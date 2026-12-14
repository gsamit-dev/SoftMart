import hashlib
import hmac
import uuid

from django.conf import settings
from django.db import models
from django.utils.text import slugify
from SoftMart.storage import private_media_storage


class SoftProduct(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('pending', 'Pending Approval'),
        ('published', 'Published'),
        ('rejected', 'Rejected'),
        ('archived', 'Archived'),
    ]

    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='soft_products',
    )
    title = models.CharField(max_length=200)
    slug = models.SlugField(unique=True, blank=True)
    short_description = models.CharField(max_length=300, blank=True)
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount_price = models.DecimalField(max_digits=10, decimal_places=2, default=0, blank=True)
    version = models.CharField(max_length=50, blank=True)
    license_type = models.CharField(max_length=100, default='Lifetime', blank=True)
    duration_days = models.PositiveIntegerField(default=365)
    LICENSE_VALIDITY_CHOICES = [
        ('lifetime', 'Lifetime'), ('30', '30 Days'), ('90', '90 Days'),
        ('180', '180 Days'), ('365', '1 Year'), ('custom', 'Custom'),
    ]
    LICENSE_DELIVERY_CHOICES = [('dashboard_email', 'Customer dashboard and email'), ('dashboard_only', 'Customer dashboard only')]
    LICENSE_DEVICE_CHOICES = [('single', 'Single Device'), ('multiple', 'Multiple Devices')]
    requires_license_key = models.BooleanField(default=True)
    license_delivery_method = models.CharField(max_length=20, choices=LICENSE_DELIVERY_CHOICES, default='dashboard_email')
    license_device_type = models.CharField(max_length=12, choices=LICENSE_DEVICE_CHOICES, default='single')
    license_validity = models.CharField(max_length=12, choices=LICENSE_VALIDITY_CHOICES, default='365')
    license_custom_validity_days = models.PositiveIntegerField(null=True, blank=True)
    license_activation_limit = models.PositiveSmallIntegerField(default=1)
    license_instructions = models.TextField(blank=True)
    softmart_validation_enabled = models.BooleanField(default=True)
    operating_system = models.CharField(max_length=50, choices=[
        ('windows', 'Windows'), ('mac', 'Mac'), ('linux', 'Linux'), ('multi', 'Multi-platform'),
    ], default='windows')
    category = models.ForeignKey(
        'catalog.Category',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='soft_products',
    )
    image = models.ImageField(upload_to='soft_products/images/', blank=True, null=True)
    file = models.FileField(storage=private_media_storage, upload_to='soft_products/files/')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='published')
    rating = models.FloatField(default=0)
    rating_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(price__gte=0)
                    & models.Q(discount_price__gte=0)
                    & (models.Q(discount_price=0) | models.Q(discount_price__lte=models.F('price')))
                ),
                name='products_valid_soft_product_prices',
            ),
        ]

    def __str__(self):
        return self.title

    def get_price(self):
        return self.discount_price if self.discount_price and self.discount_price > 0 else self.price

    def _auto_detect_category(self):
        """Match title+description keywords against active Category names."""
        from catalog.models import Category
        text = f'{self.title} {self.short_description} {self.description}'.lower()
        for category in Category.objects.filter(is_active=True):
            if category.name.lower() in text:
                return category
        # fallback: return first active category if any exists
        return Category.objects.filter(is_active=True).first()

    def save(self, *args, **kwargs):
        # auto slug
        if not self.slug:
            base_slug = slugify(self.title) or 'product'
            self.slug = base_slug
            suffix = 2
            while SoftProduct.objects.exclude(pk=self.pk).filter(slug=self.slug).exists():
                self.slug = f'{base_slug[:45]}-{suffix}'
                suffix += 1
        # auto category only if not set by seller
        if not self.category_id:
            self.category = self._auto_detect_category()
        super().save(*args, **kwargs)


class SoftProductFeature(models.Model):
    product = models.ForeignKey(SoftProduct, on_delete=models.CASCADE, related_name='features')
    text = models.CharField(max_length=255)

    def __str__(self):
        return self.text


class SoftProductPurchase(models.Model):
    PAYMENT_STATUS_CHOICES = [('pending', 'Pending'), ('paid', 'Paid'), ('failed', 'Failed'), ('refunded', 'Refunded')]
    LICENSE_DELIVERY_STATUS_CHOICES = [('not_required', 'Not required'), ('pending', 'License pending'), ('delivered', 'Delivered')]
    ORDER_STATUS_CHOICES = [
        ('pending', 'Pending'), ('seller_confirmed', 'Seller confirmed'),
        ('admin_confirmed', 'Admin confirmed'), ('confirmed', 'Confirmed'),
        ('rejected', 'Rejected'), ('cancelled', 'Cancelled'), ('completed', 'Completed'),
    ]
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='soft_purchases',
    )
    product = models.ForeignKey(SoftProduct, on_delete=models.CASCADE, related_name='purchases')
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2)
    is_paid = models.BooleanField(default=False)
    payment_status = models.CharField(max_length=20, choices=PAYMENT_STATUS_CHOICES, default='pending')
    order_status = models.CharField(max_length=20, choices=ORDER_STATUS_CHOICES, default='pending')
    order_confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='confirmed_soft_purchases')
    order_confirmed_at = models.DateTimeField(null=True, blank=True)
    order_rejected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='rejected_soft_purchases')
    order_rejected_at = models.DateTimeField(null=True, blank=True)
    license_delivery_status = models.CharField(max_length=20, choices=LICENSE_DELIVERY_STATUS_CHOICES, default='delivered')
    license_key_hash = models.CharField(max_length=64, blank=True, db_index=True)
    payment_session_id = models.CharField(max_length=255, blank=True)
    gateway_bank_reference = models.CharField(max_length=120, blank=True)
    risk_score = models.PositiveSmallIntegerField(default=0)
    risk_level = models.CharField(max_length=10, choices=[('low', 'Low'), ('review', 'Review'), ('high', 'High')], default='low')
    risk_reasons = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('buyer', 'product')

    def __str__(self):
        return f'{self.buyer.email} -> {self.product.title}'

    def generate_license_key(self):
        if not self.license_key_hash:
            key = self._derived_license_key()
            self.license_key_hash = hashlib.sha256(key.encode('utf-8')).hexdigest()
            self.save(update_fields=['license_key_hash'])
            return key
        return None

    def _derived_license_key(self):
        from django.conf import settings
        digest = hmac.new(
            settings.SOFTMART_LICENSE_KEY.encode('utf-8'),
            f'softmart-license:{self.pk}'.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()[:32]
        return str(uuid.UUID(hex=digest)).upper()

    @property
    def license_key_display(self):
        if not self.pk or not self.license_key_hash:
            return ''
        from catalog.models import License
        license_item = License.objects.filter(soft_purchase=self).first()
        if license_item and license_item.key_encrypted:
            from products.license_keys import decrypt_license_key
            return decrypt_license_key(license_item.key_encrypted)
        key = self._derived_license_key()
        expected = hashlib.sha256(key.encode('utf-8')).hexdigest()
        return key if hmac.compare_digest(expected, self.license_key_hash) else ''


class LicenseActivation(models.Model):
    purchase = models.OneToOneField(SoftProductPurchase, on_delete=models.CASCADE, related_name='activation')
    device_fingerprint_hash = models.CharField(max_length=64, blank=True)
    pending_device_fingerprint_hash = models.CharField(max_length=64, blank=True)
    authorized_device_hashes = models.JSONField(default=list, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_blocked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def is_active(self):
        from django.utils import timezone
        if self.is_blocked or not (self.device_fingerprint_hash or self.authorized_device_hashes):
            return False
        if self.expires_at:
            return self.expires_at > timezone.now()
        license_item = getattr(self.purchase, 'license_record', None)
        return bool(license_item and not license_item.expires_at and self.purchase.product.license_validity == 'lifetime')

    def __str__(self):
        return f'{self.purchase} device license'


class SoftProductReview(models.Model):
    SENTIMENT_CHOICES = [('Positive', 'Positive'), ('Neutral', 'Neutral'), ('Negative', 'Negative')]
    SENTIMENT_SOURCE_CHOICES = [('gemini', 'Gemini AI'), ('rules', 'Keyword fallback')]
    product = models.ForeignKey(SoftProduct, on_delete=models.CASCADE, related_name='reviews')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='soft_reviews')
    rating = models.PositiveSmallIntegerField(default=5)
    comment = models.TextField(blank=True)
    sentiment_label = models.CharField(max_length=10, choices=SENTIMENT_CHOICES, blank=True, default='')
    sentiment_source = models.CharField(max_length=10, choices=SENTIMENT_SOURCE_CHOICES, blank=True, default='')
    is_reported = models.BooleanField(default=False)
    report_reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('product', 'user')
        constraints = [
            models.CheckConstraint(condition=models.Q(rating__gte=1, rating__lte=5), name='soft_review_rating_1_to_5'),
        ]

    def __str__(self):
        return f'{self.user.email} rated {self.product.title}'
