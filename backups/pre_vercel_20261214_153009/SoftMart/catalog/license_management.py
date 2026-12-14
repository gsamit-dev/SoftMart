import re
import time

from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F

from .models import License, Product
from products.license_keys import LicenseEncryptionUnavailable, encrypt_license_key, license_fingerprint


def import_catalog_license_rows(product, rows):
    """Atomically add unique encrypted catalog keys and retry paid pending orders."""
    try:
        prepared = [(row, encrypt_license_key(row['key']), license_fingerprint(row['key'])) for row in rows]
    except LicenseEncryptionUnavailable as error:
        return 0, 0, [str(error)]
    for attempt in range(3):
        try:
            return _import_prepared_rows(product, prepared)
        except OperationalError as error:
            if 'locked' not in str(error).lower() or attempt == 2:
                if 'locked' in str(error).lower():
                    return 0, 0, ['The database is busy. No keys were imported; please retry in a few seconds.']
                raise
            time.sleep(0.25 * (attempt + 1))
    return 0, 0, ['The database is busy. No keys were imported; please retry in a few seconds.']


def _import_prepared_rows(product, prepared):
    imported = duplicates = 0
    errors = []
    with transaction.atomic():
        locked = Product.objects.select_for_update().get(pk=product.pk)
        fingerprints = [fingerprint for _, _, fingerprint in prepared]
        existing = set(License.objects.filter(key_fingerprint__in=fingerprints).values_list('key_fingerprint', flat=True))
        licenses, seen = [], set()
        for row, encrypted, fingerprint in prepared:
            if fingerprint in existing or fingerprint in seen:
                duplicates += 1
                continue
            seen.add(fingerprint)
            compact = re.sub(r'[^A-Za-z0-9]', '', row['key'])
            licenses.append(License(
                product=locked, key_hash=make_password(row['key']), key_fingerprint=fingerprint,
                key_encrypted=encrypted, key_preview=f'{compact[:4]}-••••-{compact[-4:]}'[:40],
                validity_days=int(row['validity_days']), status='available',
            ))
        imported = 0
        for license_item in licenses:
            try:
                with transaction.atomic():
                    license_item.save(force_insert=True)
                imported += 1
            except IntegrityError:
                duplicates += 1
        if imported:
            Product.objects.filter(pk=locked.pk).update(stock=F('stock') + imported)
            from orders.models import Order
            from orders.services import deliver_order_if_ready
            pending = Order.objects.filter(
                items__product=locked, status__in=['confirmed', 'completed'],
                payment__status__in=['approved', 'paid'], license_delivery_status='license_pending',
            ).distinct().values_list('pk', flat=True)
            for order_id in pending:
                deliver_order_if_ready(Order.objects.select_for_update().get(pk=order_id))
    return imported, duplicates, errors
