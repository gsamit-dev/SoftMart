from decimal import Decimal
from datetime import timedelta
from django.utils import timezone

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from catalog.models import Category, License, Product
from orders.models import Order, OrderItem
from payments.models import Payment
from products.license_keys import encrypt_license_key, license_fingerprint


class SellerLicenseManagementTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.seller = User.objects.create_user(email='keyseller@example.com', username='keyseller', password='Pass-12345', role='seller', account_status='active')
        self.other_seller = User.objects.create_user(email='otherkeyseller@example.com', username='otherkeyseller', password='Pass-12345', role='seller', account_status='active')
        self.category = Category.objects.create(name='License Test', slug='license-test')
        self.product = Product.objects.create(title='Key Product', slug='key-product', description='Test', category=self.category, seller=self.seller, price=Decimal('10.00'))
        self.other_product = Product.objects.create(title='Other Product', slug='other-product', description='Test', category=self.category, seller=self.other_seller, price=Decimal('10.00'))
        self.client.force_login(self.seller)

    def test_manual_entry_is_encrypted_unique_and_keeps_validity_for_assignment(self):
        url = reverse('sellers:inventory_license_manage')
        response = self.client.post(url, {
            'action': 'manual_add', 'product_id': self.product.pk,
            'license_key': 'MANUAL-KEY-0001', 'validity_days': '180',
        })
        self.assertEqual(response.status_code, 302)
        key = License.objects.get(product=self.product)
        self.assertEqual(key.status, 'available')
        self.assertEqual(key.validity_days, 180)
        self.assertNotEqual(key.key_encrypted, 'MANUAL-KEY-0001')
        self.assertEqual(key.key_fingerprint, license_fingerprint('MANUAL-KEY-0001'))
        self.client.post(url, {'action': 'manual_add', 'product_id': self.product.pk, 'license_key': 'MANUAL-KEY-0001', 'validity_days': '365'})
        self.assertEqual(License.objects.filter(product=self.product).count(), 1)

    def test_bulk_preview_shows_row_errors_and_confirmation_imports_only_valid_keys(self):
        csv_data = b'license_key,validity_days\nBULK-KEY-00001,90\nBULK-KEY-00001,90\n,30\nINVALID-KEY-0001,zero\n'
        preview = self.client.post(reverse('sellers:inventory_license_manage'), {
            'action': 'preview_upload', 'product_id': self.product.pk,
            'license_file': SimpleUploadedFile('keys.csv', csv_data, content_type='text/csv'),
        })
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context['preview']['total'], 4)
        self.assertEqual(preview.context['preview']['valid'], 1)
        self.assertEqual(preview.context['preview']['duplicates'], 1)
        self.assertEqual(preview.context['preview']['empty'], 1)
        self.assertEqual(preview.context['preview']['invalid'], 1)
        token = preview.context['preview']['token']
        result = self.client.post(reverse('sellers:inventory_license_manage'), {
            'action': 'confirm_upload', 'product_id': self.product.pk, 'token': token,
        })
        self.assertEqual(result.status_code, 302)
        imported = License.objects.get(product=self.product)
        self.assertEqual(imported.validity_days, 90)
        self.assertEqual(imported.status, 'available')

    def test_seller_cannot_manage_another_sellers_product_or_keys(self):
        response = self.client.post(reverse('sellers:inventory_license_manage'), {
            'action': 'manual_add', 'product_id': self.other_product.pk,
            'license_key': 'UNAUTHORIZED-KEY', 'validity_days': '365',
        })
        self.assertEqual(response.status_code, 404)
        self.assertFalse(License.objects.filter(product=self.other_product).exists())

    def test_customer_downloads_hide_keys_until_approval_and_from_other_customers(self):
        User = get_user_model()
        buyer = User.objects.create_user(email='downloadbuyer@example.com', username='downloadbuyer', password='Pass-12345')
        stranger = User.objects.create_user(email='stranger@example.com', username='stranger', password='Pass-12345')
        order = Order.objects.create(user=buyer, total_amount=Decimal('10.00'), status='confirmed')
        OrderItem.objects.create(order=order, product=self.product, quantity=1, unit_price=Decimal('10.00'))
        key_value = 'PRIVATE-DOWNLOAD-KEY'
        License.objects.create(
            product=self.product, key_hash='hashed', key_fingerprint=license_fingerprint(key_value),
            key_encrypted=encrypt_license_key(key_value), key_preview='PRIV-KEY',
            status='assigned', owner=buyer, order=order, assigned_at=timezone.now(),
            valid_from=timezone.now(), validity_days=365, expires_at=timezone.now() + timedelta(days=365),
        )
        payment = Payment.objects.create(order=order, user=buyer, amount=Decimal('10.00'), status='pending')
        self.client.force_login(buyer)
        waiting = self.client.get(reverse('orders:my_downloads'))
        self.assertNotContains(waiting, key_value)
        payment.status = 'approved'
        payment.save(update_fields=['status'])
        visible = self.client.get(reverse('orders:my_downloads'))
        self.assertContains(visible, key_value)
        self.client.force_login(stranger)
        private = self.client.get(reverse('orders:my_downloads'))
        self.assertNotContains(private, key_value)

    def test_admin_can_access_global_license_management(self):
        User = get_user_model()
        admin = User.objects.create_user(email='licenseadmin@example.com', username='licenseadmin', password='Pass-12345', role='admin', is_staff=True)
        self.client.force_login(admin)
        response = self.client.get(reverse('dashboard:admin_license_manage'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Add license keys')
        self.assertContains(response, self.product.title)

    def test_assigned_license_expires_when_checked_after_its_validity(self):
        license_item = License.objects.create(
            product=self.product, key_hash='expired-hash', key_fingerprint=license_fingerprint('EXPIRED-KEY-01'),
            status='assigned', validity_days=30, owner=self.seller,
            assigned_at=timezone.now() - timedelta(days=31), expires_at=timezone.now() - timedelta(seconds=1),
        )
        self.assertTrue(license_item.mark_expired_if_due())
        license_item.refresh_from_db()
        self.assertEqual(license_item.status, 'expired')

