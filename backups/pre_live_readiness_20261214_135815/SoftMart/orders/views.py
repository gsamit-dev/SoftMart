import hashlib
import hmac

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from cart.models import Cart
from catalog.models import License, Product
from orders.models import FraudAssessment, Order, OrderItem
from dashboard.activity import log_user_activity
from notifications.models import Notification
from .fraud import assess_order_risk
from .services import expire_unpaid_orders_if_due, record_order_action, release_order_reservations


@login_required
def checkout_view(request):
    expire_unpaid_orders_if_due(limit=100)
    cart = Cart.objects.filter(user=request.user).first()
    if not cart or not cart.items.exists():
        return redirect('catalog:products')
    cart_items = list(cart.items.select_related('product'))
    cart_total = 0
    for item in cart_items:
        item.line_total = item.product.get_price() * item.quantity
        cart_total += item.line_total
    seller_group_count = len({item.product.seller_id for item in cart_items})
    checkout_context = {
        'cart': cart,
        'cart_items': cart_items,
        'cart_total': cart_total,
        'seller_group_count': seller_group_count,
    }
    if request.method == 'POST':
        with transaction.atomic():
            items = list(cart.items.select_related('product'))
            if not items:
                return redirect('catalog:products')
            locked_products = {
                product.id: product
                for product in Product.objects.select_for_update().filter(
                    id__in=[item.product_id for item in items], status='published'
                ).order_by('id')
            }
            for item in items:
                product = locked_products.get(item.product_id)
                if not product or item.quantity > product.stock:
                    return render(request, 'orders/checkout.html', {
                        **checkout_context,
                        'error': f'{item.product.title} no longer has enough stock.',
                    })
                if product.get_price() <= 0:
                    return render(request, 'orders/checkout.html', {
                        **checkout_context,
                        'error': f'{product.title} is not currently available for purchase.',
                    })
                if License.objects.select_for_update().filter(
                    product=product, status='available'
                ).count() < item.quantity:
                    return render(request, 'orders/checkout.html', {
                        **checkout_context,
                        'error': f'{item.product.title} does not have enough license inventory.',
                    })

            checkout_total = sum(
                (locked_products[item.product_id].get_price() * item.quantity for item in items)
            )

            groups = {}
            for item in items:
                product = locked_products[item.product_id]
                groups.setdefault(product.seller_id, []).append((item, product))
            from dashboard.models import SiteSettings
            from sellers.models import SellerProfile
            payment_setup_missing = []
            site_settings = SiteSettings.get()
            for seller_id in groups:
                if seller_id is None:
                    has_payment_method = bool(
                        site_settings.bkash_payment_enabled
                        and site_settings.bkash_receiving_number
                    )
                    owner_name = 'SoftMart'
                else:
                    seller_profile = SellerProfile.objects.filter(user_id=seller_id).first()
                    has_payment_method = bool(seller_profile and (
                        (seller_profile.bkash_enabled and seller_profile.bkash_number)
                        or (seller_profile.nagad_enabled and seller_profile.nagad_number)
                    ))
                    owner_name = (
                        seller_profile.store_name or seller_profile.business_name
                        if seller_profile else 'A seller'
                    )
                if not has_payment_method:
                    payment_setup_missing.append(owner_name)
            if payment_setup_missing:
                owners = ', '.join(payment_setup_missing)
                return render(request, 'orders/checkout.html', {
                    **checkout_context,
                    'error': f'Payment is not configured for {owners}. Please contact the seller or support before placing this order.',
                })
            group_totals = {
                seller_id: sum((product.get_price() * item.quantity for item, product in group_items))
                for seller_id, group_items in groups.items()
            }
            first_seller_id = next(iter(groups))
            order = Order.objects.create(
                user=request.user,
                total_amount=checkout_total,
            )
            assessment = assess_order_risk(
                order, sum(item.quantity for item in items), amount_override=checkout_total,
            )
            if assessment.risk_level == 'high':
                order.status = 'cancelled'
                order.save(update_fields=['status', 'updated_at'])
                return render(request, 'orders/checkout.html', {
                    **checkout_context,
                    'error': 'This order was held for a security review. Your inventory was not reserved and no payment was taken. Please contact support.',
                })

            order.total_amount = group_totals[first_seller_id]
            order.save(update_fields=['total_amount', 'updated_at'])
            orders_by_seller = {first_seller_id: order}
            for seller_id in groups:
                if seller_id == first_seller_id:
                    continue
                seller_order = Order.objects.create(
                    user=request.user,
                    total_amount=group_totals[seller_id],
                )
                FraudAssessment.objects.create(
                    order=seller_order,
                    score=assessment.score,
                    risk_level=assessment.risk_level,
                    reasons=assessment.reasons,
                )
                orders_by_seller[seller_id] = seller_order

            for seller_id, group_items in groups.items():
                seller_order = orders_by_seller[seller_id]
                for item, product in group_items:
                    OrderItem.objects.create(
                        order=seller_order,
                        product=product,
                        quantity=item.quantity,
                        unit_price=product.get_price(),
                        license_type=product.license_type,
                    )
                    reserved_licenses = list(License.objects.select_for_update().filter(
                        product=product, status='available'
                    ).order_by('id')[:item.quantity])
                    License.objects.filter(id__in=[license.id for license in reserved_licenses]).update(
                        status='reserved', order=seller_order
                    )
                    product.stock -= item.quantity
                    product.save(update_fields=['stock', 'updated_at'])
                record_order_action(seller_order, actor=request.user, actor_role='customer', action='placed')
                log_user_activity(request.user, 'checkout', f'order #{seller_order.pk}', request)

            cart.items.all().delete()
            created_orders = list(orders_by_seller.values())
        if len(created_orders) > 1:
            messages.success(
                request,
                f'Your cart was split into {len(created_orders)} orders, one for each seller. '
                'Pay each order separately from your order history.',
            )
            return redirect('orders:history')
        return redirect('payments:checkout', order_id=created_orders[0].pk)
    return render(request, 'orders/checkout.html', checkout_context)


@login_required
def order_history_view(request):
    expire_unpaid_orders_if_due(limit=100)
    from payments.models import Payment
    orders = list(Order.objects.filter(user=request.user).prefetch_related('items__product', 'actions__actor').order_by('-created_at'))
    order_ids = [o.id for o in orders]
    payment_by_order = {payment.order_id: payment for payment in Payment.objects.filter(order_id__in=order_ids).select_related('verified_by')}
    licenses_qs = list(
        License.objects.filter(order_id__in=order_ids, status__in=['assigned', 'expired', 'revoked'])
        .select_related('product')
        .order_by('product__title')
    )
    for lic in licenses_qs:
        lic.mark_expired_if_due()
    licenses_by_order = {}
    for lic in licenses_qs:
        licenses_by_order.setdefault(lic.order_id, []).append(lic)
    for order in orders:
        order.license_keys = licenses_by_order.get(order.id, [])
        order.action_history = order.actions.all()
        order.payment_record = payment_by_order.get(order.id)
        order.payment_approved = bool(order.payment_record and order.payment_record.status == 'approved')
    return render(request, 'orders/history.html', {'orders': orders})


@login_required
def my_downloads_view(request):
    """Show catalog downloads and keys only to the customer who placed each order."""
    orders = Order.objects.filter(user=request.user).select_related('payment').prefetch_related('items__product').order_by('-created_at')
    order_ids = list(orders.values_list('pk', flat=True))
    licenses = License.objects.filter(order_id__in=order_ids).select_related('product').order_by('id')
    licenses_by_order_product = {}
    for license_item in licenses:
        if license_item.status == 'assigned' and license_item.expires_at and license_item.expires_at <= timezone.now():
            license_item.mark_expired_if_due()
        licenses_by_order_product.setdefault((license_item.order_id, license_item.product_id), []).append(license_item)

    rows = []
    for order in orders:
        payment = getattr(order, 'payment', None)
        payment_approved = bool(payment and payment.status in {'approved', 'paid'})
        for item in order.items.all():
            assigned = [license_item for license_item in licenses_by_order_product.get((order.pk, item.product_id), [])
                        if license_item.owner_id == request.user.pk and license_item.status in {'assigned', 'revoked', 'expired'}] if payment_approved else []
            for license_item in assigned:
                license_item.customer_key = ''
                if license_item.status in {'assigned', 'revoked', 'expired'} and license_item.key_encrypted:
                    try:
                        from products.license_keys import decrypt_license_key
                        license_item.customer_key = decrypt_license_key(license_item.key_encrypted)
                    except Exception:
                        license_item.customer_key = ''
            rows.append({
                'order': order, 'item': item, 'payment': payment,
                'payment_approved': payment_approved, 'licenses': assigned,
                'license_pending': payment_approved and len([l for l in assigned if l.owner_id == request.user.pk and l.status in {'assigned', 'revoked', 'expired'}]) < item.quantity,
                'can_download': payment_approved and order.status in {'paid', 'confirmed', 'completed'}
                    and item.download_request_status == 'approved'
                    and len([l for l in assigned if l.status == 'assigned' and (not l.expires_at or l.expires_at > timezone.now())]) >= item.quantity,
                'can_request_download': payment_approved and order.status in {'paid', 'confirmed', 'completed'}
                    and item.download_request_status in {'not_requested', 'rejected'},
            })
    return render(request, 'orders/my_downloads.html', {'download_rows': rows})


@login_required
def license_verify_view(request):
    result = None
    key_input = ''
    if request.method == 'POST':
        key_input = request.POST.get('key', '').strip()
        if key_input:
            lic = None
            candidates = License.objects.filter(owner=request.user).select_related('product', 'soft_product')
            sha256_key = hashlib.sha256(key_input.encode('utf-8')).hexdigest()
            for candidate in candidates:
                matches = candidate.key_preview == key_input
                if not matches:
                    try:
                        matches = check_password(key_input, candidate.key_hash)
                    except (TypeError, ValueError):
                        matches = False
                    # Older imported keys and software inventory use raw SHA-256
                    # digests; Django's hasher can return False without raising.
                    if not matches:
                        matches = hmac.compare_digest(candidate.key_hash, sha256_key)
                if matches:
                    lic = candidate
                    break
            if lic:
                lic.mark_expired_if_due()
                result = {'found': True, 'license': lic}
            else:
                result = {'found': False}
    return render(request, 'orders/verify_license.html', {'result': result, 'key_input': key_input})


@login_required
def download_order_item_view(request, order_item_id):
    item = get_object_or_404(
        OrderItem.objects.select_related('order', 'product'),
        pk=order_item_id, order__user=request.user,
    )
    from payments.models import Payment
    if item.order.status not in {'paid', 'confirmed', 'completed'} or not Payment.objects.filter(
        order=item.order, status__in=['approved', 'paid'],
    ).exists():
        raise Http404('Payment approval is required before downloading.')
    if item.download_request_status != 'approved':
        raise Http404('Seller approval is required before downloading.')
    if not item.product.file:
        raise Http404('Download file is not available.')
    active_licenses = License.objects.filter(
        order=item.order, product=item.product, owner=request.user, status='assigned'
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())).count()
    if active_licenses < item.quantity:
        raise Http404('An active license is required to download this product.')
    try:
        download = item.product.file.open('rb')
    except (FileNotFoundError, OSError):
        raise Http404('Download file is not available.')
    return FileResponse(download, as_attachment=True, filename=item.product.file.name.rsplit('/', 1)[-1])


@login_required
@transaction.atomic
@require_POST
def request_download_view(request, order_item_id):
    item = get_object_or_404(
        OrderItem.objects.select_for_update().select_related('product', 'order'),
        pk=order_item_id, order__user=request.user,
    )
    from payments.models import Payment
    if item.order.status not in {'paid', 'confirmed', 'completed'} or not Payment.objects.filter(
        order=item.order, status__in=['approved', 'paid'],
    ).exists():
        messages.error(request, 'The order must be confirmed and payment approved before requesting a download.')
        return redirect('orders:history')
    if not item.product.file:
        raise Http404('Download file is not available.')
    if item.download_request_status in {'pending', 'approved'}:
        messages.info(request, 'A download request already exists for this product.')
        return redirect('orders:history')
    item.download_requested_at = timezone.now()
    item.download_response = ''
    seller = item.product.seller
    if seller:
        item.download_request_status = 'pending'
        item.save(update_fields=['download_request_status', 'download_requested_at', 'download_response'])
        Notification.objects.create(
            user=seller,
            message=f'{request.user.email} requested download approval for {item.product.title} (order #{item.order_id}). Reply yes or ok in Seller Inventory.',
            target_url=reverse('sellers:inventory_order_detail', args=[item.order_id]),
            target_label='Review request',
        )
        messages.success(request, 'Download request sent to the seller. You will get a notification after approval.')
    else:
        active_licenses = License.objects.filter(
            order=item.order, product=item.product, owner=request.user, status='assigned',
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())).count()
        if active_licenses < item.quantity:
            messages.error(request, 'Active license inventory is not ready yet. Please try again later.')
            return redirect('orders:history')
        item.download_request_status = 'approved'
        item.download_approved_at = timezone.now()
        item.download_approved_by = None
        item.download_response = 'auto'
        item.save(update_fields=[
            'download_request_status', 'download_requested_at', 'download_approved_at',
            'download_approved_by', 'download_response',
        ])
        Notification.objects.create(
            user=request.user,
            message=f'Your download for {item.product.title} is ready.',
            target_url=reverse('orders:download', args=[item.pk]),
            target_label='Download',
        )
        messages.success(request, 'Your download is ready.')
    return redirect('orders:history')


@login_required
@require_POST
def cancel_order_view(request, order_id):
    if request.user.role != 'customer':
        return HttpResponseForbidden('Only the customer who placed the order can cancel it.')
    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update(), pk=order_id, user=request.user)
        if order.status != 'pending':
            messages.error(request, 'This order can no longer be cancelled online. Contact support if you need help.')
            return redirect('orders:history')
        from payments.models import Payment
        payment = Payment.objects.select_for_update().filter(order=order).first()
        if payment and payment.submitted_at:
            messages.error(
                request,
                'A payment has already been submitted for this order. Contact support to cancel or resolve it.',
            )
            return redirect('orders:history')
        release_order_reservations(order)
        order.status = 'cancelled'
        order.save(update_fields=['status', 'updated_at'])
        record_order_action(order, actor=request.user, actor_role='customer', action='customer_cancelled')
    messages.success(request, f'Order #{order.pk} was cancelled and its reserved license stock was released.')
    return redirect('orders:history')
