from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from catalog.models import License, Product
from notifications.models import Notification
from .models import Order, OrderAction, OrderItem


def record_order_action(order=None, *, soft_purchase=None, actor=None, actor_role='system', action, note=''):
    return OrderAction.objects.create(
        order=order, soft_purchase=soft_purchase, actor=actor, actor_role=actor_role,
        action=action, note=(note or '').strip()[:4000],
    )


def release_order_reservations(order):
    product_ids = list(
        License.objects.filter(order=order, status='reserved')
        .values_list('product_id', flat=True).distinct().order_by('product_id')
    )
    list(Product.objects.select_for_update().filter(pk__in=product_ids).order_by('id'))
    reserved = list(License.objects.select_for_update().filter(order=order, status='reserved').order_by('id'))
    counts = {}
    for license_item in reserved:
        counts[license_item.product_id] = counts.get(license_item.product_id, 0) + 1
    for product_id, quantity in counts.items():
        Product.objects.filter(pk=product_id).update(stock=F('stock') + quantity)
    License.objects.filter(pk__in=[item.pk for item in reserved]).update(
        status='available', order=None, owner=None, valid_from=None,
        assigned_at=None, used_at=None, expires_at=None,
    )
    return len(reserved)


def expire_unpaid_orders(*, user=None, limit=100, now=None):
    """Expire stale unpaid orders and return their reserved catalog inventory."""
    now = now or timezone.now()
    hold_minutes = max(1, getattr(settings, 'ORDER_RESERVATION_MINUTES', 30))
    cutoff = now - timedelta(minutes=hold_minutes)
    eligible_statuses = {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'}
    candidates = Order.objects.filter(
        status__in=eligible_statuses,
        created_at__lte=cutoff,
    ).order_by('created_at').values_list('pk', flat=True)
    if user is not None:
        candidates = candidates.filter(user=user)

    expired_count = 0
    for order_id in list(candidates[:max(1, limit)]):
        with transaction.atomic():
            order = Order.objects.select_for_update().filter(pk=order_id).first()
            if not order or order.status not in eligible_statuses or order.created_at > cutoff:
                continue
            from payments.models import Payment
            payment = Payment.objects.select_for_update().filter(order=order).first()
            if payment and (
                payment.submitted_at or payment.status in {'approved', 'paid'}
            ):
                continue

            release_order_reservations(order)
            order.status = 'expired'
            order.save(update_fields=['status', 'updated_at'])
            record_order_action(
                order, actor_role='system', action='expired',
                note=f'Order expired after {hold_minutes} minutes without a submitted payment.',
            )
            Notification.objects.create(
                user=order.user,
                message=f'Order #{order.pk} expired because payment was not submitted in time. Reserved stock was released.',
            )
            expired_count += 1
    return expired_count


def expire_unpaid_orders_if_due(*, limit=100):
    """Run opportunistic cleanup at most once per minute per shared cache."""
    if not cache.add('softmart:unpaid-order-expiry-lock', True, timeout=60):
        return 0
    try:
        return expire_unpaid_orders(limit=limit)
    except Exception:
        cache.delete('softmart:unpaid-order-expiry-lock')
        raise


def deliver_order_if_ready(order):
    """Assign only this order's reserved keys after both independent approvals."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    from payments.models import Payment
    payment = Payment.objects.filter(order=order).first()
    if order.status not in {'confirmed', 'completed'} or not payment or payment.status not in {'approved', 'paid'}:
        return False

    requirements = {}
    if not order.items.exists():
        return False
    for item in order.items.values('product_id', 'quantity'):
        requirements[item['product_id']] = requirements.get(item['product_id'], 0) + item['quantity']
    missing_inventory = False
    for product_id, required in requirements.items():
        assigned_count = License.objects.filter(
            order=order, product_id=product_id, owner=order.user, status='assigned',
        ).count()
        reserved_count = License.objects.filter(order=order, product_id=product_id, status='reserved').count()
        if assigned_count + reserved_count > required:
            missing_inventory = True
            continue
        missing = required - assigned_count - reserved_count
        if missing > 0:
            product = Product.objects.select_for_update().get(pk=product_id)
            available = list(License.objects.select_for_update().filter(
                product_id=product_id, status='available', order__isnull=True,
            ).order_by('id')[:missing])
            if len(available) < missing or product.stock < missing:
                missing_inventory = True
                continue
            License.objects.filter(pk__in=[item.pk for item in available]).update(order=order, status='reserved')
            Product.objects.filter(pk=product_id).update(stock=F('stock') - missing)
    if missing_inventory:
        changed = order.license_delivery_status != 'license_pending'
        order.license_delivery_status = 'license_pending'
        order.save(update_fields=['license_delivery_status', 'updated_at'])
        if changed:
            record_order_action(order, action='license_pending', note='Payment and order are approved, but reserved license stock is incomplete.')
            for seller in User.objects.filter(products__order_items__order=order, role='seller').distinct():
                Notification.objects.create(user=seller, message=f'Order #{order.pk} needs license stock before delivery can finish.')
            for administrator in User.objects.filter(role='admin', is_staff=True):
                Notification.objects.create(user=administrator, message=f'License Key Pending: order #{order.pk} has no available license key for one or more products.')
        return False

    reserved = License.objects.select_for_update().filter(order=order, status='reserved').order_by('id')
    now = timezone.now()
    for license_item in reserved:
        license_item.owner = order.user
        license_item.status = 'assigned'
        license_item.valid_from = now
        license_item.assigned_at = now
        license_item.expires_at = now + timedelta(days=license_item.validity_days or 365)
        license_item.save(update_fields=['owner', 'status', 'valid_from', 'assigned_at', 'expires_at'])
    order.license_delivery_status = 'delivered'
    order.save(update_fields=['license_delivery_status', 'updated_at'])
    if not order.actions.filter(action='delivered').exists():
        record_order_action(order, action='delivered')
        for item in order.items.select_related('product').all():
            Notification.objects.create(
                user=order.user,
                message=f'{item.product.title} from order #{order.pk} is ready to download.',
                target_url=f"{reverse('orders:history')}#order-{order.pk}",
                target_label='View order',
            )
    return True


@transaction.atomic
def decide_order(order_id, *, actor, action, note=''):
    """Record a single seller/admin confirmation or rejection for a pending order."""
    order = Order.objects.select_for_update().get(pk=order_id)
    if order.status != 'pending':
        return order, False, 'This order has already been confirmed, rejected, or cancelled.'
    if action == 'reject':
        from payments.models import Payment
        payment = Payment.objects.select_for_update().filter(order=order).first()
        if payment and payment.submitted_at:
            return order, False, 'A payment was submitted for this order. Resolve or refund it before rejecting the order.'

    now = timezone.now()
    role = 'admin' if actor.role == 'admin' else 'seller'
    if action == 'confirm':
        order.status = 'confirmed'
        order.confirmed_by = actor
        order.confirmed_at = now
        action_name = f'{role}_confirmed'
        notice = f'Order #{order.pk} was confirmed by {actor.full_name or actor.email}.'
    elif action == 'reject':
        order.status = 'rejected'
        order.rejected_by = actor
        order.rejected_at = now
        release_order_reservations(order)
        action_name = f'{role}_rejected'
        notice = f'Order #{order.pk} was rejected by {actor.full_name or actor.email}.'
    else:
        return order, False, 'Invalid order action.'

    order.save(update_fields=['status', 'confirmed_by', 'confirmed_at', 'rejected_by', 'rejected_at', 'updated_at'])
    record_order_action(order, actor=actor, actor_role=role, action=action_name, note=note)
    Notification.objects.create(user=order.user, message=notice)
    if action == 'confirm':
        deliver_order_if_ready(order)
    order.refresh_from_db()
    return order, True, ''


@transaction.atomic
def decide_soft_purchase(purchase_id, *, actor, action, note=''):
    from dashboard.models import RefundRequest
    from payments.models import Payment
    from products.models import SoftProductPurchase

    purchase = SoftProductPurchase.objects.select_for_update().select_related('product', 'buyer').get(pk=purchase_id)
    can_admin_cancel = action == 'cancel' and actor.role == 'admin' and purchase.order_status in {'pending', 'confirmed'}
    if purchase.order_status != 'pending' and not can_admin_cancel:
        return purchase, False, 'This purchase has already been confirmed, rejected, or cancelled.'
    payment = Payment.objects.select_for_update().filter(soft_purchase=purchase).first()
    if action in {'reject', 'cancel'} and payment and payment.submitted_at:
        if payment.status not in {'rejected', 'failed', 'refunded'}:
            return purchase, False, 'A submitted payment must be rejected or refunded before this purchase can be closed.'
    if action in {'reject', 'cancel'} and purchase.is_paid:
        return purchase, False, 'A paid purchase must go through the refund workflow before it can be closed.'
    if action == 'cancel' and RefundRequest.objects.filter(
        soft_purchase=purchase, status__in={'pending', 'approved'},
    ).exists():
        return purchase, False, 'Resolve the open refund request before cancelling this purchase.'
    now = timezone.now()
    role = 'admin' if actor.role == 'admin' else 'seller'
    if action == 'confirm':
        purchase.order_status = 'confirmed'
        purchase.order_confirmed_by = actor
        purchase.order_confirmed_at = now
        action_name = f'{role}_confirmed'
        notice = f'Your order for {purchase.product.title} was confirmed. '
    elif action == 'reject':
        purchase.order_status = 'rejected'
        purchase.order_rejected_by = actor
        purchase.order_rejected_at = now
        action_name = f'{role}_rejected'
        notice = f'Your order for {purchase.product.title} was rejected. '
    elif action == 'cancel' and role == 'admin':
        if purchase.license_delivery_status == 'delivered' or (purchase.is_paid and not purchase.product.requires_license_key):
            return purchase, False, 'A delivered software order cannot be cancelled here; review its refund request instead.'
        purchase.order_status = 'cancelled'
        action_name = 'admin_cancelled'
        notice = f'Your order for {purchase.product.title} was cancelled by an administrator. '
    else:
        return purchase, False, 'Invalid order action.'

    purchase.save(update_fields=[
        'order_status', 'order_confirmed_by', 'order_confirmed_at',
        'order_rejected_by', 'order_rejected_at',
    ])
    record_order_action(soft_purchase=purchase, actor=actor, actor_role=role, action=action_name, note=note)
    suffix = 'Delivery will start after an admin approves payment.' if action == 'confirm' and not purchase.is_paid else ''
    Notification.objects.create(user=purchase.buyer, message=notice + suffix + (f' Note: {note[:500]}' if note else ''))
    if action == 'confirm' and purchase.is_paid:
        if purchase.product.requires_license_key:
            from payments.services import assign_available_soft_product_licenses
            assign_available_soft_product_licenses(purchase.product)
        else:
            purchase.license_delivery_status = 'not_required'
            purchase.save(update_fields=['license_delivery_status'])
    return purchase, True, ''


@transaction.atomic
def decide_order_action_target(*, target_type, target_id, actor, action, note=''):
    if target_type == 'order':
        return decide_order(target_id, actor=actor, action=action, note=note)
    if target_type == 'soft_purchase':
        return decide_soft_purchase(target_id, actor=actor, action=action, note=note)
    raise ValueError('Unknown order target type.')
