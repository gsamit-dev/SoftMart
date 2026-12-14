import uuid

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from catalog.license_management import import_catalog_license_rows
from catalog.models import License, Product
from dashboard.activity import log_user_activity
from products.license_keys import LicenseKeyError, license_fingerprint, masked_license, preview_license_import

from .inventory_views import inventory_seller_required


@inventory_seller_required
def manage_catalog_licenses(request):
    products = Product.objects.filter(seller=request.user).order_by('title')
    product_id = request.POST.get('product_id') or request.GET.get('product')
    product = get_object_or_404(products, pk=product_id) if product_id else products.first()
    preview = None
    action = request.POST.get('action', '') if request.method == 'POST' else ''

    if action == 'manual_add' and product:
        key = request.POST.get('license_key', '').strip()
        try:
            days = int(request.POST.get('validity_days', '365'))
        except (TypeError, ValueError):
            days = 0
        if not 8 <= len(key) <= 512 or not 1 <= days <= 36500:
            messages.error(request, 'Enter a key with 8–512 characters and validity from 1 to 36,500 days.')
        else:
            count, _, errors = import_catalog_license_rows(product, [{'key': key, 'validity_days': days}])
            if count:
                log_user_activity(request.user, 'license_add', f'{product.title}: manual key')
                messages.success(request, 'License key added to available inventory.')
            else:
                messages.error(request, errors[0] if errors else 'This license key already exists.')
        return redirect(f'{reverse("sellers:inventory_license_manage")}?product={product.pk}')

    if action == 'preview_upload' and product:
        try:
            parsed = preview_license_import(request.FILES['license_file'])
            fingerprints = [license_fingerprint(row['key']) for row in parsed if not row['error']]
            existing = set(License.objects.filter(key_fingerprint__in=fingerprints).values_list('key_fingerprint', flat=True))
            for row in parsed:
                if not row['error'] and license_fingerprint(row['key']) in existing:
                    row['error'] = 'License key already exists in inventory.'
            preview = self_preview(parsed)
            token = uuid.uuid4().hex
            request.session[f'license_import_{token}'] = {
                'product_id': product.pk,
                'rows': [{'key': row['key'], 'validity_days': row['validity_days']} for row in parsed if not row['error']],
            }
            preview['token'] = token
        except (LicenseKeyError, KeyError) as error:
            messages.error(request, str(error) or 'Choose a CSV or XLSX file.')
    elif action == 'confirm_upload' and product:
        token = request.POST.get('token', '')
        stored = request.session.pop(f'license_import_{token}', {}) if token else {}
        rows = stored.get('rows', []) if stored.get('product_id') == product.pk else []
        if not rows:
            messages.error(request, 'This import preview expired. Upload the file again.')
        else:
            count, duplicates, errors = import_catalog_license_rows(product, rows)
            if errors and not count:
                messages.error(request, errors[0])
            else:
                messages.success(request, f'{count} key(s) imported; {duplicates} duplicate(s) skipped.')
                for error in errors:
                    messages.warning(request, error)
            log_user_activity(request.user, 'license_bulk_import', f'{product.title}: {count} keys')
            return redirect(f'{reverse("sellers:inventory_license_manage")}?product={product.pk}')

    now = timezone.now()
    base = License.objects.filter(product__seller=request.user)
    licenses = base.select_related('product', 'owner', 'order').order_by('-issued_at')
    status = request.GET.get('status', '')
    query = request.GET.get('q', '').strip()[:100]
    if product:
        licenses = licenses.filter(product=product)
    if status == 'expired':
        licenses = licenses.filter(Q(status='expired') | Q(expires_at__lte=now))
    elif status == 'active':
        licenses = licenses.filter(status='assigned').filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
    elif status:
        licenses = licenses.filter(status=status)
    if query:
        licenses = licenses.filter(Q(product__title__icontains=query) | Q(owner__email__icontains=query) | Q(key_preview__icontains=query))
    page = Paginator(licenses, 25).get_page(request.GET.get('page'))
    counts = {
        'total': base.count(), 'available': base.filter(status='available').count(),
        'assigned': base.filter(status='assigned').count(), 'revoked': base.filter(status='revoked').count(),
        'active': base.filter(status='assigned').filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).count(),
        'expired': base.filter(Q(status='expired') | Q(expires_at__lte=now)).count(),
    }
    return render(request, 'sellers/inventory/license_manage.html', {
        'products': products, 'selected': product, 'licenses': page, 'page_obj': page,
        'status': status, 'q': query, 'counts': counts, 'preview': preview,
        'status_choices': License.STATUS_CHOICES,
    })


def self_preview(rows):
    return {
        'rows': [{'row': row['row'], 'key_preview': masked_license(row['key']) if row['key'] else '',
                  'validity_days': row['validity_days'], 'error': row['error']} for row in rows],
        'total': len(rows), 'valid': sum(not row['error'] for row in rows),
        'duplicates': sum('duplicate' in row['error'].lower() or 'already exists' in row['error'].lower() for row in rows),
        'invalid': sum(bool(row['error']) and 'empty' not in row['error'].lower() and 'duplicate' not in row['error'].lower() and 'already exists' not in row['error'].lower() for row in rows),
        'empty': sum('empty' in row['error'].lower() for row in rows),
    }


@inventory_seller_required
@require_POST
def revoke_catalog_license(request, license_id):
    with transaction.atomic():
        license_item = get_object_or_404(License.objects.select_for_update().select_related('product'), pk=license_id, product__seller=request.user)
        if license_item.status not in {'revoked', 'expired'}:
            license_item.status = 'revoked'
            license_item.revoked_by = request.user
            license_item.revoked_at = timezone.now()
            license_item.save(update_fields=['status', 'revoked_by', 'revoked_at', 'updated_at'])
            log_user_activity(request.user, 'license_revoke', f'{license_item.product.title}: {license_item.key_preview}', request)
    messages.success(request, 'License key revoked.')
    return redirect('sellers:inventory_license_manage')
