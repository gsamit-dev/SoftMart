from decimal import Decimal
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cart.models import Cart, CartItem
from catalog.models import Category, License, Product
from dashboard.models import SiteSettings
from orders.models import FraudAssessment, Order, OrderAction, OrderItem
from orders.services import expire_unpaid_orders, release_order_reservations
from payments.models import Payment
from sellers.models import SellerProfile


class CheckoutFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email='buyer@example.com', username='buyer', password='strong-password-123', phone_number='01700000000'
        )
        category = Category.objects.create(name='Productivity', slug='productivity')
        self.product = Product.objects.create(
            title='Office Suite', slug='office-suite', description='Test product', category=category,
            price=Decimal('25.00'), stock=1,
        )
        self.license = License.objects.create(
            product=self.product, key_hash=make_password('AAAA-BBBB-CCCC'), key_preview='AAAA-…-CCCC'
        )
        cart = Cart.objects.create(user=self.user)
        CartItem.objects.create(cart=cart, product=self.product, quantity=1)
        SiteSettings.objects.create(pk=1, bkash_payment_enabled=True, bkash_receiving_number='01712345678')
        self.client.login(email='buyer@example.com', password='strong-password-123')

    def test_checkout_submits_manual_payment_and_remains_unpaid(self):
        response = self.client.post(reverse('orders:checkout'))
        self.assertRedirects(response, reverse('payments:checkout', args=[1]))
        order = Order.objects.get()
        self.product.refresh_from_db()
        self.license.refresh_from_db()
        self.assertEqual(self.product.stock, 0)
        self.assertEqual(self.license.status, 'reserved')
        self.assertEqual(self.license.order, order)

        response = self.client.post(reverse('payments:checkout', args=[order.id]), {
            'sender_number': '01711111111', 'transaction_id': 'BKTRX123456',
            'amount': '25.00', 'payment_datetime': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
        })
        self.assertRedirects(response, reverse('orders:history'))
        payment = order.payment
        order.refresh_from_db()
        self.assertEqual(payment.status, 'pending')
        self.assertIsNotNone(payment.submitted_at)
        self.assertEqual(order.status, 'pending')

    def test_cancelling_a_pending_order_releases_stock_and_license(self):
        self.client.post(reverse('orders:checkout'))
        order = Order.objects.get()

        response = self.client.post(reverse('orders:cancel', args=[order.id]))
        self.assertRedirects(response, reverse('orders:history'))
        self.product.refresh_from_db()
        self.license.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(order.status, 'cancelled')
        self.assertEqual(self.product.stock, 1)
        self.assertEqual(self.license.status, 'available')
        self.assertIsNone(self.license.order)

    def test_old_unpaid_order_expires_and_releases_inventory(self):
        order = Order.objects.create(user=self.user, total_amount=Decimal('25.00'))
        OrderItem.objects.create(order=order, product=self.product, quantity=1, unit_price=Decimal('25.00'))
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(minutes=31))
        self.product.stock = 0
        self.product.save(update_fields=['stock'])
        self.license.status = 'reserved'
        self.license.order = order
        self.license.save(update_fields=['status', 'order'])

        count = expire_unpaid_orders(now=timezone.now())

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.license.refresh_from_db()
        self.assertEqual(count, 1)
        self.assertEqual(order.status, 'expired')
        self.assertEqual(self.product.stock, 1)
        self.assertEqual(self.license.status, 'available')
        self.assertIsNone(self.license.order_id)
        self.assertTrue(order.actions.filter(action='expired').exists())

    def test_order_with_submitted_payment_does_not_expire(self):
        order = Order.objects.create(user=self.user, total_amount=Decimal('25.00'))
        OrderItem.objects.create(order=order, product=self.product, quantity=1, unit_price=Decimal('25.00'))
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(minutes=31))
        Payment.objects.create(
            order=order, user=self.user, amount=order.total_amount,
            submitted_at=timezone.now(), transaction_id='OLDPAYMENT123',
        )

        count = expire_unpaid_orders(now=timezone.now())

        order.refresh_from_db()
        self.assertEqual(count, 0)
        self.assertEqual(order.status, 'pending')

    def test_releasing_reservations_clears_stale_owner_and_assignment_metadata(self):
        order = Order.objects.create(user=self.user, total_amount=Decimal('25.00'))
        self.license.owner = self.user
        self.license.order = order
        self.license.status = 'reserved'
        self.license.assigned_at = timezone.now()
        self.license.valid_from = self.license.assigned_at
        self.license.expires_at = self.license.assigned_at + timedelta(days=365)
        self.license.save(update_fields=['owner', 'order', 'status', 'assigned_at', 'valid_from', 'expires_at'])

        released = release_order_reservations(order)

        self.license.refresh_from_db()
        self.assertEqual(released, 1)
        self.assertEqual(self.license.status, 'available')
        self.assertIsNone(self.license.order_id)
        self.assertIsNone(self.license.owner_id)
        self.assertIsNone(self.license.assigned_at)
        self.assertIsNone(self.license.valid_from)
        self.assertIsNone(self.license.expires_at)

    def test_cannot_cancel_order_after_payment_was_submitted(self):
        self.client.post(reverse('orders:checkout'))
        order = Order.objects.get()
        payment_url = reverse('payments:checkout', args=[order.pk])
        self.client.get(payment_url)
        self.client.post(payment_url, {
            'sender_number': '01711111111', 'transaction_id': 'BKTRXCANCEL1',
            'amount': '25.00', 'payment_datetime': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
        })

        response = self.client.post(reverse('orders:cancel', args=[order.pk]), follow=True)
        self.assertEqual(response.redirect_chain[-1][0], reverse('orders:history'))
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.license.refresh_from_db()
        self.assertEqual(order.status, 'pending')
        self.assertIsNotNone(order.payment.submitted_at)
        self.assertEqual(self.product.stock, 0)
        self.assertEqual(self.license.status, 'reserved')
        self.assertContains(response, 'payment has already been submitted')

    def test_multi_seller_cart_creates_payable_separate_orders(self):
        seller_one = get_user_model().objects.create_user(
            email='one@example.com', username='seller-one', password='strong-password-123',
            phone_number='01800000001', role='seller',
        )
        seller_two = get_user_model().objects.create_user(
            email='two@example.com', username='seller-two', password='strong-password-123',
            phone_number='01800000002', role='seller',
        )
        SellerProfile.objects.create(
            user=seller_one, business_name='Seller One', store_name='One Store',
            bkash_enabled=True, bkash_number='01800000001',
        )
        SellerProfile.objects.create(
            user=seller_two, business_name='Seller Two', store_name='Two Store',
            nagad_enabled=True, nagad_number='01800000002',
        )
        self.product.seller = seller_one
        self.product.save(update_fields=['seller', 'updated_at'])
        second_product = Product.objects.create(
            title='Backup Tool', slug='backup-tool', description='Second test product',
            category=self.product.category, seller=seller_two, price=Decimal('40.00'), stock=1,
        )
        second_license = License.objects.create(
            product=second_product, key_hash=make_password('DDDD-EEEE-FFFF'), key_preview='DDDD-…-FFFF',
        )
        CartItem.objects.create(cart=self.user.cart, product=second_product, quantity=1)

        response = self.client.post(reverse('orders:checkout'))
        self.assertRedirects(response, reverse('orders:history'))
        orders = list(Order.objects.filter(user=self.user).order_by('id'))
        self.assertEqual(len(orders), 2)
        self.assertEqual(orders[0].total_amount, Decimal('25.00'))
        self.assertEqual(orders[1].total_amount, Decimal('40.00'))
        self.assertEqual(FraudAssessment.objects.filter(order__in=orders).count(), 2)
        self.assertEqual(CartItem.objects.filter(cart=self.user.cart).count(), 0)
        self.assertEqual(orders[0].items.get().product.seller, seller_one)
        self.assertEqual(orders[1].items.get().product.seller, seller_two)
        second_license.refresh_from_db()
        self.assertEqual(second_license.order, orders[1])
        payment_page = self.client.get(reverse('payments:checkout', args=[orders[1].pk]))
        self.assertContains(payment_page, '01800000002')
        self.assertTrue(payment_page.context['can_submit'])

    def test_checkout_does_not_create_order_without_seller_payment_method(self):
        seller = get_user_model().objects.create_user(
            email='no-payment@example.com', username='seller-no-payment',
            password='strong-password-123', phone_number='01800000003', role='seller',
        )
        self.product.seller = seller
        self.product.save(update_fields=['seller', 'updated_at'])

        response = self.client.post(reverse('orders:checkout'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Payment is not configured')
        self.assertFalse(Order.objects.filter(user=self.user).exists())
        self.product.refresh_from_db()
        self.license.refresh_from_db()
        self.assertEqual(self.product.stock, 1)
        self.assertEqual(self.license.status, 'available')
