from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core import mail
from django.test import TestCase
from django.test import TransactionTestCase
from django.urls import reverse
from django.db import close_old_connections
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import re
from datetime import timedelta
from django.utils import timezone

from .models import OTP
from .services import consume_otp


class OTPTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email='verify@example.com', username='verify', password='strong-password-123', phone_number='01800000000'
        )
        self.client.login(email='verify@example.com', password='strong-password-123')

    def test_request_otp_hashes_the_code_and_sends_an_email(self):
        response = self.client.post(reverse('otp:request'))
        self.assertRedirects(response, reverse('otp:verify'))
        otp = OTP.objects.get(user=self.user)
        code = re.search(r'Your OTP is:\s*(\d{6})', mail.outbox[0].body).group(1)
        self.assertNotEqual(otp.code, code)
        self.assertEqual(len(mail.outbox), 1)

        response = self.client.post(reverse('otp:verify'), {
            **{f'd{index}': digit for index, digit in enumerate(code, start=1)},
        })
        self.assertRedirects(response, reverse('dashboard:home'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_email_verified)
        reused = self.client.post(reverse('otp:verify'), {
            **{f'd{index}': digit for index, digit in enumerate(code, start=1)},
        })
        self.assertEqual(reused.status_code, 302)
        otp.refresh_from_db()
        self.assertTrue(otp.is_used)

    def test_invalid_otp_attempt_is_incremented(self):
        otp = OTP.objects.create(
            user=self.user, purpose='email', code=make_password('123456'),
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        session = self.client.session
        session['otp_user_id'] = self.user.pk
        session.save()

        self.client.post(reverse('otp:verify'), {
            **{f'd{index}': digit for index, digit in enumerate('000000', start=1)},
        })
        otp.refresh_from_db()
        self.assertEqual(otp.attempts, 1)

    def test_expired_otp_cannot_be_consumed_or_charged(self):
        otp = OTP.objects.create(
            user=self.user, purpose='email', code=make_password('123456'),
            expires_at=timezone.now() - timedelta(seconds=1),
        )

        consumed, error = consume_otp(user=self.user, purpose='email', code='123456')

        self.assertIsNone(consumed)
        self.assertEqual(error, 'expired')
        otp.refresh_from_db()
        self.assertFalse(otp.is_used)
        self.assertEqual(otp.attempts, 0)

    def test_otp_at_attempt_limit_cannot_be_consumed_or_charged_again(self):
        otp = OTP.objects.create(
            user=self.user, purpose='email', code=make_password('123456'),
            expires_at=timezone.now() + timedelta(minutes=5), attempts=OTP.MAX_ATTEMPTS,
        )

        consumed, error = consume_otp(user=self.user, purpose='email', code='123456')

        self.assertIsNone(consumed)
        self.assertEqual(error, 'attempts')
        otp.refresh_from_db()
        self.assertFalse(otp.is_used)
        self.assertEqual(otp.attempts, OTP.MAX_ATTEMPTS)

    def test_seller_becomes_active_after_email_otp_verification(self):
        User = get_user_model()
        seller = User.objects.create_user(
            email='pending-seller@example.com', username='pending-seller',
            password='strong-password-123', role=User.ROLE_SELLER,
            account_status='pending', is_active=False,
        )
        OTP.objects.create(
            user=seller, purpose='email', code=make_password('123456'),
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        session = self.client.session
        session['otp_user_id'] = seller.pk
        session.save()

        response = self.client.post(reverse('otp:verify'), {
            **{f'd{index}': digit for index, digit in enumerate('123456', start=1)},
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('accounts:login'))
        seller.refresh_from_db()
        self.assertTrue(seller.is_email_verified)
        self.assertEqual(seller.account_status, 'active')
        self.assertTrue(seller.is_active)


class OTPConcurrentConsumptionTests(TransactionTestCase):
    reset_sequences = True

    def test_only_one_concurrent_request_consumes_the_same_otp(self):
        user = get_user_model().objects.create_user(
            email='otp-race@example.com', username='otp-race', password='strong-password-123',
        )
        otp = OTP.objects.create(
            user=user, purpose='email', code=make_password('123456'),
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        barrier = Barrier(2)

        def verify_from_separate_connection():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                consumed, error = consume_otp(user=user, purpose='email', code='123456')
                return consumed is not None, error
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _index: verify_from_separate_connection(), range(2)))

        self.assertEqual(sum(success for success, _error in results), 1, results)
        otp.refresh_from_db()
        self.assertTrue(otp.is_used)
