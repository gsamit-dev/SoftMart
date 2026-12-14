from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from SoftMart.storage import private_media_storage

from orders.models import Order


class Payment(models.Model):
    METHOD_CHOICES = [('bkash', 'bKash'), ('nagad', 'Nagad')]
    STATUS_CHOICES = [
        ('pending', 'Pending verification'), ('approved', 'Approved'), ('rejected', 'Rejected'),
        # Retained for existing gateway payment records and historical refunds.
        ('paid', 'Paid (legacy)'), ('failed', 'Failed (legacy)'), ('refunded', 'Refunded'),
    ]
    order = models.OneToOneField(Order, related_name='payment', on_delete=models.CASCADE, null=True, blank=True)
    soft_purchase = models.OneToOneField(
        'products.SoftProductPurchase', related_name='payment_record',
        on_delete=models.CASCADE, null=True, blank=True,
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='payments', on_delete=models.CASCADE)
    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name='seller_payment_requests',
        null=True, blank=True, on_delete=models.SET_NULL,
    )
    payment_method = models.CharField(max_length=12, choices=METHOD_CHOICES, default='bkash')
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    provider = models.CharField(max_length=50, default='bkash_manual')
    gateway_reference = models.CharField(max_length=120, blank=True)
    bank_transaction_id = models.CharField(max_length=120, blank=True)
    sender_number = models.CharField(max_length=20, blank=True)
    transaction_id = models.CharField(max_length=64, blank=True)
    payment_datetime = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    screenshot = models.ImageField(upload_to='payments/proofs/', storage=private_media_storage, blank=True, null=True)
    verification_notes = models.TextField(blank=True)
    rejection_reason = models.TextField(blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='verified_manual_payments',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(order__isnull=False, soft_purchase__isnull=True) | Q(order__isnull=True, soft_purchase__isnull=False)),
                name='payment_exactly_one_purchase',
            ),
            models.UniqueConstraint(
                fields=['transaction_id'], condition=~Q(transaction_id=''),
                name='payment_unique_manual_transaction_id',
            ),
        ]

    def __str__(self):
        return f'Payment {self.id} - {self.status}'
