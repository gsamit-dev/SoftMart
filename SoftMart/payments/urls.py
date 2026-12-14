from django.urls import path

from .views import payment_checkout_view, payment_history_view, payment_proof, request_refund, request_soft_refund, seller_manual_payment_action, software_payment_checkout_view

app_name = 'payments'

urlpatterns = [
    path('checkout/<int:order_id>/', payment_checkout_view, name='checkout'),
    path('software-checkout/<int:purchase_id>/', software_payment_checkout_view, name='software_checkout'),
    path('payments/', payment_history_view, name='history'),
    path('seller/inventory/payment-verification/<int:payment_id>/action/', seller_manual_payment_action, name='seller_manual_payment_action'),
    path('payments/<int:payment_id>/proof/', payment_proof, name='proof'),
    path('payments/<int:payment_id>/refund-request/', request_refund, name='request_refund'),
    path('software-purchases/<int:purchase_id>/refund-request/', request_soft_refund, name='request_soft_refund'),
]
