from decimal import Decimal

from django.conf import settings
from django.db import models

from catalog.models import Product


class Order(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'), ('seller_confirmed', 'Seller confirmed'),
        ('admin_confirmed', 'Admin confirmed'), ('confirmed', 'Confirmed'),
        ('rejected', 'Rejected'), ('cancelled', 'Cancelled'), ('expired', 'Expired'),
        ('completed', 'Completed'), ('paid', 'Paid (legacy)'),
    ]
    DELIVERY_STATUS_CHOICES = [
        ('pending', 'Pending'), ('license_pending', 'LICENSE_PENDING'), ('delivered', 'Delivered'),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='orders', on_delete=models.CASCADE)
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    license_delivery_status = models.CharField(max_length=20, choices=DELIVERY_STATUS_CHOICES, default='pending')
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='confirmed_orders')
    confirmed_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='rejected_orders')
    rejected_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Order #{self.id}'


class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='order_items', on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    license_type = models.CharField(max_length=50, blank=True)
    seller_archived = models.BooleanField(default=False)
    seller_payment_confirmed = models.BooleanField(default=False)
    seller_payment_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='confirmed_order_items',
    )
    seller_payment_confirmed_at = models.DateTimeField(null=True, blank=True)
    download_request_status = models.CharField(
        max_length=16,
        choices=[('not_requested', 'Not requested'), ('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')],
        default='not_requested',
    )
    download_requested_at = models.DateTimeField(null=True, blank=True)
    download_approved_at = models.DateTimeField(null=True, blank=True)
    download_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='approved_download_requests',
    )
    download_response = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return f'{self.product.title} x {self.quantity}'


class Review(models.Model):
    SENTIMENT_CHOICES = [('Positive', 'Positive'), ('Neutral', 'Neutral'), ('Negative', 'Negative')]
    SENTIMENT_SOURCE_CHOICES = [('gemini', 'Gemini AI'), ('rules', 'Keyword fallback')]
    product = models.ForeignKey('catalog.Product', related_name='reviews', on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='reviews', on_delete=models.CASCADE)
    rating = models.PositiveSmallIntegerField(default=5)
    comment = models.TextField(blank=True)
    sentiment_label = models.CharField(max_length=10, choices=SENTIMENT_CHOICES, blank=True, default='')
    sentiment_source = models.CharField(max_length=10, choices=SENTIMENT_SOURCE_CHOICES, blank=True, default='')
    is_reported = models.BooleanField(default=False)
    report_reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.user.email} rated {self.product.title}'

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['product', 'user'], name='one_review_per_customer_product'),
            models.CheckConstraint(condition=models.Q(rating__gte=1, rating__lte=5), name='review_rating_between_one_and_five'),
        ]


class FraudAssessment(models.Model):
    RISK_CHOICES = [('low', 'Low'), ('review', 'Review'), ('high', 'High')]
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='fraud_assessment')
    score = models.PositiveSmallIntegerField(default=0)
    risk_level = models.CharField(max_length=10, choices=RISK_CHOICES, default='low')
    reasons = models.JSONField(default=list, blank=True)
    reviewed = models.BooleanField(default=False)
    staff_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'Order #{self.order_id}: {self.risk_level} risk ({self.score})'


class OrderAction(models.Model):
    ACTION_CHOICES = [
        ('placed', 'Order placed'), ('seller_confirmed', 'Seller confirmed order'),
        ('admin_confirmed', 'Admin confirmed order'), ('seller_rejected', 'Seller rejected order'),
        ('admin_rejected', 'Admin rejected order'), ('admin_cancelled', 'Admin cancelled order'),
        ('customer_cancelled', 'Customer cancelled order'), ('payment_approved', 'Payment approved'),
        ('payment_rejected', 'Payment rejected'), ('delivered', 'License delivered'),
        ('license_pending', 'License delivery pending'), ('completed', 'Order completed'), ('expired', 'Order expired'),
    ]
    ROLE_CHOICES = [
        ('customer', 'Customer'), ('seller', 'Seller'), ('admin', 'Admin'), ('system', 'System'),
    ]
    order = models.ForeignKey(Order, related_name='actions', null=True, blank=True, on_delete=models.CASCADE)
    soft_purchase = models.ForeignKey('products.SoftProductPurchase', related_name='order_actions', null=True, blank=True, on_delete=models.CASCADE)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='order_actions')
    actor_role = models.CharField(max_length=12, choices=ROLE_CHOICES, default='system')
    action = models.CharField(max_length=24, choices=ACTION_CHOICES)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(order__isnull=False, soft_purchase__isnull=True) | models.Q(order__isnull=True, soft_purchase__isnull=False)),
                name='order_action_one_purchase_target',
            ),
        ]

    def __str__(self):
        target = f'Order #{self.order_id}' if self.order_id else f'Software purchase #{self.soft_purchase_id}'
        return f'{target}: {self.get_action_display()}'
