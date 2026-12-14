from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from .models import AdminActivityLog, SecurityEvent, SellerPayout, SiteSettings, UserActivityLog


class AdminSecurityEventsTests(TestCase):
    def test_admin_security_events_renders_deleted_account_rows(self):
        admin = get_user_model().objects.create_user(
            email='admin-security@example.com', username='admin-security',
            password='test-password', role='admin', is_staff=True,
        )
        SecurityEvent.objects.create(user=None, email='', event='login_failure')
        UserActivityLog.objects.create(user=None, role='customer', action='login', target='anonymized')
        self.client.force_login(admin)

        response = self.client.get(reverse('dashboard:admin_security_events'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Unknown account')
        self.assertContains(response, 'Anonymized account')

    def test_non_admin_cannot_view_security_events(self):
        customer = get_user_model().objects.create_user(
            email='customer-security@example.com', username='customer-security',
            password='test-password', role='customer',
        )
        self.client.force_login(customer)

        response = self.client.get(reverse('dashboard:admin_security_events'))

        self.assertRedirects(response, reverse('dashboard:home'))


class AdminActivityLogPaginationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_user(
            email='activity-admin@example.com', username='activity-admin',
            password='test-password', role='admin', is_staff=True,
        )
        AdminActivityLog.objects.bulk_create([
            AdminActivityLog(
                admin=cls.admin, action='settings_update',
                target=f'entry-{index:02d}',
            )
            for index in range(65)
        ])

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('dashboard:admin_activity_log')

    def test_first_page_has_no_previous_and_keeps_action_filter(self):
        response = self.client.get(self.url, {'page': 1, 'action': 'settings_update'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].number, 1)
        self.assertIsNone(response.context['previous_page'])
        self.assertEqual(response.context['next_page'], 2)
        self.assertNotContains(response, 'Previous')
        self.assertContains(response, '?page=2&amp;action=settings_update')

    def test_middle_page_has_both_navigation_links(self):
        response = self.client.get(self.url, {'page': 2, 'action': 'settings_update'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].number, 2)
        self.assertEqual(response.context['previous_page'], 1)
        self.assertEqual(response.context['next_page'], 3)
        self.assertContains(response, '?page=1&amp;action=settings_update')
        self.assertContains(response, '?page=3&amp;action=settings_update')

    def test_last_page_has_no_next(self):
        response = self.client.get(self.url, {'page': 3})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].number, 3)
        self.assertEqual(response.context['page_obj'].paginator.num_pages, 3)
        self.assertEqual(response.context['next_page'], None)
        self.assertNotContains(response, 'Next')

    def test_missing_zero_negative_and_invalid_pages_fall_back_to_first(self):
        for query in ({}, {'page': '0'}, {'page': '-1'}, {'page': 'invalid'}):
            with self.subTest(query=query):
                response = self.client.get(self.url, query)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['page_obj'].number, 1)
                self.assertIsNone(response.context['previous_page'])

    def test_page_beyond_last_falls_back_to_last(self):
        response = self.client.get(self.url, {'page': '999'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].number, 3)
        self.assertIsNone(response.context['next_page'])


class AdminPayoutWorkflowTests(TestCase):
    def setUp(self):
        from products.models import SoftProduct, SoftProductPurchase

        User = get_user_model()
        self.admin = User.objects.create_user(
            email='payout-admin@example.com', username='payout-admin',
            password='Strong-password-123', role='admin', is_staff=True,
        )
        self.seller = User.objects.create_user(
            email='payout-seller@example.com', username='payout-seller',
            password='Strong-password-123', role='seller',
        )
        SiteSettings.objects.create(pk=1, seller_commission_percent=10)
        product = SoftProduct.objects.create(
            seller=self.seller, title='Payout test software', price='100.00',
            file=SimpleUploadedFile('payout.zip', b'software'),
        )
        SoftProductPurchase.objects.create(
            buyer=User.objects.create_user(
                email='payout-buyer@example.com', username='payout-buyer',
                password='Strong-password-123',
            ),
            product=product, amount_paid='100.00', is_paid=True,
            payment_status='paid', order_status='confirmed',
        )

    def test_admin_can_create_and_settle_or_fail_payout_once(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('dashboard:admin_payments'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('dashboard:admin_record_payout'))

        create_url = reverse('dashboard:admin_record_payout')
        self.client.post(create_url, {
            'seller_id': self.seller.pk, 'amount': '25.00', 'status': 'pending',
        })
        pending = SellerPayout.objects.get(seller=self.seller)
        action_url = reverse('dashboard:admin_payout_action', args=[pending.pk])
        payout_page = self.client.get(reverse('dashboard:admin_payments'))
        self.assertContains(payout_page, action_url)
        self.client.post(action_url, {'status': 'paid', 'reference': 'PAYOUT-PAID-01'})
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'paid')
        self.assertEqual(pending.reference, 'PAYOUT-PAID-01')

        self.client.post(action_url, {'status': 'failed'})
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'paid')

        self.client.post(create_url, {
            'seller_id': self.seller.pk, 'amount': '20.00', 'status': 'pending',
        })
        failed = SellerPayout.objects.exclude(pk=pending.pk).get(seller=self.seller)
        failed_url = reverse('dashboard:admin_payout_action', args=[failed.pk])
        self.client.post(failed_url, {'status': 'paid', 'reference': 'PAYOUT-PAID-01'})
        failed.refresh_from_db()
        self.assertEqual(failed.status, 'pending')
        self.client.post(failed_url, {'status': 'failed'})
        failed.refresh_from_db()
        self.assertEqual(failed.status, 'failed')
        self.client.post(failed_url, {'status': 'paid', 'reference': 'PAYOUT-FAILED-01'})
        failed.refresh_from_db()
        self.assertEqual(failed.status, 'failed')

    def test_non_admin_cannot_record_or_settle_payouts(self):
        self.client.force_login(self.seller)
        response = self.client.get(reverse('dashboard:admin_payments'))
        self.assertRedirects(response, reverse('dashboard:home'))
        self.client.post(reverse('dashboard:admin_record_payout'), {
            'seller_id': self.seller.pk, 'amount': '10.00', 'status': 'paid',
            'reference': 'NO-ACCESS',
        })
        self.assertFalse(SellerPayout.objects.filter(seller=self.seller).exists())
