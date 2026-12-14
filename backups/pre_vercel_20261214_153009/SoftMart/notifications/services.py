from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.urls import reverse

from .models import Notification


def notify_admins_product_pending(product, product_type):
    """Notify active admins when a catalog or software product needs review."""
    if product_type not in {'catalog', 'soft'}:
        raise ValueError('product_type must be catalog or soft')

    User = get_user_model()
    kind = 'license product' if product_type == 'catalog' else 'software product'
    target_url = f"{reverse('dashboard:admin_products')}?{urlencode({'type': product_type, 'status': 'pending'})}"
    Notification.objects.bulk_create([
        Notification(
            user=admin,
            message=f'New {kind} awaiting approval: {product.title}',
            target_url=target_url,
            target_label='Review',
        )
        for admin in User.objects.filter(role='admin', is_staff=True, is_active=True)
    ])
