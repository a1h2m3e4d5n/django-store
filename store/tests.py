from unittest.mock import patch

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from .models import Book, Category

class BookModelTests(TestCase):
    """اختبارات نموذج الكتاب وحساب الأسعار."""

    def test_current_price_without_discount(self):
        book = Book(
            title="كتاب تجريبي",
            price=Decimal("100.00"),
            discount_price=Decimal("70.00"),
            is_discount_active=False,
        )

        self.assertEqual(book.current_price, Decimal("100.00"))

    def test_current_price_with_active_discount(self):
        book = Book(
            title="كتاب تجريبي",
            price=Decimal("100.00"),
            discount_price=Decimal("70.00"),
            is_discount_active=True,
        )

        self.assertEqual(book.current_price, Decimal("70.00"))

    def test_current_price_when_discount_price_is_missing(self):
        book = Book(
            title="كتاب تجريبي",
            price=Decimal("100.00"),
            discount_price=None,
            is_discount_active=True,
        )

        self.assertEqual(book.current_price, Decimal("100.00"))

class StoreViewsTests(TestCase):
    """اختبارات الصفحات الأساسية والسلة."""

    def setUp(self):
        self.category = Category.objects.create(
            name="قسم الاختبارات",
            is_active=True,
        )

        # منع معالجة صورة الغلاف أثناء الاختبار؛
        # نختبر منطق المتجر وليس ضغط الصور.
        with patch(
            "store.models.optimize_image_to_webp",
            side_effect=lambda image: image,
        ):
            self.book = Book.objects.create(
                title="كتاب الاختبار",
                description="وصف تجريبي للكتاب",
                price=Decimal("100.00"),
                discount_price=Decimal("80.00"),
                is_discount_active=True,
                cover_image="test/cover.webp",
                is_visible=True,
            )

        self.book.categories.add(self.category)

    def test_home_page_returns_success(self):
        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)

    def test_book_detail_page_returns_success(self):
        response = self.client.get(
            reverse("book_detail", args=[self.book.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["book"], self.book)

    def test_category_detail_page_returns_success(self):
        response = self.client.get(
            reverse("category_detail", args=[self.category.id])
        )

        self.assertEqual(response.status_code, 200)

    def test_add_book_to_cart(self):
        response = self.client.get(
            reverse("add_to_cart", args=[self.book.id])
        )

        self.assertEqual(response.status_code, 302)

        cart = self.client.session.get("cart", {})

        self.assertIn(str(self.book.id), cart)
        self.assertEqual(
            cart[str(self.book.id)]["quantity"],
            1,
        )

        self.assertEqual(
            cart[str(self.book.id)]["price"],
            80.0,
        )

    def test_adding_same_book_increases_quantity(self):
        url = reverse("add_to_cart", args=[self.book.id])

        self.client.get(url)
        self.client.get(url)

        cart = self.client.session.get("cart", {})

        self.assertEqual(
            cart[str(self.book.id)]["quantity"],
            2,
        )

    def test_remove_book_from_cart(self):
        self.client.get(
            reverse("add_to_cart", args=[self.book.id])
        )

        response = self.client.get(
            reverse("remove_from_cart", args=[self.book.id])
        )

        self.assertEqual(response.status_code, 302)

        cart = self.client.session.get("cart", {})

        self.assertNotIn(str(self.book.id), cart)
