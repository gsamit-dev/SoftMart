from django.urls import path

from .views import home_view, legal_page_view, product_detail_view, product_list_view, report_review_view, submit_review_view, support_chat_view, support_chat_reply, wishlist_toggle, wishlist_view

app_name = 'catalog'

urlpatterns = [
    path('', home_view, name='home'),
    path('terms/', legal_page_view, {'page': 'terms'}, name='terms'),
    path('privacy/', legal_page_view, {'page': 'privacy'}, name='privacy'),
    path('about/', legal_page_view, {'page': 'about'}, name='about'),
    path('support/chat/', support_chat_view, name='support_chat'),
    path('support/chat/reply/', support_chat_reply, name='support_chat_reply'),
    path('products/', product_list_view, name='products'),
    path('products/<slug:slug>/', product_detail_view, name='product_detail'),
    path('products/<slug:slug>/review/', submit_review_view, name='submit_review'),
    path('reviews/<int:review_id>/report/', report_review_view, name='report_review'),
    path('wishlist/', wishlist_view, name='wishlist'),
    path('wishlist/<slug:slug>/toggle/', wishlist_toggle, name='wishlist_toggle'),
]
