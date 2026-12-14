from functools import wraps
from datetime import timedelta
import json
import re
from decimal import Decimal, InvalidOperation
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Avg, Count, DecimalField, ExpressionWrapper, F, Q, Sum
from django.db import transaction
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User, UserProfile
from catalog.models import Category, License, Product
from dashboard.models import AdminActivityLog, RefundRequest, SecurityEvent, SellerPayout, SiteSettings, SupportTicket, UserActivityLog
from notifications.models import Notification
from orders.models import Order, OrderAction, OrderItem, Review
from orders.services import decide_order, decide_order_action_target, deliver_order_if_ready, record_order_action, release_order_reservations
from otp.models import OTP
from payments.models import Payment
from products.models import LicenseActivation, SoftProduct, SoftProductPurchase, SoftProductReview
from sellers.models import SellerProfile


def _log(request, action, target='', detail=''):
    AdminActivityLog.objects.create(admin=request.user, action=action, target=target, detail=detail)


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.is_staff or request.user.role != User.ROLE_ADMIN:
            messages.error(request, 'Admin access required.')
            return redirect('dashboard:home')
        return view(request, *args, **kwargs)
    return wrapped


# ── keep existing dashboard_home ──
@login_required
def dashboard_home(request):
    context = {}
    if request.user.role == 'seller':
        products = SoftProduct.objects.filter(seller=request.user)
        catalog_stock_units = Product.objects.filter(
            seller=request.user, status='published',
        ).aggregate(total=Sum('stock'))['total'] or 0
        digital_stock_units = License.objects.filter(
            soft_product__seller=request.user,
            soft_product__status='published',
            status='available',
        ).count()
        sales = SoftProductPurchase.objects.filter(product__seller=request.user, is_paid=True)
        catalog_sales = OrderItem.objects.filter(
            product__seller=request.user,
            order__status__in=['paid', 'confirmed', 'completed'],
            order__payment__status__in=['approved', 'paid'],
        ).select_related('order__user', 'product').order_by('-order__created_at')
        catalog_sale_units = catalog_sales.aggregate(total=Sum('quantity'))['total'] or 0
        catalog_revenue = catalog_sales.aggregate(total=Sum(
            ExpressionWrapper(
                F('unit_price') * F('quantity'),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            ),
        ))['total'] or 0
        software_revenue = sales.aggregate(total=Sum('amount_paid'))['total'] or 0
        total_revenue = catalog_revenue + software_revenue
        recent_software_sales = list(sales.values(
            'buyer__full_name', 'buyer__email', 'product__title', 'amount_paid', 'created_at',
        ).order_by('-created_at')[:10])
        recent_catalog_sales = [
            {
                'buyer__full_name': item.order.user.full_name,
                'buyer__email': item.order.user.email,
                'product__title': item.product.title,
                'amount_paid': item.unit_price * item.quantity,
                'created_at': item.order.created_at,
            }
            for item in catalog_sales[:10]
        ]
        recent_sales = sorted(
            recent_software_sales + recent_catalog_sales,
            key=lambda sale: sale['created_at'], reverse=True,
        )[:10]
        top_products = (
            products.annotate(sale_count=Count('purchases', filter=Q(purchases__is_paid=True)))
            .order_by('-sale_count')[:5]
        )
        context.update({
            'is_seller': True,
            'total_products': catalog_stock_units + digital_stock_units,
            'total_sales': catalog_sale_units + sales.count(),
            'total_revenue': total_revenue,
            'recent_sales': recent_sales,
            'top_products': top_products,
        })
    else:
        orders = Order.objects.filter(user=request.user).order_by('-created_at')[:5]
        purchases = SoftProductPurchase.objects.filter(buyer=request.user, is_paid=True).select_related('product').order_by('-created_at')[:5]
        unresolved_statuses = ['pending', 'seller_confirmed', 'admin_confirmed']
        confirmed_statuses = ['confirmed', 'completed', 'paid']
        pending_catalog_orders = Order.objects.filter(
            user=request.user,
            status__in=unresolved_statuses,
        ).count()
        pending_app_orders = SoftProductPurchase.objects.filter(
            buyer=request.user,
            order_status__in=unresolved_statuses,
        ).count()
        catalog_purchases = Order.objects.filter(
            user=request.user,
            status__in=confirmed_statuses,
        ).count()
        app_purchases = SoftProductPurchase.objects.filter(
            buyer=request.user,
            order_status__in=confirmed_statuses,
        ).count()
        context.update({
            'is_seller': False,
            'orders': orders,
            'purchases': purchases,
            'total_orders': pending_catalog_orders + pending_app_orders,
            'total_purchases': catalog_purchases + app_purchases,
        })
    return render(request, 'dashboard/dashboard.html', context)


# ══════════════════════════════════════════
#  OVERVIEW
# ══════════════════════════════════════════
@admin_required
def admin_overview(request):
    now = timezone.now()
    catalog_revenue = Payment.objects.filter(status__in=['paid', 'approved'], order__isnull=False).aggregate(t=Sum('amount'))['t'] or 0
    soft_revenue = SoftProductPurchase.objects.filter(is_paid=True).aggregate(t=Sum('amount_paid'))['t'] or 0
    first_day = (now - timedelta(days=29)).date()
    daily_totals = {}
    for row in Payment.objects.filter(status__in=['paid', 'approved'], order__isnull=False, created_at__date__gte=first_day).annotate(day=TruncDate('created_at')).values('day').annotate(total=Sum('amount')):
        daily_totals[row['day']] = daily_totals.get(row['day'], 0) + (row['total'] or 0)
    for row in SoftProductPurchase.objects.filter(is_paid=True, created_at__date__gte=first_day).annotate(day=TruncDate('created_at')).values('day').annotate(total=Sum('amount_paid')):
        daily_totals[row['day']] = daily_totals.get(row['day'], 0) + (row['total'] or 0)
    daily_revenue = [
        {'date': (first_day + timedelta(days=offset)).isoformat(), 'revenue': float(daily_totals.get(first_day + timedelta(days=offset), 0))}
        for offset in range(30)
    ]
    daily_order_totals = {}
    for row in Order.objects.filter(created_at__date__gte=first_day).annotate(day=TruncDate('created_at')).values('day').annotate(total=Count('id')):
        daily_order_totals[row['day']] = daily_order_totals.get(row['day'], 0) + row['total']
    for row in SoftProductPurchase.objects.filter(created_at__date__gte=first_day).annotate(day=TruncDate('created_at')).values('day').annotate(total=Count('id')):
        daily_order_totals[row['day']] = daily_order_totals.get(row['day'], 0) + row['total']
    daily_orders = [
        {'date': (first_day + timedelta(days=offset)).isoformat(), 'orders': daily_order_totals.get(first_day + timedelta(days=offset), 0)}
        for offset in range(30)
    ]
    order_status_counts = {
        status: Order.objects.filter(status=status).count()
        for status, _label in Order.STATUS_CHOICES
    }
    popular_categories = Category.objects.annotate(
        catalog_sales=Count('products__order_items', filter=Q(products__order_items__order__status__in=['paid', 'confirmed', 'completed'], products__order_items__order__payment__status__in=['approved', 'paid']), distinct=True),
        software_sales=Count('soft_products__purchases', filter=Q(soft_products__purchases__is_paid=True), distinct=True),
    ).annotate(total_sales=F('catalog_sales') + F('software_sales')).filter(total_sales__gt=0).order_by('-total_sales', 'name')[:4]
    context = {
        'total_customers': User.objects.filter(role='customer').count(),
        'total_sellers': User.objects.filter(role='seller').count(),
        'total_catalog_products': Product.objects.count(),
        'total_soft_products': SoftProduct.objects.count(),
        'total_orders': Order.objects.count(),
        'total_soft_purchases': SoftProductPurchase.objects.filter(is_paid=True).count(),
        'total_revenue': catalog_revenue + soft_revenue,
        'total_sales': Payment.objects.filter(status__in=['paid', 'approved'], order__isnull=False).count() + SoftProductPurchase.objects.filter(is_paid=True).count(),
        'pending_seller_approvals': User.objects.filter(role='seller', account_status='pending').count(),
        'pending_product_approvals': Product.objects.filter(status='pending').count() + SoftProduct.objects.filter(status='pending').count(),
        'pending_catalog_approvals': Product.objects.filter(status='pending').count(),
        'pending_software_approvals': SoftProduct.objects.filter(status='pending').count(),
        'pending_orders': Order.objects.filter(status='pending').count(),
        'active_licenses': License.objects.filter(status='assigned').filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).count() + LicenseActivation.objects.filter(is_blocked=False, expires_at__gt=now).count(),
        'high_risk': SoftProductPurchase.objects.filter(risk_level='high').count(),
        'recent_orders': Order.objects.select_related('user').order_by('-created_at')[:8],
        'recent_users': User.objects.order_by('-date_joined')[:8],
        'daily_revenue': daily_revenue,
        'daily_orders': daily_orders,
        'order_status_counts': order_status_counts,
        'popular_categories': popular_categories,
        'pending_payments': Payment.objects.filter(status='pending', submitted_at__isnull=False).count() + SoftProductPurchase.objects.filter(payment_status='pending', is_paid=False, payment_record__isnull=True).count(),
        'recent_registrations': User.objects.order_by('-date_joined')[:8],
        'pending_refunds': RefundRequest.objects.filter(status='pending').count(),
        'open_tickets': SupportTicket.objects.filter(status__in=['open', 'in_progress']).count(),
        'recent_activities': AdminActivityLog.objects.select_related('admin').all()[:8],
    }
    return render(request, 'dashboard/admin/overview.html', context)


# ══════════════════════════════════════════
#  CUSTOMER MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_customers(request):
    qs = User.objects.filter(role='customer').order_by('-date_joined')
    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    if q:
        qs = qs.filter(Q(email__icontains=q) | Q(full_name__icontains=q))
    if status:
        qs = qs.filter(account_status=status)
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/customers.html', {
        'customers': page, 'page_obj': page, 'q': q, 'status': status,
    })


@admin_required
def admin_customer_detail(request, user_id):
    customer = get_object_or_404(User, id=user_id, role='customer')
    orders = Order.objects.filter(user=customer).order_by('-created_at')
    purchases = SoftProductPurchase.objects.filter(buyer=customer, is_paid=True).select_related('product').order_by('-created_at')
    licenses = License.objects.filter(owner=customer).select_related('product', 'soft_product').order_by('-issued_at')
    return render(request, 'dashboard/admin/customer_detail.html', {
        'customer': customer, 'orders': orders, 'purchases': purchases, 'licenses': licenses,
    })


@admin_required
@require_POST
def admin_customer_action(request, user_id):
    user = get_object_or_404(User, id=user_id, role='customer')
    action = request.POST.get('action')
    if action == 'suspend':
        user.account_status = 'suspended'
        user.is_active = False
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your account has been suspended. Contact support.')
        _log(request, 'user_suspend', user.email)
        messages.success(request, f'{user.email} suspended.')
    elif action == 'activate':
        user.account_status = 'active'
        user.is_active = True
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your account has been reactivated.')
        _log(request, 'user_activate', user.email)
        messages.success(request, f'{user.email} activated.')
    elif action == 'anonymize':
        if request.POST.get('confirm') != 'yes':
            messages.error(request, 'Confirm anonymization before removing customer account details.')
            return redirect('dashboard:admin_customer_detail', user_id=user.pk)
        old_email = user.email
        profile = UserProfile.objects.filter(user=user).first()
        if user.avatar:
            user.avatar.delete(save=False)
            user.avatar = None
        user.email = f'deleted-{user.pk}@deleted.softmart.invalid'
        user.username = f'deleted-user-{user.pk}'
        user.full_name = ''
        user.phone_number = None
        user.account_status = 'suspended'
        user.is_active = False
        user.is_email_verified = False
        user.set_unusable_password()
        user.save(update_fields=['email', 'username', 'full_name', 'phone_number', 'account_status', 'is_active', 'is_email_verified', 'password', 'avatar'])
        if profile:
            profile.address = profile.city = profile.country = profile.postal_code = profile.bio = ''
            profile.save(update_fields=['address', 'city', 'country', 'postal_code', 'bio'])
        SupportTicket.objects.filter(user=user).update(user=None)
        _log(request, 'user_anonymize', old_email, f'customer #{user.pk}; financial records retained without account identity')
        messages.success(request, 'Customer personal account details were anonymized; order and financial records were retained.')
        return redirect('dashboard:admin_customers')
    return redirect('dashboard:admin_customers')


# ══════════════════════════════════════════
#  SELLER MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_sellers(request):
    qs = User.objects.filter(role='seller').order_by('-date_joined')
    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    if q:
        qs = qs.filter(Q(email__icontains=q) | Q(full_name__icontains=q))
    if status:
        qs = qs.filter(account_status=status)
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/sellers.html', {
        'sellers': page, 'page_obj': page, 'q': q, 'status': status,
    })


@admin_required
def admin_seller_detail(request, user_id):
    seller = get_object_or_404(User, id=user_id, role='seller')
    profile = SellerProfile.objects.filter(user=seller).first()
    catalog_products = Product.objects.filter(seller=seller).order_by('-created_at')
    soft_products = SoftProduct.objects.filter(seller=seller).order_by('-created_at')
    soft_revenue = SoftProductPurchase.objects.filter(product__seller=seller, is_paid=True).aggregate(t=Sum('amount_paid'))['t'] or 0
    catalog_items = OrderItem.objects.filter(order__status__in=['paid', 'confirmed', 'completed'], order__payment__status__in=['approved', 'paid'], product__seller=seller)
    catalog_revenue = catalog_items.aggregate(total=Sum(ExpressionWrapper(
        F('unit_price') * F('quantity'),
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )))['total'] or 0
    soft_sales_count = SoftProductPurchase.objects.filter(product__seller=seller, is_paid=True).count()
    catalog_sales_count = catalog_items.aggregate(total=Sum('quantity'))['total'] or 0
    return render(request, 'dashboard/admin/seller_detail.html', {
        'seller': seller, 'profile': profile,
        'catalog_products': catalog_products, 'soft_products': soft_products,
        'soft_revenue': soft_revenue, 'catalog_revenue': catalog_revenue,
        'total_seller_revenue': soft_revenue + catalog_revenue,
        'total_seller_sales': soft_sales_count + catalog_sales_count,
    })


@admin_required
@require_POST
def admin_seller_action(request, user_id):
    user = get_object_or_404(User, id=user_id, role='seller')
    action = request.POST.get('action')
    if action == 'suspend':
        user.account_status = 'suspended'
        user.is_active = False
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your seller account has been suspended.')
        _log(request, 'user_suspend', user.email, 'seller suspended')
        messages.success(request, f'{user.email} suspended.')
    elif action == 'activate':
        user.account_status = 'active'
        user.is_active = True
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your seller account has been reactivated.')
        _log(request, 'user_activate', user.email, 'seller activated')
        messages.success(request, f'{user.email} activated.')
    elif action == 'approve' and user.account_status == 'pending' and user.is_email_verified:
        user.account_status = 'active'
        user.is_active = True
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your seller account was approved and is active.')
        _log(request, 'seller_approve', user.email)
        messages.success(request, f'{user.email} approved.')
    elif action == 'approve' and not user.is_email_verified:
        messages.error(request, 'Seller must verify their email before approval.')
    elif action == 'reject' and user.account_status == 'pending':
        user.account_status = 'suspended'
        user.is_active = False
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your seller application was not approved. Contact support if you need help.')
        _log(request, 'seller_reject', user.email)
        messages.success(request, f'{user.email} rejected.')
    elif action == 'make_customer':
        user.role = User.ROLE_CUSTOMER
        user.save(update_fields=['role'])
        _log(request, 'user_role_change', user.email, 'seller → customer')
        messages.success(request, f'{user.email} changed to customer.')
    return redirect('dashboard:admin_sellers')


# ══════════════════════════════════════════
#  USER MANAGEMENT (existing, kept)
# ══════════════════════════════════════════
@admin_required
def admin_users(request):
    q = request.GET.get('q', '').strip()
    role = request.GET.get('role', '')
    status = request.GET.get('status', '')
    users = User.objects.all().order_by('-date_joined')
    if q:
        users = users.filter(Q(email__icontains=q) | Q(full_name__icontains=q))
    if role:
        users = users.filter(role=role)
    if status:
        users = users.filter(account_status=status)
    page = Paginator(users, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/users.html', {
        'users': page, 'page_obj': page, 'q': q, 'role': role, 'status': status,
    })


@admin_required
@require_POST
def admin_user_action(request, user_id):
    user = get_object_or_404(User, id=user_id)
    action = request.POST.get('action')
    if action == 'suspend':
        user.account_status = 'suspended'
        user.is_active = False
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your account has been suspended. Contact support for help.')
        _log(request, 'user_suspend', user.email)
        messages.success(request, f'{user.email} suspended.')
    elif action == 'activate':
        user.account_status = 'active'
        user.is_active = True
        user.save(update_fields=['account_status', 'is_active'])
        Notification.objects.create(user=user, message='Your account has been reactivated.')
        _log(request, 'user_activate', user.email)
        messages.success(request, f'{user.email} activated.')
    elif action == 'make_seller':
        user.role = User.ROLE_SELLER
        user.save(update_fields=['role'])
        _log(request, 'user_role_change', user.email, 'customer → seller')
        messages.success(request, f'{user.email} is now a seller.')
    elif action == 'make_customer':
        user.role = User.ROLE_CUSTOMER
        user.save(update_fields=['role'])
        _log(request, 'user_role_change', user.email, 'seller → customer')
        messages.success(request, f'{user.email} is now a customer.')
    return redirect('dashboard:admin_users')


# ══════════════════════════════════════════
#  PRODUCT MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_products(request):
    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    ptype = request.GET.get('type', 'soft')
    if ptype == 'catalog':
        qs = Product.objects.select_related('seller', 'category').order_by('-created_at')
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(seller__email__icontains=q))
        if status:
            qs = qs.filter(status=status)
    else:
        qs = SoftProduct.objects.select_related('seller', 'category').order_by('-created_at')
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(seller__email__icontains=q))
        if status:
            qs = qs.filter(status=status)
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/products.html', {
        'products': page, 'page_obj': page, 'q': q, 'status': status, 'ptype': ptype,
    })


@admin_required
@require_POST
def admin_product_action(request, product_id):
    ptype = request.POST.get('type', 'soft')
    action = request.POST.get('action')
    if ptype == 'catalog':
        product = get_object_or_404(Product, id=product_id)
    else:
        product = get_object_or_404(SoftProduct, id=product_id)
    if action in ('published', 'archived', 'draft'):
        product.status = action
        product.save(update_fields=['status', 'updated_at'])
        if product.seller:
            Notification.objects.create(user=product.seller, message=f'Your product "{product.title}" status changed to {action}.')
        log_action = {'published': 'product_publish', 'archived': 'product_archive', 'draft': 'product_draft'}[action]
        _log(request, log_action, product.title)
        messages.success(request, f'Product status set to {action}.')
    elif action == 'approve':
        product.status = 'published'
        product.save(update_fields=['status', 'updated_at'])
        if product.seller:
            Notification.objects.create(user=product.seller, message=f'Your product "{product.title}" was approved and published.')
        _log(request, 'product_approve', product.title)
        messages.success(request, f'Product "{product.title}" approved.')
    elif action == 'reject':
        product.status = 'rejected'
        product.save(update_fields=['status', 'updated_at'])
        if product.seller:
            Notification.objects.create(user=product.seller, message=f'Your product "{product.title}" was rejected. Contact support for details.')
        _log(request, 'product_reject', product.title)
        messages.success(request, f'Product "{product.title}" rejected.')
    elif action == 'delete':
        title = product.title
        has_sales = product.order_items.exists() if ptype == 'catalog' else product.purchases.exists()
        if has_sales:
            product.status = 'archived'
            product.save(update_fields=['status', 'updated_at'])
            _log(request, 'product_archive', title, 'delete attempted on product with sales')
            messages.warning(request, 'Product has purchase history, so it was archived instead of removing order records.')
            return redirect(f'/admin-panel/products/?type={ptype}')
        product.delete()
        _log(request, 'product_delete', title)
        messages.success(request, f'Product "{title}" deleted.')
    return redirect(f'/admin-panel/products/?type={ptype}')


@admin_required
def admin_product_edit(request, product_id):
    ptype = request.GET.get('type', request.POST.get('type', 'soft'))
    model = Product if ptype == 'catalog' else SoftProduct
    product = get_object_or_404(model, pk=product_id)
    editable = [f.name for f in model._meta.fields if f.name not in {'id', 'seller', 'created_at', 'updated_at', 'slug', 'rating', 'rating_count'}]
    EditForm = type('AdminProductForm', (forms.ModelForm,), {'Meta': type('Meta', (), {'model': model, 'fields': editable})})
    form = EditForm(request.POST or None, request.FILES or None, instance=product)
    if request.method == 'POST' and form.is_valid():
        form.save()
        _log(request, 'product_edit', product.title, 'admin edited product')
        messages.success(request, 'Product updated.')
        return redirect(f'/admin-panel/products/?type={ptype}')
    return render(request, 'dashboard/admin/product_edit.html', {'form': form, 'product': product, 'ptype': ptype})


# ══════════════════════════════════════════
#  ORDER MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_orders(request):
    status = request.GET.get('status', '')
    q = request.GET.get('q', '').strip()
    risk = request.GET.get('risk', '')
    qs = Order.objects.select_related('user').order_by('-created_at')
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(user__email__icontains=q) | Q(id__icontains=q))
    if risk:
        qs = qs.filter(fraud_assessment__risk_level=risk)
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    purchases = SoftProductPurchase.objects.select_related(
        'buyer', 'product', 'product__seller', 'payment_record', 'order_confirmed_by', 'order_rejected_by',
    ).prefetch_related('order_actions__actor').order_by('-created_at')
    if q:
        purchases = purchases.filter(Q(buyer__email__icontains=q) | Q(product__title__icontains=q))
    if risk:
        purchases = purchases.filter(risk_level=risk)
    return render(request, 'dashboard/admin/orders.html', {
        'orders': page, 'purchases': purchases[:100], 'page_obj': page, 'status': status, 'q': q, 'risk': risk,
        'order_statuses': Order.STATUS_CHOICES,
    })


@admin_required
def admin_soft_order_detail(request, purchase_id):
    purchase = get_object_or_404(
        SoftProductPurchase.objects.select_related(
            'buyer', 'product', 'product__seller', 'payment_record',
            'order_confirmed_by', 'order_rejected_by',
        ), pk=purchase_id,
    )
    payment = Payment.objects.filter(soft_purchase=purchase).first()
    return render(request, 'dashboard/admin/soft_order_detail.html', {
        'purchase': purchase,
        'payment': payment,
        'licenses': License.objects.filter(soft_purchase=purchase).select_related('owner', 'soft_product'),
        'actions': purchase.order_actions.select_related('actor'),
        'can_decide': purchase.order_status == 'pending',
        'can_cancel': purchase.order_status in {'pending', 'confirmed'} and (
            not purchase.is_paid or (purchase.product.requires_license_key and purchase.license_delivery_status != 'delivered')
        ),
    })


@admin_required
def admin_order_detail(request, order_id):
    order = get_object_or_404(Order.objects.select_related('user', 'confirmed_by', 'rejected_by'), id=order_id)
    items = list(order.items.select_related('product').all())
    for item in items:
        item.line_total = item.unit_price * item.quantity
    licenses = License.objects.filter(order=order).select_related('product', 'soft_product')
    payment = Payment.objects.filter(order=order).first()
    return render(request, 'dashboard/admin/order_detail.html', {
        'order': order, 'items': items, 'licenses': licenses, 'payment': payment,
        'actions': order.actions.select_related('actor').all(),
        'can_decide': order.status == 'pending',
        'can_cancel': order.status in {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'} and order.license_delivery_status != 'delivered' and not (payment and payment.submitted_at),
        'can_complete': order.status == 'confirmed' and order.license_delivery_status == 'delivered',
        'can_retry_delivery': order.status == 'confirmed' and order.license_delivery_status == 'license_pending' and payment and payment.status == 'approved',
    })


@admin_required
@require_POST
def admin_order_action(request, order_id):
    action = request.POST.get('action') or request.POST.get('status', '')
    note = request.POST.get('note', '').strip()[:4000]
    order = get_object_or_404(Order, pk=order_id)
    if action in {'confirm', 'reject'}:
        order, changed, error = decide_order(order_id, actor=request.user, action=action, note=note)
        if not changed:
            messages.error(request, error)
            return redirect('dashboard:admin_order_detail', order_id=order.pk)
        _log(request, f'order_{action}', f'Order #{order.pk}', note[:255])
        if action == 'confirm' and order.license_delivery_status == 'delivered':
            from payments.services import _send_license_keys_email
            _send_license_keys_email(Order.objects.select_related('user').get(pk=order.pk))
        messages.success(request, 'Order confirmed. Delivery waits for admin payment approval.' if action == 'confirm' else 'Order rejected and reserved licenses released.')
    elif action == 'cancel':
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update(), pk=order_id)
            if order.status not in {'pending', 'confirmed', 'seller_confirmed', 'admin_confirmed'} or order.license_delivery_status == 'delivered':
                messages.error(request, 'This order can no longer be cancelled.')
                return redirect('dashboard:admin_order_detail', order_id=order.pk)
            payment = Payment.objects.select_for_update().filter(order=order).first()
            if payment and payment.submitted_at:
                messages.error(request, 'A payment was submitted for this order. Resolve or refund it before cancelling the order.')
                return redirect('dashboard:admin_order_detail', order_id=order.pk)
            release_order_reservations(order)
            order.status = 'cancelled'
            order.save(update_fields=['status', 'updated_at'])
            record_order_action(order, actor=request.user, actor_role='admin', action='admin_cancelled', note=note)
            Notification.objects.create(user=order.user, message=f'Order #{order.pk} was cancelled by an administrator.')
            _log(request, 'order_cancel', f'Order #{order.pk}', note[:255])
        messages.success(request, f'Order #{order.pk} cancelled.')
    elif action == 'complete':
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update(), pk=order_id)
            if order.status != 'confirmed' or order.license_delivery_status != 'delivered':
                messages.error(request, 'Only a confirmed and delivered order can be completed.')
                return redirect('dashboard:admin_order_detail', order_id=order.pk)
            order.status = 'completed'
            order.save(update_fields=['status', 'updated_at'])
            record_order_action(order, actor=request.user, actor_role='admin', action='completed', note=note)
            _log(request, 'order_complete', f'Order #{order.pk}', note[:255])
        messages.success(request, f'Order #{order.pk} marked completed.')
    elif action == 'retry_delivery':
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update(), pk=order_id)
            delivered = deliver_order_if_ready(order)
            order.refresh_from_db()
            if not delivered:
                messages.warning(request, f'Order #{order.pk} still needs enough reserved license stock.')
                return redirect('dashboard:admin_order_detail', order_id=order.pk)
        from payments.services import _send_license_keys_email
        _send_license_keys_email(Order.objects.select_related('user').get(pk=order_id))
        messages.success(request, f'License delivery for order #{order_id} is complete.')
    else:
        messages.error(request, 'Invalid order action.')
    return redirect('dashboard:admin_order_detail', order_id=order.pk)


@admin_required
@require_POST
def admin_soft_order_action(request, purchase_id):
    action = request.POST.get('action', '')
    note = request.POST.get('note', '').strip()[:4000]
    if request.POST.get('confirmed') != 'yes' or action not in {'confirm', 'reject', 'cancel'}:
        messages.error(request, 'Select an order action and confirm the review.')
        return redirect('dashboard:admin_soft_order_detail', purchase_id=purchase_id)
    purchase, changed, error = decide_order_action_target(
        target_type='soft_purchase', target_id=purchase_id, actor=request.user,
        action=action, note=note,
    )
    if not changed:
        messages.error(request, error)
    else:
        _log(request, f'software_order_{action}', f'Purchase #{purchase.pk}', note[:255])
        messages.success(request, f'Software order #{purchase.pk} {action}d.')
    return redirect('dashboard:admin_soft_order_detail', purchase_id=purchase.pk)


# ══════════════════════════════════════════
#  PAYMENT MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_payments(request):
    status = request.GET.get('status', '')
    q = request.GET.get('q', '').strip()
    qs = Payment.objects.filter(order__isnull=False).select_related('user', 'order').order_by('-created_at')
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(user__email__icontains=q) | Q(gateway_reference__icontains=q) | Q(transaction_id__icontains=q) | Q(sender_number__icontains=q))
    total_paid = Payment.objects.filter(status__in=['paid', 'approved'], order__isnull=False).aggregate(t=Sum('amount'))['t'] or 0
    soft_paid = SoftProductPurchase.objects.filter(is_paid=True).aggregate(t=Sum('amount_paid'))['t'] or 0
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    soft_qs = SoftProductPurchase.objects.select_related('buyer', 'product', 'product__seller').order_by('-created_at')
    if status == 'paid':
        soft_qs = soft_qs.filter(is_paid=True)
    elif status in ('pending', 'failed', 'refunded'):
        soft_qs = soft_qs.filter(payment_status=status, is_paid=False)
    if q:
        soft_qs = soft_qs.filter(Q(buyer__email__icontains=q) | Q(product__title__icontains=q) | Q(payment_session_id__icontains=q))
    soft_page = Paginator(soft_qs, 20).get_page(request.GET.get('spage'))
    commission_rate = SiteSettings.get().seller_commission_percent
    seller_rows = {}
    for row in SoftProductPurchase.objects.filter(is_paid=True).values('product__seller_id', 'product__seller__email').annotate(gross=Sum('amount_paid')):
        seller_rows[row['product__seller_id']] = {'seller_id': row['product__seller_id'], 'email': row['product__seller__email'], 'gross': row['gross'] or Decimal('0.00')}
    catalog_rows = OrderItem.objects.filter(order__status__in=['paid', 'confirmed', 'completed'], order__payment__status__in=['approved', 'paid'], product__seller__isnull=False).values('product__seller_id', 'product__seller__email').annotate(gross=Sum(ExpressionWrapper(F('unit_price') * F('quantity'), output_field=DecimalField(max_digits=12, decimal_places=2))))
    for row in catalog_rows:
        seller = seller_rows.setdefault(row['product__seller_id'], {'seller_id': row['product__seller_id'], 'email': row['product__seller__email'], 'gross': Decimal('0.00')})
        seller['gross'] += row['gross'] or Decimal('0.00')
    paid_payouts = SellerPayout.objects.filter(status__in=['paid', 'pending']).values('seller_id').annotate(total=Sum('amount'))
    payout_totals = {row['seller_id']: row['total'] or Decimal('0.00') for row in paid_payouts}
    seller_financials = []
    for seller in seller_rows.values():
        seller['commission'] = (seller['gross'] * commission_rate / Decimal('100')).quantize(Decimal('0.01'))
        seller['paid_out'] = payout_totals.get(seller['seller_id'], Decimal('0.00'))
        seller['available'] = max(Decimal('0.00'), seller['gross'] - seller['commission'] - seller['paid_out'])
        seller_financials.append(seller)
    seller_financials.sort(key=lambda row: row['gross'], reverse=True)
    return render(request, 'dashboard/admin/payments.html', {
        'payments': page, 'page_obj': page, 'status': status, 'q': q,
        'payment_statuses': Payment.STATUS_CHOICES,
        'soft_payments': soft_page,
        'seller_financials': seller_financials,
        'commission_rate': commission_rate,
        'payouts': SellerPayout.objects.select_related('seller', 'recorded_by')[:30],
        'total_paid': total_paid, 'soft_paid': soft_paid,
        'total_revenue': total_paid + soft_paid,
    })


@admin_required
def admin_manual_payments(request):
    qs = Payment.objects.select_related('user', 'seller', 'verified_by', 'order', 'soft_purchase__product').filter(provider__in=['bkash_manual', 'nagad_manual']).exclude(transaction_id='').order_by('-submitted_at')
    status = request.GET.get('status', '')
    query = request.GET.get('q', '').strip()[:120]
    if status in {'pending', 'approved', 'rejected'}:
        qs = qs.filter(status=status)
    if query:
        search = Q(user__email__icontains=query) | Q(user__full_name__icontains=query) | Q(sender_number__icontains=query) | Q(transaction_id__icontains=query) | Q(soft_purchase__product__title__icontains=query) | Q(order__items__product__title__icontains=query)
        order_number = query.lower().removeprefix('order').strip(' #')
        if order_number.isdigit():
            search |= Q(order_id=int(order_number))
        qs = qs.filter(search)
    page = Paginator(qs, 25).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/manual_payments.html', {
        'payments': page, 'page_obj': page, 'status': status, 'q': query,
        'status_choices': [('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')],
    })


@admin_required
def admin_manual_payment_detail(request, payment_id):
    payment = get_object_or_404(
        Payment.objects.select_related('user', 'order', 'soft_purchase__product'),
        pk=payment_id, provider__in=['bkash_manual', 'nagad_manual'],
    )
    actions = payment.order.actions.select_related('actor').all() if payment.order_id else payment.soft_purchase.order_actions.select_related('actor').all()
    actions = actions.filter(action__in=['payment_approved', 'payment_rejected']).select_related('actor')
    return render(request, 'dashboard/admin/manual_payment_detail.html', {'payment': payment, 'actions': actions})


@admin_required
@require_POST
def admin_manual_payment_action(request, payment_id):
    from django.core.exceptions import ValidationError
    from payments.verification import decide_manual_payment

    action = request.POST.get('action', '')
    if action == 'approve' and request.POST.get('verified') != 'yes':
        messages.error(request, 'Confirm that you verified this transfer in the bKash or Nagad account.')
        return redirect('dashboard:admin_manual_payment_detail', payment_id=payment_id)
    try:
        payment, target, _ = decide_manual_payment(
            payment_id, actor=request.user, action=action,
            rejection_reason=request.POST.get('rejection_reason', ''),
            verification_notes=request.POST.get('verification_notes', ''),
        )
    except (ValidationError, Payment.DoesNotExist) as error:
        message = error.messages[0] if isinstance(error, ValidationError) else 'Payment was not found.'
        messages.error(request, message)
    else:
        _log(request, f'payment_{action}', payment.transaction_id, payment.rejection_reason or payment.verification_notes[:255])
        messages.success(request, 'Payment approved and download access enabled.' if action == 'approve' else 'Payment rejected. The customer can resubmit corrected details.')
    return redirect('dashboard:admin_manual_payment_detail', payment_id=payment_id)


@admin_required
@require_POST
def admin_record_payout(request):
    with transaction.atomic():
        seller = get_object_or_404(User.objects.select_for_update(), pk=request.POST.get('seller_id'), role='seller')
        return _record_seller_payout(request, seller)


def _record_seller_payout(request, seller):
    try:
        amount = Decimal(request.POST.get('amount', '0')).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError, ValueError):
        messages.error(request, 'Enter a valid payout amount.')
        return redirect('dashboard:admin_payments')
    if amount <= 0:
        messages.error(request, 'Payout amount must be greater than zero.')
        return redirect('dashboard:admin_payments')
    payout_status = request.POST.get('status', 'pending')
    if payout_status not in {'paid', 'pending'}:
        messages.error(request, 'Invalid payout status.')
        return redirect('dashboard:admin_payments')
    reference = request.POST.get('reference', '').strip()[:120]
    if payout_status == 'paid' and not reference:
        messages.error(request, 'Enter the completed external transfer reference before recording a paid payout.')
        return redirect('dashboard:admin_payments')
    rate = SiteSettings.get().seller_commission_percent
    soft_gross = SoftProductPurchase.objects.filter(product__seller=seller, is_paid=True).aggregate(total=Sum('amount_paid'))['total'] or Decimal('0.00')
    catalog_gross = OrderItem.objects.filter(product__seller=seller, order__status__in=['paid', 'confirmed', 'completed'], order__payment__status__in=['approved', 'paid']).aggregate(total=Sum(ExpressionWrapper(F('unit_price') * F('quantity'), output_field=DecimalField(max_digits=12, decimal_places=2))))['total'] or Decimal('0.00')
    already_reserved = SellerPayout.objects.filter(seller=seller, status__in=['paid', 'pending']).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    available = ((soft_gross + catalog_gross) * (Decimal('100') - rate) / Decimal('100')).quantize(Decimal('0.01')) - already_reserved
    if amount > max(Decimal('0.00'), available):
        messages.error(request, f'Payout exceeds the available balance of BDT {max(Decimal("0.00"), available):.2f}.')
        return redirect('dashboard:admin_payments')
    if payout_status == 'paid':
        SiteSettings.get()
        SiteSettings.objects.select_for_update().get(pk=1)
        if SellerPayout.objects.filter(status='paid', reference__iexact=reference).exists():
            messages.error(request, 'This transfer reference is already recorded for another paid payout.')
            return redirect('dashboard:admin_payments')
    SellerPayout.objects.create(
        seller=seller, amount=amount, status=payout_status,
        reference=reference,
        note=request.POST.get('note', '').strip()[:2000], recorded_by=request.user,
    )
    _log(request, 'payout_record', seller.email, f'{amount} BDT')
    if payout_status == 'paid':
        Notification.objects.create(user=seller, message=f'Your SoftMart payout was recorded as paid: BDT {amount}.')
    messages.success(request, 'Seller payout record saved and reserved against the seller balance.')
    return redirect('dashboard:admin_payments')


@admin_required
@require_POST
def admin_payout_action(request, payout_id):
    with transaction.atomic():
        seller_id = get_object_or_404(SellerPayout.objects.only('seller_id'), pk=payout_id).seller_id
        User.objects.select_for_update().get(pk=seller_id, role='seller')
        payout = get_object_or_404(SellerPayout.objects.select_for_update().select_related('seller'), pk=payout_id)
        status = request.POST.get('status')
        reference = request.POST.get('reference', '').strip()[:120]
        if payout.status != 'pending' or status not in {'paid', 'failed'}:
            messages.error(request, 'Only a pending payout can be settled or marked failed.')
            return redirect('dashboard:admin_payments')
        if status == 'paid' and not reference:
            messages.error(request, 'Enter the completed external transfer reference.')
            return redirect('dashboard:admin_payments')
        if status == 'paid':
            SiteSettings.get()
            SiteSettings.objects.select_for_update().get(pk=1)
            if SellerPayout.objects.filter(status='paid', reference__iexact=reference).exclude(pk=payout.pk).exists():
                messages.error(request, 'This transfer reference is already recorded for another paid payout.')
                return redirect('dashboard:admin_payments')
        payout.status = status
        if reference:
            payout.reference = reference
        payout.recorded_by = request.user
        payout.save(update_fields=['status', 'reference', 'recorded_by'])
        _log(request, 'payout_record', payout.seller.email, f'{status}: {payout.amount}; {payout.reference}')
        if status == 'paid':
            Notification.objects.create(user=payout.seller, message=f'Your SoftMart payout was sent: BDT {payout.amount}.')
    messages.success(request, f'Payout marked {status}.')
    return redirect('dashboard:admin_payments')


@admin_required
def admin_refunds(request):
    qs = RefundRequest.objects.select_related('payment__user', 'payment__order', 'soft_purchase__buyer', 'soft_purchase__product').order_by('-created_at')
    status = request.GET.get('status', '')
    if status:
        qs = qs.filter(status=status)
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/refunds.html', {'refunds': page, 'page_obj': page, 'status': status, 'refund_statuses': RefundRequest.STATUS_CHOICES})


@admin_required
@require_POST
@transaction.atomic
def admin_refund_action(request, refund_id):
    target = get_object_or_404(
        RefundRequest.objects.values('payment_id', 'soft_purchase_id'), pk=refund_id,
    )
    if target['soft_purchase_id']:
        purchase = get_object_or_404(
            SoftProductPurchase.objects.select_for_update().select_related('buyer', 'product'),
            pk=target['soft_purchase_id'],
        )
        payment = Payment.objects.select_for_update().filter(soft_purchase=purchase).first()
    else:
        payment_id = target['payment_id']
        order_id = Payment.objects.filter(pk=payment_id).values_list('order_id', flat=True).get()
        if order_id:
            Order.objects.select_for_update().get(pk=order_id)
        payment = get_object_or_404(Payment.objects.select_for_update().select_related('user', 'order'), pk=payment_id)
        purchase = None
    refund = get_object_or_404(
        RefundRequest.objects.select_for_update().select_related(
            'payment__user', 'payment__order', 'soft_purchase__buyer', 'soft_purchase__product',
        ), pk=refund_id,
    )
    status = request.POST.get('status')
    admin_note = request.POST.get('admin_note', '').strip()[:4000]
    if purchase and status in {'approved', 'refunded'}:
        if purchase.payment_status == 'refunded' or (payment and payment.status == 'refunded'):
            messages.error(request, 'This software purchase has already been refunded.')
            return redirect('dashboard:admin_refunds')
        if RefundRequest.objects.filter(
            soft_purchase=purchase, status__in={'pending', 'approved', 'refunded'},
        ).exclude(pk=refund.pk).exists():
            messages.error(request, 'Another active refund request already exists for this software purchase.')
            return redirect('dashboard:admin_refunds')
    if refund.status == 'refunded':
        messages.error(request, 'A completed refund cannot be changed.')
        return redirect('dashboard:admin_refunds')
    if status == 'rejected' and refund.status == 'pending':
        refund.status = 'rejected'
        refund.admin_note = admin_note
        refund.save(update_fields=['status', 'admin_note', 'updated_at'])
        _log(request, 'refund_status', str(refund.pk), 'rejected')
        messages.success(request, 'Refund request rejected.')
        return redirect('dashboard:admin_refunds')
    if status == 'approved' and refund.status == 'pending':
        amount = refund.payment.amount if refund.payment_id else refund.soft_purchase.amount_paid
        owner = refund.payment.user if refund.payment_id else refund.soft_purchase.buyer
        target = f'order #{refund.payment.order_id}' if refund.payment_id else refund.soft_purchase.product.title
        refund.status = 'approved'
        refund.refund_amount = amount
        refund.admin_note = admin_note
        refund.save(update_fields=['status', 'refund_amount', 'admin_note', 'updated_at'])
        Notification.objects.create(user=owner, message=f'Your refund for {target} was approved. The administrator will send the refund through bKash and confirm it here.')
        _log(request, 'refund_status', str(refund.pk), 'manual bKash refund approved')
        messages.success(request, 'Refund approved. Send the money manually, then record its bKash TrxID to complete the refund.')
        return redirect('dashboard:admin_refunds')
    if status == 'refunded' and refund.status == 'approved':
        refund_reference = request.POST.get('refund_reference', '').strip()[:120]
        if not refund_reference:
            messages.error(request, 'Enter the bKash TrxID for the refund transfer before completing it.')
            return redirect('dashboard:admin_refunds')
        if refund.payment_id:
            payment.status = 'refunded'
            payment.save(update_fields=['status', 'updated_at'])
            payment.order.status = 'cancelled'
            payment.order.save(update_fields=['status', 'updated_at'])
            release_order_reservations(payment.order)
            License.objects.filter(order=payment.order, status='assigned').update(status='revoked')
            owner = payment.user
            target = f'order #{payment.order_id}'
        else:
            purchase = refund.soft_purchase
            if purchase is None or (payment is not None and payment.soft_purchase_id != purchase.pk):
                messages.error(request, 'The software payment record is missing; the refund was not changed.')
                return redirect('dashboard:admin_refunds')
            purchase.is_paid = False
            purchase.payment_status = 'refunded'
            purchase.order_status = 'cancelled'
            purchase.license_delivery_status = 'pending'
            purchase.license_key_hash = ''
            purchase.save(update_fields=[
                'is_paid', 'payment_status', 'order_status',
                'license_delivery_status', 'license_key_hash',
            ])
            if payment:
                payment.status = 'refunded'
                payment.save(update_fields=['status', 'updated_at'])
            License.objects.filter(soft_purchase=purchase).update(status='revoked', soft_purchase=None)
            activation = LicenseActivation.objects.filter(purchase=purchase).first()
            if activation:
                activation.is_blocked = True
                activation.save(update_fields=['is_blocked', 'updated_at'])
            owner = purchase.buyer
            target = purchase.product.title
        refund.status = 'refunded'
        refund.refund_reference = refund_reference
        refund.admin_note = admin_note
        refund.save(update_fields=['status', 'refund_reference', 'admin_note', 'updated_at'])
        Notification.objects.create(user=owner, message=f'The refund for {target} is complete.')
        _log(request, 'refund_status', str(refund.pk), f'manual bKash refund confirmed: {refund.refund_reference}')
        messages.success(request, 'Manual refund recorded. Related license access has been revoked.')
    else:
        messages.error(request, 'Invalid refund transition. Approve a pending request to submit it, then verify the provider response.')
    return redirect('dashboard:admin_refunds')


@login_required
def customer_chat(request):
    from dashboard.models import DirectMessage
    from django.http import JsonResponse
    if request.user.role != 'seller':
        return redirect('dashboard:home')
    admin_user = User.objects.filter(role=User.ROLE_ADMIN, is_staff=True).first()
    if not admin_user:
        return render(request, 'dashboard/customer_chat.html', {'no_admin': True})
    if request.method == 'POST':
        text = request.POST.get('text', '').strip()[:1000]
        if text:
            DirectMessage.objects.create(sender=request.user, receiver=admin_user, text=text)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'ok': True})
        return redirect('dashboard:customer_chat')
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        since_id = request.GET.get('since', 0)
        msgs = DirectMessage.objects.filter(
            Q(sender=request.user, receiver__role=User.ROLE_ADMIN) |
            Q(sender__role=User.ROLE_ADMIN, receiver=request.user),
            id__gt=since_id
        ).values('id', 'sender_id', 'text', 'created_at', 'is_read')
        DirectMessage.objects.filter(sender__role=User.ROLE_ADMIN, receiver=request.user, is_read=False).update(is_read=True)
        return JsonResponse({'messages': [
            {'id': m['id'], 'mine': m['sender_id'] == request.user.id,
             'text': m['text'], 'time': m['created_at'].strftime('%H:%M')}
            for m in msgs
        ]})
    messages_qs = list(DirectMessage.objects.filter(
        Q(sender=request.user, receiver__role=User.ROLE_ADMIN) |
        Q(sender__role=User.ROLE_ADMIN, receiver=request.user)
    ).order_by('created_at'))
    DirectMessage.objects.filter(sender__role=User.ROLE_ADMIN, receiver=request.user, is_read=False).update(is_read=True)
    last_msg_id = messages_qs[-1].id if messages_qs else 0
    return render(request, 'dashboard/customer_chat.html', {
        'chat_messages': messages_qs, 'admin_user': admin_user, 'last_msg_id': last_msg_id,
    })


@admin_required
def admin_direct_messages(request):
    from dashboard.models import DirectMessage
    from django.http import JsonResponse
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' and request.GET.get('format') == 'count':
        count = DirectMessage.objects.filter(receiver__role=User.ROLE_ADMIN, is_read=False).count()
        return JsonResponse({'count': count})
    user_id = request.GET.get('user')
    chat_user = None
    if user_id:
        chat_user = get_object_or_404(User, pk=user_id)
        if request.method == 'POST':
            text = request.POST.get('text', '').strip()[:1000]
            if text:
                DirectMessage.objects.create(sender=request.user, receiver=chat_user, text=text)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': True})
            return redirect(f"{request.path}?user={user_id}")
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            since_id = request.GET.get('since', 0)
            msgs = DirectMessage.objects.filter(
                Q(sender=chat_user, receiver__role=User.ROLE_ADMIN) |
                Q(sender__role=User.ROLE_ADMIN, receiver=chat_user),
                id__gt=since_id
            ).values('id', 'sender_id', 'sender__role', 'text', 'created_at')
            DirectMessage.objects.filter(sender=chat_user, receiver__role=User.ROLE_ADMIN, is_read=False).update(is_read=True)
            return JsonResponse({'messages': [
                {'id': m['id'], 'mine': m['sender_id'] == request.user.id,
                 'admin': m['sender__role'] == User.ROLE_ADMIN,
                 'text': m['text'], 'time': m['created_at'].strftime('%H:%M')}
                for m in msgs
            ]})
        msgs = list(DirectMessage.objects.filter(
            Q(sender=chat_user, receiver__role=User.ROLE_ADMIN) |
            Q(sender__role=User.ROLE_ADMIN, receiver=chat_user)
        ).order_by('created_at'))
        DirectMessage.objects.filter(sender=chat_user, receiver__role=User.ROLE_ADMIN, is_read=False).update(is_read=True)
        last_msg_id = msgs[-1].id if msgs else 0
        return render(request, 'dashboard/admin/direct_messages.html', {
            'chat_user': chat_user, 'chat_messages': msgs, 'detail': True, 'last_msg_id': last_msg_id,
        })
    # List all users who messaged admin
    sender_ids = DirectMessage.objects.filter(
        receiver=request.user
    ).values_list('sender_id', flat=True).distinct()
    users = User.objects.filter(pk__in=sender_ids).exclude(pk=request.user.pk).annotate(
        unread=Count('sent_messages', filter=Q(sent_messages__receiver=request.user, sent_messages__is_read=False))
    )
    return render(request, 'dashboard/admin/direct_messages.html', {
        'users': users, 'detail': False,
    })


@admin_required
def admin_chat_history(request):
    from dashboard.models import ChatMessage
    from django.db.models import Max, Count
    q = request.GET.get('q', '').strip()
    user_id = request.GET.get('user')
    session_key = request.GET.get('session')

    # Show single user/guest conversation
    if user_id or session_key:
        if user_id:
            qs = ChatMessage.objects.filter(user_id=user_id).order_by('created_at')
            from accounts.models import User
            chat_user = User.objects.filter(pk=user_id).first()
        else:
            qs = ChatMessage.objects.filter(user__isnull=True, session_key=session_key).order_by('created_at')
            chat_user = None
        return render(request, 'dashboard/admin/chat_history.html', {
            'messages': qs, 'q': q, 'chat_user': chat_user, 'detail_view': True,
        })

    # Show grouped list by user/session
    from django.db.models.functions import Coalesce
    user_chats = (
        ChatMessage.objects.filter(user__isnull=False)
        .values('user__id', 'user__email', 'user__full_name')
        .annotate(last_msg=Max('created_at'), msg_count=Count('id'))
        .order_by('-last_msg')
    )
    if q:
        user_chats = user_chats.filter(Q(user__email__icontains=q) | Q(text__icontains=q))

    guest_chats = (
        ChatMessage.objects.filter(user__isnull=True)
        .exclude(session_key='')
        .values('session_key')
        .annotate(last_msg=Max('created_at'), msg_count=Count('id'))
        .order_by('-last_msg')[:20]
    )
    page = Paginator(user_chats, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/chat_history.html', {
        'user_chats': page, 'page_obj': page, 'guest_chats': guest_chats, 'q': q, 'detail_view': False,
    })


@admin_required
def admin_tickets(request):
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' and request.GET.get('format') == 'count':
        from django.http import JsonResponse
        count = SupportTicket.objects.filter(status__in=['open', 'in_progress']).count()
        return JsonResponse({'count': count})
    qs = SupportTicket.objects.select_related('user', 'catalog_product', 'soft_product').order_by('-created_at')
    status = request.GET.get('status', '')
    sender_role = request.GET.get('role', '')
    q = request.GET.get('q', '').strip()
    if status:
        qs = qs.filter(status=status)
    if sender_role in {'customer', 'seller'}:
        qs = qs.filter(submitted_role=sender_role)
    if q:
        qs = qs.filter(Q(subject__icontains=q) | Q(user__email__icontains=q) | Q(message__icontains=q) | Q(catalog_product__title__icontains=q) | Q(soft_product__title__icontains=q))
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/tickets.html', {'tickets': page, 'page_obj': page, 'status': status, 'role': sender_role, 'q': q})


@admin_required
@require_POST
def admin_ticket_action(request, ticket_id):
    ticket = get_object_or_404(SupportTicket, pk=ticket_id)
    status = request.POST.get('status')
    allowed = {choice[0] for choice in SupportTicket.STATUS_CHOICES}
    if status in allowed:
        previous_reply = ticket.admin_reply
        ticket.status = status
        ticket.admin_reply = request.POST.get('admin_reply', '').strip()[:10000]
        ticket.save(update_fields=['status', 'admin_reply', 'updated_at'])
        if ticket.user_id and ticket.admin_reply and ticket.admin_reply != previous_reply:
            Notification.objects.create(user=ticket.user, message=f'Support reply for "{ticket.subject}": {ticket.admin_reply}')
        _log(request, 'ticket_status', str(ticket.pk), status)
        messages.success(request, 'Support ticket updated.')
    return redirect('dashboard:admin_tickets')


# ══════════════════════════════════════════
#  LICENSE & OTP MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_licenses(request):
    status = request.GET.get('status', '')
    q = request.GET.get('q', '').strip()
    qs = License.objects.select_related('product', 'soft_product', 'owner', 'order').order_by('-issued_at')
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(key_preview__icontains=q) | Q(owner__email__icontains=q) | Q(product__title__icontains=q))
    now = timezone.now()
    activations = LicenseActivation.objects.select_related('purchase__buyer', 'purchase__product').order_by('-created_at')[:50]
    soft_licenses = SoftProductPurchase.objects.filter(is_paid=True).select_related(
        'buyer', 'product', 'activation'
    ).order_by('-created_at')
    if status == 'assigned':
        soft_licenses = soft_licenses.filter(activation__isnull=True)
    elif status == 'expired':
        soft_licenses = soft_licenses.filter(activation__expires_at__lte=now)
    elif status:
        soft_licenses = soft_licenses.none()
    if q:
        soft_licenses = soft_licenses.filter(
            Q(buyer__email__icontains=q) | Q(product__title__icontains=q)
        )
    otps_qs = OTP.objects.select_related('user').order_by('-created_at')
    if q:
        otps_qs = otps_qs.filter(user__email__icontains=q)
    otps = otps_qs[:30]
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/licenses.html', {
        'licenses': page, 'page_obj': page, 'status': status, 'q': q,
        'activations': activations, 'soft_licenses': soft_licenses[:100], 'otps': otps,
        'now': now, 'license_statuses': License.STATUS_CHOICES,
    })


@transaction.atomic
@admin_required
@require_POST
def admin_license_action(request, license_id):
    lic = get_object_or_404(License.objects.select_for_update().select_related('product', 'soft_product'), id=license_id)
    action = request.POST.get('action')
    if action == 'block':
        lic.status = 'revoked'
        lic.revoked_by = request.user
        lic.revoked_at = timezone.now()
        lic.save(update_fields=['status', 'revoked_by', 'revoked_at', 'updated_at'])
        product_title = lic.product.title if lic.product_id else (lic.soft_product.title if lic.soft_product_id else 'Unknown product')
        _log(request, 'license_block', lic.key_preview, f'product: {product_title}')
        messages.success(request, 'License revoked.')
    elif action == 'unblock' and lic.status == 'revoked':
        lic.status = 'assigned' if lic.owner_id else 'available'
        lic.revoked_by = None
        lic.revoked_at = None
        lic.save(update_fields=['status', 'revoked_by', 'revoked_at', 'updated_at'])
        _log(request, 'license_block', lic.key_preview, 'license restored')
        messages.success(request, 'License restored.')
    return redirect('dashboard:admin_licenses')


@admin_required
@require_POST
def admin_activation_action(request, activation_id):
    activation = get_object_or_404(LicenseActivation.objects.select_related('purchase'), pk=activation_id)
    action = request.POST.get('action')
    if action in {'block', 'unblock'}:
        activation.is_blocked = action == 'block'
        activation.save(update_fields=['is_blocked', 'updated_at'])
        _log(request, 'license_block', str(activation.pk), f'device activation {action}')
        messages.success(request, 'Device activation blocked.' if action == 'block' else 'Device activation unblocked.')
    return redirect('dashboard:admin_licenses')


@admin_required
@require_POST
def admin_soft_license_action(request, purchase_id):
    purchase = get_object_or_404(SoftProductPurchase, pk=purchase_id, is_paid=True)
    activation, _ = LicenseActivation.objects.get_or_create(purchase=purchase)
    action = request.POST.get('action')
    if action in {'block', 'unblock'}:
        activation.is_blocked = action == 'block'
        activation.save(update_fields=['is_blocked', 'updated_at'])
        _log(request, 'license_block', str(purchase.pk), f'software license {action}: {purchase.product.title}')
        messages.success(request, f'Software license {action}ed.')
    return redirect('dashboard:admin_licenses')


# ══════════════════════════════════════════
#  CATEGORY MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_categories(request):
    categories = Category.objects.annotate(
        product_count=Count('products', distinct=True),
        soft_count=Count('soft_products', distinct=True),
    ).order_by('name')
    return render(request, 'dashboard/admin/categories.html', {'categories': categories, 'parent_categories': Category.objects.filter(parent__isnull=True).order_by('name')})


@admin_required
@require_POST
def admin_category_add(request):
    name = request.POST.get('name', '').strip()[:100]
    description = request.POST.get('description', '').strip()
    icon = request.POST.get('icon', '').strip()[:50]
    parent_id = request.POST.get('parent') or None
    is_active = request.POST.get('is_active') == 'on'
    if name:
        cat = Category.objects.create(name=name, description=description, icon=icon, parent_id=parent_id, is_active=is_active)
        _log(request, 'category_add', cat.name)
        messages.success(request, f'Category "{cat.name}" created.')
    else:
        messages.error(request, 'Category name is required.')
    return redirect('dashboard:admin_categories')


@admin_required
@require_POST
def admin_category_edit(request, category_id):
    cat = get_object_or_404(Category, id=category_id)
    cat.name = request.POST.get('name', cat.name).strip()[:100]
    cat.description = request.POST.get('description', cat.description).strip()
    cat.icon = request.POST.get('icon', cat.icon).strip()[:50]
    cat.parent_id = request.POST.get('parent') or None
    cat.is_active = request.POST.get('is_active') == 'on'
    cat.save()
    _log(request, 'category_edit', cat.name)
    messages.success(request, f'Category "{cat.name}" updated.')
    return redirect('dashboard:admin_categories')


@admin_required
@require_POST
def admin_category_delete(request, category_id):
    cat = get_object_or_404(Category, id=category_id)
    name = cat.name
    if cat.products.exists() or cat.soft_products.exists():
        cat.is_active = False
        cat.save(update_fields=['is_active'])
        _log(request, 'category_edit', name, 'deactivated because products still reference it')
        messages.warning(request, 'Category is in use, so it was deactivated instead of deleting its products.')
        return redirect('dashboard:admin_categories')
    cat.delete()
    _log(request, 'category_delete', name)
    messages.success(request, f'Category "{name}" deleted.')
    return redirect('dashboard:admin_categories')


# ══════════════════════════════════════════
#  REVIEW MANAGEMENT
# ══════════════════════════════════════════
@admin_required
def admin_reviews(request):
    q = request.GET.get('q', '').strip()
    rtype = request.GET.get('type', 'catalog')
    reported = request.GET.get('reported', '')
    if rtype == 'soft':
        qs = SoftProductReview.objects.select_related('product', 'user').order_by('-created_at')
        if q:
            qs = qs.filter(Q(product__title__icontains=q) | Q(user__email__icontains=q))
        if reported == 'yes':
            qs = qs.filter(is_reported=True)
    else:
        qs = Review.objects.select_related('product', 'user').order_by('-created_at')
        if q:
            qs = qs.filter(Q(product__title__icontains=q) | Q(user__email__icontains=q))
        if reported == 'yes':
            qs = qs.filter(is_reported=True)
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/admin/reviews.html', {
        'reviews': page, 'page_obj': page, 'q': q, 'rtype': rtype, 'reported': reported,
    })


@admin_required
@require_POST
def admin_review_delete(request, review_id):
    rtype = request.POST.get('type', 'catalog')
    if rtype == 'soft':
        review = get_object_or_404(SoftProductReview, id=review_id)
    else:
        review = get_object_or_404(Review, id=review_id)
    info = f'{review.user.email} on {review.product.title}'
    product = review.product
    review.delete()
    summary = product.reviews.aggregate(average=Avg('rating'), total=Count('id'))
    product.rating = summary['average'] or 0
    product.rating_count = summary['total']
    product.save(update_fields=['rating', 'rating_count', 'updated_at'])
    _log(request, 'review_delete', info)
    messages.success(request, 'Review deleted.')
    return redirect(f'/admin-panel/reviews/?type={rtype}')


@admin_required
@require_POST
def admin_review_report_action(request, review_id):
    rtype = request.POST.get('type', 'catalog')
    model = SoftProductReview if rtype == 'soft' else Review
    review = get_object_or_404(model, pk=review_id)
    review.is_reported = False
    review.report_reason = ''
    review.save(update_fields=['is_reported', 'report_reason'])
    _log(request, 'review_unreport', str(review.pk), 'report cleared')
    messages.success(request, 'Review report cleared.')
    return redirect('dashboard:admin_reviews')


# ══════════════════════════════════════════
#  REPORTS & ANALYTICS
# ══════════════════════════════════════════
@admin_required
def admin_reports(request):
    now = timezone.now()

    top_soft = (
        SoftProduct.objects.annotate(sales=Count('purchases', filter=Q(purchases__is_paid=True)))
        .order_by('-sales')[:10]
    )
    top_catalog = (
        Product.objects.annotate(sales=Count('order_items', filter=Q(order_items__order__status__in=['paid', 'confirmed', 'completed'], order_items__order__payment__status__in=['approved', 'paid'])))
        .order_by('-sales')[:10]
    )
    seller_totals = {}
    for row in SoftProductPurchase.objects.filter(is_paid=True).values('product__seller_id', 'product__seller__email').annotate(revenue=Sum('amount_paid')):
        seller_totals[row['product__seller_id']] = {'email': row['product__seller__email'], 'revenue': row['revenue'] or Decimal('0.00')}
    for row in OrderItem.objects.filter(order__status__in=['paid', 'confirmed', 'completed'], order__payment__status__in=['approved', 'paid'], product__seller__isnull=False).values('product__seller_id', 'product__seller__email').annotate(revenue=Sum(ExpressionWrapper(F('unit_price') * F('quantity'), output_field=DecimalField(max_digits=12, decimal_places=2)))):
        seller = seller_totals.setdefault(row['product__seller_id'], {'email': row['product__seller__email'], 'revenue': Decimal('0.00')})
        seller['revenue'] += row['revenue'] or Decimal('0.00')
    top_sellers = sorted(seller_totals.values(), key=lambda row: row['revenue'], reverse=True)[:10]
    popular_categories = list(Category.objects.annotate(
        catalog_sales=Count('products__order_items', filter=Q(products__order_items__order__status__in=['paid', 'confirmed', 'completed'], products__order_items__order__payment__status__in=['approved', 'paid']), distinct=True),
        software_sales=Count('soft_products__purchases', filter=Q(soft_products__purchases__is_paid=True), distinct=True),
    ).annotate(total_sales=F('catalog_sales') + F('software_sales')).order_by('-total_sales', 'name')[:10])
    first_day = (now - timedelta(days=29)).date()
    registration_counts = {
        row['day']: row['total']
        for row in User.objects.filter(role='customer', date_joined__date__gte=first_day)
        .annotate(day=TruncDate('date_joined')).values('day').annotate(total=Count('id'))
    }
    reg_days = [
        {'date': str(first_day + timedelta(days=offset)), 'count': registration_counts.get(first_day + timedelta(days=offset), 0)}
        for offset in range(30)
    ]

    period = request.GET.get('period', 'daily')
    from django.db.models.functions import TruncWeek, TruncMonth, TruncYear
    trunc = {'daily': TruncDate, 'weekly': TruncWeek, 'monthly': TruncMonth, 'yearly': TruncYear}.get(period, TruncDate)
    catalog_series = Payment.objects.filter(status__in=['paid', 'approved'], order__isnull=False).annotate(bucket=trunc('created_at')).values('bucket').annotate(total=Sum('amount')).order_by('bucket')
    soft_series = SoftProductPurchase.objects.filter(is_paid=True).annotate(bucket=trunc('created_at')).values('bucket').annotate(total=Sum('amount_paid')).order_by('bucket')
    series_json = json.dumps(
        [{'date': row['bucket'].strftime('%Y-%m-%d'), 'value': float(row['total'] or 0), 'type': 'Catalog'} for row in catalog_series]
        + [{'date': row['bucket'].strftime('%Y-%m-%d'), 'value': float(row['total'] or 0), 'type': 'Software'} for row in soft_series]
    )
    return render(request, 'dashboard/admin/reports.html', {
        'top_soft': top_soft, 'top_catalog': top_catalog,
        'top_sellers': top_sellers, 'reg_days': reg_days, 'period': period,
        'popular_categories': popular_categories,
        'catalog_series': catalog_series, 'soft_series': soft_series,
        'series_json': series_json,
        'period_labels': {'daily': 'Daily', 'weekly': 'Weekly', 'monthly': 'Monthly', 'yearly': 'Yearly'},
    })


# ══════════════════════════════════════════
#  SITE SETTINGS
# ══════════════════════════════════════════
@admin_required
def admin_settings(request):
    site = SiteSettings.get()
    if request.method == 'POST':
        site.site_name = request.POST.get('site_name', site.site_name).strip()[:100]
        site.tagline = request.POST.get('tagline', '').strip()[:200]
        site.homepage_headline = request.POST.get('homepage_headline', '').strip()[:200]
        site.homepage_subheadline = request.POST.get('homepage_subheadline', '').strip()[:2000]
        site.about_us = request.POST.get('about_us', '').strip()[:10000]
        site.contact_email = request.POST.get('contact_email', '').strip()[:254]
        site.contact_phone = request.POST.get('contact_phone', '').strip()[:30]
        site.contact_address = request.POST.get('contact_address', '').strip()
        site.terms_and_conditions = request.POST.get('terms_and_conditions', '').strip()
        site.privacy_policy = request.POST.get('privacy_policy', '').strip()
        site.bkash_receiving_number = request.POST.get('bkash_receiving_number', '').strip()[:20]
        if site.bkash_receiving_number and not re.fullmatch(r'01[3-9]\d{8}', site.bkash_receiving_number):
            messages.error(request, 'Enter a valid 11-digit Bangladesh bKash receiving number.')
            return render(request, 'dashboard/admin/settings.html', {'site': site}, status=400)
        account_type = request.POST.get('bkash_account_type', 'personal')
        if account_type not in {'personal', 'merchant'}:
            messages.error(request, 'Choose a valid bKash account type.')
            return render(request, 'dashboard/admin/settings.html', {'site': site}, status=400)
        site.bkash_account_type = account_type
        site.bkash_payment_instructions = request.POST.get('bkash_payment_instructions', '').strip()[:5000]
        site.bkash_payment_enabled = request.POST.get('bkash_payment_enabled') == 'on'
        try:
            commission = Decimal(request.POST.get('seller_commission_percent', str(site.seller_commission_percent)))
            if not commission.is_finite() or commission < 0 or commission > 100:
                raise InvalidOperation
        except (InvalidOperation, TypeError, ValueError):
            messages.error(request, 'Seller commission must be between 0 and 100 percent.')
            return render(request, 'dashboard/admin/settings.html', {'site': site}, status=400)
        site.seller_commission_percent = commission
        if 'logo' in request.FILES:
            site.logo = request.FILES['logo']
        if 'banner' in request.FILES:
            site.banner = request.FILES['banner']
        site.save()
        _log(request, 'settings_update', 'SiteSettings')
        messages.success(request, 'Site settings updated.')
        return redirect('dashboard:admin_settings')
    return render(request, 'dashboard/admin/settings.html', {'site': site})


# ══════════════════════════════════════════
#  ACTIVITY LOG
# ══════════════════════════════════════════
@admin_required
def admin_activity_log(request):
    qs = AdminActivityLog.objects.select_related('admin').order_by('-created_at')
    action = request.GET.get('action', '')
    if action:
        qs = qs.filter(action=action)
    paginator = Paginator(qs, 30)
    requested_page = request.GET.get('page', 1)
    page = paginator.get_page(request.GET.get('page', 1))
    try:
        if int(requested_page) < 1:
            page = paginator.page(1)
    except (TypeError, ValueError):
        pass  # get_page() already maps invalid values to the first page.
    previous_page = page.number - 1 if page.has_previous() else None
    next_page = page.number + 1 if page.has_next() else None
    return render(request, 'dashboard/admin/activity_log.html', {
        'logs': page, 'page_obj': page, 'action': action,
        'previous_page': previous_page, 'next_page': next_page,
        'action_choices': AdminActivityLog.ACTION_CHOICES,
    })


@admin_required
def admin_security_events(request):
    qs = SecurityEvent.objects.select_related('user').order_by('-created_at')
    event = request.GET.get('event', '')
    q = request.GET.get('q', '').strip()[:100]
    if event in {value for value, _label in SecurityEvent.EVENT_CHOICES}:
        qs = qs.filter(event=event)
    if q:
        qs = qs.filter(Q(email__icontains=q) | Q(ip_address__icontains=q))
    page = Paginator(qs, 40).get_page(request.GET.get('page'))
    activity_qs = UserActivityLog.objects.select_related('user')
    role = request.GET.get('role', '')
    action = request.GET.get('action', '').strip()
    if role in {'customer', 'seller'}:
        activity_qs = activity_qs.filter(role=role)
    if action:
        activity_qs = activity_qs.filter(action=action)
    if q:
        activity_qs = activity_qs.filter(Q(target__icontains=q) | Q(user__email__icontains=q))
    user_activity = Paginator(activity_qs, 40).get_page(request.GET.get('activity_page'))
    return render(request, 'dashboard/admin/security_events.html', {
        'events': page, 'page_obj': page, 'event': event, 'q': q,
        'event_choices': SecurityEvent.EVENT_CHOICES,
        'user_activity': user_activity, 'activity_page_obj': user_activity,
        'role': role, 'action': action,
    })


# ══════════════════════════════════════════
#  NOTIFY (existing, kept)
# ══════════════════════════════════════════
@admin_required
def admin_notify_all(request):
    if request.method == 'POST':
        msg = request.POST.get('message', '').strip()[:500]
        role = request.POST.get('role', '')
        if msg:
            users = User.objects.filter(account_status='active')
            if role:
                users = users.filter(role=role)
            Notification.objects.bulk_create([Notification(user=u, message=msg) for u in users])
            _log(request, 'notification_sent', role or 'all', msg[:100])
            messages.success(request, f'Notification sent to {users.count()} users.')
        return redirect('dashboard:admin_overview')
    return render(request, 'dashboard/admin/notify.html')
