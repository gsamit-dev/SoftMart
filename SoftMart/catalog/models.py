from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from SoftMart.storage import private_media_storage


class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children')
    description = models.TextField(blank=True)
    icon = models.CharField(max_length=50, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name_plural = 'Categories'

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or 'category'
            self.slug = base_slug
            suffix = 2
            while Category.objects.exclude(pk=self.pk).filter(slug=self.slug).exists():
                self.slug = f'{base_slug[:45]}-{suffix}'
                suffix += 1
        super().save(*args, **kwargs)


class Product(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('pending', 'Pending Approval'),
        ('published', 'Published'),
        ('rejected', 'Rejected'),
        ('archived', 'Archived'),
    ]
    OPERATING_SYSTEM_CHOICES = [
        ('windows', 'Windows'),
        ('mac', 'Mac'),
        ('linux', 'Linux'),
        ('multi', 'Multi-platform'),
    ]

    title = models.CharField(max_length=200)
    slug = models.SlugField(unique=True, blank=True)
    short_description = models.CharField(max_length=220, blank=True)
    description = models.TextField()
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='products')
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name='products')
    brand = models.CharField(max_length=100, blank=True)
    version = models.CharField(max_length=50, blank=True)
    license_type = models.CharField(max_length=100, default='Lifetime')
    duration_days = models.PositiveIntegerField(default=365)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    discount_price = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    stock = models.PositiveIntegerField(default=1)
    operating_system = models.CharField(max_length=50, choices=OPERATING_SYSTEM_CHOICES, default='windows')
    image = models.ImageField(upload_to='products/', blank=True, null=True)
    file = models.FileField(storage=private_media_storage, upload_to='products/files/', blank=True, null=True, help_text='Upload the application file (ZIP, EXE, etc.)')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='published')
    is_featured = models.BooleanField(default=False)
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
                name='catalog_valid_product_prices',
            ),
        ]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.title) or 'product'
            self.slug = base_slug
            suffix = 2
            while Product.objects.exclude(pk=self.pk).filter(slug=self.slug).exists():
                self.slug = f'{base_slug[:45]}-{suffix}'
                suffix += 1
        super().save(*args, **kwargs)

    def get_price(self):
        if self.discount_price and self.discount_price > 0:
            return self.discount_price
        return self.price

    def clean(self):
        super().clean()
        if self.discount_price and self.discount_price > self.price:
            raise ValidationError({'discount_price': 'Discount price cannot exceed the regular price.'})

    def get_discount_percent(self):
        if not self.price or self.price == 0:
            return 0
        if self.discount_price and self.discount_price > 0:
            return int(((self.price - self.discount_price) / self.price) * 100)
        return 0

    def get_absolute_url(self):
        return reverse('catalog:product_detail', kwargs={'slug': self.slug})


class ProductImage(models.Model):
    product = models.ForeignKey(Product, related_name='images', on_delete=models.CASCADE)
    image = models.ImageField(upload_to='products/gallery/')

    def __str__(self):
        return f'{self.product.title} image'


class ProductFeature(models.Model):
    product = models.ForeignKey(Product, related_name='features', on_delete=models.CASCADE)
    text = models.CharField(max_length=200)

    def __str__(self):
        return self.text


class License(models.Model):
    STATUS_CHOICES = [('available', 'Available'), ('reserved', 'Reserved'), ('assigned', 'Assigned'), ('used', 'Used'), ('expired', 'Expired'), ('revoked', 'Revoked')]
    DEVICE_TYPE_CHOICES = [('single', 'Single Device'), ('multiple', 'Multiple Devices')]
    product = models.ForeignKey(Product, related_name='licenses', null=True, blank=True, on_delete=models.CASCADE)
    soft_product = models.ForeignKey('products.SoftProduct', related_name='license_inventory', null=True, blank=True, on_delete=models.CASCADE)
    soft_purchase = models.OneToOneField('products.SoftProductPurchase', related_name='license_record', null=True, blank=True, on_delete=models.SET_NULL)
    key_hash = models.CharField(max_length=255)
    key_fingerprint = models.CharField(max_length=64, blank=True)
    key_encrypted = models.TextField(blank=True)
    key_preview = models.CharField(max_length=40, blank=True)
    license_type = models.CharField(max_length=100, default='Lifetime')
    device_type = models.CharField(max_length=12, choices=DEVICE_TYPE_CHOICES, default='single')
    activation_limit = models.PositiveSmallIntegerField(default=1)
    license_notes = models.TextField(blank=True)
    validity_days = models.PositiveIntegerField(default=365, validators=[MinValueValidator(1)])
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='available')
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='licenses')
    order = models.ForeignKey('orders.Order', null=True, blank=True, on_delete=models.SET_NULL, related_name='licenses')
    issued_at = models.DateTimeField(auto_now_add=True)
    valid_from = models.DateTimeField(null=True, blank=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='revoked_licenses')
    revoked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(product__isnull=False, soft_product__isnull=True) | models.Q(product__isnull=True, soft_product__isnull=False)),
                name='license_exactly_one_product',
            ),
            models.UniqueConstraint(fields=['key_fingerprint'], condition=~models.Q(key_fingerprint=''), name='license_unique_fingerprint'),
        ]

    def __str__(self):
        return self.key_preview or self.key_hash

    def is_expired(self):
        if self.status in {'expired', 'revoked'}:
            return True
        if self.expires_at and timezone.now() > self.expires_at:
            return True
        return False

    def mark_expired_if_due(self):
        """Call this to auto-expire if past expires_at. Returns True if newly expired."""
        if self.status in {'assigned', 'used'} and self.expires_at and timezone.now() > self.expires_at:
            self.status = 'expired'
            self.save(update_fields=['status', 'updated_at'])
            return True
        return False


class Wishlist(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='wishlist', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='wishlists', null=True, blank=True, on_delete=models.CASCADE)
    soft_product = models.ForeignKey('products.SoftProduct', related_name='wishlists', null=True, blank=True, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'product')
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(product__isnull=False, soft_product__isnull=True) | models.Q(product__isnull=True, soft_product__isnull=False)),
                name='wishlist_exactly_one_product',
            ),
            models.UniqueConstraint(fields=['user', 'soft_product'], condition=models.Q(soft_product__isnull=False), name='wishlist_unique_soft_product'),
        ]
