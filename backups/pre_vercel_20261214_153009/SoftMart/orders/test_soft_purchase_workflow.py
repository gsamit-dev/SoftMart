from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from dashboard.models import RefundRequest
from payments.models import Payment
from payments.verification import decide_manual_payment
from products.models import SoftProduct, SoftProductPurchase
from orders.services import decide_soft_purchase


class SoftPurchasePaymentTransitionTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.buyer = User.objects.create_user(
            email='transition-buyer@example.com', username='transition-buyer',
            password='Strong-password-123', role='customer',
        )
        self.seller = User.objects.create_user(
            email='transition-seller@example.com', username='transition-seller',
            password='Strong-password-123', role='seller',
        )
        self.admin = User.objects.create_user(
            email='transition-admin@example.com', username='transition-admin',
            password='Strong-password-123', role='admin', is_staff=True,
        )
        self.product = SoftProduct.objects.create(
            seller=self.seller, title='Transition Tool', price='20.00',
            file=SimpleUploadedFile('transition.zip', b'software'),
        )
        self.purchase = SoftProductPurchase.objects.create(
            buyer=self.buyer, product=self.product, amount_paid='20.00',
            order_status='pending',
        )
        self.payment = Payment.objects.create(
            soft_purchase=self.purchase, user=self.buyer, seller=self.seller,
            amount='20.00', provider='bkash_manual',
        )

    def submit_payment(self, transaction_id='SOFTTRX12345'):
        self.payment.transaction_id = transaction_id
        self.payment.submitted_at = timezone.now()
        self.payment.save(update_fields=['transaction_id', 'submitted_at'])
        return transaction_id

    def test_rejection_is_allowed_before_payment_submission(self):
        purchase, changed, error = decide_soft_purchase(
            self.purchase.pk, actor=self.seller, action='reject', note='Not available',
        )

        self.assertTrue(changed, error)
        self.assertEqual(purchase.order_status, 'rejected')
        self.assertEqual(self.payment.status, 'pending')

    def test_rejection_and_admin_cancellation_are_blocked_for_submitted_payment(self):
        transaction_id = self.submit_payment()

        rejected, changed, error = decide_soft_purchase(
            self.purchase.pk, actor=self.seller, action='reject',
        )
        self.assertFalse(changed)
        self.assertIn('submitted payment', error)
        cancelled, changed, error = decide_soft_purchase(
            self.purchase.pk, actor=self.admin, action='cancel',
        )
        self.assertFalse(changed)
        self.assertIn('submitted payment', error)
        self.purchase.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.purchase.order_status, 'pending')
        self.assertEqual(self.payment.transaction_id, transaction_id)
        self.assertEqual(self.payment.status, 'pending')

    def test_payment_rejection_resolves_submission_and_keeps_transaction_history(self):
        transaction_id = self.submit_payment()

        payment, _, _ = decide_manual_payment(
            self.payment.pk, actor=self.admin, action='reject',
            rejection_reason='Not found in merchant records.',
        )
        self.assertEqual(payment.status, 'rejected')
        self.assertEqual(payment.transaction_id, transaction_id)

        purchase, changed, error = decide_soft_purchase(
            self.purchase.pk, actor=self.seller, action='reject',
        )
        self.assertTrue(changed, error)
        self.assertEqual(purchase.order_status, 'rejected')
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).transaction_id, transaction_id)

    def test_payment_cannot_be_decided_twice(self):
        self.submit_payment()
        decide_manual_payment(
            self.payment.pk, actor=self.admin, action='reject',
            rejection_reason='Transaction could not be verified.',
        )

        with self.assertRaises(ValidationError):
            decide_manual_payment(
                self.payment.pk, actor=self.admin, action='approve',
                verification_notes='Attempt to change a final decision.',
            )

    def test_submitted_payment_can_be_refunded_once_and_then_closed(self):
        transaction_id = self.submit_payment('SOFTREFUND123')
        self.client.force_login(self.buyer)
        refund_url = reverse('payments:request_soft_refund', args=[self.purchase.pk])
        self.client.post(refund_url, {'reason': 'Transfer needs manual resolution.'})
        self.client.post(refund_url, {'reason': 'Duplicate request.'})
        self.assertEqual(RefundRequest.objects.filter(soft_purchase=self.purchase).count(), 1)
        refund = RefundRequest.objects.get(soft_purchase=self.purchase)

        self.client.force_login(self.admin)
        action_url = reverse('dashboard:admin_refund_action', args=[refund.pk])
        self.client.post(action_url, {'status': 'approved', 'admin_note': 'Refund verified.'})
        refund.refresh_from_db()
        self.assertEqual(refund.status, 'approved')
        with self.assertRaises(ValidationError):
            decide_manual_payment(
                self.payment.pk, actor=self.admin, action='approve',
                verification_notes='Payment found after refund was opened.',
            )

        self.client.post(action_url, {'status': 'refunded', 'refund_reference': 'REF-2026-123'})
        refund.refresh_from_db()
        self.purchase.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(refund.status, 'refunded')
        self.assertEqual(self.purchase.order_status, 'cancelled')
        self.assertEqual(self.purchase.payment_status, 'refunded')
        self.assertEqual(self.payment.status, 'refunded')
        self.assertEqual(self.payment.transaction_id, transaction_id)

        self.client.post(action_url, {'status': 'refunded', 'refund_reference': 'REF-DUPLICATE'})
        refund.refresh_from_db()
        self.assertEqual(refund.refund_reference, 'REF-2026-123')

    def test_closed_purchase_cannot_reopen_payment_checkout(self):
        self.purchase.order_status = 'cancelled'
        self.purchase.save(update_fields=['order_status'])
        self.client.force_login(self.buyer)

        response = self.client.get(reverse('payments:software_checkout', args=[self.purchase.pk]))

        self.assertRedirects(response, reverse('products:detail', args=[self.product.slug]))
