from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from catalog.models import Product

from .forms import SellerPaymentSettingsForm, SellerProductForm
from .models import SellerProfile
from dashboard.activity import log_user_activity
from notifications.services import notify_admins_product_pending


def seller_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if request.user.role != 'seller' and not request.user.is_staff:
            return HttpResponseForbidden('Seller access is required.')
        if request.user.role == 'seller' and request.user.account_status != 'active':
            return HttpResponseForbidden('Seller account approval is required.')
        return view(request, *args, **kwargs)
    return wrapped


@seller_required
def product_list(request):
    SellerProfile.objects.get_or_create(
        user=request.user,
        defaults={'business_name': request.user.full_name or request.user.email, 'store_name': request.user.full_name or request.user.email},
    )
    products = Product.objects.filter(seller=request.user).select_related('category')
    return render(request, 'sellers/products.html', {'products': products})


@seller_required
def product_create(request):
    form = SellerProductForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        product = form.save(commit=False)
        product.seller = request.user
        product.status = 'pending'
        product.save()
        notify_admins_product_pending(product, 'catalog')
        log_user_activity(request.user, 'product_create', product.title, request)
        messages.success(request, 'Product uploaded successfully.')
        return redirect('sellers:products')
    return render(request, 'sellers/product_form.html', {'form': form, 'heading': 'Upload Product'})


@seller_required
def product_edit(request, product_id):
    product = get_object_or_404(Product, id=product_id, seller=request.user)
    form = SellerProductForm(request.POST or None, request.FILES or None, instance=product)
    if request.method == 'POST' and form.is_valid():
        product = form.save(commit=False)
        product.status = 'pending'
        product.save()
        notify_admins_product_pending(product, 'catalog')
        log_user_activity(request.user, 'product_edit', product.title, request)
        messages.success(request, 'Product updated successfully.')
        return redirect('sellers:products')
    return render(request, 'sellers/product_form.html', {'form': form, 'heading': 'Edit Product'})


@seller_required
@require_POST
def product_archive(request, product_id):
    product = get_object_or_404(Product, id=product_id, seller=request.user)
    product.status = 'archived'
    product.save(update_fields=['status', 'updated_at'])
    log_user_activity(request.user, 'product_archive', product.title, request)
    messages.info(request, 'Product removed from the store. Order records were kept safely.')
    return redirect('sellers:products')


@seller_required
def payment_settings(request):
    profile, _ = SellerProfile.objects.get_or_create(
        user=request.user,
        defaults={'business_name': request.user.full_name or request.user.email, 'store_name': request.user.full_name or request.user.email},
    )
    form = SellerPaymentSettingsForm(request.POST or None, instance=profile)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Your manual payment methods were saved.')
        return redirect('sellers:payment_settings')
    return render(request, 'sellers/payment_settings.html', {'form': form})
