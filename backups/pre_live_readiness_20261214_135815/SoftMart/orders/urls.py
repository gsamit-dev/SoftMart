from django.urls import path

from .views import cancel_order_view, checkout_view, download_order_item_view, license_verify_view, my_downloads_view, order_history_view, request_download_view

app_name = 'orders'

urlpatterns = [
    path('checkout/', checkout_view, name='checkout'),
    path('orders/', order_history_view, name='history'),
    path('orders/my-downloads/', my_downloads_view, name='my_downloads'),
    path('orders/download/<int:order_item_id>/', download_order_item_view, name='download'),
    path('orders/download/<int:order_item_id>/request/', request_download_view, name='request_download'),
    path('orders/<int:order_id>/cancel/', cancel_order_view, name='cancel'),
    path('orders/verify-license/', license_verify_view, name='verify_license'),
]
