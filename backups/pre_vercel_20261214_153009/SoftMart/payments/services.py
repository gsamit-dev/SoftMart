import hashlib
import logging
from datetime import timedelta

from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Q
from django.utils.html import escape
from django.utils import timezone

from catalog.models import License
from notifications.models import Notification
from orders.models import Order
from products.models import SoftProduct, SoftProductPurchase

logger = logging.getLogger(__name__)


def assign_available_soft_product_licenses(product):
    """Deliver paid purchases that were waiting for stock, one key per buyer."""
    delivered = []
    purchase_ids = SoftProductPurchase.objects.filter(
        product=product, is_paid=True, order_status__in=['confirmed', 'completed'], license_delivery_status='pending',
    ).order_by('created_at').values_list('pk', flat=True)
    for purchase_id in purchase_ids:
        key = None
        with transaction.atomic():
            locked_product = SoftProduct.objects.select_for_update().get(pk=product.pk)
            purchase = SoftProductPurchase.objects.select_for_update().filter(
                pk=purchase_id, product=locked_product, is_paid=True,
                order_status__in=['confirmed', 'completed'], license_delivery_status='pending',
            ).first()
            if not purchase:
                continue
            now = timezone.now()
            license_item = License.objects.select_for_update().filter(
                soft_product=locked_product, status='available',
            ).filter(Q(valid_from__isnull=True) | Q(valid_from__lte=now)).filter(
                Q(expires_at__isnull=True) | Q(expires_at__gt=now),
            ).order_by('id').first()
            if not license_item:
                break
            from products.license_keys import decrypt_license_key
            key = decrypt_license_key(license_item.key_encrypted)
            license_item.soft_purchase = purchase
            license_item.owner = purchase.buyer
            license_item.status = 'assigned'
            license_item.valid_from = now
            license_item.assigned_at = now
            license_item.expires_at = now + timedelta(days=license_item.validity_days or 365)
            license_item.save(update_fields=['soft_purchase', 'owner', 'status', 'valid_from', 'assigned_at', 'expires_at'])
            purchase.license_key_hash = hashlib.sha256(key.encode('utf-8')).hexdigest()
            purchase.license_delivery_status = 'delivered'
            purchase.save(update_fields=['license_key_hash', 'license_delivery_status'])
            delivered.append((purchase.pk, key))
    for purchase_id, key in delivered:
        purchase = SoftProductPurchase.objects.select_related('buyer', 'product').get(pk=purchase_id)
        Notification.objects.create(user=purchase.buyer, message=f'Your license for {purchase.product.title} has been delivered. See your purchase page for the key and instructions.')
        if purchase.product.license_delivery_method == 'dashboard_email':
            if not _send_software_license_email(purchase, key):
                Notification.objects.create(
                    user=purchase.buyer,
                    message=f'We could not email the license for {purchase.product.title}. Your key is available on your purchase page.',
                )
    return len(delivered)


def _send_software_license_email(purchase, key):
    try:
        msg = EmailMultiAlternatives(
            subject=f'SoftMart license delivered: {purchase.product.title}',
            body=(f'Hello {purchase.buyer.full_name or purchase.buyer.email},\n\n'
                  f'Your license key for {purchase.product.title} is: {key}\n\n'
                  f'{purchase.product.license_instructions or "Use the software activation instructions provided by the seller."}\n\n'
                  'Keep this key private. SoftMart'),
            from_email=None, to=[purchase.buyer.email],
        )
        sent = msg.send(fail_silently=False)
        if sent != 1:
            logger.error('Software license email was not accepted for purchase %s', purchase.pk)
            return False
        return True
    except Exception:
        logger.exception('Software license email failed for purchase %s', purchase.pk)
        return False


def _send_license_keys_email(order):
    """Send assigned license keys to the buyer after successful payment."""
    try:
        user = order.user
        licenses = (
            License.objects.filter(order=order, status='assigned')
            .select_related('product')
            .order_by('product__title')
        )
        if not licenses.exists():
            return

        name = escape(user.full_name or user.email)

        # Build license rows for HTML and plain text
        html_rows = ''
        plain_rows = ''
        for lic in licenses:
            # Decode the actual key from hash for display
            raw_key = _decode_license_key(lic)
            html_rows += f"""
            <tr>
              <td style="padding:12px 16px;border-bottom:1px solid rgba(125,146,255,0.15);color:#ecf2ff;">{escape(lic.product.title)}</td>
              <td style="padding:12px 16px;border-bottom:1px solid rgba(125,146,255,0.15);">
                <code style="background:rgba(94,123,255,0.15);border:1px solid rgba(125,146,255,0.3);border-radius:8px;padding:6px 12px;font-family:'Courier New',monospace;font-size:1rem;color:#7cc7ff;letter-spacing:2px;">{escape(raw_key)}</code>
              </td>
            </tr>"""
            plain_rows += f"  {lic.product.title}\n  Key: {raw_key}\n\n"

        html = f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"/></head>
<body style="margin:0;padding:0;background:#0d1a31;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#0d1a31;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#111b2e;border-radius:20px;border:1px solid rgba(125,146,255,0.25);overflow:hidden;max-width:600px;width:100%;">
        <tr>
          <td style="background:linear-gradient(135deg,#5e7bff,#845dff);padding:36px 40px;text-align:center;">
            <h1 style="margin:0;color:#fff;font-size:2rem;letter-spacing:1px;">SoftMart</h1>
            <p style="margin:8px 0 0;color:rgba(255,255,255,0.85);font-size:.95rem;">Your License Keys Are Ready 🎉</p>
          </td>
        </tr>
        <tr>
          <td style="padding:36px 40px;">
            <p style="margin:0 0 8px;color:#c0ccf2;font-size:.95rem;line-height:1.6;">
              Hi <strong style="color:#ecf2ff;">{name}</strong>, thank you for your purchase!
            </p>
            <p style="margin:0 0 24px;color:#c0ccf2;font-size:.95rem;line-height:1.6;">
              Your license key(s) for <strong>Order #{order.id}</strong> are below. Keep them safe — these keys are tied to your account.
            </p>

            <table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid rgba(125,146,255,0.2);border-radius:12px;overflow:hidden;margin-bottom:28px;">
              <thead>
                <tr style="background:rgba(94,123,255,0.15);">
                  <th style="padding:12px 16px;text-align:left;color:#a8badc;font-size:.82rem;text-transform:uppercase;letter-spacing:.05em;">Product</th>
                  <th style="padding:12px 16px;text-align:left;color:#a8badc;font-size:.82rem;text-transform:uppercase;letter-spacing:.05em;">License Key</th>
                </tr>
              </thead>
              <tbody>{html_rows}</tbody>
            </table>

            <div style="background:rgba(255,193,97,0.08);border:1px solid rgba(255,193,97,0.2);border-radius:10px;padding:14px 18px;margin-bottom:24px;">
              <p style="margin:0;color:#ffc161;font-size:.85rem;">⚠️ <strong>Important:</strong> Do not share your license key with anyone. Each key activates on one device only.</p>
            </div>

            <p style="margin:0;color:#8396bf;font-size:.85rem;line-height:1.6;">
              If you have any issues activating your key, visit our <a href="https://softmart.com/support/" style="color:#7cc7ff;text-decoration:none;">Support Chat ↗</a> or reply to this email.
            </p>
          </td>
        </tr>
        <tr>
          <td style="background:rgba(0,0,0,0.2);padding:20px 40px;text-align:center;border-top:1px solid rgba(125,146,255,0.1);">
            <p style="margin:0;color:#4a5a80;font-size:.8rem;">© 2026 SoftMart. All rights reserved.</p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""

        plain = f"Hi {user.full_name or user.email},\n\nThank you for your purchase! Here are your license keys for Order #{order.id}:\n\n{plain_rows}Keep these keys safe. Each key activates on one device only.\n\nSoftMart Team"

        msg = EmailMultiAlternatives(
            subject=f'SoftMart — Your License Keys for Order #{order.id}',
            body=plain,
            from_email=None,
            to=[user.email],
        )
        msg.attach_alternative(html, 'text/html')
        sent_count = msg.send(fail_silently=False)
        if sent_count != 1:
            logger.error('Catalog license email was not accepted for order %s', order.pk)
            Notification.objects.create(
                user=user,
                message=f'We could not email the license keys for order #{order.pk}. They are available in your order history.',
            )
            return False
        return True

    except Exception:
        logger.exception('Catalog license email failed for order %s', order.pk)
        Notification.objects.create(
            user=order.user,
            message=f'We could not email the license keys for order #{order.pk}. They are available in your order history.',
        )
        return False


def _decode_license_key(license_obj):
    """Decrypt inventory keys for delivery, with a legacy preview fallback."""
    if license_obj.key_encrypted:
        try:
            from products.license_keys import decrypt_license_key
            return decrypt_license_key(license_obj.key_encrypted)
        except Exception:
            return '(key unavailable)'
    return license_obj.key_preview or '(key unavailable)'
