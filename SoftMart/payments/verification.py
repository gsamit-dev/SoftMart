import time

from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from django.urls import reverse
from django.utils import timezone

from notifications.models import Notification
from orders.models import Order
from orders.services import deliver_order_if_ready, record_order_action
from products.models import SoftProductPurchase

from .models import Payment


def _payment_target(payment):
    if payment.order_id:
        return payment.order.user, payment.order.total_amount, payment.order
    purchase = payment.soft_purchase
    return purchase.buyer, purchase.amount_paid, purchase


@transaction.atomic
def _decide_manual_payment(payment_id, *, actor, action, rejection_reason='', verification_notes=''):
    """Allow the first authorized seller or admin to make the final payment decision."""
    if action not in {'approve', 'reject'}:
        raise ValidationError('Choose approve or reject.')
    if action == 'reject' and not rejection_reason.strip():
        raise ValidationError('A rejection reason is required.')
    if action == 'approve' and not verification_notes.strip():
        raise ValidationError('Add notes describing where you verified the transaction.')

    target_ids = Payment.objects.filter(pk=payment_id).values('order_id', 'soft_purchase_id').get()
    locked_soft_purchase = None
    if target_ids['order_id']:
        # Keep the lock order consistent with customer cancellation/submission:
        # order first, then payment.
        Order.objects.select_for_update().get(pk=target_ids['order_id'])
    elif target_ids['soft_purchase_id']:
        # Software purchase workflows lock purchase, payment, then refund rows.
        locked_soft_purchase = SoftProductPurchase.objects.select_for_update().select_related(
            'product', 'buyer',
        ).get(pk=target_ids['soft_purchase_id'])
    payment = Payment.objects.select_for_update().select_related(
        'order', 'soft_purchase__product', 'user', 'seller',
    ).get(pk=payment_id)
    if payment.status != 'pending' or not payment.submitted_at or not payment.transaction_id:
        raise ValidationError('This payment has already been decided or has no submitted transaction.')

    buyer, expected_amount, target = _payment_target(payment)
    if actor.role == 'seller':
        seller_id = payment.seller_id
        if payment.order_id and not seller_id:
            seller_ids = list(payment.order.items.values_list('product__seller_id', flat=True).distinct())
            seller_id = seller_ids[0] if len(seller_ids) == 1 else None
        elif payment.soft_purchase_id and not seller_id:
            seller_id = payment.soft_purchase.product.seller_id
        if seller_id != actor.pk:
            raise ValidationError('You can only verify payments for your own products.')
    elif actor.role != 'admin' or not actor.is_staff:
        raise ValidationError('Only the product seller or an administrator can verify this payment.')

    if payment.amount <= 0 or payment.amount != expected_amount:
        raise ValidationError('The submitted payment amount does not match the purchase total.')

    now = timezone.now()
    actor_role = 'admin' if actor.role == 'admin' else 'seller'
    method = payment.get_payment_method_display()
    history_note = f'Transaction ID: {payment.transaction_id}; method: {method}. '
    if action == 'reject':
        payment.status = 'rejected'
        payment.rejection_reason = rejection_reason.strip()[:2000]
        history_note += f'Rejection reason: {payment.rejection_reason}'
    else:
        payment.status = 'approved'
        payment.rejection_reason = ''
        payment.verification_notes = verification_notes.strip()[:4000]
        history_note += f'Verification: {payment.verification_notes}'
    payment.verified_by = actor
    payment.verified_at = now
    payment.save(update_fields=[
        'status', 'rejection_reason', 'verification_notes', 'verified_by',
        'verified_at', 'updated_at',
    ])

    if payment.order_id:
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        record_order_action(
            order, actor=actor, actor_role=actor_role,
            action='payment_approved' if action == 'approve' else 'payment_rejected',
            note=history_note,
        )
        if action == 'approve':
            if order.status in {'rejected', 'cancelled', 'expired'}:
                raise ValidationError('This order is closed and cannot be approved.')
            if order.status not in {'confirmed', 'completed'}:
                order.status = 'confirmed'
                order.confirmed_by = actor
                order.confirmed_at = now
                order.save(update_fields=['status', 'confirmed_by', 'confirmed_at', 'updated_at'])
                record_order_action(
                    order, actor=actor, actor_role=actor_role,
                    action=f'{actor_role}_confirmed', note='Order confirmed with verified payment.',
                )
            deliver_order_if_ready(order)
        Notification.objects.create(
            user=buyer,
            message=(
                f'Payment for order #{order.pk} was approved. Your order is confirmed.'
                if action == 'approve' else f'Payment for order #{order.pk} was rejected: {payment.rejection_reason}'
            ),
            target_url=f"{reverse('orders:history')}#order-{order.pk}",
            target_label='View order',
        )
        for seller in order.items.values_list('product__seller', flat=True).distinct():
            if seller and seller != actor.pk:
                Notification.objects.create(
                    user_id=seller,
                    message=f'Payment for order #{order.pk} was {"approved" if action == "approve" else "rejected"} by {actor_role}.',
                )
        return payment, order, None

    purchase = locked_soft_purchase
    if purchase is None or purchase.pk != payment.soft_purchase_id:
        raise ValidationError('This software purchase is no longer available for payment review.')
    if action == 'approve':
        from dashboard.models import RefundRequest
        if purchase.order_status in {'rejected', 'cancelled', 'completed'} or purchase.is_paid:
            raise ValidationError('This software purchase is closed or already paid.')
        if RefundRequest.objects.filter(
            soft_purchase=purchase, status__in={'pending', 'approved', 'refunded'},
        ).exists():
            raise ValidationError('Resolve or reject the open refund request before approving this payment.')
    record_order_action(
        soft_purchase=purchase, actor=actor, actor_role=actor_role,
        action='payment_approved' if action == 'approve' else 'payment_rejected',
        note=history_note,
    )
    if action == 'approve':
        purchase.is_paid = True
        purchase.payment_status = 'paid'
        purchase.order_status = 'confirmed'
        purchase.order_confirmed_by = actor
        purchase.order_confirmed_at = now
        purchase.license_delivery_status = 'pending' if purchase.product.requires_license_key else 'not_required'
        purchase.save(update_fields=[
            'is_paid', 'payment_status', 'order_status', 'order_confirmed_by',
            'order_confirmed_at', 'license_delivery_status',
        ])
        record_order_action(
            soft_purchase=purchase, actor=actor, actor_role=actor_role,
            action=f'{actor_role}_confirmed', note='Purchase confirmed with verified payment.',
        )
    else:
        purchase.payment_status = 'failed'
        purchase.save(update_fields=['payment_status'])
    Notification.objects.create(
        user=buyer,
        message=(
            f'Payment for {purchase.product.title} was approved. Your order is confirmed.'
            if action == 'approve' else f'Payment for {purchase.product.title} was rejected: {payment.rejection_reason}'
        ),
    )
    seller_id = purchase.product.seller_id
    if seller_id and seller_id != actor.pk:
        Notification.objects.create(
            user_id=seller_id,
            message=f'Payment for {purchase.product.title} was {"approved" if action == "approve" else "rejected"} by {actor_role}.',
        )
    if action == 'approve' and purchase.product.requires_license_key:
        from .services import assign_available_soft_product_licenses
        delivered = assign_available_soft_product_licenses(purchase.product)
        if not delivered and purchase.license_delivery_status == 'pending':
            Notification.objects.create(
                user=buyer,
                message=f'Payment was approved for {purchase.product.title}; your license is pending seller stock.',
            )
    return payment, purchase, None


def decide_manual_payment(payment_id, *, actor, action, rejection_reason='', verification_notes=''):
    for attempt in range(20):
        try:
            return _decide_manual_payment(
                payment_id, actor=actor, action=action,
                rejection_reason=rejection_reason, verification_notes=verification_notes,
            )
        except OperationalError as error:
            if 'locked' not in str(error).lower() and 'busy' not in str(error).lower():
                raise
            if attempt == 19:
                raise ValidationError('Another reviewer is processing this payment. Refresh to see its final decision.') from error
            time.sleep(0.05)
