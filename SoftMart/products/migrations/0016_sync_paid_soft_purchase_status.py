from django.db import migrations


def sync_status(apps, schema_editor):
    Purchase = apps.get_model('products', 'SoftProductPurchase')
    Purchase.objects.filter(is_paid=True).update(payment_status='paid')


class Migration(migrations.Migration):
    dependencies = [('products', '0015_softproductpurchase_payment_status')]
    operations = [migrations.RunPython(sync_status, migrations.RunPython.noop)]
