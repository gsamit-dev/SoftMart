import hashlib
import json
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import Client, SimpleTestCase, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from datetime import timedelta
from django.utils import timezone
from PIL import Image

from catalog.models import License
from dashboard.models import SiteSettings
from notifications.models import Notification
from products.license_keys import encrypt_license_key, license_fingerprint, parse_license_upload
from products.forms import SoftProductForm
from products.models import LicenseActivation, SoftProduct, SoftProductPurchase
from payments.models import Payment
from otp.models import OTP
from sellers.models import SellerProfile
from sellers.forms import SellerProductForm
from accounts.forms import AvatarForm
from products import ai_services


class SoftProductPriceValidationTests(TestCase):
    def test_discount_cannot_exceed_zero_regular_price(self):
        form = SoftProductForm(data={
            'title': 'Invalid price', 'short_description': '', 'description': '',
            'price': '0.00', 'discount_price': '10.00', 'version': '',
            'license_type': 'Lifetime', 'duration_days': '365',
            'operating_system': 'windows', 'status': 'pending',
        }, files={'file': SimpleUploadedFile('software.zip', b'software')})

        self.assertFalse(form.is_valid())
        self.assertIn('Discount price cannot exceed the regular price.', form.errors['discount_price'])

    def test_database_rejects_discount_above_regular_price(self):
        seller = get_user_model().objects.create_user(
            email='price-seller@example.com', username='price-seller', password='test-password',
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SoftProduct.objects.create(
                    seller=seller, title='Invalid price', price='0.00', discount_price='10.00',
                    file=SimpleUploadedFile('software.zip', b'software'),
                )


class PillowImageUploadCompatibilityTests(TestCase):
    def setUp(self):
        self.image_bytes = BytesIO()
        Image.new('RGB', (2, 2), color='blue').save(self.image_bytes, format='PNG')
        self.image_bytes.seek(0)

    def image_upload(self, name='test.png'):
        return SimpleUploadedFile(name, self.image_bytes.getvalue(), content_type='image/png')

    def test_profile_avatar_image_field_accepts_png(self):
        user = get_user_model().objects.create_user(
            email='pillow-avatar@example.com', username='pillow-avatar', password='strong-password-123',
        )
        form = AvatarForm(files={'avatar': self.image_upload()}, instance=user)
        self.assertTrue(form.is_valid(), form.errors)

    def test_catalog_product_image_field_accepts_png(self):
        from catalog.models import Category

        category = Category.objects.create(name='Image tools', slug='image-tools')
        form = SellerProductForm(data={
            'title': 'Image upload product', 'short_description': 'test', 'description': 'test description',
            'category': category.pk, 'brand': '', 'version': '', 'license_type': 'Lifetime',
            'duration_days': 365, 'price': '10.00', 'discount_price': '0.00', 'stock': 1,
            'operating_system': 'windows', 'status': 'draft', 'is_featured': False,
        }, files={'image': self.image_upload()})
        self.assertTrue(form.is_valid(), form.errors)

    def test_software_product_image_field_accepts_png(self):
        form = SoftProductForm(data={
            'title': 'Software image upload', 'short_description': '', 'description': '',
            'price': '10.00', 'discount_price': '0.00', 'version': '', 'license_type': 'Lifetime',
            'duration_days': 365, 'operating_system': 'windows', 'status': 'draft',
        }, files={
            'image': self.image_upload(), 'file': SimpleUploadedFile('tool.zip', b'zip data'),
        })
        self.assertTrue(form.is_valid(), form.errors)


class GeminiFallbackTests(SimpleTestCase):
    def test_timeout_quota_and_invalid_key_errors_return_fallback(self):
        for error in (TimeoutError('request timeout'), RuntimeError('quota exceeded'), PermissionError('invalid key')):
            client = type('FakeGeminiClient', (), {})()
            client.models = type('FakeModels', (), {
                'generate_content': lambda _self, **_kwargs: (_ for _ in ()).throw(error),
            })()
            with self.subTest(error=type(error).__name__), patch.object(ai_services, '_get_gemini', return_value=client):
                self.assertEqual(ai_services._gemini_generate('offline test prompt', fallback='local fallback'), 'local fallback')

    def test_chatbot_uses_faq_fallback_for_timeout_quota_and_invalid_key(self):
        for error in (TimeoutError('request timeout'), RuntimeError('quota exceeded'), PermissionError('invalid key')):
            client = type('FakeGeminiClient', (), {})()
            client.models = type('FakeModels', (), {
                'generate_content': lambda _self, **_kwargs: (_ for _ in ()).throw(error),
            })()
            with self.subTest(error=type(error).__name__), patch.object(ai_services, '_get_gemini', return_value=client):
                reply = ai_services.answer_support_message('How do I make a bKash payment?')
                self.assertIn('bKash', reply)

    @override_settings(GEMINI_API_KEY='test-only-key', GEMINI_TIMEOUT_MS=1234)
    def test_lazy_client_uses_configured_request_timeout(self):
        from google import genai
        with patch.object(ai_services, '_gemini_client', None), patch.object(genai, 'Client') as client_factory:
            client_factory.return_value = object()
            ai_services._get_gemini()
            self.assertEqual(client_factory.call_args.kwargs['http_options'].timeout, 1234)


class SoftProductBuyNowPaymentFlowTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.buyer = User.objects.create_user(
            email='buy-now-buyer@example.com', username='buy-now-buyer',
            password='Strong-password-123', role='customer',
        )
        self.seller = User.objects.create_user(
            email='buy-now-seller@example.com', username='buy-now-seller',
            password='Strong-password-123', role='seller',
        )
        self.admin = User.objects.create_user(
            email='buy-now-admin@example.com', username='buy-now-admin',
            password='Strong-password-123', role='admin', is_staff=True,
        )
        SellerProfile.objects.create(
            user=self.seller, business_name='Buy Now Seller', store_name='Buy Now Store',
            bkash_enabled=True, bkash_number='01800000010',
        )
        self.product = SoftProduct.objects.create(
            seller=self.seller, title='Buy Now Tool', price='10.00',
            file=SimpleUploadedFile('buy-now.zip', b'software'),
        )
        self.license = License.objects.create(
            soft_product=self.product, key_hash=hashlib.sha256(b'BUY-NOW-KEY-123').hexdigest(),
            key_fingerprint=license_fingerprint('BUY-NOW-KEY-123'),
            key_encrypted=encrypt_license_key('BUY-NOW-KEY-123'),
            key_preview='BUY-â€¢â€¢â€¢', status='available',
        )

    def test_buy_now_manual_payment_approval_and_license_assignment(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.buyer)
        buy_url = reverse('products:buy', args=[self.product.slug])
        page = client.get(buy_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, reverse('products:pay', args=[self.product.slug]))
        self.assertContains(page, 'csrfmiddlewaretoken')
        csrf_token = client.cookies['csrftoken'].value

        response = client.post(reverse('products:pay', args=[self.product.slug]), {
            'csrfmiddlewaretoken': csrf_token,
        }, HTTP_X_CSRFTOKEN=csrf_token)
        purchase = SoftProductPurchase.objects.get(buyer=self.buyer, product=self.product)
        self.assertRedirects(response, reverse('payments:software_checkout', args=[purchase.pk]))
        checkout = client.get(reverse('payments:software_checkout', args=[purchase.pk]))
        self.assertEqual(checkout.status_code, 200)

        response = client.post(reverse('payments:software_checkout', args=[purchase.pk]), {
            'csrfmiddlewaretoken': csrf_token,
            'payment_method': 'bkash', 'sender_number': '01711111111',
            'transaction_id': 'BUYNOWTRX1234', 'amount': '10.00',
            'payment_datetime': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
        })
        self.assertRedirects(response, reverse('payments:history'))
        payment = Payment.objects.get(soft_purchase=purchase)
        self.assertIsNotNone(payment.submitted_at)
        self.assertEqual(payment.status, 'pending')

        client.force_login(self.admin)
        with patch('payments.services._send_software_license_email', return_value=True):
            response = client.post(reverse('dashboard:admin_manual_payment_action', args=[payment.pk]), {
                'csrfmiddlewaretoken': csrf_token,
                'action': 'approve', 'verified': 'yes',
                'verification_notes': 'Verified against the seller payment account.',
            })
        self.assertEqual(response.status_code, 302)

        purchase.refresh_from_db()
        payment.refresh_from_db()
        self.license.refresh_from_db()
        self.assertEqual(payment.status, 'approved')
        self.assertTrue(purchase.is_paid)
        self.assertEqual(purchase.license_delivery_status, 'delivered')
        self.assertEqual(self.license.status, 'assigned')
        self.assertEqual(self.license.owner, self.buyer)


class LicenseKeyImportTests(TestCase):
    def test_csv_parser_reports_duplicate_and_invalid_rows(self):
        upload = SimpleUploadedFile(
            'keys.csv',
            b'license_key,notes\nFIRST-VALID-KEY,one\nFIRST-VALID-KEY,two\nshort,no\n',
            content_type='text/csv',
        )

        rows, errors = parse_license_upload(upload)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['notes'], 'one')
        self.assertEqual(len(errors), 2)

    def test_xlsx_parser_reads_key_and_notes_columns(self):
        content = BytesIO()
        sheet = '''<?xml version="1.0" encoding="UTF-8"?>
        <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
          <row r="1"><c r="A1" t="inlineStr"><is><t>license_key</t></is></c><c r="B1" t="inlineStr"><is><t>notes</t></is></c></row>
          <row r="2"><c r="A2" t="inlineStr"><is><t>XLSX-VALID-KEY-01</t></is></c><c r="B2" t="inlineStr"><is><t>spreadsheet</t></is></c></row>
        </sheetData></worksheet>'''
        with ZipFile(content, 'w') as workbook:
            workbook.writestr('xl/worksheets/sheet1.xml', sheet)
        upload = SimpleUploadedFile('keys.xlsx', content.getvalue())

        rows, errors = parse_license_upload(upload)

        self.assertEqual(errors, [])
        self.assertEqual(rows[0]['key'], 'XLSX-VALID-KEY-01')
        self.assertEqual(rows[0]['notes'], 'spreadsheet')


class LicenseValidationApiTests(TestCase):
    def setUp(self):
        seller = get_user_model().objects.create_user(
            email='api-seller@example.com', username='api-seller', password='pass12345', role='seller',
        )
        buyer = get_user_model().objects.create_user(
            email='api-buyer@example.com', username='api-buyer', password='pass12345',
        )
        product = SoftProduct.objects.create(
            seller=seller, title='API license product', price='10.00',
            file=SimpleUploadedFile('api-product.zip', b'software'),
            license_validity='365',
        )
        self.license_key = 'VALID-API-LICENSE-KEY'
        self.device_id = 'device-id-for-validation'
        self.purchase = SoftProductPurchase.objects.create(
            buyer=buyer, product=product, amount_paid='10.00', is_paid=True,
            order_status='confirmed', license_delivery_status='delivered',
            license_key_hash=hashlib.sha256(self.license_key.encode('utf-8')).hexdigest(),
        )
        device_hash = hashlib.sha256(self.device_id.encode('utf-8')).hexdigest()
        self.activation = LicenseActivation.objects.create(
            purchase=self.purchase,
            device_fingerprint_hash=device_hash,
            authorized_device_hashes=[device_hash],
            activated_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=30),
        )
        self.url = reverse('products:api_validate_license')

    def validate(self):
        return self.client.post(self.url, data=json.dumps({
            'license_key': self.license_key,
            'device_id': self.device_id,
        }), content_type='application/json')

    def test_blocked_activation_is_not_valid(self):
        self.activation.is_blocked = True
        self.activation.save(update_fields=['is_blocked'])

        response = self.validate()

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['status'], 'blocked')

    def test_expired_activation_is_not_valid(self):
        self.activation.expires_at = timezone.now() - timedelta(seconds=1)
        self.activation.save(update_fields=['expires_at'])

        response = self.validate()

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['status'], 'inactive_or_wrong_device')

    def test_active_unblocked_activation_stays_valid(self):
        response = self.validate()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'valid')


class DeviceActivationOtpTests(TestCase):
    def test_device_otp_is_consumed_with_activation_in_one_flow(self):
        seller = get_user_model().objects.create_user(
            email='device-seller@example.com', username='device-seller', password='strong-password-123', role='seller',
        )
        buyer = get_user_model().objects.create_user(
            email='device-buyer@example.com', username='device-buyer', password='strong-password-123',
        )
        product = SoftProduct.objects.create(
            seller=seller, title='OTP device test', price='10.00',
            file=SimpleUploadedFile('otp-device.zip', b'software'), license_validity='365',
        )
        purchase = SoftProductPurchase.objects.create(
            buyer=buyer, product=product, amount_paid='10.00', is_paid=True, order_status='confirmed',
        )
        device_hash = hashlib.sha256(b'device-for-otp-test').hexdigest()
        activation = LicenseActivation.objects.create(
            purchase=purchase, pending_device_fingerprint_hash=device_hash,
        )
        otp = OTP.objects.create(
            user=buyer, activation=activation, purpose='device_activation',
            code=make_password('123456'), expires_at=timezone.now() + timedelta(minutes=5),
        )
        self.client.force_login(buyer)
        session = self.client.session
        session.update({
            'license_activation_id': activation.pk,
            'license_otp_id': otp.pk,
            'license_device_hash': device_hash,
            'license_otp_purpose': 'device_activation',
        })
        session.save()

        response = self.client.post(reverse('products:verify_device_otp'), {'code': '123456'})

        self.assertRedirects(response, reverse('products:detail', args=[product.slug]))
        activation.refresh_from_db()
        otp.refresh_from_db()
        self.assertEqual(activation.device_fingerprint_hash, device_hash)
        self.assertEqual(activation.authorized_device_hashes, [device_hash])
        self.assertTrue(otp.is_used)


class SellerLicenseInventoryTests(TestCase):
    def setUp(self):
        self.seller = get_user_model().objects.create_user(
            email='seller@example.com', username='seller', password='pass12345',
            role='seller', account_status='active',
        )
        self.other_seller = get_user_model().objects.create_user(
            email='other@example.com', username='other', password='pass12345',
            role='seller', account_status='active',
        )
        self.client.force_login(self.seller)

    @patch('sellers.inventory_views.encrypt_license_key', return_value='encrypted-test-value')
    def test_add_software_creates_key_for_logged_in_seller(self, encrypt_key):
        response = self.client.post(
            reverse('sellers:inventory_product_add') + '?type=soft',
            {
                'product_type': 'soft',
                'title': 'Seller Software',
                'short_description': 'Test software',
                'description': 'Test description',
                'price': '12.00',
                'discount_price': '0.00',
                'version': '1.0',
                'license_type': 'Annual',
                'duration_days': '365',
                'operating_system': 'windows',
                'requires_license_key': 'on',
                'license_delivery_method': 'dashboard_only',
                'license_device_type': 'single',
                'license_validity': '365',
                'license_activation_limit': '1',
                'license_entry_method': 'manual',
                'manual_license_keys': 'SELLER-TEST-KEY-001',
                'action': 'save_product',
                'file': SimpleUploadedFile('software.zip', b'test-file'),
            },
        )

        self.assertRedirects(response, reverse('sellers:inventory_products'))
        product = SoftProduct.objects.get(title='Seller Software')
        key = License.objects.get(soft_product=product)
        self.assertEqual(product.seller, self.seller)
        self.assertEqual(key.key_encrypted, 'encrypted-test-value')
        self.assertNotIn('SELLER-TEST-KEY-001', key.key_hash)
        encrypt_key.assert_called_once_with('SELLER-TEST-KEY-001')

    def test_inventory_never_lists_another_sellers_keys(self):
        own = SoftProduct.objects.create(
            seller=self.seller, title='Own software', price='10.00',
            file=SimpleUploadedFile('own.zip', b'own'),
        )
        foreign = SoftProduct.objects.create(
            seller=self.other_seller, title='Foreign software', price='10.00',
            file=SimpleUploadedFile('foreign.zip', b'foreign'),
        )
        License.objects.create(soft_product=own, key_hash='own-hash', key_fingerprint='own-fingerprint', key_encrypted='encrypted-own', key_preview='OWN-â€¢â€¢', status='available')
        License.objects.create(soft_product=foreign, key_hash='foreign-hash', key_fingerprint='foreign-fingerprint', key_encrypted='encrypted-foreign', key_preview='FOREIGN', status='available')

        response = self.client.get(reverse('sellers:inventory_licenses'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'OWN-â€¢â€¢')
        self.assertNotContains(response, 'FOREIGN')
        products_response = self.client.get(reverse('sellers:inventory_products') + '?type=soft')
        self.assertContains(products_response, 'Add License Keys')

    def test_paid_purchase_waits_for_stock_then_receives_one_key(self):
        from payments.services import assign_available_soft_product_licenses

        buyer = get_user_model().objects.create_user(
            email='buyer@example.com', username='buyer', password='pass12345', role='customer',
        )
        product = SoftProduct.objects.create(
            seller=self.seller, title='Stocked software', price='10.00',
            file=SimpleUploadedFile('stocked.zip', b'software'),
        )
        purchase = SoftProductPurchase.objects.create(
            buyer=buyer, product=product, amount_paid='10.00', order_status='confirmed',
        )
        payment = Payment.objects.create(
            soft_purchase=purchase, user=buyer, amount='10.00', provider='bkash_manual',
            sender_number='01711112222', transaction_id='STOCKTRX1234',
            submitted_at=timezone.now(), status='pending',
        )
        admin = get_user_model().objects.create_user(
            email='admin@example.com', username='admin', password='pass12345', role='admin', is_staff=True,
        )
        self.client.force_login(admin)
        self.client.post(reverse('dashboard:admin_manual_payment_action', args=[payment.pk]), {
            'action': 'approve', 'verified': 'yes',
            'verification_notes': 'Verified using merchant records.',
        })
        purchase.refresh_from_db()
        self.assertEqual(purchase.license_delivery_status, 'pending')
        self.assertTrue(Notification.objects.filter(user=buyer, message__icontains='pending seller stock').exists())

        License.objects.create(
            soft_product=product, key_hash='stock-key-hash', key_fingerprint='stock-key-fingerprint',
            key_encrypted='encrypted-stock-key', key_preview='STOC-â€¢â€¢', status='available',
        )
        with patch('products.license_keys.decrypt_license_key', return_value='REAL-STOCK-KEY-001'), \
             patch('payments.services._send_software_license_email'):
            self.assertEqual(assign_available_soft_product_licenses(product), 1)

        purchase.refresh_from_db()
        license_item = License.objects.get(soft_product=product)
        self.assertEqual(purchase.license_delivery_status, 'delivered')
        self.assertEqual(license_item.status, 'assigned')
        self.assertEqual(license_item.owner, buyer)
