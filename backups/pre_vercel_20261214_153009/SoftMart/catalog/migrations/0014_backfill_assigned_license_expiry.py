from datetime import timedelta

from django.db import migrations
from django.utils import timezone


def backfill_assigned_expiry(apps, schema_editor):
    License = apps.get_model('catalog', 'License')
    Payment = apps.get_model('payments', 'Payment')
    Order = apps.get_model('orders', 'Order')
    SoftPurchase = apps.get_model('products', 'SoftProductPurchase')
    database = schema_editor.connection.alias
    licenses = License.objects.using(database).filter(
        status__in=['assigned', 'used'], expires_at__isnull=True,
    ).iterator()
    for license_item in licenses:
        assignment_time = license_item.assigned_at or license_item.valid_from or license_item.used_at
        if not assignment_time and license_item.order_id:
            assignment_time = Payment.objects.using(database).filter(
                order_id=license_item.order_id,
            ).values_list('verified_at', flat=True).first()
            if not assignment_time:
                assignment_time = Order.objects.using(database).filter(
                    pk=license_item.order_id,
                ).values_list('confirmed_at', flat=True).first()
        if not assignment_time and license_item.soft_purchase_id:
            assignment_time = Payment.objects.using(database).filter(
                soft_purchase_id=license_item.soft_purchase_id,
            ).values_list('verified_at', flat=True).first()
            if not assignment_time:
                assignment_time = SoftPurchase.objects.using(database).filter(
                    pk=license_item.soft_purchase_id,
                ).values_list('order_confirmed_at', flat=True).first()
        if assignment_time:
            license_item.assigned_at = assignment_time
            license_item.valid_from = license_item.valid_from or assignment_time
            license_item.expires_at = assignment_time + timedelta(days=license_item.validity_days or 365)
            license_item.save(update_fields=['assigned_at', 'valid_from', 'expires_at'], using=database)


class Migration(migrations.Migration):
    dependencies = [
        ('catalog', '0013_license_assigned_at_license_revoked_at_and_more'),
        ('payments', '0007_payment_payment_method_payment_seller_and_more'),
        ('orders', '0009_orderitem_seller_archived'),
        ('products', '0020_softproductpurchase_order_confirmed_at_and_more'),
    ]

    operations = [migrations.RunPython(backfill_assigned_expiry, migrations.RunPython.noop)]
