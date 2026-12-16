from django.conf import settings
from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator


class SiteSettings(models.Model):
    site_name = models.CharField(max_length=100, default='SoftMart')
    tagline = models.CharField(max_length=200, blank=True)
    homepage_headline = models.CharField(max_length=200, blank=True)
    homepage_subheadline = models.TextField(blank=True)
    about_us = models.TextField(blank=True)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=30, blank=True)
    contact_address = models.TextField(blank=True)
    terms_and_conditions = models.TextField(blank=True)
    privacy_policy = models.TextField(blank=True)
    seller_commission_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0), MaxValueValidator(100)])
    bkash_receiving_number = models.CharField(max_length=20, blank=True)
    bkash_account_type = models.CharField(max_length=12, choices=[('personal', 'Personal'), ('merchant', 'Merchant')], default='personal')
    bkash_payment_instructions = models.TextField(blank=True)
    bkash_payment_enabled = models.BooleanField(default=False)
    logo = models.ImageField(upload_to='site/', blank=True, null=True)
    banner = models.ImageField(upload_to='site/', blank=True, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Site Settings'
        verbose_name_plural = 'Site Settings'

    def __str__(self):
        return self.site_name

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class AdminActivityLog(models.Model):
    ACTION_CHOICES = [
        ('user_suspend', 'User Suspended'),
        ('user_activate', 'User Activated'),
        ('user_role_change', 'User Role Changed'),
        ('user_anonymize', 'Customer Personal Data Anonymized'),
        ('seller_approve', 'Seller Approved'),
        ('seller_reject', 'Seller Rejected'),
        ('product_approve', 'Product Approved'),
        ('product_reject', 'Product Rejected'),
        ('product_edit', 'Product Edited'),
        ('order_status', 'Order Status Changed'),
        ('refund_status', 'Refund Status Changed'),
        ('ticket_status', 'Support Ticket Updated'),
        ('payout_record', 'Seller Payout Recorded'),
        ('product_publish', 'Product Published'),
        ('product_archive', 'Product Archived'),
        ('product_draft', 'Product Drafted'),
        ('product_delete', 'Product Deleted'),
        ('category_add', 'Category Added'),
        ('category_edit', 'Category Edited'),
        ('category_delete', 'Category Deleted'),
        ('review_delete', 'Review Deleted'),
        ('review_unreport', 'Review Report Cleared'),
        ('license_block', 'License Blocked'),
        ('license_add', 'License Key Added'),
        ('license_import', 'License Keys Imported'),
        ('license_revoke', 'License Revoked'),
        ('settings_update', 'Settings Updated'),
        ('notification_sent', 'Notification Sent'),
    ]
    admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='activity_logs')
    action = models.CharField(max_length=30, choices=ACTION_CHOICES)
    target = models.CharField(max_length=255, blank=True)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.admin} — {self.action} — {self.target}'


class SecurityEvent(models.Model):
    EVENT_CHOICES = [
        ('login_success', 'Successful login'),
        ('login_failure', 'Failed login'),
        ('rate_limited', 'Rate limited login'),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    email = models.EmailField(blank=True)
    event = models.CharField(max_length=24, choices=EVENT_CHOICES)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_event_display()}: {self.email or self.user_id}'


class UserActivityLog(models.Model):
    ROLE_CHOICES = [('customer', 'Customer'), ('seller', 'Seller')]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    action = models.CharField(max_length=40)
    target = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_role_display()} {self.action}: {self.target}'


class SupportTicket(models.Model):
    STATUS_CHOICES = [('open', 'Open'), ('in_progress', 'In progress'), ('resolved', 'Resolved'), ('closed', 'Closed')]
    ROLE_CHOICES = [('customer', 'Customer'), ('seller', 'Seller'), ('admin', 'Admin'), ('unknown', 'Unknown')]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='support_tickets')
    submitted_role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='unknown')
    subject = models.CharField(max_length=200)
    message = models.TextField()
    catalog_product = models.ForeignKey('catalog.Product', on_delete=models.SET_NULL, null=True, blank=True, related_name='support_tickets')
    soft_product = models.ForeignKey('products.SoftProduct', on_delete=models.SET_NULL, null=True, blank=True, related_name='support_tickets')
    admin_reply = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.subject


class RefundRequest(models.Model):
    STATUS_CHOICES = [('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('refunded', 'Refunded')]
    payment = models.ForeignKey('payments.Payment', on_delete=models.CASCADE, null=True, blank=True, related_name='refund_requests')
    soft_purchase = models.ForeignKey('products.SoftProductPurchase', on_delete=models.CASCADE, null=True, blank=True, related_name='refund_requests')
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    admin_note = models.TextField(blank=True)
    gateway_refund_id = models.CharField(max_length=50, blank=True)
    refund_reference = models.CharField(max_length=50, blank=True)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.CheckConstraint(
            condition=(models.Q(payment__isnull=False, soft_purchase__isnull=True) | models.Q(payment__isnull=True, soft_purchase__isnull=False)),
            name='refund_has_exactly_one_purchase',
        )]

    def __str__(self):
        return f'Refund #{self.pk}: {self.status}'


class DirectMessage(models.Model):
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sent_messages')
    receiver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='received_messages')
    text = models.TextField()
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'{self.sender.email} → {self.receiver.email}: {self.text[:40]}'


class ChatMessage(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name='chat_messages')
    session_key = models.CharField(max_length=40, blank=True)
    role = models.CharField(max_length=10)  # 'user' or 'assistant'
    text = models.TextField()
    reply_to = models.OneToOneField('self', on_delete=models.CASCADE, null=True, blank=True, related_name='assistant_reply')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'{self.role}: {self.text[:50]}'


class SellerPayout(models.Model):
    STATUS_CHOICES = [('paid', 'Paid'), ('pending', 'Pending'), ('failed', 'Failed')]
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='softmart_payouts')
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)])
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='paid')
    reference = models.CharField(max_length=120, blank=True)
    note = models.TextField(blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='recorded_seller_payouts')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.seller.email} · {self.amount} · {self.status}'
