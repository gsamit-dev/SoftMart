from django.conf import settings
from django.db import models


class SellerProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='seller_profile')
    business_name = models.CharField(max_length=150)
    store_name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    bkash_number = models.CharField(max_length=20, blank=True)
    nagad_number = models.CharField(max_length=20, blank=True)
    bkash_enabled = models.BooleanField(default=True)
    nagad_enabled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.store_name or self.business_name
