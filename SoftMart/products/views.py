import mimetypes
import logging
import uuid
import hashlib
import json
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.core.cache import cache
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Avg, Case, Count, DecimalField, F, Q, When
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from catalog.models import Category, Wishlist
from .forms import SoftProductFeatureFormSet, SoftProductForm, SoftProductReviewForm
from .models import SoftProduct, SoftProductPurchase, SoftProductReview
from .ai_services import analyze_review_sentiment, personalize_queryset
from otp.models import OTP
from otp.services import consume_otp
from notifications.services import notify_admins_product_pending

logger = logging.getLogger(__name__)


def _device_fingerprint_hash(value):
    if not isinstance(value, str) or not 8 <= len(value.strip()) <= 512:
        return ''
    return hashlib.sha256(value.strip().encode('utf-8')).hexdigest()


def _license_expiration(purchase, now=None):
    from catalog.models import License
    now = now or timezone.now()
    license_item = License.objects.filter(soft_purchase=purchase).first()
    if license_item and license_item.expires_at:
        return license_item.expires_at
    product = purchase.product
    if product.license_validity == 'lifetime':
        return None
    days = {'30': 30, '90': 90, '180': 180, '365': 365}.get(product.license_validity)
    if product.license_validity == 'custom':
        days = product.license_custom_validity_days
    return now + timedelta(days=days or product.duration_days or 365)


def _renew_license_expiration(purchase, now=None):
    """Extend an expired, non-revoked inventory license for its existing device."""
    from catalog.models import License
    now = now or timezone.now()
    license_item = License.objects.select_for_update().filter(soft_purchase=purchase).first()
    if license_item:
        if license_item.status not in {'assigned', 'used', 'expired'} or license_item.revoked_at:
            return None
        license_item.status = 'assigned'
        license_item.valid_from = now
        license_item.expires_at = now + timedelta(days=license_item.validity_days or 365)
        license_item.save(update_fields=['status', 'valid_from', 'expires_at', 'updated_at'])
        return license_item.expires_at
    return _license_expiration(purchase, now)


def _send_license_otp(user, activation, purpose):
    now = timezone.now()
    if OTP.objects.filter(activation=activation, purpose=purpose, created_at__gte=now - timedelta(minutes=1)).exists():
        return None, 'Please wait one minute before requesting another license code.'
    code = OTP.generate_code()
    product_name = activation.purchase.product.title
    if purpose == 'device_renewal':
        subject = f'Renew your {product_name} license'
        intro = 'Enter this code to renew your license for one year on its authorized device.'
    else:
        subject = f'Authorize your {product_name} device'
        intro = 'Enter this code to authorize this device for your purchased software license.'
    OTP.objects.filter(activation=activation, is_used=False).update(is_used=True)
    otp = OTP.objects.create(
        user=user, activation=activation, purpose=purpose, code=make_password(code),
        expires_at=now + timedelta(minutes=5),
    )
    try:
        sent_count = EmailMultiAlternatives(
            subject=subject,
            body=f'{intro}\n\nYour verification code is {code}. It expires in 5 minutes. Do not share this code.',
            from_email=None,
            to=[user.email],
        ).send(fail_silently=False)
    except Exception:
        logger.exception('License OTP email delivery failed')
        OTP.objects.filter(pk=otp.pk, is_used=False).update(is_used=True)
        return None, 'We could not send the verification email. Please try again later.'
    if sent_count != 1:
        logger.error('License OTP email backend did not confirm delivery')
        OTP.objects.filter(pk=otp.pk, is_used=False).update(is_used=True)
        return None, 'We could not send the verification email. Please try again later.'
    return otp, None


# ---------- helpers ----------

def seller_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if request.user.role != 'seller' and not request.user.is_staff:
            return HttpResponseForbidden('Seller access required.')
        if request.user.role == 'seller' and request.user.account_status != 'active':
            return HttpResponseForbidden('Seller account approval is required.')
        return view(request, *args, **kwargs)
    return wrapped


# ---------- public views ----------

def product_list(request):
    products = SoftProduct.objects.filter(status='published').exclude(
        category__slug__in=['demo-category', 'demo-utilities']
    ).select_related('category').annotate(
        effective_price=Case(
            When(discount_price__gt=0, then=F('discount_price')),
            default=F('price'),
            output_field=DecimalField(max_digits=10, decimal_places=2),
        )
    )
    q = request.GET.get('q', '').strip()[:100]
    category_slug = request.GET.get('category', '').strip()
    if q:
        from django.db.models import Q
        products = products.filter(Q(title__icontains=q) | Q(short_description__icontains=q) | Q(description__icontains=q) | Q(category__name__icontains=q))
    if category_slug:
        products = products.filter(category__slug=category_slug)
    min_price = request.GET.get('min_price', '').strip()
    max_price = request.GET.get('max_price', '').strip()
    sort = request.GET.get('sort', 'recommended')
    try:
        value = Decimal(min_price) if min_price else None
        if value is not None and value.is_finite() and value >= 0:
            products = products.filter(effective_price__gte=value)
    except InvalidOperation:
        min_price = ''
    try:
        value = Decimal(max_price) if max_price else None
        if value is not None and value.is_finite() and value >= 0:
            products = products.filter(effective_price__lte=value)
    except InvalidOperation:
        max_price = ''
    ordering = {'newest': '-created_at', 'price_low': 'effective_price', 'price_high': '-effective_price', 'rating': '-rating'}
    if sort not in ordering and sort != 'recommended':
        sort = 'recommended'
    if sort == 'recommended':
        products = personalize_queryset(products, request.user)
    else:
        products = products.order_by(ordering.get(sort, '-created_at'))
    query_params = request.GET.copy()
    query_params.pop('page', None)
    page = Paginator(products, 24).get_page(request.GET.get('page'))
    categories = Category.objects.filter(is_active=True).exclude(
        slug__in=['demo-category', 'demo-utilities']
    )
    return render(request, 'products/product_list.html', {
        'products': page.object_list, 'page_obj': page, 'query_string': query_params.urlencode(),
        'q': q,
        'categories': categories,
        'active_category': category_slug,
        'min_price': min_price, 'max_price': max_price,
        'sort': sort,
    })


def product_detail(request, slug):
    visible_products = Q(status='published')
    if request.user.is_authenticated:
        visible_products |= Q(purchases__buyer=request.user, purchases__is_paid=True) | Q(seller=request.user)
    product = get_object_or_404(
        SoftProduct.objects.filter(visible_products).exclude(
            category__slug__in=['demo-category', 'demo-utilities']
        ).distinct(), slug=slug
    )
    purchase = SoftProductPurchase.objects.filter(
        buyer=request.user, product=product,
    ).first() if request.user.is_authenticated else None
    payment_submitted = False
    purchase_payment = None
    if purchase:
        from payments.models import Payment
        purchase_payment = Payment.objects.filter(soft_purchase=purchase).first()
        payment_submitted = bool(purchase_payment and purchase_payment.submitted_at)
        purchase.order_action_history = purchase.order_actions.select_related('actor').all()
    has_paid_purchase = bool(purchase and purchase.is_paid)
    already_purchased = bool(
        has_paid_purchase and purchase.order_status in {'confirmed', 'completed'}
    )
    existing_review = None
    if request.user.is_authenticated and already_purchased:
        existing_review = SoftProductReview.objects.filter(product=product, user=request.user).first()
    activation = None
    license_key_display = ''
    if already_purchased and purchase and product.requires_license_key:
        from .models import LicenseActivation
        activation = LicenseActivation.objects.filter(purchase=purchase).first()
        if purchase.license_delivery_status == 'delivered' and not hasattr(purchase, 'license_record'):
            # Older purchases used a deterministic SoftMart key before seller inventory existed.
            license_key_display = purchase._derived_license_key()
            current_hash = hashlib.sha256(license_key_display.encode('utf-8')).hexdigest()
            if purchase.license_key_hash != current_hash:
                purchase.license_key_hash = current_hash
                purchase.save(update_fields=['license_key_hash'])
        elif purchase.license_delivery_status == 'delivered':
            license_key_display = purchase.license_key_display
    reviews = list(product.reviews.select_related('user').order_by('-created_at')[:100])
    sentiment_counts = {'Positive': 0, 'Neutral': 0, 'Negative': 0}
    for review in reviews:
        if not review.sentiment_label:
            legacy_sentiment = analyze_review_sentiment(review.comment, use_gemini=False)
            review.sentiment_label = legacy_sentiment['label']
            review.sentiment_source = legacy_sentiment['source']
        sentiment_counts[review.sentiment_label] += 1
    return render(request, 'products/product_detail.html', {
        'product': product,
        'already_purchased': already_purchased,
        'purchase_needs_order_review': bool(purchase and purchase.order_status in {'pending', 'seller_confirmed', 'admin_confirmed'} and (purchase.is_paid or payment_submitted)),
        'purchase_closed': bool(purchase and purchase.order_status in {'rejected', 'cancelled'}),
        'purchase': purchase,
        'purchase_payment': purchase_payment,
        'license_key_display': license_key_display,
        'can_review': already_purchased,
        'existing_review': existing_review,
        'reviews': reviews,
        'sentiment_counts': sentiment_counts,
        'activation': activation,
        'authorized_device_count': len(set((activation.authorized_device_hashes or []) + ([activation.device_fingerprint_hash] if activation and activation.device_fingerprint_hash else []))) if activation else 0,
        'license_active': bool(activation and activation.is_active),
        'license_expired': bool(activation and activation.expires_at and activation.expires_at <= timezone.now()),
        'license_delivery_pending': bool(purchase and purchase.license_delivery_status == 'pending'),
        'is_wishlisted': request.user.is_authenticated and request.user.wishlist.filter(soft_product=product).exists(),
    })


@login_required
@require_POST
def wishlist_toggle(request, slug):
    product = get_object_or_404(SoftProduct, slug=slug, status='published')
    entry, created = Wishlist.objects.get_or_create(user=request.user, soft_product=product)
    if not created:
        entry.delete()
    from dashboard.activity import log_user_activity
    log_user_activity(request.user, 'wishlist_update', product.title, request)
    messages.success(request, 'Added to wishlist.' if created else 'Removed from wishlist.')
    return redirect('products:detail', slug=slug)


# ---------- purchase / payment ----------

@login_required
def buy_product(request, slug):
    product = get_object_or_404(SoftProduct, slug=slug, status='published')
    purchase, _ = SoftProductPurchase.objects.get_or_create(
        buyer=request.user,
        product=product,
        defaults={'amount_paid': product.get_price(), 'is_paid': False},
    )
    if purchase.is_paid:
        messages.info(request, 'You already purchased this product.')
        return redirect('products:detail', slug=product.slug)
    return render(request, 'products/payment.html', {'product': product, 'purchase': purchase})


@login_required
@require_POST
def activate_device(request, slug):
    from .models import LicenseActivation
    product = get_object_or_404(SoftProduct, slug=slug, status='published')
    purchase = get_object_or_404(SoftProductPurchase, buyer=request.user, product=product, is_paid=True, order_status__in=['confirmed', 'completed'])
    if not product.requires_license_key or not product.softmart_validation_enabled:
        messages.info(request, 'This purchase does not use SoftMart device activation.')
        return redirect('products:detail', slug=slug)
    if purchase.license_delivery_status != 'delivered':
        messages.info(request, 'Your license key is pending seller inventory.')
        return redirect('products:detail', slug=slug)
    raw_device_id = request.POST.get('device_id', '').strip()
    try:
        device_id = str(uuid.UUID(raw_device_id))
    except (ValueError, AttributeError):
        messages.error(request, 'Could not identify this browser. Enable browser storage and try again.')
        return redirect('products:detail', slug=slug)
    device_hash = hashlib.sha256(device_id.encode('utf-8')).hexdigest()
    activation, _ = LicenseActivation.objects.get_or_create(purchase=purchase)
    if activation.is_blocked:
        messages.error(request, 'This license activation was blocked by an administrator. Contact support.')
        return redirect('products:detail', slug=slug)
    allowed_devices = set(activation.authorized_device_hashes or [])
    if activation.device_fingerprint_hash:
        allowed_devices.add(activation.device_fingerprint_hash)
    if activation.is_active and device_hash in allowed_devices:
        expiry_text = activation.expires_at.strftime('%d %b %Y') if activation.expires_at else 'lifetime'
        messages.info(request, 'This device is already authorized until ' + expiry_text + '.')
        return redirect('products:detail', slug=slug)
    if device_hash not in allowed_devices and len(allowed_devices) >= product.license_activation_limit:
        messages.error(request, 'This license has reached its activation limit.')
        return redirect('products:detail', slug=slug)

    purpose = 'device_renewal' if device_hash in allowed_devices else 'device_activation'
    otp, error = _send_license_otp(request.user, activation, purpose)
    if error:
        messages.error(request, error)
        return redirect('products:detail', slug=slug)
    activation.pending_device_fingerprint_hash = device_hash
    activation.save(update_fields=['pending_device_fingerprint_hash', 'updated_at'])
    request.session['license_activation_id'] = activation.id
    request.session['license_otp_id'] = otp.id
    request.session['license_device_hash'] = device_hash
    request.session['license_otp_purpose'] = purpose
    messages.success(request, f'A verification code has been sent to {request.user.email}.')
    return redirect('products:verify_device_otp')


@login_required
def verify_device_otp(request):
    from .models import LicenseActivation
    activation_id = request.session.get('license_activation_id')
    otp_id = request.session.get('license_otp_id')
    device_hash = request.session.get('license_device_hash')
    purpose = request.session.get('license_otp_purpose')
    if not all((activation_id, otp_id, device_hash, purpose)):
        return redirect('products:list')
    activation = get_object_or_404(
        LicenseActivation.objects.select_related('purchase__product'),
        pk=activation_id, purchase__buyer=request.user, purchase__is_paid=True,
        purchase__order_status__in=['confirmed', 'completed'],
    )
    if request.method == 'POST':
        code = request.POST.get('code', '').strip()
        otp_error = None
        with transaction.atomic():
            activation = LicenseActivation.objects.select_for_update().select_related('purchase__product').get(pk=activation.pk)
            product = activation.purchase.product
            if activation.pending_device_fingerprint_hash != device_hash:
                messages.error(request, 'This device verification request is no longer valid.')
                return redirect('products:detail', slug=product.slug)
            authorized = set(activation.authorized_device_hashes or [])
            if activation.device_fingerprint_hash:
                authorized.add(activation.device_fingerprint_hash)
            if device_hash not in authorized and len(authorized) >= product.license_activation_limit:
                return redirect('products:detail', slug=product.slug)
            if purpose == 'device_renewal' and (
                device_hash not in authorized or (activation.expires_at and activation.expires_at > timezone.now())
            ):
                messages.error(request, 'This renewal request is no longer valid. Start again from the software page.')
                return redirect('products:detail', slug=product.slug)
            expiry = _renew_license_expiration(activation.purchase) if purpose == 'device_renewal' else None
            if purpose == 'device_renewal' and expiry is None:
                messages.error(request, 'This license was revoked and cannot be renewed.')
                return redirect('products:detail', slug=product.slug)

            _otp, otp_error = consume_otp(
                user=request.user, purpose=purpose, code=code, otp_id=otp_id, activation=activation,
            )
            if otp_error is None:
                authorized.add(device_hash)
                if purpose == 'device_activation':
                    activation.device_fingerprint_hash = activation.device_fingerprint_hash or device_hash
                    activation.activated_at = timezone.now()
                    activation.expires_at = _license_expiration(activation.purchase)
                else:
                    activation.expires_at = expiry
                activation.pending_device_fingerprint_hash = ''
                activation.authorized_device_hashes = sorted(authorized)
                activation.save(update_fields=['authorized_device_hashes', 'device_fingerprint_hash', 'pending_device_fingerprint_hash', 'activated_at', 'expires_at', 'updated_at'])

        if otp_error:
            if otp_error == 'expired':
                messages.error(request, 'The code expired. Request a new one from the software page.')
            elif otp_error == 'attempts':
                messages.error(request, 'Too many attempts. Request a new code from the software page.')
            elif otp_error == 'missing':
                messages.error(request, 'This verification request has already been used or is no longer valid.')
            else:
                messages.error(request, 'That code is incorrect.')
        else:
            for key in ('license_activation_id', 'license_otp_id', 'license_device_hash', 'license_otp_purpose'):
                request.session.pop(key, None)
            messages.success(request, 'Device authorization confirmed.')
            return redirect('products:detail', slug=activation.purchase.product.slug)
    return render(request, 'products/device_otp.html', {'email': request.user.email, 'product': activation.purchase.product})


def _license_api_rate_limited(request, action, limit):
    """Basic per-IP fixed-window throttle for public license endpoints."""
    remote_ip = request.META.get('REMOTE_ADDR', 'unknown')
    ip_digest = hashlib.sha256(remote_ip.encode('utf-8')).hexdigest()[:24]
    key = f'softmart:license-api:{action}:{ip_digest}'
    if cache.add(key, 1, timeout=60):
        return False
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=60)
        count = 1
    return count > limit

def _license_api_payload(request):
    if request.content_type == 'application/json':
        try:
            payload = json.loads(request.body or b'{}')
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return payload if isinstance(payload, dict) else None
    return request.POST


def _inventory_license_invalid(purchase, *, allow_expired_for_renewal=False):
    """Honor revocation; allow natural expiry only for an existing device renewal."""
    from catalog.models import License
    license_item = License.objects.filter(soft_purchase=purchase).first()
    if not license_item:
        return False
    license_item.mark_expired_if_due()
    if license_item.status == 'revoked' or license_item.revoked_at:
        return True
    if allow_expired_for_renewal and license_item.status == 'expired':
        return False
    return license_item.status not in {'assigned', 'used'} or bool(license_item.expires_at and license_item.expires_at <= timezone.now())


@csrf_exempt
@require_POST
def api_activate_license(request):
    from .models import LicenseActivation
    if _license_api_rate_limited(request, 'activate', 20):
        return JsonResponse({'status': 'rate_limited', 'message': 'Too many activation requests. Try again in one minute.'}, status=429)
    payload = _license_api_payload(request)
    if payload is None:
        return JsonResponse({'status': 'error', 'message': 'Send a valid JSON body.'}, status=400)
    license_key = str(payload.get('license_key', '')).strip()
    device_hash = _device_fingerprint_hash(payload.get('device_id'))
    if not license_key or not device_hash:
        return JsonResponse({'status': 'error', 'message': 'license_key and a stable device_id are required.'}, status=400)
    purchase = SoftProductPurchase.objects.select_related('buyer', 'product').filter(
        license_key_hash=hashlib.sha256(license_key.encode('utf-8')).hexdigest(), is_paid=True,
        order_status__in=['confirmed', 'completed'],
        license_delivery_status='delivered', product__requires_license_key=True,
        product__softmart_validation_enabled=True,
    ).first()
    if not purchase:
        return JsonResponse({'status': 'invalid_license'}, status=404)
    activation = LicenseActivation.objects.filter(purchase=purchase).first()
    if activation and activation.is_blocked:
        return JsonResponse({'status': 'blocked'}, status=403)
    authorized = set((activation.authorized_device_hashes or []) if activation else [])
    if activation and activation.device_fingerprint_hash:
        authorized.add(activation.device_fingerprint_hash)
    now = timezone.now()
    allow_expired_for_renewal = bool(
        activation and device_hash in authorized and activation.expires_at
        and activation.expires_at <= now
    )
    if _inventory_license_invalid(purchase, allow_expired_for_renewal=allow_expired_for_renewal):
        return JsonResponse({'status': 'revoked_or_expired'}, status=403)
    if not activation:
        activation, _ = LicenseActivation.objects.get_or_create(purchase=purchase)
    if activation.is_active and device_hash in authorized:
        return JsonResponse({'status': 'active', 'expires_at': activation.expires_at.isoformat() if activation.expires_at else None})
    is_existing_device = device_hash in authorized
    if not is_existing_device and len(authorized) >= purchase.product.license_activation_limit:
        return JsonResponse({'status': 'activation_limit_reached'}, status=409)

    purpose = 'device_renewal' if is_existing_device else 'device_activation'
    supplied_code = str(payload.get('otp', '')).strip()
    if not supplied_code:
        otp, error = _send_license_otp(purchase.buyer, activation, purpose)
        if error:
            code = 429 if 'one minute' in error else 503
            return JsonResponse({'status': 'error', 'message': error}, status=code)
        activation.pending_device_fingerprint_hash = device_hash
        activation.save(update_fields=['pending_device_fingerprint_hash', 'updated_at'])
        return JsonResponse({'status': 'otp_sent', 'purpose': purpose, 'expires_in_seconds': 300})

    with transaction.atomic():
        activation = LicenseActivation.objects.select_for_update().get(pk=activation.pk)
        otp = OTP.objects.select_for_update().filter(
            activation=activation, purpose=purpose, is_used=False
        ).order_by('-created_at').first()
        if not otp or otp.expires_at <= timezone.now() or otp.attempts >= OTP.MAX_ATTEMPTS:
            return JsonResponse({'status': 'otp_expired', 'message': 'Request a new activation code.'}, status=400)
        if not re.fullmatch(r'\d{6}', supplied_code) or not check_password(supplied_code, otp.code):
            otp.attempts += 1
            otp.save(update_fields=['attempts'])
            return JsonResponse({'status': 'invalid_otp'}, status=400)
        if activation.pending_device_fingerprint_hash != device_hash:
            return JsonResponse({'status': 'activation_request_changed'}, status=409)
        authorized = set(activation.authorized_device_hashes or [])
        if activation.device_fingerprint_hash:
            authorized.add(activation.device_fingerprint_hash)
        if device_hash not in authorized and len(authorized) >= purchase.product.license_activation_limit:
            return JsonResponse({'status': 'activation_limit_reached'}, status=409)
        if purpose == 'device_renewal':
            if device_hash not in authorized or (activation.expires_at and activation.expires_at > timezone.now()):
                return JsonResponse({'status': 'renewal_not_due'}, status=409)
            expires_at = _renew_license_expiration(purchase)
            if expires_at is None:
                return JsonResponse({'status': 'revoked_or_expired'}, status=403)
        else:
            expires_at = _license_expiration(purchase)
        authorized.add(device_hash)
        activation.authorized_device_hashes = sorted(authorized)
        activation.device_fingerprint_hash = activation.device_fingerprint_hash or device_hash
        activation.pending_device_fingerprint_hash = ''
        activation.activated_at = activation.activated_at or timezone.now()
        activation.expires_at = expires_at
        activation.save(update_fields=['authorized_device_hashes', 'device_fingerprint_hash', 'pending_device_fingerprint_hash', 'activated_at', 'expires_at', 'updated_at'])
        otp.is_used = True
        otp.save(update_fields=['is_used'])
    return JsonResponse({'status': 'active', 'expires_at': activation.expires_at.isoformat() if activation.expires_at else None})


@csrf_exempt
@require_POST
def api_validate_license(request):
    from .models import LicenseActivation
    if _license_api_rate_limited(request, 'validate', 120):
        return JsonResponse({'status': 'rate_limited', 'message': 'Too many validation requests. Try again in one minute.'}, status=429)
    payload = _license_api_payload(request)
    if payload is None:
        return JsonResponse({'status': 'error', 'message': 'Send a valid JSON body.'}, status=400)
    device_hash = _device_fingerprint_hash(payload.get('device_id'))
    license_key = str(payload.get('license_key', '')).strip()
    purchase = SoftProductPurchase.objects.filter(
        license_key_hash=hashlib.sha256(license_key.encode('utf-8')).hexdigest(), is_paid=True,
        order_status__in=['confirmed', 'completed'],
        license_delivery_status='delivered', product__requires_license_key=True,
        product__softmart_validation_enabled=True,
    ).first()
    if not purchase or not device_hash:
        return JsonResponse({'status': 'invalid_license'}, status=403)
    if _inventory_license_invalid(purchase):
        return JsonResponse({'status': 'revoked_or_expired'}, status=403)
    activation = LicenseActivation.objects.filter(purchase=purchase).first()
    allowed = set((activation.authorized_device_hashes or []) if activation else [])
    if activation and activation.device_fingerprint_hash:
        allowed.add(activation.device_fingerprint_hash)
    if activation and activation.is_blocked:
        return JsonResponse({'status': 'blocked'}, status=403)
    if not activation or not activation.is_active or device_hash not in allowed:
        return JsonResponse({'status': 'inactive_or_wrong_device'}, status=403)
    return JsonResponse({'status': 'valid', 'expires_at': activation.expires_at.isoformat() if activation.expires_at else None})


@login_required
@require_POST
@transaction.atomic
def confirm_payment(request, slug):
    product = get_object_or_404(SoftProduct.objects.select_for_update(), slug=slug, status='published')
    purchase, _ = SoftProductPurchase.objects.select_for_update().get_or_create(
        buyer=request.user,
        product=product,
        defaults={'amount_paid': product.get_price(), 'is_paid': False},
    )
    if purchase.is_paid or purchase.order_status in {'rejected', 'cancelled', 'completed'}:
        messages.info(request, 'This purchase is already paid or closed.')
        return redirect('products:detail', slug=product.slug)
    from payments.models import Payment
    Payment.objects.select_for_update().get_or_create(
        soft_purchase=purchase,
        defaults={
            'user': request.user, 'seller': product.seller,
            'amount': purchase.amount_paid, 'provider': 'bkash_manual',
        },
    )
    return redirect('payments:software_checkout', purchase_id=purchase.pk)


# ---------- download ----------

@login_required
def download_product(request, slug):
    from .models import LicenseActivation
    from payments.models import Payment
    product = get_object_or_404(SoftProduct, slug=slug)
    purchase = SoftProductPurchase.objects.filter(
        buyer=request.user, product=product, is_paid=True, payment_record__status__in=['approved', 'paid'],
        order_status__in=['confirmed', 'completed'],
    ).first()
    if not purchase:
        messages.error(request, 'You need to purchase this product before downloading.')
        return redirect('products:detail', slug=slug)
    if not product.requires_license_key or not product.softmart_validation_enabled:
        return _serve_software_download(product)
    activation = LicenseActivation.objects.filter(purchase=purchase).first()
    raw_device_id = request.POST.get('device_id', '').strip()
    try:
        device_id = str(uuid.UUID(raw_device_id))
    except (ValueError, AttributeError):
        device_id = ''
    submitted_hash = hashlib.sha256(device_id.encode('utf-8')).hexdigest() if device_id else ''
    allowed_devices = set((activation.authorized_device_hashes or []) if activation else [])
    if activation and activation.device_fingerprint_hash:
        allowed_devices.add(activation.device_fingerprint_hash)
    if not activation or not activation.is_active or submitted_hash not in allowed_devices:
        messages.error(request, 'Authorize this device with the email OTP before downloading.')
        return redirect('products:detail', slug=slug)
    return _serve_software_download(product)


def _serve_software_download(product):
    if not product.file:
        raise Http404('File not available.')
    mime_type, _ = mimetypes.guess_type(product.file.name)
    mime_type = mime_type or 'application/octet-stream'
    try:
        download = product.file.open('rb')
    except (FileNotFoundError, OSError, NotImplementedError):
        raise Http404('File not available.')
    return FileResponse(
        download, as_attachment=True, filename=product.file.name.rsplit('/', 1)[-1],
        content_type=mime_type,
    )


# ---------- review ----------

@login_required
@require_POST
def submit_review(request, slug):
    product = get_object_or_404(SoftProduct, slug=slug)
    if not SoftProductPurchase.objects.filter(buyer=request.user, product=product, is_paid=True, order_status__in=['confirmed', 'completed']).exists():
        messages.error(request, 'Only buyers can review this product.')
        return redirect('products:detail', slug=slug)
    form = SoftProductReviewForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Please provide a valid rating and a comment under 3,000 characters.')
        return redirect('products:detail', slug=slug)
    review = form.save(commit=False)
    review.product = product
    review.user = request.user
    review.comment = review.comment.strip()
    previous = SoftProductReview.objects.filter(product=product, user=request.user).first()
    if previous and previous.comment == review.comment:
        sentiment = {'label': previous.sentiment_label, 'source': previous.sentiment_source}
    else:
        sentiment = analyze_review_sentiment(review.comment)
    if not sentiment['label']:
        sentiment = analyze_review_sentiment(review.comment)
    SoftProductReview.objects.update_or_create(
        product=product, user=request.user,
        defaults={
            'rating': review.rating,
            'comment': review.comment,
            'sentiment_label': sentiment['label'],
            'sentiment_source': sentiment['source'],
        },
    )
    summary = product.reviews.aggregate(avg=Avg('rating'), total=Count('id'))
    SoftProduct.objects.filter(pk=product.pk).update(
        rating=summary['avg'] or 0,
        rating_count=summary['total'],
    )
    messages.success(request, 'Your review has been saved.')
    return redirect('products:detail', slug=slug)


@login_required
@require_POST
def report_soft_review(request, review_id):
    review = get_object_or_404(SoftProductReview, pk=review_id)
    if review.user_id == request.user.id:
        messages.error(request, 'You cannot report your own review.')
    elif not review.is_reported:
        review.is_reported = True
        review.report_reason = request.POST.get('reason', '').strip()[:300]
        review.save(update_fields=['is_reported', 'report_reason'])
        messages.success(request, 'Review reported for admin review.')
    return redirect('products:detail', slug=review.product.slug)


# ---------- seller views ----------

@seller_required
def seller_product_list(request):
    products = SoftProduct.objects.filter(seller=request.user)
    return render(request, 'products/seller_products.html', {'products': products})


@seller_required
def seller_product_create(request):
    form = SoftProductForm(request.POST or None, request.FILES or None)
    formset = SoftProductFeatureFormSet(request.POST or None, prefix='features')
    if request.method == 'POST' and form.is_valid() and formset.is_valid():
        product = form.save(commit=False)
        product.seller = request.user
        product.status = 'pending'
        product.save()
        notify_admins_product_pending(product, 'soft')
        formset.instance = product
        formset.save()
        messages.success(request, 'Product created successfully.')
        return redirect('products:seller_products')
    return render(request, 'products/seller_product_form.html', {
        'form': form, 'formset': formset, 'heading': 'Add New Product',
    })


@seller_required
def seller_product_edit(request, pk):
    product = get_object_or_404(SoftProduct, pk=pk, seller=request.user)
    form = SoftProductForm(request.POST or None, request.FILES or None, instance=product)
    formset = SoftProductFeatureFormSet(request.POST or None, instance=product, prefix='features')
    if request.method == 'POST' and form.is_valid() and formset.is_valid():
        product = form.save(commit=False)
        product.status = 'pending'
        product.save()
        notify_admins_product_pending(product, 'soft')
        formset.save()
        messages.success(request, 'Product updated successfully.')
        return redirect('products:seller_products')
    return render(request, 'products/seller_product_form.html', {
        'form': form, 'formset': formset, 'heading': 'Edit Product',
    })


@seller_required
@require_POST
def seller_product_delete(request, pk):
    product = get_object_or_404(SoftProduct, pk=pk, seller=request.user)
    product.status = 'archived'
    product.save(update_fields=['status', 'updated_at'])
    messages.success(request, 'Product archived. Existing purchase and license records were preserved.')
    return redirect('products:seller_products')
