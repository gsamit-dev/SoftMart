from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from mimetypes import guess_type
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from django.utils import timezone
from accounts.models import User
from accounts.phone_utils import normalize_bd_mobile
from catalog.models import License
from notifications.models import Notification
from orders.models import FraudAssessment, Order, OrderAction, OrderItem
from orders.services import expire_unpaid_orders_if_due, record_order_action
from products.models import SoftProductPurchase
from dashboard.models import SiteSettings
from .models import Payment
from dashboard.models import RefundRequest
from .forms import ManualBkashPaymentForm


def _split_legacy_multi_seller_order(order):
    """Split an old, unpaid combined order when each seller can receive payment."""
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(pk=order.pk).first()
        eligible_statuses = {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'}
        if not order or order.status not in eligible_statuses:
            return []
        payment = Payment.objects.select_for_update().filter(order=order).first()
        if payment and (payment.submitted_at or payment.status in {'approved', 'paid'}):
            return []

        items = list(order.items.select_related('product'))
        groups = {}
        for item in items:
            groups.setdefault(item.product.seller_id, []).append(item)
        if len(groups) < 2:
            return []

        site_settings = SiteSettings.get()
        for seller_id in groups:
            if seller_id is None:
                has_payment_method = bool(
                    site_settings.bkash_payment_enabled and site_settings.bkash_receiving_number
                )
            else:
                profile = getattr(
                    User.objects.filter(pk=seller_id).first(), 'seller_profile', None,
                )
                has_payment_method = bool(profile and (
                    (profile.bkash_enabled and profile.bkash_number)
                    or (profile.nagad_enabled and profile.nagad_number)
                ))
            if not has_payment_method:
                return []

        group_totals = {
            seller_id: sum((item.unit_price * item.quantity for item in group_items))
            for seller_id, group_items in groups.items()
        }
        first_seller_id = next(iter(groups))
        was_confirmed = order.status != 'pending'
        if was_confirmed:
            order.status = 'pending'
            order.confirmed_by = None
            order.confirmed_at = None
        order.total_amount = group_totals[first_seller_id]
        update_fields = ['total_amount', 'updated_at']
        if was_confirmed:
            update_fields.extend(['status', 'confirmed_by', 'confirmed_at'])
        order.save(update_fields=update_fields)
        if was_confirmed:
            record_order_action(
                order, actor_role='system', action='placed',
                note='Legacy combined order reopened for separate seller confirmation.',
            )
        result = {first_seller_id: order}
        assessment = FraudAssessment.objects.filter(order=order).first()
        placed_action = order.actions.filter(action='placed').order_by('created_at').first()

        for seller_id, group_items in groups.items():
            if seller_id == first_seller_id:
                seller_order = order
            else:
                seller_order = Order.objects.create(
                    user=order.user,
                    total_amount=group_totals[seller_id],
                    status=order.status,
                )
                if assessment:
                    FraudAssessment.objects.create(
                        order=seller_order, score=assessment.score,
                        risk_level=assessment.risk_level, reasons=assessment.reasons,
                    )
                record_order_action(
                    seller_order,
                    actor=placed_action.actor if placed_action else None,
                    actor_role=placed_action.actor_role if placed_action else 'system',
                    action='placed',
                    note=placed_action.note if placed_action else '',
                )
                result[seller_id] = seller_order

            item_ids = [item.pk for item in group_items]
            OrderItem.objects.filter(pk__in=item_ids).update(order=seller_order)
            License.objects.filter(
                order=order, product__seller_id=seller_id, status='reserved',
            ).update(order=seller_order)

        if payment:
            payment.delete()
        return list(result.values())


@login_required
@require_POST
def seller_manual_payment_action(request, payment_id):
    if request.user.role != 'seller' or request.user.account_status != 'active':
        raise Http404
    from .verification import decide_manual_payment
    if request.POST.get('action') == 'approve' and request.POST.get('verified') != 'yes':
        messages.error(request, 'Confirm that you verified the transaction in your bKash or Nagad account.')
        return redirect('sellers:inventory_payment_reviews')
    try:
        payment, _, _ = decide_manual_payment(
            payment_id, actor=request.user, action=request.POST.get('action', ''),
            rejection_reason=request.POST.get('rejection_reason', ''),
            verification_notes=request.POST.get('verification_notes', ''),
        )
    except (ValidationError, Payment.DoesNotExist) as error:
        message = error.messages[0] if isinstance(error, ValidationError) else 'Payment was not found.'
        messages.error(request, message)
    else:
        from dashboard.activity import log_user_activity
        log_user_activity(request.user, f'payment_{request.POST.get("action")}', payment.transaction_id, request)
        messages.success(request, 'Payment approved and download access enabled.' if payment.status == 'approved' else 'Payment rejected. The customer can resubmit corrected details.')
    return redirect('sellers:inventory_payment_reviews')


@login_required
def payment_checkout_view(request, order_id):
    expire_unpaid_orders_if_due(limit=100)
    order = get_object_or_404(Order, id=order_id, user=request.user)
    if order.status not in {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'}:
        messages.error(request, 'This order is no longer available for payment.')
        return redirect('orders:history')
    split_orders = _split_legacy_multi_seller_order(order)
    if len(split_orders) > 1:
        messages.info(
            request,
            f'This older combined order was split into {len(split_orders)} seller orders. '
            'Pay each one from your order history.',
        )
        return redirect('orders:history')
    seller_ids = list(order.items.values_list('product__seller_id', flat=True).distinct())
    seller_id = seller_ids[0] if len(seller_ids) == 1 else None
    payment, _ = Payment.objects.get_or_create(
        order=order, defaults={'user': request.user, 'seller_id': seller_id, 'amount': order.total_amount, 'provider': 'bkash_manual'},
    )
    if payment.user_id != request.user.id:
        raise Http404
    return _manual_payment_checkout(request, payment, order=order)


@login_required
def software_payment_checkout_view(request, purchase_id):
    purchase = get_object_or_404(SoftProductPurchase, pk=purchase_id, buyer=request.user)
    if purchase.order_status in {'rejected', 'cancelled', 'completed'}:
        messages.error(request, 'This software purchase is closed and cannot accept another payment submission.')
        return redirect('products:detail', slug=purchase.product.slug)
    payment, _ = Payment.objects.get_or_create(
        soft_purchase=purchase,
        defaults={'user': request.user, 'seller': purchase.product.seller, 'amount': purchase.amount_paid, 'provider': 'bkash_manual'},
    )
    if payment.user_id != request.user.id:
        raise Http404
    if not purchase.is_paid and not payment.submitted_at and payment.status in {'pending', 'rejected', 'failed'}:
        current_price = purchase.product.get_price()
        if purchase.amount_paid != current_price:
            purchase.amount_paid = current_price
            purchase.save(update_fields=['amount_paid'])
        if payment.amount != current_price:
            payment.amount = current_price
            payment.save(update_fields=['amount'])
    return _manual_payment_checkout(request, payment, purchase=purchase)


def _manual_payment_checkout(request, payment, *, order=None, purchase=None):
    site_settings = SiteSettings.get()
    seller = purchase.product.seller if purchase else None
    if order:
        seller_ids = list(order.items.values_list('product__seller_id', flat=True).distinct())
        seller = User.objects.filter(pk=seller_ids[0], role='seller').first() if len(seller_ids) == 1 and seller_ids[0] else None
    seller_profile = getattr(seller, 'seller_profile', None) if seller else None
    available_methods = []
    receiving_numbers = {}
    if seller_profile:
        if seller_profile.bkash_enabled and seller_profile.bkash_number:
            available_methods.append(('bkash', 'bKash'))
            receiving_numbers['bkash'] = normalize_bd_mobile(seller_profile.bkash_number)
        if seller_profile.nagad_enabled and seller_profile.nagad_number:
            available_methods.append(('nagad', 'Nagad'))
            receiving_numbers['nagad'] = normalize_bd_mobile(seller_profile.nagad_number)
    elif not seller:
        if site_settings.bkash_payment_enabled and site_settings.bkash_receiving_number:
            available_methods.append(('bkash', 'bKash'))
            receiving_numbers['bkash'] = normalize_bd_mobile(site_settings.bkash_receiving_number)
    payment_unavailable_reason = ''
    if not available_methods and not payment_unavailable_reason:
        payment_unavailable_reason = 'No manual payment method is configured for this purchase. Please contact the seller.'
    selected_method = request.POST.get('payment_method', payment.payment_method)
    if selected_method not in {method for method, _ in available_methods} and available_methods:
        selected_method = available_methods[0][0]
    method_label = dict(available_methods).get(selected_method, 'Manual payment')
    receiver_number = receiving_numbers.get(selected_method, '')
    receiver_account_type = f'Seller {method_label} account' if seller else site_settings.get_bkash_account_type_display()
    receiver_instructions = (
        f'Send the exact amount to {seller.get_full_name() or seller.email} using {method_label} Send Money. '
        'Never share your PIN or OTP. The seller or an admin will verify the transaction.'
        if seller else site_settings.bkash_payment_instructions or 'Send the exact payable amount using bKash Send Money. Never share your PIN or OTP.'
    )
    form = ManualBkashPaymentForm(initial={'amount': payment.amount, 'payment_datetime': timezone.localtime(), 'payment_method': selected_method})
    form.fields['payment_method'].choices = available_methods
    if request.method == 'POST':
        if payment_unavailable_reason:
            messages.error(request, payment_unavailable_reason)
        elif (order and order.status not in {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'}) or (purchase and purchase.is_paid):
            messages.info(request, 'This purchase has already been paid or is no longer available.')
            return redirect('orders:history' if order else 'products:detail', **({'slug': purchase.product.slug} if purchase else {}))
        elif payment.status == 'approved' or payment.status == 'paid':
            messages.info(request, 'This payment has already been approved.')
            return redirect('payments:history')
        elif payment.status == 'pending' and payment.submitted_at:
            messages.info(request, 'Your payment is waiting for verification.')
            return redirect('payments:history')
        else:
            form = ManualBkashPaymentForm(request.POST, request.FILES)
            form.fields['payment_method'].choices = available_methods
            if form.is_valid():
                expected_amount = order.total_amount if order else purchase.amount_paid
                if form.cleaned_data['amount'] != expected_amount or payment.amount != expected_amount:
                    form.add_error('amount', 'The submitted amount must exactly match the order total.')
                elif Payment.objects.filter(transaction_id=form.cleaned_data['transaction_id']).exclude(pk=payment.pk).exists():
                    form.add_error('transaction_id', 'This transaction ID has already been submitted.')
                else:
                    try:
                        with transaction.atomic():
                            locked_order = None
                            if order:
                                locked_order = Order.objects.select_for_update().get(
                                    pk=order.pk, user=request.user,
                                )
                                if locked_order.status not in {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'}:
                                    raise ValidationError('This order is no longer available for payment.')
                            locked = Payment.objects.select_for_update().get(pk=payment.pk, user=request.user)
                            if locked.status not in {'pending', 'rejected', 'failed'}:
                                raise ValidationError('This payment can no longer be submitted.')
                            expected_amount = locked_order.total_amount if locked_order else purchase.amount_paid
                            if locked.amount != expected_amount or form.cleaned_data['amount'] != expected_amount:
                                raise ValidationError('The submitted amount must exactly match the order total.')
                            previous_status = locked.status
                            first_submission = locked.submitted_at is None
                            method = form.cleaned_data['payment_method'] or (available_methods[0][0] if available_methods else 'bkash')
                            locked.payment_method = method
                            locked.provider = f'{method}_manual'
                            locked.seller = seller
                            locked.sender_number = form.cleaned_data['sender_number'].strip()
                            locked.transaction_id = form.cleaned_data['transaction_id']
                            locked.payment_datetime = form.cleaned_data['payment_datetime']
                            locked.submitted_at = timezone.now()
                            locked.amount = expected_amount
                            locked.status = 'pending'
                            locked.rejection_reason = ''
                            locked.verification_notes = ''
                            locked.verified_by = None
                            locked.verified_at = None
                            if locked.soft_purchase_id:
                                locked.soft_purchase.payment_status = 'pending'
                                locked.soft_purchase.save(update_fields=['payment_status'])
                            if form.cleaned_data.get('screenshot'):
                                locked.screenshot = form.cleaned_data['screenshot']
                            elif previous_status == 'rejected' and locked.screenshot:
                                locked.screenshot.delete(save=False)
                                locked.screenshot = None
                            locked.save()
                            if locked.soft_purchase_id and first_submission:
                                purchase = locked.soft_purchase
                                record_order_action(
                                    soft_purchase=purchase, actor=request.user,
                                    actor_role='customer', action='placed',
                                )
                            if locked.soft_purchase_id:
                                purchase = locked.soft_purchase
                                if purchase.product.seller_id:
                                    Notification.objects.create(
                                        user=purchase.product.seller,
                                        message=f'Payment submitted for {purchase.product.title}. Verify it in Seller Inventory.',
                                        target_url=reverse('sellers:inventory_payment_reviews'),
                                    )
                                for admin in User.objects.filter(role='admin', is_staff=True, is_active=True):
                                    Notification.objects.create(
                                        user=admin,
                                        message=f'Payment for software order #{purchase.pk} ({purchase.product.title}) was submitted for verification.',
                                        target_url=reverse('dashboard:admin_manual_payments'),
                                    )
                            elif locked.order_id:
                                order = locked.order
                                seller_ids = order.items.exclude(product__seller__isnull=True).values_list(
                                    'product__seller_id', flat=True,
                                ).distinct()
                                for seller in User.objects.filter(pk__in=seller_ids, role='seller'):
                                    Notification.objects.create(
                                        user=seller,
                                        message=f'Payment for order #{order.pk} was submitted for verification.',
                                        target_url=reverse('sellers:inventory_payment_reviews'),
                                    )
                                for admin in User.objects.filter(role='admin', is_staff=True, is_active=True):
                                    Notification.objects.create(
                                        user=admin,
                                        message=f'Payment for customer order #{order.pk} was submitted for verification.',
                                        target_url=reverse('dashboard:admin_manual_payments'),
                                    )
                    except IntegrityError:
                        form.add_error('transaction_id', 'This transaction ID has already been submitted.')
                    except ValidationError as error:
                        form.add_error(None, error.messages)
                    else:
                        messages.success(request, 'Payment submitted successfully. The seller or an admin will verify it.')
                        return redirect('orders:history' if order else 'payments:history')
    can_submit = (
        not payment_unavailable_reason
        and (not order or order.status in {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'})
        and (not purchase or not purchase.is_paid)
        and payment.status in {'pending', 'rejected', 'failed'}
        and not (payment.status == 'pending' and payment.submitted_at)
    )
    return render(request, 'payments/checkout.html', {
        'order': order, 'purchase': purchase, 'payment': payment,
        'payment_settings': site_settings, 'form': form, 'can_submit': can_submit,
        'receiver_number': receiver_number, 'receiver_account_type': receiver_account_type,
        'receiver_instructions': receiver_instructions,
        'available_methods': available_methods, 'selected_method': selected_method, 'method_label': method_label,
        'receiving_numbers': receiving_numbers, 'is_seller_payment': bool(seller),
        'payment_unavailable_reason': payment_unavailable_reason,
    })


@login_required
def payment_history_view(request):
    payments = Payment.objects.filter(user=request.user).select_related('order', 'soft_purchase__product', 'verified_by').prefetch_related('order__items__product').order_by('-created_at')
    for payment in payments:
        sender = payment.sender_number
        transaction_id = payment.transaction_id
        payment.masked_sender = f'{sender[:3]}••••{sender[-2:]}' if len(sender) >= 6 else sender
        payment.masked_transaction = f'{transaction_id[:2]}••••{transaction_id[-2:]}' if len(transaction_id) >= 4 else ('•' * len(transaction_id))
        target = payment.order if payment.order_id else payment.soft_purchase
        action_set = target.actions if payment.order_id else target.order_actions
        payment.verification_history = action_set.filter(
            action__in=['payment_approved', 'payment_rejected'],
        ).select_related('actor')
    return render(request, 'payments/history.html', {'payments': payments})


@login_required
@require_POST
def request_refund(request, payment_id):
    payment = get_object_or_404(Payment, pk=payment_id, user=request.user, status__in=['paid', 'approved'])
    if RefundRequest.objects.filter(payment=payment, status__in=['pending', 'approved', 'refunded']).exists():
        messages.info(request, 'A refund request already exists for this payment.')
    else:
        reason = request.POST.get('reason', '').strip()[:4000]
        if not reason:
            messages.error(request, 'Please include a reason for the refund request.')
        else:
            RefundRequest.objects.create(payment=payment, reason=reason)
            messages.success(request, 'Refund request submitted for admin review.')
    return redirect('orders:history')


@login_required
@require_POST
@transaction.atomic
def request_soft_refund(request, purchase_id):
    reason = request.POST.get('reason', '').strip()[:4000]
    purchase = get_object_or_404(
        SoftProductPurchase.objects.select_for_update().select_related('product'),
        pk=purchase_id, buyer=request.user,
    )
    payment = Payment.objects.select_for_update().filter(soft_purchase=purchase).first()
    has_resolvable_submission = bool(
        payment and payment.submitted_at and payment.status in {'pending', 'rejected', 'approved', 'paid'}
    )
    if not purchase.is_paid and not has_resolvable_submission:
        messages.error(request, 'A refund can be requested only after payment submission or approval.')
    elif RefundRequest.objects.filter(soft_purchase=purchase, status__in=['pending', 'approved', 'refunded']).exists():
        messages.info(request, 'A refund request already exists for this software purchase.')
    elif not reason:
        messages.error(request, 'Please include a reason for the refund request.')
    else:
        RefundRequest.objects.create(
            soft_purchase=purchase, reason=reason,
            refund_amount=payment.amount if payment and payment.submitted_at else purchase.amount_paid,
        )
        messages.success(request, 'Refund or payment resolution request submitted for admin review.')
    return redirect('products:detail', slug=purchase.product.slug)


@login_required
def payment_proof(request, payment_id):
    allowed = Payment.objects.filter(pk=payment_id)
    if request.user.is_staff and request.user.role == 'admin':
        pass
    elif request.user.role == 'seller' and request.user.account_status == 'active':
        allowed = allowed.filter(
            Q(order__items__product__seller=request.user)
            | Q(soft_purchase__product__seller=request.user)
        ).distinct()
    else:
        allowed = allowed.filter(user=request.user)
    payment = get_object_or_404(allowed)
    if not payment.screenshot:
        raise Http404
    try:
        proof = payment.screenshot.open('rb')
    except (FileNotFoundError, OSError):
        raise Http404
    return FileResponse(
        proof, as_attachment=False, filename=payment.screenshot.name.rsplit('/', 1)[-1],
        content_type=guess_type(payment.screenshot.name)[0] or 'application/octet-stream',
    )
