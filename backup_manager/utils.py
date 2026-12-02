import os
from django.conf import settings
from django.core.management import call_command
from datetime import datetime
from .models import DatabaseBackup

def create_backup():
    backup_dir = settings.BACKUP_DIR
    os.makedirs(backup_dir, exist_ok=True)

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f'backup_{timestamp}.json'
    filepath = os.path.join(backup_dir, filename)

    with open(filepath, 'w', encoding='utf-8') as f:
        call_command(
            'dumpdata',
            '--natural-foreign',
            '--natural-primary',
            '-e', 'contenttypes',
            '-e', 'auth.Permission',
            '-e', 'sessions',
            '-e', 'admin.LogEntry',
            stdout=f
        )

    size = os.path.getsize(filepath)
    backup = DatabaseBackup.objects.create(
        file_name=filename,
        file_path=filepath,
        size=size
    )
    return backup

def restore_backup(backup_id):
    backup = DatabaseBackup.objects.get(id=backup_id)
    filepath = backup.file_path

    if not os.path.exists(filepath):
        raise FileNotFoundError("ملف النسخة غير موجود")

    # مسح كل بيانات قاعدة البيانات
    call_command('flush', '--noinput')
    # استعادة النسخة
    call_command('loaddata', filepath)

# ---------------------------------------------------------------------------
# نسخ واستعادة ملفات MEDIA_ROOT بشكل مستقل عن قاعدة البيانات
# ---------------------------------------------------------------------------
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from django.utils import timezone
from .models import MediaBackup


def _media_backup_dir():
    directory = Path(settings.BACKUP_DIR) / "media"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _make_media_zip(destination):
    media_root = Path(settings.MEDIA_ROOT).resolve()
    if not media_root.exists() or not media_root.is_dir():
        raise FileNotFoundError(f"مجلد الوسائط غير موجود: {media_root}")

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for current, dirs, files in os.walk(media_root, followlinks=False):
            current_path = Path(current)
            # لا نتبع الروابط الرمزية ولا نضعها داخل النسخة.
            dirs[:] = [d for d in dirs if not (current_path / d).is_symlink()]
            relative_dir = current_path.relative_to(media_root)
            if relative_dir != Path(".") and not dirs and not files:
                archive.writestr(relative_dir.as_posix().rstrip("/") + "/", "")
            for filename in files:
                source = current_path / filename
                if source.is_symlink() or not source.is_file():
                    continue
                relative = source.relative_to(media_root).as_posix()
                archive.write(source, relative)
    return destination


def create_media_backup(file_prefix="media_backup"):
    backup_dir = _media_backup_dir()
    timestamp = timezone.localtime().strftime("%Y%m%d_%H%M%S_%f")
    filename = f"{file_prefix}_{timestamp}.zip"
    filepath = backup_dir / filename
    _make_media_zip(filepath)
    return MediaBackup.objects.create(
        file_name=filename,
        file_path=str(filepath),
        size=filepath.stat().st_size,
    )



def _safe_zip_members(archive, staging_dir):
    """Validate every ZIP member before extracting anything."""
    root = Path(staging_dir).resolve()
    members = archive.infolist()
    if len(members) > 100000:
        raise ValueError("ملف ZIP يحتوي على عدد كبير جداً من العناصر.")

    total_size = 0
    for info in members:
        name = info.filename
        if not name or "\x00" in name or "\\" in name:
            raise ValueError("مسار غير صالح داخل ملف ZIP.")

        member = PurePosixPath(name)
        if (
            member.is_absolute()
            or not member.parts
            or any(part in ("..", "") for part in member.parts)
            or (member.parts and ":" in member.parts[0])
        ):
            raise ValueError("ملف ZIP يحتوي على مسار غير آمن.")

        mode = (info.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(mode):
            raise ValueError("لا يُسمح باستعادة الروابط الرمزية.")

        target = (root / Path(*member.parts)).resolve()
        if target != root and root not in target.parents:
            raise ValueError("محاولة استخراج ملف خارج مجلد الاستعادة.")

        total_size += info.file_size
        if total_size > 10 * 1024 * 1024 * 1024:
            raise ValueError("حجم الملفات بعد فك الضغط يتجاوز الحد المسموح (10GB).")

    return members


def _extract_media_archive(archive_path, destination):
    """Extract a previously validated archive into an empty staging directory."""
    destination = Path(destination)
    with zipfile.ZipFile(archive_path, "r") as archive:
        members = _safe_zip_members(archive, destination)
        for info in members:
            member = PurePosixPath(info.filename)
            target = (destination / Path(*member.parts)).resolve()
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, open(target, "wb") as dest:
                    shutil.copyfileobj(source, dest)


def _clear_directory_contents(directory):
    directory = Path(directory)
    if not directory.exists():
        return
    for child in directory.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def _ensure_no_symlink_path(root, target):
    """Prevent existing symlinks inside MEDIA_ROOT from redirecting a merge outside it."""
    root = Path(root).resolve()
    target = Path(target)
    if target != root and root not in target.parents:
        raise ValueError("مسار الاستعادة يقع خارج مجلد media.")
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("تعذر الدمج لأن المسار المستهدف يحتوي على رابط رمزي.")


def restore_media_backup(backup_id, restore_mode="merge"):
    """
    restore_mode='merge': keep existing files and skip colliding paths.
    restore_mode='replace': replace all media contents after making a safety ZIP.
    """
    if restore_mode not in {"merge", "replace"}:
        raise ValueError("طريقة الاستعادة غير صالحة.")

    backup = MediaBackup.objects.get(pk=backup_id)
    archive_path = Path(backup.file_path)
    if not archive_path.is_file():
        raise FileNotFoundError("ملف النسخة الاحتياطية غير موجود.")

    media_root = Path(settings.MEDIA_ROOT).resolve()
    media_root.parent.mkdir(parents=True, exist_ok=True)
    backup_dir = _media_backup_dir()
    timestamp = timezone.localtime().strftime("%Y%m%d_%H%M%S_%f")

    safety_record = None
    media_existed = media_root.exists()
    if restore_mode == "replace" and media_existed:
        if not media_root.is_dir():
            raise NotADirectoryError(f"مسار الوسائط ليس مجلداً: {media_root}")
        safety_file = backup_dir / f"before_restore_{timestamp}.zip"
        _make_media_zip(safety_file)
        safety_record = MediaBackup.objects.create(
            file_name=safety_file.name,
            file_path=str(safety_file),
            size=safety_file.stat().st_size,
        )

    staging = Path(tempfile.mkdtemp(prefix="media_restore_", dir=str(media_root.parent)))
    try:
        # Validate and extract the complete ZIP before changing the current media.
        _extract_media_archive(archive_path, staging)
        media_root.mkdir(parents=True, exist_ok=True)

        if restore_mode == "replace":
            _clear_directory_contents(media_root)
            for child in staging.iterdir():
                shutil.move(str(child), str(media_root / child.name))
        else:
            # Merge without deleting or overwriting existing files.
            for current, dirs, files in os.walk(staging):
                current_path = Path(current)
                relative_dir = current_path.relative_to(staging)
                target_dir = media_root / relative_dir
                target_dir.mkdir(parents=True, exist_ok=True)

                for dirname in dirs:
                    directory_target = target_dir / dirname
                    _ensure_no_symlink_path(media_root, directory_target)
                    if directory_target.exists() and not directory_target.is_dir():
                        continue
                    directory_target.mkdir(parents=True, exist_ok=True)

                for filename in files:
                    source = current_path / filename
                    target = target_dir / filename
                    _ensure_no_symlink_path(media_root, target)
                    if target.exists():
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(source), str(target))

    except Exception:
        # If replacement fails, try restoring the previous media from its safety ZIP.
        if restore_mode == "replace":
            try:
                _clear_directory_contents(media_root)
                if safety_record and Path(safety_record.file_path).is_file():
                    rollback_staging = Path(
                        tempfile.mkdtemp(prefix="media_rollback_", dir=str(media_root.parent))
                    )
                    try:
                        _extract_media_archive(safety_record.file_path, rollback_staging)
                        for child in rollback_staging.iterdir():
                            shutil.move(str(child), str(media_root / child.name))
                    finally:
                        shutil.rmtree(rollback_staging, ignore_errors=True)
            except Exception:
                # Preserve the original exception; the safety ZIP remains available.
                pass
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return safety_record
