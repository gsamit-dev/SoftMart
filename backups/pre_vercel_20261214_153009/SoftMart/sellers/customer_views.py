import re

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import BooleanField, Case, CharField, Q, Value, When
from django.http import HttpResponseForbidden
from django.shortcuts import render

from accounts.models import User
from dashboard.models import SupportTicket
from orders.models import OrderAction, OrderItem
from catalog.models import License
from payments.models import Payment
from products.models import SoftProduct, SoftProductPurchase, SoftProductReview


def seller_customer_required(view):
    @login_required
    def wrapped(request, *args, **kwargs):
        if request.user.role != 'seller' or request.user.account_status != 'active':
            return HttpResponseForbidden('An active seller account is required.')
        return view(request, *args, **kwargs)
    wrapped.__name__ = view.__name__
    wrapped.__doc__ = view.__doc__
    return wrapped


def _seller_purchases(user):
    return SoftProductPurchase.objects.filter(
        product__seller=user,
    ).select_related('buyer', 'product').order_by('-created_at')


def _seller_payment_status(payment, item=None):
    if not payment:
        return 'No payment record'
    if payment.status == 'approved':
        return 'Approved by admin'
    if payment.status == 'paid':
        return 'Paid (legacy)'
    if payment.status == 'pending' and payment.submitted_at:
        return 'Awaiting admin verification'
    if payment.status == 'pending':
        return 'Not submitted'
    return payment.get_status_display()


def _seller_customer_tickets(user, buyer, product_ids, catalog_product_ids):
    titles = list(SoftProduct.objects.filter(seller=user, pk__in=product_ids).values_list('title', flat=True))
    from catalog.models import Product
    titles.extend(Product.objects.filter(seller=user, pk__in=catalog_product_ids).values_list('title', flat=True))
    product_mention = Q()
    for title in titles:
        if title.strip():
            product_mention |= Q(subject__icontains=title) | Q(message__icontains=title)
    if not product_mention:
        return SupportTicket.objects.none()
    tickets = SupportTicket.objects.filter(user=buyer).filter(
        Q(soft_product__seller=user) | Q(catalog_product__seller=user) | (
            Q(soft_product__isnull=True, catalog_product__isnull=True) & product_mention
        )
    ).only(
        'id', 'subject', 'message', 'status', 'created_at',
    ).order_by('-created_at')
    return [
        {
            'subject': _redact_sensitive_text(ticket.subject),
            'message': _redact_sensitive_text(ticket.message),
            'status_label': ticket.get_status_display(),
            'created_at': ticket.created_at,
        }
        for ticket in tickets
    ]


def _redact_sensitive_text(value):
    value = re.sub(r'(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)', '[redacted payment number]', value)
    value = re.sub(
        r'(?i)\b(?:card|credit|debit|bank|account|routing|cvv|cvc|security code|pin|password|otp)\b'
        r'\s*(?:number|no\.?|details?|code)?\s*[:=#-]\s*[^\r\n,;]{1,100}',
        '[redacted sensitive information]',
        value,
    )
    value = re.sub(r'\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]){11,30}\b', '[redacted bank identifier]', value)
    return value


@seller_customer_required
def seller_customers(request):
    name = request.GET.get('name', '').strip()[:100]
    email = request.GET.get('email', '').strip()[:254]
    status = request.GET.get('status', '').strip()
    order_id = request.GET.get('order_id', '').strip()[:30]
    aggregates = {}

    def add_record(buyer_id, created_at, is_paid):
        row = aggregates.setdefault(buyer_id, {'purchase_count': 0, 'paid_count': 0, 'pending_count': 0, 'latest_purchase': created_at})
        row['purchase_count'] += 1
        row['paid_count'] += int(is_paid)
        row['pending_count'] += int(not is_paid)
        row['latest_purchase'] = max(row['latest_purchase'], created_at)

    soft_rows = _seller_purchases(request.user).values('id', 'buyer_id', 'created_at', 'is_paid')
    catalog_rows = OrderItem.objects.filter(
        product__seller=request.user
    ).values('order_id', 'order__user_id', 'order__created_at', 'order__status').distinct()
    normalized_id = order_id.removeprefix('SP-').removeprefix('sp-')
    if status != 'paid':
        for row in soft_rows:
            if status == 'pending' and row['is_paid']:
                continue
            if normalized_id.isdigit() and order_id.lower().startswith('sp-') and row['id'] != int(normalized_id):
                continue
            add_record(row['buyer_id'], row['created_at'], row['is_paid'])
    if status != 'pending':
        for row in catalog_rows:
            paid = row['order__status'] in {'paid', 'completed'}
            if status == 'paid' and not paid:
                continue
            if normalized_id.isdigit() and not order_id.lower().startswith('sp-') and row['order_id'] != int(normalized_id):
                continue
            add_record(row['order__user_id'], row['order__created_at'], paid)

    customer_ids = list(aggregates)
    customers = User.objects.filter(pk__in=customer_ids).only('id', 'full_name', 'username', 'email')
    if name:
        customers = customers.filter(Q(full_name__icontains=name) | Q(username__icontains=name))
    if email:
        customers = customers.filter(email__icontains=email)
    rows = []
    for buyer in customers:
        aggregate = aggregates[buyer.pk]
        rows.append({
            'buyer_id': buyer.pk, 'buyer__full_name': buyer.full_name,
            'buyer__username': buyer.username, 'buyer__email': buyer.email,
            **aggregate,
        })
    rows.sort(key=lambda row: (row['latest_purchase'], row['buyer__email']), reverse=True)
    page = Paginator(rows, 20).get_page(request.GET.get('page'))
    return render(request, 'sellers/customers/list.html', {
        'customers': page,
        'page_obj': page,
        'q': '',
        'name': name,
        'email': email,
        'order_id': order_id,
        'status': status,
    })


@seller_customer_required
def seller_customer_detail(request, buyer_id):
    purchases = _seller_purchases(request.user).filter(buyer_id=buyer_id)
    buyer = User.objects.only(
        'id', 'full_name', 'username', 'email', 'phone_number',
    ).filter(pk=buyer_id).filter(
        Q(soft_purchases__product__seller=request.user) | Q(orders__items__product__seller=request.user)
    ).distinct().first()
    if not buyer:
        from django.http import Http404
        raise Http404
    purchases = purchases.values(
        'id', 'product__title', 'created_at', 'is_paid', 'order_status',
        'order_confirmed_by__full_name', 'order_confirmed_by__email', 'order_confirmed_at',
        'order_rejected_by__full_name', 'order_rejected_by__email', 'order_rejected_at',
        'payment_record__id', 'payment_record__status', 'payment_record__submitted_at',
        'payment_record__sender_number', 'payment_record__transaction_id',
        'payment_record__amount', 'payment_record__payment_datetime', 'payment_record__screenshot',
    ).annotate(
        license_issued=Case(
            When(license_key_hash__gt='', then=Value(True)),
            default=Value(False),
            output_field=BooleanField(),
        ),
        payment_status=Case(
            When(payment_record__status='approved', payment_record__verified_by__role='seller', then=Value('Approved by seller')),
            When(payment_record__status='approved', then=Value('Approved by admin')),
            When(is_paid=True, then=Value('Paid (legacy)')),
            When(payment_record__status='rejected', payment_record__verified_by__role='seller', then=Value('Rejected by seller')),
            When(payment_record__status='rejected', then=Value('Rejected by admin')),
            When(payment_record__submitted_at__isnull=False, then=Value('Awaiting seller or admin verification')),
            default=Value('Not submitted'),
            output_field=CharField(),
        ),
    ).order_by('-created_at')
    purchases = list(purchases)
    for purchase in purchases:
        purchase['actions'] = OrderAction.objects.filter(
            soft_purchase_id=purchase['id'],
        ).select_related('actor')
    catalog_lines = list(OrderItem.objects.filter(
        order__user=buyer, product__seller=request.user,
    ).select_related('order', 'product').order_by('-order__created_at', 'product__title'))
    order_ids = {line.order_id for line in catalog_lines}
    payments = {item.order_id: item for item in Payment.objects.filter(order_id__in=order_ids)}
    licenses = License.objects.filter(order_id__in=order_ids, product__seller=request.user).values(
        'order_id', 'product_id', 'status',
    )
    issued = {}
    for license_row in licenses:
        key = (license_row['order_id'], license_row['product_id'])
        issued[key] = issued.get(key, 0) + int(license_row['status'] in {'assigned', 'used'})
    catalog_purchases = []
    for line in catalog_lines:
        payment = payments.get(line.order_id)
        issued_count = issued.get((line.order_id, line.product_id), 0)
        catalog_purchases.append({
            'order_id': line.order_id,
            'product_title': line.product.title,
            'created_at': line.order.created_at,
            'status': line.order.get_status_display(),
            'payment_status': _seller_payment_status(payment, line),
            'license_status': 'Issued' if issued_count >= line.quantity else 'Pending delivery',
        })
    product_ids = SoftProductPurchase.objects.filter(
        product__seller=request.user, buyer=buyer,
    ).values('product_id')
    catalog_product_ids = OrderItem.objects.filter(
        order__user=buyer, product__seller=request.user,
    ).values('product_id')
    reviews = SoftProductReview.objects.filter(
        product__seller=request.user,
        user=buyer,
    ).select_related('product').order_by('-created_at')
    tickets = _seller_customer_tickets(request.user, buyer, product_ids, catalog_product_ids)
    return render(request, 'sellers/customers/detail.html', {
        'customer': buyer,
        'purchases': purchases,
        'catalog_purchases': catalog_purchases,
        'reviews': reviews,
        'tickets': tickets,
    })
import re

