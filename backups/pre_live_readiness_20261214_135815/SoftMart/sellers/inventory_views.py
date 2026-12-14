from datetime import timedelta
from decimal import Decimal
import hashlib
import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.db.models import BooleanField, Case, Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value, When
from django.db.models.functions import TruncMonth
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from catalog.models import Category, License, Product
from orders.models import Order, OrderItem
from orders.services import decide_order, decide_order_action_target
from notifications.models import Notification
from notifications.services import notify_admins_product_pending
from payments.models import Payment
from products.models import LicenseActivation, SoftProduct, SoftProductPurchase
from dashboard.activity import log_user_activity
from products.license_keys import LicenseEncryptionUnavailable, LicenseKeyError, encrypt_license_key, generate_license_key, license_fingerprint, masked_license, parse_license_upload, preview_license_import
from catalog.license_management import import_catalog_license_rows

from .forms import InventoryCatalogProductForm, InventorySoftProductForm


def inventory_seller_required(view):
    @login_required
    def wrapped(request, *args, **kwargs):
        if request.user.role != 'seller' or request.user.account_status != 'active':
            return HttpResponseForbidden('An active seller account is required.')
        return view(request, *args, **kwargs)
    wrapped.__name__ = view.__name__
    wrapped.__doc__ = view.__doc__
    return wrapped


def _catalog_products(user):
    return Product.objects.filter(seller=user).select_related('category')


def _soft_products(user):
    return SoftProduct.objects.filter(seller=user).select_related('category')


def _seller_payment_status(payment, order_id=None, seller=None):
    if not payment:
        return 'No payment record'
    if payment.status == 'approved':
        role = 'seller' if payment.verified_by_id and payment.verified_by.role == 'seller' else 'admin'
        return f'Approved by {role}'
    if payment.status == 'paid':
        return 'Paid (legacy)'
    if payment.status == 'rejected':
        role = 'seller' if payment.verified_by_id and payment.verified_by.role == 'seller' else 'admin'
        return f'Rejected by {role}'
    if payment.status == 'pending' and payment.submitted_at:
        return 'Awaiting seller or admin verification'
    if payment.status == 'pending':
        return 'Not submitted'
    return payment.get_status_display()


def _seller_order_lines(user):
    return OrderItem.objects.filter(
        product__seller=user,
        order__status__in=['paid', 'confirmed', 'completed'],
        order__payment__status__in=['approved', 'paid'],
    ).select_related('order', 'order__user', 'product')


def _seller_soft_sales(user):
    return SoftProductPurchase.objects.filter(
        product__seller=user, is_paid=True,
    ).select_related('buyer', 'product')


def _sales_amount(lines):
    return lines.aggregate(total=Sum(ExpressionWrapper(
        F('unit_price') * F('quantity'),
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )))['total'] or Decimal('0.00')


@inventory_seller_required
def inventory_dashboard(request):
    now = timezone.now()
    catalog = _catalog_products(request.user)
    software = _soft_products(request.user)
    own_licenses = License.objects.filter(Q(product__seller=request.user) | Q(soft_product__seller=request.user))
    available = own_licenses.filter(status='available').count()
    sold_license_count = License.objects.filter(
        Q(product__seller=request.user) | Q(soft_product__seller=request.user),
        status__in=['assigned', 'used', 'expired', 'revoked'],
    ).count()
    soft_sales = _seller_soft_sales(request.user)
    paid_lines = _seller_order_lines(request.user)
    total_sales = (paid_lines.aggregate(qty=Sum('quantity'))['qty'] or 0) + soft_sales.count()
    catalog_stock = catalog.annotate(available_licenses=Count('licenses', filter=Q(licenses__status='available'), distinct=True))
    low_stock = catalog_stock.filter(available_licenses__lte=5).order_by('available_licenses', 'title')[:8]
    software_stock = software.annotate(available_licenses=Count('license_inventory', filter=Q(license_inventory__status='available'), distinct=True))
    soft_low_stock = software_stock.filter(requires_license_key=True, available_licenses__lte=5).order_by('available_licenses', 'title')[:8]
    context = {
        'total_products': catalog.count() + software.count(),
        'active_products': catalog.filter(status='published').count() + software.filter(status='published').count(),
        'pending_products': catalog.filter(status='pending').count() + software.filter(status='pending').count(),
        'rejected_products': catalog.filter(status='rejected').count() + software.filter(status='rejected').count(),
        'available_licenses': available,
        'sold_licenses': sold_license_count + soft_sales.count(),
        'total_license_keys': own_licenses.count(),
        'reserved_licenses': own_licenses.filter(status='reserved').count(),
        'assigned_licenses': own_licenses.filter(status='assigned').count(),
        'expired_licenses': own_licenses.filter(Q(status='expired') | Q(expires_at__lt=now)).count(),
        'revoked_licenses': own_licenses.filter(status='revoked').count(),
        'total_sales': total_sales,
        'total_revenue': _sales_amount(paid_lines) + (soft_sales.aggregate(total=Sum('amount_paid'))['total'] or Decimal('0.00')),
        'low_stock': low_stock,
        'soft_low_stock': soft_low_stock,
        'recent_catalog_sales': paid_lines.values(
            'order_id', 'order__user__email', 'product__title', 'unit_price', 'order__created_at',
        ).order_by('-order__created_at')[:6],
        'recent_software_sales': soft_sales.values(
            'product__title', 'buyer__email', 'amount_paid', 'created_at',
        ).order_by('-created_at')[:6],
        'active_activations': LicenseActivation.objects.filter(
            purchase__product__seller=request.user,
            is_blocked=False,
            activated_at__isnull=False,
        ).filter(Q(expires_at__gt=now) | Q(expires_at__isnull=True, purchase__product__license_validity='lifetime')).count(),
    }
    return render(request, 'sellers/inventory/dashboard.html', context)


@inventory_seller_required
def inventory_products(request):
    search = request.GET.get('q', '').strip()[:100]
    status = request.GET.get('status', '')
    kind = request.GET.get('type', 'all')
    rows = []
    if kind in ('all', 'catalog'):
        catalog = _catalog_products(request.user).annotate(
            available_license_count=Count('licenses', filter=Q(licenses__status='available'), distinct=True),
        )
        if search:
            catalog = catalog.filter(Q(title__icontains=search) | Q(category__name__icontains=search))
        if status:
            catalog = catalog.filter(status=status)
        rows.extend({'product': p, 'type': 'catalog', 'type_label': 'License product'} for p in catalog)
    if kind in ('all', 'soft'):
        software = _soft_products(request.user)
        if search:
            software = software.filter(Q(title__icontains=search) | Q(category__name__icontains=search))
        if status:
            software = software.filter(status=status)
        rows.extend({'product': p, 'type': 'soft', 'type_label': 'Software'} for p in software)
    rows.sort(key=lambda row: row['product'].created_at, reverse=True)
    page = Paginator(rows, 20).get_page(request.GET.get('page'))
    return render(request, 'sellers/inventory/products.html', {
        'products': page.object_list,
        'page_obj': page,
        'q': search,
        'status': status,
        'kind': kind,
        'status_choices': Product.STATUS_CHOICES,
    })


@inventory_seller_required
def inventory_product_form(request, product_type='catalog', product_id=None):
    if not product_id:
        product_type = request.POST.get('product_type') or request.GET.get('type', product_type)
    if product_type not in {'catalog', 'soft'}:
        return HttpResponseForbidden('Unknown product type.')
    if product_type == 'catalog':
        instance = get_object_or_404(Product, pk=product_id, seller=request.user) if product_id else None
        form_class = InventoryCatalogProductForm
    else:
        instance = get_object_or_404(SoftProduct, pk=product_id, seller=request.user) if product_id else None
        form_class = InventorySoftProductForm
    form = form_class(request.POST or None, request.FILES or None, instance=instance)
    preview_rows = []
    preview_errors = []
    if request.method == 'POST' and form.is_valid():
        action = request.POST.get('action', 'save_product')
        entry_method = form.cleaned_data.get('license_entry_method') or 'manual'
        if product_type == 'soft' and form.cleaned_data.get('requires_license_key') and entry_method == 'bulk':
            try:
                rows, preview_errors = parse_license_upload(request.FILES['license_upload'])
            except (LicenseKeyError, KeyError) as error:
                form.add_error('license_upload', str(error) if str(error) else 'Select a CSV or .xlsx file.')
            else:
                existing = set(License.objects.filter(
                    key_fingerprint__in=[license_fingerprint(row['key']) for row in rows]
                ).values_list('key_fingerprint', flat=True))
                for row in rows:
                    duplicate = license_fingerprint(row['key']) in existing
                    preview_rows.append({**row, 'masked': masked_license(row['key']), 'valid': not duplicate,
                                         'error': 'Already exists in license inventory.' if duplicate else ''})
                if any(not row['valid'] for row in preview_rows):
                    preview_errors.append('Existing duplicate keys will be skipped if you confirm the valid rows.')
        elif product_type == 'soft':
            if form.cleaned_data.get('requires_license_key'):
                if entry_method == 'automatic':
                    count = form.cleaned_data.get('generated_key_count') or 0
                    seen = set()
                    for _ in range(count):
                        for _attempt in range(20):
                            key = generate_license_key(
                                length=form.cleaned_data.get('generated_key_length') or 24,
                                prefix=form.cleaned_data.get('generated_key_prefix') or 'SM',
                            )
                            fingerprint = license_fingerprint(key)
                            if fingerprint not in seen and not License.objects.filter(key_fingerprint=fingerprint).exists():
                                seen.add(fingerprint)
                                preview_rows.append({'key': key, 'notes': '', 'masked': masked_license(key), 'valid': True})
                                break
                        else:
                            form.add_error(None, 'Could not create enough unique keys. Try again.')
                            break
                elif entry_method == 'manual':
                    values = []
                    for text in request.POST.getlist('manual_license_keys'):
                        values.extend(line.strip() for line in text.splitlines() if line.strip())
                    if len(values) > 2000:
                        form.add_error('manual_license_keys', 'Add up to 2,000 keys per save.')
                    seen = set()
                    for key in values:
                        fingerprint = license_fingerprint(key)
                        invalid = len(key) < 8 or len(key) > 512
                        duplicate = fingerprint in seen or License.objects.filter(key_fingerprint=fingerprint).exists()
                        if invalid or duplicate:
                            preview_errors.append('One or more manual keys were skipped because they are invalid or duplicated.')
                            continue
                        seen.add(fingerprint)
                        preview_rows.append({'key': key, 'notes': '', 'masked': masked_license(key), 'valid': True})
                elif entry_method == 'bulk' and action == 'confirm_license_upload':
                    values = request.POST.getlist('preview_license_key')
                    notes = request.POST.getlist('preview_license_note')
                    if len(values) > 2000:
                        form.add_error(None, 'Upload up to 2,000 keys at a time.')
                    seen = set()
                    for index, key in enumerate(values):
                        key = key.strip()
                        fingerprint = license_fingerprint(key)
                        if len(key) < 8 or len(key) > 512 or fingerprint in seen or License.objects.filter(key_fingerprint=fingerprint).exists():
                            preview_errors.append('One or more keys became invalid or duplicated before confirmation and were skipped.')
                            continue
                        seen.add(fingerprint)
                        preview_rows.append({'key': key, 'notes': notes[index] if index < len(notes) else '', 'masked': masked_license(key), 'valid': True})
            else:
                entry_method = 'manual'

            if entry_method == 'bulk' and action != 'confirm_license_upload':
                return render(request, 'sellers/inventory/product_form.html', {
                    'form': form, 'product_type': product_type, 'product': instance,
                    'heading': 'Edit product' if instance else 'Add software product',
                    'license_preview': preview_rows, 'license_preview_errors': preview_errors,
                    'license_preview_valid_count': sum(1 for row in preview_rows if row['valid']),
                    'license_preview_rejected_count': sum(1 for row in preview_rows if not row['valid']) + len(preview_errors),
                    'excluded_fields': ['requires_license_key', 'license_delivery_method', 'license_device_type', 'license_validity', 'license_custom_validity_days', 'license_activation_limit', 'license_instructions', 'softmart_validation_enabled', 'license_entry_method', 'manual_license_keys', 'license_upload', 'generated_key_count', 'generated_key_prefix', 'generated_key_length', 'license_key_expiry'],
                })
            if entry_method == 'bulk' and action == 'confirm_license_upload':
                preview_rows = [row for row in preview_rows if row['valid']]

            if not form.errors:
                try:
                    encrypted_rows = [
                        (row, encrypt_license_key(row['key']), license_fingerprint(row['key']))
                        for row in preview_rows
                    ]
                except LicenseEncryptionUnavailable as error:
                    form.add_error(None, str(error))
                    return render(request, 'sellers/inventory/product_form.html', {
                        'form': form, 'product_type': product_type, 'product': instance,
                        'heading': 'Edit product' if instance else 'Add software product',
                    'license_preview': preview_rows, 'license_preview_errors': preview_errors,
                    'license_preview_valid_count': sum(1 for row in preview_rows if row['valid']),
                    'license_preview_rejected_count': sum(1 for row in preview_rows if not row['valid']) + len(preview_errors),
                        'excluded_fields': ['requires_license_key', 'license_delivery_method', 'license_device_type', 'license_validity', 'license_custom_validity_days', 'license_activation_limit', 'license_instructions', 'softmart_validation_enabled', 'license_entry_method', 'manual_license_keys', 'license_upload', 'generated_key_count', 'generated_key_prefix', 'generated_key_length', 'license_key_expiry'],
                    }, status=503)
                # Product validity begins at purchase/activation. A key-specific
                # expiry date is the only expiry stored on stock before sale.
                expires_at = None
                custom_expiry = form.cleaned_data.get('license_key_expiry')
                if custom_expiry:
                    from datetime import datetime, time
                    expires_at = timezone.make_aware(datetime.combine(custom_expiry, time.max))
                with transaction.atomic():
                    product = form.save(commit=False)
                    product.seller = request.user
                    product.status = 'pending'
                    product.save()
                    for row, encrypted, fingerprint in encrypted_rows:
                        License.objects.create(
                            soft_product=product, key_hash=hashlib.sha256(row['key'].encode('utf-8')).hexdigest(),
                            key_fingerprint=fingerprint, key_encrypted=encrypted,
                            key_preview=masked_license(row['key']), status='available',
                            license_type=product.license_type, device_type=product.license_device_type,
                            activation_limit=product.license_activation_limit,
                            license_notes=row.get('notes') or product.license_instructions,
                            valid_from=timezone.now(), expires_at=expires_at,
                        )
                    if encrypted_rows:
                        from payments.services import assign_available_soft_product_licenses
                        assign_available_soft_product_licenses(product)
                    if product_type == 'soft' and (not instance or product.pk):
                        form.save_m2m()
                    if product_type == 'catalog' and not instance:
                        product.is_featured = False
                        product.save(update_fields=['is_featured'])
                notify_admins_product_pending(product, product_type)
                log_user_activity(request.user, 'product_create' if not instance else 'product_edit', product.title, request)
                messages.success(request, 'Product saved and sent to Admin for approval.' + (f' {len(encrypted_rows)} license keys added.' if encrypted_rows else ''))
                for error in preview_errors[:5]:
                    messages.warning(request, error)
                if preview_errors:
                    messages.warning(request, f'{len(preview_errors)} duplicate or invalid key row(s) were skipped.')
                return redirect('sellers:inventory_products')
        else:
            product = form.save(commit=False)
            product.seller = request.user
            product.status = 'pending'
            if not instance:
                product.is_featured = False
            product.save()
            notify_admins_product_pending(product, product_type)
            log_user_activity(request.user, 'product_create' if not instance else 'product_edit', product.title, request)
            messages.success(request, 'Product saved and sent to Admin for approval.')
            return redirect('sellers:inventory_products')
    return render(request, 'sellers/inventory/product_form.html', {
        'form': form,
        'product_type': product_type,
        'product': instance,
        'heading': 'Edit product' if instance else 'Add software product',
        'license_preview': preview_rows,
        'license_preview_errors': preview_errors,
        'excluded_fields': ['requires_license_key', 'license_delivery_method', 'license_device_type', 'license_validity', 'license_custom_validity_days', 'license_activation_limit', 'license_instructions', 'softmart_validation_enabled', 'license_entry_method', 'manual_license_keys', 'license_upload', 'generated_key_count', 'generated_key_prefix', 'generated_key_length', 'license_key_expiry'],
    })


@inventory_seller_required
@require_POST
def inventory_product_delete(request, product_type, product_id):
    if product_type == 'catalog':
        product = get_object_or_404(Product, pk=product_id, seller=request.user)
        has_history = product.order_items.exists() or product.licenses.exclude(status='available').exists()
    elif product_type == 'soft':
        product = get_object_or_404(SoftProduct, pk=product_id, seller=request.user)
        has_history = product.purchases.exists()
    else:
        return HttpResponseForbidden('Unknown product type.')
    title = product.title
    if has_history:
        product.status = 'archived'
        product.save(update_fields=['status', 'updated_at'])
        messages.info(request, f'{title} has sales history, so it was archived to preserve records.')
    else:
        product.delete()
        messages.success(request, f'{title} was deleted.')
    log_user_activity(request.user, 'product_remove', title, request)
    return redirect('sellers:inventory_products')


@inventory_seller_required
def inventory_license_sample(request):
    response = HttpResponse('license_key,validity_days\nSM-ABCD-EFGH-IJKL,365\n', content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="softmart-license-keys-sample.csv"'
    return response


@inventory_seller_required
def inventory_categories(request):
    categories = Category.objects.filter(is_active=True).annotate(
        catalog_count=Count('products', filter=Q(products__seller=request.user), distinct=True),
        software_count=Count('soft_products', filter=Q(soft_products__seller=request.user), distinct=True),
    ).order_by('parent__name', 'name')
    return render(request, 'sellers/inventory/categories.html', {'categories': categories})


@inventory_seller_required
def inventory_stock(request):
    products = _catalog_products(request.user).order_by('title')
    selected_id = request.POST.get('product_id') or request.GET.get('product')
    selected = get_object_or_404(products, pk=selected_id) if selected_id else products.first()
    if request.method == 'POST' and request.POST.get('action') == 'add' and selected:
        raw_keys = request.POST.get('license_keys', '')
        keys = [line.strip() for line in raw_keys.splitlines() if line.strip()]
        if not keys:
            messages.error(request, 'Paste one license key per line.')
        elif len(keys) > 500:
            messages.error(request, 'Add up to 500 license keys in one batch.')
        elif len({key.casefold() for key in keys}) != len(keys):
            messages.error(request, 'The pasted list contains duplicate keys.')
        elif any(len(key) < 8 or len(key) > 512 for key in keys):
            messages.error(request, 'Each license key must contain 8 to 512 characters.')
        elif License.objects.filter(key_fingerprint__in=[license_fingerprint(key) for key in keys]).exists():
            messages.error(request, 'One or more keys already exist in the license inventory.')
        else:
            try:
                encrypted_keys = [encrypt_license_key(key) for key in keys]
            except LicenseEncryptionUnavailable as error:
                messages.error(request, str(error))
                return redirect(f'/seller/inventory/stock/?product={selected.pk}')
            with transaction.atomic():
                locked = Product.objects.select_for_update().get(pk=selected.pk, seller=request.user)
                licenses = []
                for key, encrypted in zip(keys, encrypted_keys):
                    compact = re.sub(r'[^A-Za-z0-9]', '', key)
                    preview = f'{compact[:4]}-••••-{compact[-4:]}' if len(compact) >= 8 else '••••••••'
                    licenses.append(License(
                        product=locked,
                        key_hash=make_password(key),
                        key_fingerprint=license_fingerprint(key),
                        key_encrypted=encrypted,
                        key_preview=preview[:40],
                        status='available',
                    ))
                License.objects.bulk_create(licenses)
                locked.stock += len(licenses)
                locked.save(update_fields=['stock', 'updated_at'])
            messages.success(request, f'{len(keys)} license keys added. Keys are encrypted and will be shown only to their buyer.')
            return redirect(f'/seller/inventory/stock/?product={selected.pk}')
    license_rows = License.objects.filter(product__seller=request.user).select_related('product', 'owner').only(
        'id', 'product__id', 'product__title', 'key_preview', 'status', 'owner__id',
        'owner__email', 'issued_at', 'expires_at',
    ).order_by('-issued_at')
    if selected:
        license_rows = license_rows.filter(product=selected)
    status_filter = request.GET.get('status', '')
    if status_filter:
        license_rows = license_rows.filter(status=status_filter)
    page = Paginator(license_rows, 30).get_page(request.GET.get('page'))
    product_stock = products.annotate(
        available_count=Count('licenses', filter=Q(licenses__status='available'), distinct=True),
        sold_count=Count('licenses', filter=Q(licenses__status__in=['assigned', 'used', 'expired', 'revoked']), distinct=True),
    )
    return render(request, 'sellers/inventory/stock.html', {
        'products': products,
        'selected': selected,
        'licenses': page,
        'page_obj': page,
        'status': status_filter,
        'product_stock': product_stock,
    })


@inventory_seller_required
@require_POST
def inventory_remove_license(request, license_id):
    with transaction.atomic():
        license_item = get_object_or_404(
            License.objects.select_for_update().select_related('product'),
            pk=license_id,
            product__seller=request.user,
            status='available',
        )
        product_id = license_item.product_id
        license_item.delete()
        Product.objects.filter(pk=product_id, seller=request.user, stock__gt=0).update(stock=F('stock') - 1)
    messages.success(request, 'Available license removed from stock.')
    return redirect(f'/seller/inventory/stock/?product={product_id}')


@inventory_seller_required
def inventory_licenses(request):
    now = timezone.now()
    own_licenses = License.objects.filter(Q(product__seller=request.user) | Q(soft_product__seller=request.user))
    licenses = own_licenses.select_related('product', 'soft_product', 'owner', 'order', 'soft_purchase').order_by('-issued_at')
    counts = {
        'total': own_licenses.count(),
        'available': own_licenses.filter(status='available').count(),
        'reserved': own_licenses.filter(status='reserved').count(),
        'sold': own_licenses.filter(status__in=['assigned', 'used']).count(),
        'assigned': own_licenses.filter(status='assigned').count(),
        'active': LicenseActivation.objects.filter(purchase__product__seller=request.user, is_blocked=False, activated_at__isnull=False).filter(Q(expires_at__gt=now) | Q(expires_at__isnull=True, purchase__product__license_validity='lifetime')).count(),
        'expired': own_licenses.filter(Q(status='expired') | Q(expires_at__lt=now)).count(),
        'revoked': own_licenses.filter(status='revoked').count(),
    }
    status = request.GET.get('status', '')
    search = request.GET.get('q', '').strip()[:100]
    if status == 'expired':
        licenses = licenses.filter(Q(status='expired') | Q(expires_at__lt=now))
    elif status:
        licenses = licenses.filter(status=status)
    if search:
        licenses = licenses.filter(Q(product__title__icontains=search) | Q(soft_product__title__icontains=search) | Q(owner__email__icontains=search) | Q(key_preview__icontains=search))
    page = Paginator(licenses, 25).get_page(request.GET.get('page'))
    activation_rows = LicenseActivation.objects.filter(
        purchase__product__seller=request.user,
    ).values(
        'purchase__product__title', 'purchase__buyer__email', 'purchase__product__license_validity',
        'is_blocked', 'activated_at', 'expires_at', 'device_fingerprint_hash', 'authorized_device_hashes',
    ).annotate(
        device_registered=Case(
            When(device_fingerprint_hash__gt='', then=Value(True)),
            default=Value(False),
            output_field=BooleanField(),
        ),
    ).order_by('-created_at')[:50]
    activations = []
    for activation in activation_rows:
        activation['is_active'] = bool(
            not activation['is_blocked'] and activation['device_registered']
            and ((activation['expires_at'] and activation['expires_at'] > now)
                 or (activation['expires_at'] is None and activation['purchase__product__license_validity'] == 'lifetime'))
        )
        device_hashes = set(activation['authorized_device_hashes'] or [])
        if activation['device_fingerprint_hash']:
            device_hashes.add(activation['device_fingerprint_hash'])
        activation['authorized_device_count'] = len(device_hashes)
        activation['device_ids'] = ', '.join(f'…{value[-6:]}' for value in sorted(device_hashes))
        activations.append(activation)
    return render(request, 'sellers/inventory/licenses.html', {
        'licenses': page,
        'page_obj': page,
        'status': status,
        'q': search,
        'status_choices': License.STATUS_CHOICES,
        'activations': activations,
        'now': now,
        'license_counts': counts,
    })


@inventory_seller_required
def inventory_sales(request):
    search = request.GET.get('q', '').strip()[:100]
    lines = _seller_order_lines(request.user)
    soft_sales = _seller_soft_sales(request.user)
    if search:
        lines = lines.filter(Q(product__title__icontains=search) | Q(order__user__email__icontains=search) | Q(order__id__icontains=search))
        soft_sales = soft_sales.filter(Q(product__title__icontains=search) | Q(buyer__email__icontains=search))
    catalog_page = Paginator(lines.values(
        'id', 'order_id', 'order__created_at', 'order__user__email', 'product__title', 'quantity', 'unit_price',
    ).order_by('-order__created_at'), 15).get_page(request.GET.get('catalog_page'))
    soft_page = Paginator(soft_sales.values(
        'id', 'product__title', 'buyer__email', 'amount_paid', 'created_at', 'is_paid',
    ).order_by('-created_at'), 15).get_page(request.GET.get('soft_page'))
    for line in catalog_page.object_list:
        line['line_total'] = line['unit_price'] * line['quantity']
    catalog_total = _sales_amount(_seller_order_lines(request.user))
    soft_total = _seller_soft_sales(request.user).aggregate(total=Sum('amount_paid'))['total'] or Decimal('0.00')
    catalog_by_product = _seller_order_lines(request.user).values('product_id', 'product__title').annotate(
        units_sold=Sum('quantity'),
        revenue=Sum(F('unit_price') * F('quantity'), output_field=DecimalField(max_digits=12, decimal_places=2)),
    ).order_by('-revenue')
    soft_by_product = _seller_soft_sales(request.user).values('product_id', 'product__title').annotate(
        quantity=Count('id'), revenue=Sum('amount_paid'),
    ).order_by('-revenue')
    return render(request, 'sellers/inventory/sales.html', {
        'catalog_sales': catalog_page,
        'catalog_page': catalog_page,
        'soft_sales': soft_page,
        'soft_page': soft_page,
        'catalog_by_product': catalog_by_product,
        'soft_by_product': soft_by_product,
        'catalog_total': catalog_total,
        'soft_total': soft_total,
        'q': search,
    })


@inventory_seller_required
def inventory_orders(request):
    archived = request.GET.get('archived') == '1'
    orders = Order.objects.filter(
        items__product__seller=request.user,
        items__seller_archived=archived,
    ).values(
        'id', 'created_at', 'status', 'license_delivery_status', 'total_amount',
        'user__email', 'user__full_name', 'user__phone_number',
    ).distinct().order_by('-created_at')
    status = request.GET.get('status', '')
    search = request.GET.get('q', '').strip()[:100]
    if status:
        orders = orders.filter(status=status)
    if search:
        order_filter = Q(user__email__icontains=search) | Q(items__product__title__icontains=search)
        if search.isdigit():
            order_filter |= Q(pk=int(search))
        orders = orders.filter(order_filter).distinct()
    page = Paginator(orders, 20).get_page(request.GET.get('page'))
    page_orders = list(page.object_list)
    payment_by_order = {
        payment.order_id: payment
        for payment in Payment.objects.filter(order_id__in=[row['id'] for row in page_orders])
    }
    order_rows = []
    for order in page_orders:
        order_rows.append({
            'id': order['id'],
            'created_at': order['created_at'],
            'customer_email': order['user__email'],
            'status': order['status'],
            'status_label': dict(Order.STATUS_CHOICES).get(order['status'], order['status']),
            'license_delivery_status': dict(Order.DELIVERY_STATUS_CHOICES).get(order['license_delivery_status'], order['license_delivery_status']),
            'total_amount': order['total_amount'],
            'customer_name': order['user__full_name'] or order['user__email'],
            'customer_phone': order['user__phone_number'],
            'payment_status': _seller_payment_status(payment_by_order.get(order['id']), order['id'], request.user),
            'seller_items': list(OrderItem.objects.filter(
                order_id=order['id'], product__seller=request.user, seller_archived=archived,
            ).values(
                'product__title', 'quantity', 'unit_price',
            )),
        })
    return render(request, 'sellers/inventory/orders.html', {
        'orders': order_rows,
        'page_obj': page,
        'status': status,
        'q': search,
        'archived': archived,
        'order_statuses': Order.STATUS_CHOICES,
    })


@inventory_seller_required
@require_POST
def inventory_order_archive(request, order_id):
    order = get_object_or_404(Order, pk=order_id, items__product__seller=request.user)
    archive = request.POST.get('action') == 'archive'
    updated = OrderItem.objects.filter(order=order, product__seller=request.user).update(seller_archived=archive)
    messages.success(
        request,
        f'Order #{order.pk} was {"archived from" if archive else "restored to"} your order list ({updated} item(s)).',
    )
    return redirect('sellers:inventory_orders')


@inventory_seller_required
def inventory_payment_reviews(request):
    status = request.GET.get('status', '')
    query = request.GET.get('q', '').strip()[:120]
    payments = Payment.objects.filter(submitted_at__isnull=False).filter(
        Q(seller=request.user)
        | Q(order__items__product__seller=request.user)
        | Q(soft_purchase__product__seller=request.user)
    ).select_related(
        'user', 'seller', 'verified_by', 'order', 'soft_purchase__product',
    ).prefetch_related('order__items__product').distinct().order_by('-submitted_at')
    if status in {'pending', 'approved', 'rejected'}:
        payments = payments.filter(status=status)
    if query:
        search = Q(user__email__icontains=query) | Q(user__full_name__icontains=query) | Q(transaction_id__icontains=query) | Q(sender_number__icontains=query)
        order_number = query.lower().removeprefix('order').strip(' #')
        if order_number.isdigit():
            search |= Q(order_id=int(order_number))
        search |= Q(order__items__product__title__icontains=query) | Q(soft_purchase__product__title__icontains=query)
        payments = payments.filter(search).distinct()
    page = Paginator(payments, 25).get_page(request.GET.get('page'))
    for payment in page.object_list:
        target = payment.order if payment.order_id else payment.soft_purchase
        action_set = target.actions if payment.order_id else target.order_actions
        payment.verification_history = action_set.filter(
            action__in=['payment_approved', 'payment_rejected'],
        ).select_related('actor')
    return render(request, 'sellers/inventory/payment_reviews.html', {
        'payments': page, 'page_obj': page, 'status': status, 'q': query,
        'status_choices': [('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')],
    })


@inventory_seller_required
def inventory_order_detail(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related('user').prefetch_related('actions__actor').only(
            'id', 'created_at', 'status', 'license_delivery_status', 'user__id',
            'user__email', 'user__full_name', 'user__phone_number',
        ),
        pk=order_id,
        items__product__seller=request.user,
    )
    items = OrderItem.objects.filter(order=order, product__seller=request.user).select_related('product').only(
        'id', 'quantity', 'unit_price', 'product__id', 'product__title',
    )
    for item in items:
        item.line_total = item.unit_price * item.quantity
    licenses = License.objects.filter(order=order, product__seller=request.user).select_related('product', 'owner').only(
        'id', 'product__id', 'product__title', 'key_preview', 'status',
        'owner__id', 'owner__email', 'expires_at',
    )
    seller_item_total = sum((item.unit_price * item.quantity for item in items), Decimal('0.00'))
    return render(request, 'sellers/inventory/order_detail.html', {
        'order': {
            'id': order.pk,
            'created_at': order.created_at,
            'status_label': order.get_status_display(),
            'status': order.status,
            'license_delivery_status': order.get_license_delivery_status_display(),
            'total_amount': order.total_amount,
            'seller_item_total': seller_item_total,
            'customer_email': order.user.email,
            'customer_name': order.user.full_name or order.user.get_full_name() or order.user.email,
            'customer_phone': order.user.phone_number,
        },
        'items': items,
        'licenses': licenses.only(
            'id', 'product__id', 'product__title', 'key_preview', 'status',
            'owner__id', 'owner__email', 'expires_at',
        ),
        'actions': order.actions.all(),
        'pending_download_items': items.filter(download_request_status='pending'),
        'can_seller_confirm': bool(
            order.status == 'pending'
            and OrderItem.objects.filter(order=order, product__seller=request.user, seller_payment_confirmed=False).exists()
        ),
    })


@inventory_seller_required
@require_POST
@transaction.atomic
def approve_download_request(request, order_item_id):
    item = get_object_or_404(
        OrderItem.objects.select_for_update().select_related('order', 'product', 'order__user'),
        pk=order_item_id, product__seller=request.user,
    )
    answer = request.POST.get('response', '').strip().casefold()
    from payments.models import Payment
    payment_approved = Payment.objects.select_for_update().filter(
        order=item.order, status__in=['approved', 'paid'],
    ).exists()
    if item.download_request_status != 'pending':
        messages.error(request, 'This download request is no longer pending.')
    elif item.order.status not in {'paid', 'confirmed', 'completed'} or not payment_approved:
        messages.error(request, 'The order must be confirmed and its payment approved before download approval.')
    elif not item.product.file:
        messages.error(request, 'This product has no downloadable file attached.')
    elif answer not in {'yes', 'ok'}:
        messages.error(request, 'Type yes or ok to approve the download.')
    else:
        now = timezone.now()
        assigned = License.objects.select_for_update().filter(
            order=item.order, product=item.product, owner=item.order.user, status='assigned',
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).count()
        needed = max(0, item.quantity - assigned)
        reserved = list(License.objects.select_for_update().filter(
            order=item.order, product=item.product, status='reserved',
        ).order_by('id')[:needed]) if needed else []
        if assigned + len(reserved) < item.quantity:
            messages.error(request, 'Active license inventory is incomplete; approval was not saved.')
        else:
            for license_item in reserved:
                license_item.owner = item.order.user
                license_item.status = 'assigned'
                license_item.valid_from = now
                license_item.assigned_at = now
                license_item.expires_at = now + timedelta(days=license_item.validity_days or 365)
                license_item.save(update_fields=['owner', 'status', 'valid_from', 'assigned_at', 'expires_at'])
            item.download_request_status = 'approved'
            item.download_approved_at = now
            item.download_approved_by = request.user
            item.download_response = answer
            item.save(update_fields=['download_request_status', 'download_approved_at', 'download_approved_by', 'download_response'])
            all_licenses_assigned = True
            for order_item in item.order.items.values('product_id', 'quantity'):
                active_count = License.objects.filter(
                    order=item.order, product_id=order_item['product_id'],
                    owner=item.order.user, status='assigned',
                ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).count()
                if active_count < order_item['quantity']:
                    all_licenses_assigned = False
                    break
            if all_licenses_assigned:
                item.order.license_delivery_status = 'delivered'
            else:
                item.order.license_delivery_status = 'license_pending'
            item.order.save(update_fields=['license_delivery_status', 'updated_at'])
            Notification.objects.create(
                user=item.order.user,
                message=f'The seller approved your download for {item.product.title}. Click Download to get the ZIP file.',
                target_url=reverse('orders:download', args=[item.pk]),
                target_label='Download',
            )
            messages.success(request, 'Download approved. The customer has been notified.')
    return redirect('sellers:inventory_order_detail', order_id=item.order_id)


@inventory_seller_required
@require_POST
def inventory_confirm_order_payment(request, order_id):
    action = request.POST.get('action', 'confirm' if request.POST.get('confirmed') == 'yes' else '')
    if action not in {'confirm', 'reject'} or request.POST.get('confirmed') != 'yes':
        messages.error(request, 'Choose confirm or reject and confirm that you reviewed this order.')
        return redirect('sellers:inventory_order_detail', order_id=order_id)
    get_object_or_404(Order, pk=order_id, items__product__seller=request.user)
    order, changed, error = decide_order(
        order_id, actor=request.user, action=action,
        note=request.POST.get('note', '').strip()[:4000],
    )
    if not changed:
        messages.error(request, error)
        return redirect('sellers:inventory_order_detail', order_id=order_id)
    log_user_activity(request.user, f'seller_order_{action}', f'order #{order.pk}', request)
    if action == 'confirm' and order.license_delivery_status == 'delivered':
        from payments.services import _send_license_keys_email
        _send_license_keys_email(Order.objects.select_related('user').get(pk=order.pk))
    if action == 'confirm':
        messages.success(request, 'Order confirmed. Delivery will start after an admin approves payment.')
    else:
        messages.success(request, 'Order rejected. Reserved licenses have been released.')
    return redirect('sellers:inventory_order_detail', order_id=order_id)


@inventory_seller_required
@require_POST
def inventory_confirm_soft_payment(request, purchase_id):
    action = request.POST.get('action', 'confirm' if request.POST.get('confirmed') == 'yes' else '')
    if request.POST.get('confirmed') != 'yes' or action not in {'confirm', 'reject'}:
        messages.error(request, 'Choose confirm or reject and confirm that you reviewed this order.')
        return redirect('sellers:seller_customers')
    purchase = get_object_or_404(
        SoftProductPurchase.objects.select_related('product', 'buyer'),
        pk=purchase_id, product__seller=request.user,
    )
    purchase, changed, error = decide_order_action_target(
        target_type='soft_purchase', target_id=purchase.pk, actor=request.user,
        action=action, note=request.POST.get('note', '').strip()[:4000],
    )
    if not changed:
        messages.error(request, error)
        return redirect('sellers:seller_customer_detail', buyer_id=purchase.buyer_id)
    log_user_activity(request.user, f'seller_order_{action}', f'software purchase #{purchase.pk}', request)
    purchase.refresh_from_db()
    if action == 'confirm' and purchase.is_paid and purchase.product.requires_license_key:
        if purchase.license_delivery_status == 'pending':
            messages.success(request, 'Order confirmed. Payment is approved, but the license is pending seller stock.')
        else:
            messages.success(request, 'Order confirmed and the license was delivered.')
    elif action == 'confirm' and purchase.is_paid and not purchase.product.requires_license_key:
        messages.success(request, 'Order confirmed. The customer can download the software.')
    elif action == 'confirm':
        messages.success(request, 'Order confirmed. Delivery will start after an admin approves payment.')
    else:
        messages.success(request, 'Order rejected. The payment status remains unchanged for admin review.')
    return redirect('sellers:seller_customer_detail', buyer_id=purchase.buyer_id)


@inventory_seller_required
def inventory_sales_detail(request, product_type, record_id):
    if product_type == 'catalog':
        item = get_object_or_404(
            OrderItem.objects.select_related('order', 'order__user', 'product').only(
                'id', 'order__id', 'order__created_at', 'order__status', 'order__user__id',
                'order__user__email', 'product__id', 'product__title', 'quantity', 'unit_price',
            ),
            pk=record_id,
            product__seller=request.user,
            order__status__in=['paid', 'confirmed', 'completed'],
        )
        safe_item = {
            'id': item.pk,
            'order_id': item.order_id,
            'product_title': item.product.title,
            'customer_email': item.order.user.email,
            'quantity': item.quantity,
            'amount': item.unit_price * item.quantity,
            'status_label': item.order.get_status_display(),
        }
        licenses = License.objects.filter(order_id=item.order_id, product_id=item.product_id).values(
            'key_preview', 'status', 'expires_at',
        )
        return render(request, 'sellers/inventory/sales_detail.html', {
            'product_type': product_type, 'item': safe_item, 'licenses': licenses,
        })
    if product_type == 'soft':
        purchase = get_object_or_404(
            SoftProductPurchase.objects.filter(
                product__seller=request.user,
                is_paid=True,
            ).values(
                'id', 'product__title', 'buyer__email', 'amount_paid', 'is_paid', 'created_at',
            ).annotate(
                license_issued=Case(
                    When(license_key_hash__gt='', then=Value(True)),
                    default=Value(False),
                    output_field=BooleanField(),
                ),
            ),
            pk=record_id,
        )
        activation_record = LicenseActivation.objects.filter(purchase_id=record_id).only(
            'id', 'device_fingerprint_hash', 'is_blocked', 'expires_at', 'activated_at',
        ).first()
        activation = None
        if activation_record:
            activation = {
                'is_active': activation_record.is_active,
                'expires_at': activation_record.expires_at,
                'activated_at': activation_record.activated_at,
                'is_blocked': activation_record.is_blocked,
            }
        return render(request, 'sellers/inventory/sales_detail.html', {
            'product_type': product_type, 'purchase': purchase, 'activation': activation,
        })
    return HttpResponseForbidden('Unknown sale type.')


@inventory_seller_required
def inventory_reports(request):
    now = timezone.now()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - timedelta(days=335)
    catalog_months = _seller_order_lines(request.user).filter(order__created_at__gte=start).annotate(
        month=TruncMonth('order__created_at'),
    ).values('month').annotate(
        units_sold=Sum('quantity'),
        revenue=Sum(F('unit_price') * F('quantity'), output_field=DecimalField(max_digits=12, decimal_places=2)),
    ).order_by('month')
    soft_months = _seller_soft_sales(request.user).filter(created_at__gte=start).annotate(
        month=TruncMonth('created_at'),
    ).values('month').annotate(quantity=Count('id'), revenue=Sum('amount_paid')).order_by('month')
    monthly = {}
    for row in catalog_months:
        key = row['month'].strftime('%Y-%m')
        monthly[key] = {'month': key, 'catalog_quantity': row['units_sold'] or 0, 'catalog_revenue': float(row['revenue'] or 0), 'software_quantity': 0, 'software_revenue': 0.0}
    for row in soft_months:
        key = row['month'].strftime('%Y-%m')
        entry = monthly.setdefault(key, {'month': key, 'catalog_quantity': 0, 'catalog_revenue': 0.0, 'software_quantity': 0, 'software_revenue': 0.0})
        entry['software_quantity'] = row['quantity'] or 0
        entry['software_revenue'] = float(row['revenue'] or 0)
    monthly_rows = sorted(monthly.values(), key=lambda row: row['month'], reverse=True)
    products = _catalog_products(request.user).annotate(
        available_count=Count('licenses', filter=Q(licenses__status='available'), distinct=True),
        sold_license_count=Count('licenses', filter=Q(licenses__status__in=['assigned', 'used', 'expired', 'revoked']), distinct=True),
        sales_count=Sum('order_items__quantity', filter=Q(order_items__order__status__in=['paid', 'confirmed', 'completed'], order_items__order__payment__status__in=['approved', 'paid'])),
        total_revenue=Sum(
            F('order_items__unit_price') * F('order_items__quantity'),
            output_field=DecimalField(max_digits=12, decimal_places=2),
            filter=Q(order_items__order__status__in=['paid', 'confirmed', 'completed'], order_items__order__payment__status__in=['approved', 'paid']),
        ),
    ).order_by('title')
    software = _soft_products(request.user).annotate(
        available_count=Count('license_inventory', filter=Q(license_inventory__status='available'), distinct=True),
        sold_license_count=Count('license_inventory', filter=Q(license_inventory__status__in=['assigned', 'used', 'expired', 'revoked']), distinct=True),
        sales_count=Count('purchases', filter=Q(purchases__is_paid=True), distinct=True),
        total_revenue=Sum('purchases__amount_paid', filter=Q(purchases__is_paid=True)),
    ).order_by('title')
    return render(request, 'sellers/inventory/reports.html', {
        'monthly_rows': monthly_rows,
        'products': products,
        'software': software,
        'license_total': License.objects.filter(Q(product__seller=request.user) | Q(soft_product__seller=request.user)).count(),
        'license_available': License.objects.filter(Q(product__seller=request.user) | Q(soft_product__seller=request.user), status='available').count(),
        'license_sold': License.objects.filter(Q(product__seller=request.user) | Q(soft_product__seller=request.user), status__in=['assigned', 'used', 'expired', 'revoked']).count(),
    })
