import hashlib

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import IntegrityError
from django.core.paginator import Paginator
from django.db.models import Avg, Case, Count, DecimalField, F, Q, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from orders.models import Order, Review
from dashboard.models import SupportTicket
from .forms import ReviewForm
from .models import Category, Product, Wishlist
from products.ai_services import analyze_review_sentiment, personalize_product_search, recommended_soft_products
from products.ai_services import answer_support_message


def _support_chat_rate_limited(request, endpoint):
    """Apply one-minute identity and IP limits to chatbot work."""
    if request.user.is_authenticated:
        identity = f'user:{request.user.pk}'
        identity_limit = 20 if endpoint == 'message' else 10
    else:
        if not request.session.session_key:
            request.session.create()
        identity = f'session:{request.session.session_key}'
        identity_limit = 20 if endpoint == 'message' else 10

    remote_ip = request.META.get('REMOTE_ADDR', 'unknown')
    buckets = (
        (identity, identity_limit),
        (f'ip:{remote_ip}', 60 if endpoint == 'message' else 30),
    )
    limited = False
    for bucket, limit in buckets:
        digest = hashlib.sha256(bucket.encode('utf-8')).hexdigest()[:32]
        key = f'softmart:support-chat:{endpoint}:{digest}'
        if cache.add(key, 1, timeout=60):
            count = 1
        else:
            try:
                count = cache.incr(key)
            except ValueError:
                count = 1 if cache.add(key, 1, timeout=60) else limit + 1
        limited = limited or count > limit
    return limited


def _chat_rate_limit_response():
    response = JsonResponse({
        'reply': None,
        'error': 'rate_limited',
        'message': 'Too many support chat requests. Please wait a minute and try again.',
    }, status=429)
    response['Retry-After'] = '60'
    return response


def home_view(request):
    categories = Category.objects.filter(is_active=True).exclude(
        slug__in=['demo-category', 'demo-utilities']
    )[:8]
    featured_products = Product.objects.filter(status='published').exclude(
        category__slug__in=['demo-category', 'demo-utilities']
    ).order_by('-is_featured', '-rating')[:8]
    # import here to avoid circular import
    from products.models import SoftProduct
    soft_products = SoftProduct.objects.filter(status='published').exclude(
        category__slug__in=['demo-category', 'demo-utilities']
    ).select_related('category')[:8]
    recommended_products = recommended_soft_products(request.user)
    from dashboard.models import SiteSettings
    site_settings = SiteSettings.objects.first()
    context = {
        'site_settings': site_settings,
        'categories': categories,
        'featured_products': featured_products,
        'soft_products': soft_products,
        'recommended_products': recommended_products,
    }
    return render(request, 'home.html', context)


def legal_page_view(request, page):
    from dashboard.models import SiteSettings
    site = SiteSettings.objects.first()
    fields = {'terms': ('Terms and Conditions', 'terms_and_conditions'),
              'privacy': ('Privacy Policy', 'privacy_policy'),
              'about': ('About Us', 'about_us')}
    title, field = fields[page]
    return render(request, 'legal_page.html', {
        'page_title': title,
        'page_content': getattr(site, field, '') if site else '',
    })


def support_chat_view(request):
    from dashboard.models import ChatMessage

    def get_conversation(request):
        if request.user.is_authenticated:
            return list(ChatMessage.objects.filter(user=request.user).order_by('created_at', 'pk').values('role', 'text'))
        key = request.session.session_key
        if not key:
            request.session.create()
            key = request.session.session_key
        return list(ChatMessage.objects.filter(session_key=key).order_by('created_at', 'pk').values('role', 'text'))

    def save_messages(request, user_text, assistant_text):
        if request.user.is_authenticated:
            ChatMessage.objects.create(user=request.user, role='user', text=user_text)
            ChatMessage.objects.create(user=request.user, role='assistant', text=assistant_text)
        else:
            key = request.session.session_key or ''
            ChatMessage.objects.create(session_key=key, role='user', text=user_text)
            ChatMessage.objects.create(session_key=key, role='assistant', text=assistant_text)

    def clear_conversation(request):
        if request.user.is_authenticated:
            ChatMessage.objects.filter(user=request.user).delete()
        else:
            key = request.session.session_key or ''
            ChatMessage.objects.filter(session_key=key).delete()

    if request.method == 'POST' and request.POST.get('action') == 'clear':
        clear_conversation(request)
        return redirect('catalog:support_chat')
    if request.method == 'POST' and request.POST.get('action') == 'ticket':
        if not request.user.is_authenticated:
            messages.error(request, 'Please sign in before submitting a support ticket.')
            return redirect('accounts:login')
        subject = request.POST.get('subject', '').strip()[:200]
        message = request.POST.get('ticket_message', '').strip()[:10000]
        product_type = request.POST.get('related_product_type', '')
        product_id = request.POST.get('related_product_id', '').strip()
        catalog_product = soft_product = None
        if product_id and not product_id.isdigit():
            messages.error(request, 'Choose a valid related product.')
            return redirect('catalog:support_chat')
        if product_id and product_id.isdigit():
            from products.models import SoftProduct, SoftProductPurchase
            if product_type == 'catalog':
                allowed = Product.objects.filter(pk=product_id)
                if request.user.role == 'customer':
                    allowed = allowed.filter(order_items__order__user=request.user, order_items__order__status__in=['paid', 'confirmed', 'completed'], order_items__order__payment__status__in=['approved', 'paid'])
                elif request.user.role == 'seller':
                    allowed = allowed.filter(seller=request.user)
                catalog_product = allowed.distinct().first()
            elif product_type == 'soft':
                allowed = SoftProduct.objects.filter(pk=product_id)
                if request.user.role == 'customer':
                    allowed = allowed.filter(purchases__buyer=request.user, purchases__is_paid=True)
                elif request.user.role == 'seller':
                    allowed = allowed.filter(seller=request.user)
                soft_product = allowed.first()
            if not catalog_product and not soft_product:
                messages.error(request, 'Choose one of your own products or a product you purchased.')
                return redirect('catalog:support_chat')
        if subject and message:
            SupportTicket.objects.create(
                user=request.user,
                submitted_role=request.user.role if request.user.role in {'customer', 'seller'} else 'unknown',
                subject=subject, message=message,
                catalog_product=catalog_product, soft_product=soft_product,
            )
            from dashboard.activity import log_user_activity
            log_user_activity(request.user, 'support_ticket', subject, request)
            messages.success(request, 'Your support ticket was sent to the SoftMart team.')
        else:
            messages.error(request, 'Add a subject and describe your issue.')
        return redirect('catalog:support_chat')
    if request.method == 'POST':
        question = request.POST.get('message', '').strip()[:500]
        saved_message = None
        if question:
            if _support_chat_rate_limited(request, 'message'):
                return _chat_rate_limit_response()
            if request.user.is_authenticated:
                saved_message = ChatMessage.objects.create(user=request.user, role='user', text=question)
            else:
                key = request.session.session_key or ''
                saved_message = ChatMessage.objects.create(session_key=key, role='user', text=question)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            if not saved_message:
                return JsonResponse({'ok': False, 'message': 'Type a message first.'}, status=400)
            return JsonResponse({'ok': True, 'message_id': saved_message.pk})
        return redirect('catalog:support_chat')
    support_products = []
    if request.user.is_authenticated:
        from orders.models import OrderItem
        from products.models import SoftProduct, SoftProductPurchase
        if request.user.role == 'customer':
            catalog_products = Product.objects.filter(order_items__order__user=request.user, order_items__order__status__in=['paid', 'confirmed', 'completed'], order_items__order__payment__status__in=['approved', 'paid']).distinct()
            soft_products = SoftProduct.objects.filter(purchases__buyer=request.user, purchases__is_paid=True).distinct()
        elif request.user.role == 'seller':
            catalog_products = Product.objects.filter(seller=request.user)
            soft_products = SoftProduct.objects.filter(seller=request.user)
        else:
            catalog_products = Product.objects.none()
            soft_products = SoftProduct.objects.none()
        support_products = ([{'type': 'catalog', 'id': p.id, 'title': p.title} for p in catalog_products]
                           + [{'type': 'soft', 'id': p.id, 'title': p.title} for p in soft_products])
    return render(request, 'support/chatbot.html', {
        'conversation': get_conversation(request), 'support_products': support_products,
    })


def support_chat_reply(request):
    """Return a context-aware reply for the specified user message."""
    if _support_chat_rate_limited(request, 'reply'):
        return _chat_rate_limit_response()
    from dashboard.models import ChatMessage
    if request.user.is_authenticated:
        conversation_messages = ChatMessage.objects.filter(user=request.user)
    else:
        key = request.session.session_key or ''
        conversation_messages = ChatMessage.objects.filter(session_key=key)

    message_id = request.GET.get('message_id', '').strip()
    if message_id:
        if not message_id.isdigit():
            return JsonResponse({'reply': None, 'message': 'Invalid chat message.'}, status=400)
        last_user_msg = conversation_messages.filter(pk=message_id, role='user').first()
    else:
        # Keep the old endpoint behavior for callers that do not send an ID.
        last_user_msg = conversation_messages.filter(
            role='user', assistant_reply__isnull=True,
        ).order_by('-created_at', '-pk').first()

    if not last_user_msg:
        return JsonResponse({'reply': None})

    existing_reply = ChatMessage.objects.filter(reply_to=last_user_msg, role='assistant').first()
    if existing_reply:
        return JsonResponse({'reply': existing_reply.text})

    earlier_messages = conversation_messages.filter(
        Q(created_at__lt=last_user_msg.created_at)
        | Q(created_at=last_user_msg.created_at, pk__lt=last_user_msg.pk)
    ).order_by('-created_at', '-pk')[:8]
    conversation = list(reversed(list(earlier_messages.values('role', 'text'))))
    answer = answer_support_message(last_user_msg.text, conversation=conversation)
    try:
        if request.user.is_authenticated:
            ChatMessage.objects.create(
                user=request.user, role='assistant', text=answer, reply_to=last_user_msg,
            )
        else:
            ChatMessage.objects.create(
                session_key=key, role='assistant', text=answer, reply_to=last_user_msg,
            )
    except IntegrityError:
        # Another request may have already completed this turn.
        existing_reply = ChatMessage.objects.filter(reply_to=last_user_msg, role='assistant').first()
        if existing_reply:
            answer = existing_reply.text
        else:
            raise
    return JsonResponse({'reply': answer})


def product_list_view(request):
    from orders.services import expire_unpaid_orders_if_due
    expire_unpaid_orders_if_due(limit=100)
    products = Product.objects.filter(status='published').exclude(
        category__slug__in=['demo-category', 'demo-utilities']
    )
    category_slug = request.GET.get('category')
    search = request.GET.get('q', '').strip()[:100]
    if category_slug:
        products = products.filter(category__slug=category_slug)
    if search:
        products = products.filter(
            Q(title__icontains=search) | Q(brand__icontains=search)
            | Q(short_description__icontains=search) | Q(description__icontains=search)
            | Q(category__name__icontains=search)
        )
    min_price = request.GET.get('min_price', '').strip()
    max_price = request.GET.get('max_price', '').strip()
    sort = request.GET.get('sort', 'recommended')
    try:
        if min_price:
            from decimal import Decimal, InvalidOperation
            value = Decimal(min_price)
            if value.is_finite() and value >= 0:
                products = products.filter(
                    Q(discount_price__gte=value, discount_price__gt=0)
                    | Q(discount_price=0, price__gte=value)
                )
    except (InvalidOperation, ValueError):
        min_price = ''
    try:
        if max_price:
            from decimal import Decimal, InvalidOperation
            value = Decimal(max_price)
            if value.is_finite() and value >= 0:
                products = products.filter(
                    Q(discount_price__lte=value, discount_price__gt=0)
                    | Q(discount_price=0, price__lte=value)
                )
    except (InvalidOperation, ValueError):
        max_price = ''
    ordering = {'newest': '-created_at', 'price_low': 'price', 'price_high': '-price', 'rating': '-rating'}
    if sort not in ordering and sort != 'recommended':
        sort = 'recommended'
    if sort == 'recommended':
        products = personalize_product_search(products, request.user, search)
    else:
        if sort in {'price_low', 'price_high'}:
            products = products.annotate(
                effective_price=Case(
                    When(discount_price__gt=0, then=F('discount_price')),
                    default=F('price'),
                    output_field=DecimalField(max_digits=10, decimal_places=2),
                )
            ).order_by('effective_price' if sort == 'price_low' else '-effective_price')
        else:
            products = products.order_by(ordering.get(sort, '-created_at'))
    query_params = request.GET.copy()
    query_params.pop('page', None)
    page = Paginator(products, 24).get_page(request.GET.get('page'))
    return render(request, 'catalog/products.html', {
        'products': page.object_list, 'page_obj': page, 'query_string': query_params.urlencode(),
        'categories': Category.objects.filter(is_active=True).exclude(
            slug__in=['demo-category', 'demo-utilities']
        ),
        'q': search, 'min_price': min_price, 'max_price': max_price,
        'sort': sort, 'active_category': category_slug or '',
        'personalized_search': request.user.is_authenticated,
    })


def product_detail_view(request, slug):
    from orders.services import expire_unpaid_orders_if_due
    expire_unpaid_orders_if_due(limit=100)
    product = get_object_or_404(Product.objects.exclude(
        category__slug__in=['demo-category', 'demo-utilities']
    ), slug=slug, status='published')
    related = Product.objects.filter(category=product.category, status='published').exclude(id=product.id)[:4]
    can_review = (
        request.user.is_authenticated
        and request.user.role == 'customer'
        and Order.objects.filter(user=request.user, status__in=['paid', 'confirmed', 'completed'], payment__status__in=['approved', 'paid'], items__product=product).exists()
    )
    existing_review = Review.objects.filter(product=product, user=request.user).first() if can_review else None
    reviews = list(product.reviews.select_related('user').order_by('-created_at')[:100])
    sentiment_counts = {'Positive': 0, 'Neutral': 0, 'Negative': 0}
    for review in reviews:
        if not review.sentiment_label:
            legacy_sentiment = analyze_review_sentiment(review.comment, use_gemini=False)
            review.sentiment_label = legacy_sentiment['label']
            review.sentiment_source = legacy_sentiment['source']
        sentiment_counts[review.sentiment_label] += 1
    return render(request, 'catalog/product_detail.html', {
        'product': product,
        'related_products': related,
        'reviews': reviews,
        'sentiment_counts': sentiment_counts,
        'can_review': can_review,
        'review_form': ReviewForm(instance=existing_review),
    })


@login_required
def wishlist_view(request):
    items = Wishlist.objects.filter(user=request.user).select_related(
        'product__category', 'soft_product__category'
    ).order_by('-created_at')
    return render(request, 'catalog/wishlist.html', {'items': items})


@login_required
@require_POST
def wishlist_toggle(request, slug):
    product = get_object_or_404(Product, slug=slug, status='published')
    obj, created = Wishlist.objects.get_or_create(user=request.user, product=product)
    if not created:
        obj.delete()
    from dashboard.activity import log_user_activity
    log_user_activity(request.user, 'wishlist_update', product.title, request)
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'wishlisted': created})
    messages.success(request, 'Added to wishlist.' if created else 'Removed from wishlist.')
    return redirect('catalog:product_detail', slug=slug)


@login_required
@require_POST
def submit_review_view(request, slug):
    product = get_object_or_404(Product, slug=slug, status='published')
    review_url = f"{reverse('catalog:product_detail', kwargs={'slug': product.slug})}#reviews"
    if request.user.role != 'customer' or not Order.objects.filter(
        user=request.user, status__in=['paid', 'confirmed', 'completed'], payment__status__in=['approved', 'paid'], items__product=product
    ).exists():
        messages.error(request, 'Only customers who purchased this product can leave a review.')
        return redirect(review_url)

    review = Review.objects.filter(product=product, user=request.user).first()
    form = ReviewForm(request.POST, instance=review)
    if form.is_valid():
        comment = form.cleaned_data['comment'].strip()
        comment_changed = review is None or review.comment != comment
        review = form.save(commit=False)
        review.product = product
        review.user = request.user
        review.comment = comment
        if comment_changed or not review.sentiment_label:
            sentiment = analyze_review_sentiment(review.comment)
            review.sentiment_label = sentiment['label']
            review.sentiment_source = sentiment['source']
        review.save()
        summary = product.reviews.aggregate(average=Avg('rating'), total=Count('id'))
        product.rating = summary['average'] or 0
        product.rating_count = summary['total']
        product.save(update_fields=['rating', 'rating_count', 'updated_at'])
        messages.success(request, 'Your review has been saved.')
        from dashboard.activity import log_user_activity
        log_user_activity(request.user, 'review_submit', product.title, request)
    else:
        messages.error(request, 'Please provide a valid rating and review.')
    return redirect(review_url)


@login_required
@require_POST
def report_review_view(request, review_id):
    review = get_object_or_404(Review, pk=review_id)
    if review.user_id == request.user.id:
        messages.error(request, 'You cannot report your own review.')
    elif not review.is_reported:
        review.is_reported = True
        review.report_reason = request.POST.get('reason', '').strip()[:300]
        review.save(update_fields=['is_reported', 'report_reason'])
        messages.success(request, 'Review reported for admin review.')
    return redirect('catalog:product_detail', slug=review.product.slug)
