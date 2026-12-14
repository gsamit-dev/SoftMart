from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.utils import timezone
from datetime import timedelta
from smtplib import SMTPException
from unittest.mock import patch

from .phone_utils import normalize_bd_mobile
from .forms import ProfileForm, RegistrationForm
from sellers.models import SellerProfile
from otp.models import OTP


class BangladeshMobileNormalizationTests(SimpleTestCase):
    def test_local_country_code_and_bangla_formats_normalize(self):
        self.assertEqual(normalize_bd_mobile('01865041086'), '01865041086')
        self.assertEqual(normalize_bd_mobile('+880 18-6504-1086'), '01865041086')
        self.assertEqual(normalize_bd_mobile('০১৮৬৫০৪১০৮৬'), '01865041086')
        self.assertEqual(normalize_bd_mobile('008801865041086'), '01865041086')

    def test_incomplete_or_invalid_number_is_rejected(self):
        self.assertEqual(normalize_bd_mobile('65041086'), '')
        self.assertEqual(normalize_bd_mobile('+880 12 6504 1086'), '')


class SellerBkashProfileTests(TestCase):
    def test_seller_profile_page_creates_profile_and_saves_bkash_number(self):
        seller = get_user_model().objects.create_user(
            email='profile-seller@example.com', username='profile-seller',
            password='test-password', role='seller',
        )
        self.client.force_login(seller)

        page = self.client.get(reverse('accounts:profile'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'bKash receiving number')

        response = self.client.post(reverse('accounts:profile'), {
            'full_name': 'Profile Seller', 'phone_number': '', 'bkash_number': '+880 18-6504-1086',
            'address': '', 'city': '', 'country': '', 'postal_code': '', 'bio': '',
        })

        self.assertRedirects(response, reverse('accounts:profile'))
        seller_profile = SellerProfile.objects.get(user=seller)
        self.assertEqual(seller_profile.bkash_number, '01865041086')

    def test_seller_bkash_number_saves_independently_of_unique_phone_number(self):
        User = get_user_model()
        existing_customer = User.objects.create_user(
            email='customer@example.com', username='customer', password='test-password',
            phone_number='01865041086',
        )
        seller = User.objects.create_user(
            email='seller@example.com', username='seller', password='test-password', role='seller',
        )
        seller_profile = SellerProfile.objects.create(
            user=seller, business_name='Seller', store_name='Seller Store',
        )

        form = ProfileForm(
            data={
                'full_name': 'Seller', 'phone_number': '', 'bkash_number': '+880 18-6504-1086',
                'address': '', 'city': '', 'country': '', 'postal_code': '', 'bio': '',
            },
            instance=seller.profile, user=seller, seller_profile=seller_profile,
        )

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        seller_profile.refresh_from_db()
        self.assertEqual(seller_profile.bkash_number, existing_customer.phone_number)


class ForgotPasswordEmailFailureTests(TestCase):
    @patch('accounts.views._send_password_reset_email', side_effect=SMTPException('mail server unavailable'))
    def test_email_failure_returns_user_to_reset_form(self, send_email):
        user = get_user_model().objects.create_user(
            email='reset-user@example.com', username='reset-user', password='test-password',
            is_email_verified=True,
        )

        response = self.client.post(reverse('accounts:forgot_password'), {'email': user.email})

        self.assertRedirects(response, reverse('accounts:forgot_password'))
        send_email.assert_called_once()


class PasswordResetOtpConsumptionTests(TestCase):
    def test_password_reset_otp_is_consumed_before_reset_step(self):
        user = get_user_model().objects.create_user(
            email='reset-otp@example.com', username='reset-otp', password='strong-password-123',
        )
        OTP.objects.create(
            user=user, purpose='password_reset', code=make_password('654321'),
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        session = self.client.session
        session['reset_user_id'] = user.pk
        session.save()

        response = self.client.post(reverse('accounts:forgot_password_verify'), {
            **{f'd{index}': digit for index, digit in enumerate('654321', start=1)},
        })

        self.assertRedirects(response, reverse('accounts:forgot_password_reset'))
        self.assertTrue(OTP.objects.get(user=user, purpose='password_reset').is_used)


class PasswordMinimumLengthTests(TestCase):
    short_password = 'A9x!'
    minimum_password = 'V7!nQ'
    long_password = 'New-unique-passphrase-42!'

    def test_registration_enforces_five_characters(self):
        self.assertEqual(
            next(v['OPTIONS']['min_length'] for v in settings.AUTH_PASSWORD_VALIDATORS
                 if v['NAME'].endswith('MinimumLengthValidator')),
            5,
        )
        base = {
            'full_name': 'Policy Customer', 'email': 'policy-register@example.com',
            'phone_number': '01700000009', 'role': 'customer',
        }
        short = RegistrationForm({**base, 'password1': self.short_password, 'password2': self.short_password})
        self.assertFalse(short.is_valid())
        self.assertIn('password2', short.errors)

        minimum = RegistrationForm({**base, 'password1': self.minimum_password, 'password2': self.minimum_password})
        self.assertTrue(minimum.is_valid(), minimum.errors)

        long = RegistrationForm({**base, 'password1': self.long_password, 'password2': self.long_password})
        self.assertTrue(long.is_valid(), long.errors)

    def test_password_change_rejects_four_and_accepts_five_characters(self):
        user = get_user_model().objects.create_user(
            email='policy-change@example.com', username='policy-change',
            password='Original-strong-pass-12',
        )
        self.client.force_login(user)
        url = reverse('accounts:change_password')

        response = self.client.post(url, {
            'current_password': 'Original-strong-pass-12', 'new_password': self.short_password,
        })
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.check_password('Original-strong-pass-12'))

        response = self.client.post(url, {
            'current_password': 'Original-strong-pass-12', 'new_password': self.minimum_password,
        })
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertTrue(user.check_password(self.minimum_password))

    def test_otp_password_reset_rejects_four_and_accepts_five_characters(self):
        user = get_user_model().objects.create_user(
            email='policy-reset@example.com', username='policy-reset',
            password='Original-strong-pass-12',
        )
        session = self.client.session
        session['reset_verified_user_id'] = user.pk
        session.save()
        url = reverse('accounts:forgot_password_reset')

        response = self.client.post(url, {
            'new_password': self.short_password, 'confirm_password': self.short_password,
        })
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.check_password('Original-strong-pass-12'))

        response = self.client.post(url, {
            'new_password': self.minimum_password, 'confirm_password': self.minimum_password,
        })
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertTrue(user.check_password(self.minimum_password))
