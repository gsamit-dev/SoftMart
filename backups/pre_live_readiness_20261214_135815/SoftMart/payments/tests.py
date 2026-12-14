import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.forms import ProfileForm
from catalog.models import Category, License, Product
from dashboard.models import RefundRequest, SiteSettings
from orders.models import Order, OrderAction, OrderItem
from products.license_keys import encrypt_license_key, license_fingerprint
from products.models import SoftProduct, SoftProductPurchase
from sellers.models import SellerProfile
from .models import Payment
from .verification import decide_manual_payment


class ManualBkashPaymentTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.customer = User.objects.create_user(
            email='buyer@example.com', username='buyer', password='Strong-password-123',
            full_name='Test Buyer', phone_number='01700000001',
        )
        self.admin = User.objects.create_user(
            email='admin@example.com', username='admin', password='Strong-password-123',
            role='admin', is_staff=True,
        )
        self.seller = User.objects.create_user(
            email='seller@example.com', username='seller', password='Strong-password-123', role='seller',
            phone_number='01865041086',
        )
        self.category = Category.objects.create(name='Office', slug='office')
        self.product = Product.objects.create(
            title='Office App', slug='office-app', description='An office app', category=self.category,
            price=Decimal('25.00'), stock=1,
        )
        SiteSettings.objects.create(
            pk=1, bkash_payment_enabled=True, bkash_receiving_number='01712345678',
            bkash_account_type='personal', bkash_payment_instructions='Send exact amount by Send Money.',
        )
        self.order, self.payment = self.make_catalog_order('ORDER-1')

    def make_catalog_order(self, key_suffix):
        order = Order.objects.create(user=self.customer, total_amount=Decimal('25.00'))
        OrderItem.objects.create(order=order, product=self.product, quantity=1, unit_price=order.total_amount)
        license_item = License.objects.create(
            product=self.product, key_hash=hashlib.sha256(key_suffix.encode()).hexdigest(),
            key_preview=f'{key_suffix[:4]}-•••', status='reserved', order=order,
        )
        payment = Payment.objects.create(
            order=order, user=self.customer, amount=order.total_amount, provider='bkash_manual',
        )
        return order, payment

    def submit(self, payment, trx='BKTRX123456', amount='25.00', method='bkash'):
        if payment.order_id:
            url = reverse('payments:checkout', args=[payment.order_id])
        else:
            url = reverse('payments:software_checkout', args=[payment.soft_purchase_id])
        return self.client.post(url, {
            'payment_method': method,
            'sender_number': '01711112222', 'transaction_id': trx,
            'amount': amount,
            'payment_datetime': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
        })

    def admin_review(self, payment, action='approve', **fields):
        return self.client.post(reverse('dashboard:admin_manual_payment_action', args=[payment.pk]), {
            'action': action, **fields,
        })

    def test_customer_submission_is_pending_and_visible_to_admin(self):
        self.client.force_login(self.customer)
        response = self.submit(self.payment)
        self.assertRedirects(response, reverse('orders:history'))
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, 'pending')
        self.assertEqual(self.payment.transaction_id, 'BKTRX123456')
        self.assertEqual(self.order.status, 'pending')
        history = self.client.get(reverse('payments:history'))
        self.assertContains(history, 'BK')
        self.assertContains(history, '56')
        self.assertNotContains(history, 'BKTRX123456')
        self.assertContains(history, '017')
        self.assertNotContains(history, '01711112222')

        self.client.force_login(self.admin)
        response = self.client.get(reverse('dashboard:admin_manual_payments'), {'status': 'pending', 'q': 'BKTRX123456'})
        self.assertContains(response, 'BKTRX123456')
        detail = self.client.get(reverse('dashboard:admin_manual_payment_detail', args=[self.payment.pk]))
        self.assertContains(detail, 'Check the Transaction ID in the bKash or Nagad account')
        settings = self.client.get(reverse('dashboard:admin_settings'))
        self.assertContains(settings, 'Manual bKash payment settings')

    def test_admin_cannot_cancel_order_with_submitted_payment(self):
        self.client.force_login(self.customer)
        self.submit(self.payment)
        self.client.force_login(self.admin)

        response = self.client.post(reverse('dashboard:admin_order_action', args=[self.order.pk]), {
            'action': 'cancel', 'note': 'Cancel submitted order',
        }, follow=True)

        self.assertContains(response, 'A payment was submitted')
        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, 'pending')
        self.assertTrue(self.payment.submitted_at)
        self.assertEqual(License.objects.get(order=self.order).status, 'reserved')

    def test_admin_refund_routes_work_and_release_undelivered_inventory(self):
        self.payment.status = 'approved'
        self.payment.submitted_at = timezone.now()
        self.payment.save(update_fields=['status', 'submitted_at'])
        self.order.status = 'confirmed'
        self.order.save(update_fields=['status'])
        self.product.stock = 0
        self.product.save(update_fields=['stock'])
        refund = RefundRequest.objects.create(
            payment=self.payment, reason='Order could not be delivered', status='approved',
        )
        self.client.force_login(self.admin)

        refund_list = self.client.get(reverse('dashboard:admin_refunds'))
        response = self.client.post(reverse('dashboard:admin_refund_action', args=[refund.pk]), {
            'status': 'refunded', 'refund_reference': 'BKREFUND123',
        })

        self.assertEqual(refund_list.status_code, 200)
        self.assertRedirects(response, reverse('dashboard:admin_refunds'))
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.product.refresh_from_db()
        license_item = License.objects.get(product=self.product)
        self.assertEqual(self.payment.status, 'refunded')
        self.assertEqual(self.order.status, 'cancelled')
        self.assertEqual(self.product.stock, 1)
        self.assertEqual(license_item.status, 'available')
        self.assertIsNone(license_item.order_id)

    def test_admin_approval_requires_attestation_and_assigns_catalog_license(self):
        self.client.force_login(self.customer)
        self.submit(self.payment)
        self.client.force_login(self.admin)
        self.admin_review(self.payment, 'approve', verification_notes='Verified in merchant transaction history.')
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, 'pending')
        self.assertEqual(self.order.status, 'pending')

        order_response = self.client.post(
            reverse('dashboard:admin_order_action', args=[self.order.pk]), {'action': 'confirm'},
        )
        self.assertEqual(order_response.status_code, 302)

        response = self.admin_review(
            self.payment, 'approve', verified='yes',
            verification_notes='Verified in trusted merchant transaction history.',
        )
        self.assertEqual(response.status_code, 302)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        license_item = License.objects.get(order=self.order)
        self.assertEqual(self.payment.status, 'approved')
        self.assertEqual(self.order.status, 'confirmed')
        self.assertEqual(license_item.status, 'assigned')
        self.assertEqual(license_item.owner, self.customer)
        self.assertIsNotNone(license_item.assigned_at)
        self.assertEqual(license_item.expires_at, license_item.assigned_at + timedelta(days=license_item.validity_days))

    def test_admin_rejects_and_customer_can_resubmit_corrected_details(self):
        self.client.force_login(self.customer)
        self.submit(self.payment)
        self.client.force_login(self.admin)
        self.admin_review(self.payment, 'reject', rejection_reason='Transaction not found in merchant records.')
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, 'rejected')
        self.assertEqual(self.order.status, 'pending')
        self.assertEqual(self.payment.rejection_reason, 'Transaction not found in merchant records.')

        self.client.force_login(self.customer)
        self.submit(self.payment, trx='BKTRX654321')
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, 'pending')
        self.assertEqual(self.payment.transaction_id, 'BKTRX654321')

    def test_duplicate_transaction_id_is_blocked(self):
        self.client.force_login(self.customer)
        self.submit(self.payment)
        second_order, second_payment = self.make_catalog_order('ORDER-2')
        response = self.submit(second_payment)
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'transaction_id', 'This transaction ID has already been submitted.')
        second_payment.refresh_from_db()
        self.assertIsNone(second_payment.submitted_at)

    def test_incorrect_amount_is_rejected(self):
        self.client.force_login(self.customer)
        response = self.submit(self.payment, amount='24.99')
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'amount', 'The submitted amount must exactly match the order total.')
        self.payment.refresh_from_db()
        self.assertIsNone(self.payment.submitted_at)

    def test_customer_cannot_access_another_customers_payment(self):
        other = get_user_model().objects.create_user(
            email='other@example.com', username='other', password='Strong-password-123',
        )
        order = Order.objects.create(user=other, total_amount=Decimal('25.00'))
        other_payment = Payment.objects.create(order=order, user=other, amount=order.total_amount)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse('payments:checkout', args=[order.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('payments:proof', args=[other_payment.pk])).status_code, 404)

    def test_seller_cannot_approve_payment(self):
        self.client.force_login(self.seller)
        response = self.admin_review(
            self.payment, 'approve', verified='yes', verification_notes='Not permitted.',
        )
        self.assertEqual(response.status_code, 302)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, 'pending')

    def test_seller_can_approve_nagad_payment_and_admin_cannot_change_final_decision(self):
        self.product.seller = self.seller
        self.product.save(update_fields=['seller', 'updated_at'])
        SellerProfile.objects.create(
            user=self.seller, business_name='Test Seller', store_name='Test Store',
            bkash_number='01865041086', nagad_number='01865041087',
            bkash_enabled=False, nagad_enabled=True,
        )
        self.product.file.save(
            'manual-payment-download.zip',
            SimpleUploadedFile('manual-payment-download.zip', b'secure software bytes'),
            save=True,
        )
        self.addCleanup(self.product.file.delete, save=False)
        self.client.force_login(self.customer)
        checkout = self.client.get(reverse('payments:checkout', args=[self.order.pk]))
        self.assertContains(checkout, '01865041087')
        self.assertNotContains(checkout, '01865041086')
        self.submit(self.payment, trx='NAGADTRX12345', method='nagad')
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.payment_method, 'nagad')
        self.assertEqual(self.payment.seller, self.seller)

        wrong_seller = get_user_model().objects.create_user(
            email='other-seller@example.com', username='other-seller',
            password='Strong-password-123', role='seller', account_status='active',
        )
        self.client.force_login(wrong_seller)
        self.client.post(reverse('payments:seller_manual_payment_action', args=[self.payment.pk]), {
            'action': 'approve', 'verified': 'yes', 'verification_notes': 'Checked Nagad transaction history.',
        })
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, 'pending')

        self.client.force_login(self.seller)
        response = self.client.post(reverse('payments:seller_manual_payment_action', args=[self.payment.pk]), {
            'action': 'approve', 'verified': 'yes', 'verification_notes': 'Checked Nagad transaction history.',
        })
        self.assertEqual(response.status_code, 302)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        license_item = License.objects.get(order=self.order)
        self.assertEqual(self.payment.status, 'approved')
        self.assertEqual(self.payment.verified_by, self.seller)
        self.assertIsNotNone(self.payment.verified_at)
        self.assertEqual(self.order.status, 'confirmed')
        self.assertEqual(license_item.status, 'assigned')

        self.client.force_login(self.admin)
        self.client.post(reverse('dashboard:admin_manual_payment_action', args=[self.payment.pk]), {
            'action': 'reject', 'rejection_reason': 'Trying to override the seller decision.',
        })
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, 'approved')
        self.assertEqual(self.payment.verified_by, self.seller)

        self.client.force_login(self.customer)
        item = self.order.items.get()
        self.client.post(reverse('orders:request_download', args=[item.pk]))
        self.client.force_login(self.seller)
        self.client.post(reverse('sellers:approve_download_request', args=[item.pk]), {'response': 'yes'})
        item.refresh_from_db()
        self.assertEqual(item.download_request_status, 'approved')

        self.client.force_login(self.customer)
        response = self.client.get(reverse('orders:download', args=[item.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'secure software bytes')

    def test_unpaid_or_non_owner_cannot_download_catalog_file(self):
        self.product.file.save(
            'manual-payment-blocked.zip',
            SimpleUploadedFile('manual-payment-blocked.zip', b'private bytes'),
            save=True,
        )
        self.addCleanup(self.product.file.delete, save=False)
        item = self.order.items.get()
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse('orders:download', args=[item.pk])).status_code, 404)
        self.client.force_login(self.seller)
        self.assertEqual(self.client.get(reverse('orders:download', args=[item.pk])).status_code, 404)

    def test_seller_payment_verification_list_filters_to_owned_products(self):
        self.product.seller = self.seller
        self.product.save(update_fields=['seller', 'updated_at'])
        SellerProfile.objects.create(
            user=self.seller, business_name='Test Seller', store_name='Test Store',
            bkash_number='01865041086', bkash_enabled=True,
        )
        self.client.force_login(self.customer)
        submitted = self.submit(self.payment)
        self.assertEqual(submitted.status_code, 302)
        self.client.force_login(self.seller)
        response = self.client.get(reverse('sellers:inventory_payment_reviews'), {'status': 'pending', 'q': 'BKTRX123456'})
        self.assertContains(response, 'BKTRX123456')
        self.assertContains(response, 'Approve Payment')
        self.assertContains(response, 'Reject Payment')

    def test_seller_confirms_catalog_order_without_approving_payment(self):
        self.product.seller = self.seller
        self.product.save(update_fields=['seller', 'updated_at'])
        SellerProfile.objects.create(
            user=self.seller, business_name='Test Seller', store_name='Test Store',
            bkash_number='01865041086', bkash_enabled=True,
        )
        order_url = reverse('sellers:inventory_order_detail', args=[self.order.pk])
        self.client.force_login(self.seller)
        self.client.force_login(self.customer)
        self.submit(self.payment)
        self.client.force_login(self.seller)
        response = self.client.get(order_url)
        response = self.client.post(reverse('sellers:inventory_confirm_order_payment', args=[self.order.pk]), {'confirmed': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, 'pending')
        self.assertIsNone(self.payment.verified_by)
        self.assertEqual(self.order.status, 'confirmed')
        self.assertEqual(License.objects.get(order=self.order).status, 'reserved')

        self.client.force_login(self.admin)
        self.admin_review(
            self.payment, 'approve', verified='yes',
            verification_notes='Verified against trusted bKash merchant records.',
        )
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, 'approved')
        self.assertEqual(self.payment.verified_by, self.admin)
        self.assertEqual(self.order.status, 'confirmed')
        self.assertEqual(License.objects.get(order=self.order).status, 'assigned')

    def test_seller_bkash_number_is_used_for_single_seller_checkout(self):
        self.product.seller = self.seller
        self.product.save(update_fields=['seller', 'updated_at'])
        SellerProfile.objects.update_or_create(
            user=self.seller,
            defaults={
                'business_name': 'Test Seller', 'store_name': 'Test Store',
                'bkash_number': '+880 18-6504-1086',
            },
        )
        self.client.force_login(self.customer)
        response = self.client.get(reverse('payments:checkout', args=[self.order.pk]))
        self.assertContains(response, '01865041086')
        self.assertNotContains(response, '01712345678')
        self.assertTrue(response.context['can_submit'])

    def test_seller_profile_saves_valid_bkash_number(self):
        seller_profile = SellerProfile.objects.create(
            user=self.seller, business_name='Test Seller', store_name='Test Store',
        )
        form = ProfileForm(
            instance=self.seller.profile, user=self.seller, seller_profile=seller_profile,
            data={'full_name': 'Test Seller', 'phone_number': '01865041086', 'bkash_number': '+880 18-6504-1088', 'business_name': 'Test Seller', 'store_name': 'Test Store', 'address': '', 'city': '', 'country': '', 'postal_code': '', 'bio': ''},
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        seller_profile.refresh_from_db()
        self.assertEqual(seller_profile.bkash_number, '01865041088')

        invalid_form = ProfileForm(
            instance=self.seller.profile, user=self.seller, seller_profile=seller_profile,
            data={'full_name': 'Test Seller', 'phone_number': '01865041086', 'bkash_number': '12345', 'business_name': 'Test Seller', 'store_name': 'Test Store', 'address': '', 'city': '', 'country': '', 'postal_code': '', 'bio': ''},
        )
        self.assertFalse(invalid_form.is_valid())
        self.assertIn('bkash_number', invalid_form.errors)

    def test_legacy_multi_seller_order_can_use_platform_payment_account(self):
        self.product.seller = self.seller
        self.product.save(update_fields=['seller', 'updated_at'])
        other_seller = get_user_model().objects.create_user(
            email='seller2@example.com', username='seller2', password='Strong-password-123', role='seller',
            phone_number='01865041087',
        )
        other_product = Product.objects.create(
            title='Second App', slug='second-app', description='Second app', category=self.category,
            price=Decimal('25.00'), stock=1, seller=other_seller,
        )
        OrderItem.objects.create(order=self.order, product=other_product, quantity=1, unit_price=Decimal('25.00'))
        self.order.total_amount = Decimal('50.00')
        self.order.save(update_fields=['total_amount'])
        self.payment.amount = self.order.total_amount
        self.payment.save(update_fields=['amount'])
        self.client.force_login(self.customer)
        response = self.client.get(reverse('payments:checkout', args=[self.order.pk]))
        self.assertContains(response, '01712345678')
        self.assertTrue(response.context['can_submit'])

    def test_legacy_unsubmitted_multi_seller_order_is_split_without_platform_account(self):
        self.product.seller = self.seller
        self.product.save(update_fields=['seller', 'updated_at'])
        other_seller = get_user_model().objects.create_user(
            email='legacy-seller@example.com', username='legacy-seller',
            password='Strong-password-123', role='seller', phone_number='01865041087',
        )
        SellerProfile.objects.create(
            user=self.seller, business_name='Seller One', store_name='Store One',
            bkash_enabled=True, bkash_number='01865041086',
        )
        SellerProfile.objects.create(
            user=other_seller, business_name='Seller Two', store_name='Store Two',
            nagad_enabled=True, nagad_number='01865041087',
        )
        other_product = Product.objects.create(
            title='Legacy Second App', slug='legacy-second-app', description='Second seller item',
            category=self.category, seller=other_seller, price=Decimal('15.00'), stock=1,
        )
        OrderItem.objects.create(
            order=self.order, product=other_product, quantity=1, unit_price=Decimal('15.00'),
        )
        self.order.total_amount = Decimal('40.00')
        self.order.save(update_fields=['total_amount'])
        SiteSettings.objects.filter(pk=1).update(
            bkash_payment_enabled=False, bkash_receiving_number='',
        )
        self.client.force_login(self.customer)

        response = self.client.get(reverse('payments:checkout', args=[self.order.pk]))

        self.assertRedirects(response, reverse('orders:history'))
        orders = list(Order.objects.filter(user=self.customer).order_by('id'))
        self.assertEqual(len(orders), 2)
        self.assertEqual(orders[0].total_amount, Decimal('25.00'))
        self.assertEqual(orders[1].total_amount, Decimal('15.00'))
        self.assertFalse(Payment.objects.filter(order__in=orders).exists())
        seller_payment = self.client.get(reverse('payments:checkout', args=[orders[0].pk]))
        self.assertContains(seller_payment, '01865041086')
        self.assertTrue(seller_payment.context['can_submit'])

    def test_software_delivery_starts_after_admin_payment_approval_without_second_order_approval(self):
        software = SoftProduct.objects.create(
            seller=self.seller, title='Seller Software', price=Decimal('25.00'), status='published',
            requires_license_key=True, license_validity='lifetime',
        )
        purchase = SoftProductPurchase.objects.create(
            buyer=self.customer, product=software, amount_paid=Decimal('25.00'),
            license_delivery_status='pending',
        )
        SellerProfile.objects.create(
            user=self.seller, business_name='Test Seller', store_name='Test Store',
            bkash_number='01865041086', bkash_enabled=True,
        )
        key = 'SM-SELLER-KEY-1234'
        License.objects.create(
            soft_product=software, key_hash=hashlib.sha256(key.encode()).hexdigest(),
            key_fingerprint=license_fingerprint(key), key_encrypted=encrypt_license_key(key),
            key_preview='SM-S•••-1234', status='available',
        )
        payment = Payment.objects.create(
            soft_purchase=purchase, user=self.customer, amount=purchase.amount_paid, provider='bkash_manual',
        )
        self.client.force_login(self.customer)
        self.submit(payment, trx='SOFTTRX123456')
        purchase.refresh_from_db()
        self.assertFalse(purchase.is_paid)
        self.assertEqual(purchase.license_delivery_status, 'pending')

        self.client.force_login(self.admin)
        self.client.post(reverse('dashboard:admin_soft_order_action', args=[purchase.pk]), {
            'action': 'confirm', 'confirmed': 'yes',
        })
        self.admin_review(
            payment, 'approve', verified='yes',
            verification_notes='Verified against trusted bKash merchant records.',
        )
        purchase.refresh_from_db()
        payment.refresh_from_db()
        license_item = License.objects.get(soft_purchase=purchase)
        self.assertTrue(purchase.is_paid)
        self.assertEqual(purchase.order_status, 'confirmed')
        self.assertEqual(purchase.license_delivery_status, 'delivered')
        self.assertEqual(payment.status, 'approved')
        self.assertEqual(license_item.status, 'assigned')

    def test_seller_confirmation_confirms_software_order_but_admin_approves_payment(self):
        software = SoftProduct.objects.create(
            seller=self.seller, title='Seller Software', price=Decimal('25.00'), status='published',
            requires_license_key=True, license_validity='lifetime',
        )
        purchase = SoftProductPurchase.objects.create(
            buyer=self.customer, product=software, amount_paid=Decimal('25.00'), license_delivery_status='pending',
        )
        SellerProfile.objects.create(
            user=self.seller, business_name='Test Seller', store_name='Test Store',
            bkash_number='01865041086', bkash_enabled=True,
        )
        key = 'SM-SELLER-KEY-5678'
        License.objects.create(
            soft_product=software, key_hash=hashlib.sha256(key.encode()).hexdigest(),
            key_fingerprint=license_fingerprint(key), key_encrypted=encrypt_license_key(key),
            key_preview='SM-Sâ€¢â€¢â€¢-5678', status='available',
        )
        payment = Payment.objects.create(
            soft_purchase=purchase, user=self.customer, amount=purchase.amount_paid, provider='bkash_manual',
        )
        self.client.force_login(self.customer)
        self.submit(payment, trx='SOFTSELLER123')

        self.client.force_login(self.seller)
        response = self.client.post(
            reverse('sellers:inventory_confirm_soft_payment', args=[purchase.pk]),
            {'confirmed': 'yes', 'action': 'confirm'},
        )
        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual(payment.status, 'pending')
        self.assertEqual(purchase.order_status, 'confirmed')
        self.assertFalse(purchase.is_paid)

        self.client.force_login(self.admin)
        self.admin_review(
            payment, 'approve', verified='yes',
            verification_notes='Verified against trusted bKash merchant records.',
        )
        payment.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual(payment.status, 'approved')
        self.assertEqual(payment.verified_by, self.admin)
        self.assertTrue(purchase.is_paid)
        self.assertEqual(purchase.license_delivery_status, 'delivered')
        self.assertEqual(License.objects.get(soft_purchase=purchase).status, 'assigned')


class ManualPaymentDecisionConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        User = get_user_model()
        self.customer = User.objects.create_user(email='race-buyer@example.com', username='race-buyer', password='Strong-password-123')
        self.seller = User.objects.create_user(email='race-seller@example.com', username='race-seller', password='Strong-password-123', role='seller', account_status='active')
        self.admin = User.objects.create_user(email='race-admin@example.com', username='race-admin', password='Strong-password-123', role='admin', is_staff=True)
        category = Category.objects.create(name='Race Category', slug='race-category')
        product = Product.objects.create(
            title='Race Product', slug='race-product', description='Product', category=category,
            seller=self.seller, price=Decimal('10.00'), stock=1,
        )
        self.order = Order.objects.create(user=self.customer, total_amount=Decimal('10.00'))
        OrderItem.objects.create(order=self.order, product=product, quantity=1, unit_price=Decimal('10.00'))
        License.objects.create(product=product, key_hash='test-hash', status='reserved', order=self.order)
        self.payment = Payment.objects.create(
            order=self.order, user=self.customer, seller=self.seller, amount=Decimal('10.00'),
            provider='bkash_manual', payment_method='bkash', status='pending',
            submitted_at=timezone.now(), transaction_id='RACETRX123456', sender_number='01711112222',
        )

    def test_simultaneous_seller_approval_and_admin_rejection_only_record_one_decision(self):
        barrier = Barrier(2)

        def decide(actor, action):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                try:
                    decide_manual_payment(
                        self.payment.pk, actor=actor, action=action,
                        verification_notes='Matched account history.' if action == 'approve' else '',
                        rejection_reason='Not found in account history.' if action == 'reject' else '',
                    )
                    return ('changed', actor.pk, action)
                except ValidationError:
                    return ('final', actor.pk, action)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda args: decide(*args), [(self.seller, 'approve'), (self.admin, 'reject')]))
        self.assertEqual(sum(result[0] == 'changed' for result in results), 1)
        self.payment.refresh_from_db()
        self.assertIn(self.payment.status, {'approved', 'rejected'})
        winner = next(result for result in results if result[0] == 'changed')
        self.assertEqual(self.payment.verified_by_id, winner[1])
        self.assertEqual(
            OrderAction.objects.filter(order=self.order, action__in=['payment_approved', 'payment_rejected']).count(),
            1,
        )
