from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.core.cache import cache
from unittest.mock import patch

from orders.models import Order, OrderItem, Review
from payments.models import Payment

from .models import Category, License, Product
from dashboard.models import ChatMessage


class SellerAndReviewTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name='Utilities', slug='utilities')
        self.seller = get_user_model().objects.create_user(
            email='seller@example.com', username='seller', password='strong-password-123',
            phone_number='01900000000', role='seller',
        )
        self.customer = get_user_model().objects.create_user(
            email='customer@example.com', username='customer', password='strong-password-123',
            phone_number='01600000000', role='customer',
        )

    def test_seller_can_upload_and_archive_own_product(self):
        self.client.login(email='seller@example.com', password='strong-password-123')
        response = self.client.post(reverse('sellers:product_add'), {
            'title': 'Backup Tool', 'short_description': 'Back up files', 'description': 'Full test description',
            'category': self.category.id, 'license_type': 'Lifetime', 'duration_days': 365,
            'price': '30.00', 'discount_price': '20.00', 'stock': 3,
            'operating_system': 'windows', 'status': 'published',
        })
        self.assertRedirects(response, reverse('sellers:products'))
        product = Product.objects.get(title='Backup Tool')
        self.assertEqual(product.seller, self.seller)
        self.assertEqual(product.get_price(), Decimal('20.00'))

        response = self.client.post(reverse('sellers:product_archive', args=[product.id]))
        self.assertRedirects(response, reverse('sellers:products'))
        product.refresh_from_db()
        self.assertEqual(product.status, 'archived')

    def test_only_a_customer_who_bought_the_product_can_review(self):
        product = Product.objects.create(
            title='Cleaner', slug='cleaner', description='Test product', category=self.category,
            seller=self.seller, price=Decimal('10.00'), stock=1,
        )
        order = Order.objects.create(user=self.customer, total_amount=Decimal('10.00'), status='paid')
        OrderItem.objects.create(order=order, product=product, quantity=1, unit_price=Decimal('10.00'))
        Payment.objects.create(order=order, user=self.customer, amount=order.total_amount, status='approved')
        self.client.login(email='customer@example.com', password='strong-password-123')

        response = self.client.post(reverse('catalog:submit_review', args=[product.slug]), {
            'rating': '5', 'comment': 'Very useful.',
        })
        self.assertRedirects(response, f"{reverse('catalog:product_detail', args=[product.slug])}#reviews")
        self.assertEqual(Review.objects.get(product=product, user=self.customer).rating, 5)
        product.refresh_from_db()
        self.assertEqual(product.rating, 5)


class AvailableLicenseOwnerRepairTests(TestCase):
    def test_repair_command_dry_run_and_apply_are_safe_and_repeatable(self):
        owner = get_user_model().objects.create_user(
            email='stale-owner@example.com', username='stale-owner', password='strong-password-123',
        )
        category = Category.objects.create(name='Repair', slug='repair')
        product = Product.objects.create(
            title='Repair license', slug='repair-license', description='Test',
            category=category, price=Decimal('10.00'), stock=1,
        )
        license_item = License.objects.create(
            product=product, owner=owner, status='available', key_hash='hash',
        )

        output = StringIO()
        call_command('repair_available_license_owners', stdout=output)
        license_item.refresh_from_db()
        self.assertIn('Dry run: 1', output.getvalue())
        self.assertEqual(license_item.owner_id, owner.pk)

        output = StringIO()
        call_command('repair_available_license_owners', '--apply', stdout=output)
        license_item.refresh_from_db()
        self.assertIsNone(license_item.owner_id)
        self.assertEqual(license_item.status, 'available')
        self.assertIn('Repaired 1', output.getvalue())

        output = StringIO()
        call_command('repair_available_license_owners', '--apply', stdout=output)
        self.assertIn('Repaired 0', output.getvalue())


class SupportChatRateLimitTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    @patch('catalog.views.answer_support_message', return_value='Local test reply')
    def test_reply_endpoint_returns_429_after_user_limit(self, _answer):
        user = get_user_model().objects.create_user(
            email='chat-rate@example.com', username='chat-rate', password='strong-password-123',
        )
        self.client.force_login(user)
        ChatMessage.objects.create(user=user, role='user', text='How do downloads work?')

        for _ in range(10):
            self.assertEqual(self.client.get(reverse('catalog:support_chat_reply')).status_code, 200)
        limited = self.client.get(reverse('catalog:support_chat_reply'))

        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited['Retry-After'], '60')
        self.assertEqual(limited.json()['error'], 'rate_limited')

    def test_public_message_limit_returns_controlled_json_429(self):
        self.client.get(reverse('catalog:support_chat'))  # establish anonymous session
        url = reverse('catalog:support_chat')
        for index in range(20):
            self.assertEqual(self.client.post(
                url, {'message': f'Question {index}'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            ).status_code, 200)
        limited = self.client.post(
            url, {'message': 'One more question'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.json()['error'], 'rate_limited')

    def test_shared_ip_limit_applies_across_authenticated_users(self):
        from types import SimpleNamespace
        from catalog.views import _support_chat_rate_limited

        factory = RequestFactory()
        for user_id in range(60):
            request = factory.post('/support/chat/', {'message': 'Question'})
            request.user = SimpleNamespace(is_authenticated=True, pk=user_id)
            request.META['REMOTE_ADDR'] = '192.0.2.10'
            self.assertFalse(_support_chat_rate_limited(request, 'message'))

        last_request = factory.post('/support/chat/', {'message': 'Over shared IP limit'})
        last_request.user = SimpleNamespace(is_authenticated=True, pk=999)
        last_request.META['REMOTE_ADDR'] = '192.0.2.10'
        self.assertTrue(_support_chat_rate_limited(last_request, 'message'))
