import uuid

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.http import HttpResponse

from catalog.license_management import import_catalog_license_rows
from catalog.models import License, Product
from products.license_keys import LicenseKeyError, license_fingerprint, masked_license, preview_license_import


def _admin_allowed(request):
    return request.user.is_authenticated and request.user.is_staff and request.user.role == 'admin'


def _preview(rows):
    return {
        'rows': [{'row': r['row'], 'key_preview': masked_license(r['key']) if r['key'] else '',
                  'validity_days': r['validity_days'], 'error': r['error']} for r in rows],
        'total': len(rows), 'valid': sum(not r['error'] for r in rows),
        'duplicates': sum('duplicate' in r['error'].lower() or 'already exists' in r['error'].lower() for r in rows),
        'invalid': sum(bool(r['error']) and 'empty' not in r['error'].lower() and 'duplicate' not in r['error'].lower() and 'already exists' not in r['error'].lower() for r in rows),
        'empty': sum('empty' in r['error'].lower() for r in rows),
    }


def admin_license_manage(request):
    if not _admin_allowed(request):
        return redirect('dashboard:home')
    products = Product.objects.select_related('seller').order_by('title')
    selected_id = request.POST.get('product_id') or request.GET.get('product')
    product = get_object_or_404(products, pk=selected_id) if selected_id else products.first()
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
                from .models import AdminActivityLog
                AdminActivityLog.objects.create(admin=request.user, action='license_add', target=product.title, detail='Added one catalog license key.')
                messages.success(request, 'License key added.')
            else:
                messages.error(request, errors[0] if errors else 'Duplicate key.')
        return redirect(f'{reverse("dashboard:admin_license_manage")}?product={product.pk}')
    if action == 'preview_upload' and product:
        try:
            parsed = preview_license_import(request.FILES['license_file'])
            fingerprints = [license_fingerprint(r['key']) for r in parsed if not r['error']]
            existing = set(License.objects.filter(key_fingerprint__in=fingerprints).values_list('key_fingerprint', flat=True))
            for row in parsed:
                if not row['error'] and license_fingerprint(row['key']) in existing:
                    row['error'] = 'License key already exists in inventory.'
            preview = _preview(parsed)
            token = uuid.uuid4().hex
            request.session[f'admin_license_import_{token}'] = {
                'product_id': product.pk,
                'rows': [{'key': r['key'], 'validity_days': r['validity_days']} for r in parsed if not r['error']],
            }
            preview['token'] = token
        except (LicenseKeyError, KeyError) as error:
            messages.error(request, str(error) or 'Choose a CSV or XLSX file.')
    elif action == 'confirm_upload' and product:
        token = request.POST.get('token', '')
        stored = request.session.pop(f'admin_license_import_{token}', {}) if token else {}
        rows = stored.get('rows', []) if stored.get('product_id') == product.pk else []
        if not rows:
            messages.error(request, 'This import preview expired. Upload the file again.')
        else:
            count, duplicates, errors = import_catalog_license_rows(product, rows)
            if count:
                from .models import AdminActivityLog
                AdminActivityLog.objects.create(admin=request.user, action='license_import', target=product.title, detail=f'Bulk imported {count} catalog license key(s).')
            if errors and not count:
                messages.error(request, errors[0])
            else:
                messages.success(request, f'{count} keys imported; {duplicates} duplicates skipped.')
                for error in errors:
                    messages.warning(request, error)
            return redirect(f'{reverse("dashboard:admin_license_manage")}?product={product.pk}')

    now = timezone.now()
    licenses = License.objects.filter(product__isnull=False).select_related('product__seller', 'owner', 'order', 'revoked_by').order_by('-issued_at')
    status, query = request.GET.get('status', ''), request.GET.get('q', '').strip()[:100]
    if status == 'expired':
        licenses = licenses.filter(Q(status='expired') | Q(expires_at__lte=now))
    elif status == 'active':
        licenses = licenses.filter(status='assigned').filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
    elif status:
        licenses = licenses.filter(status=status)
    if query:
        licenses = licenses.filter(Q(product__title__icontains=query) | Q(product__seller__email__icontains=query) | Q(owner__email__icontains=query) | Q(key_preview__icontains=query))
    page = Paginator(licenses, 30).get_page(request.GET.get('page'))
    all_licenses = License.objects.filter(product__isnull=False)
    counts = {'total': all_licenses.count(), 'available': all_licenses.filter(status='available').count(),
              'assigned': all_licenses.filter(status='assigned').count(), 'revoked': all_licenses.filter(status='revoked').count(),
              'active': all_licenses.filter(status='assigned').filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).count(),
              'expired': all_licenses.filter(Q(status='expired') | Q(expires_at__lte=now)).count()}
    return render(request, 'dashboard/admin/license_management.html', {
        'products': products, 'selected': product, 'preview': preview, 'licenses': page, 'page_obj': page,
        'status': status, 'q': query, 'counts': counts, 'license_statuses': License.STATUS_CHOICES,
    })


@require_POST
def admin_revoke_catalog_license(request, license_id):
    if not _admin_allowed(request):
        return redirect('dashboard:home')
    with transaction.atomic():
        license_item = get_object_or_404(License.objects.select_for_update().select_related('product'), pk=license_id, product__isnull=False)
        if license_item.status != 'revoked':
            license_item.status = 'revoked'
            license_item.revoked_by = request.user
            license_item.revoked_at = timezone.now()
            license_item.save(update_fields=['status', 'revoked_by', 'revoked_at', 'updated_at'])
            from .models import AdminActivityLog
            AdminActivityLog.objects.create(admin=request.user, action='license_revoke', target=license_item.key_preview,
                                            detail=f'Revoked catalog key for {license_item.product.title}.')
    messages.success(request, 'License key revoked.')
    return redirect('dashboard:admin_license_manage')


def admin_license_sample(request):
    if not _admin_allowed(request):
        return redirect('dashboard:home')
    response = HttpResponse('license_key,validity_days\nSM-ABCD-EFGH-IJKL,365\n', content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="softmart-license-keys-sample.csv"'
    return response
