from django.urls import path
from .views import (
    admin_activity_log, admin_categories, admin_category_add, admin_category_delete,
    admin_category_edit, admin_customer_action, admin_customer_detail, admin_customers, admin_order_action, admin_soft_order_action, admin_soft_order_detail,
    admin_license_action, admin_licenses, admin_notify_all, admin_order_detail,
    admin_orders, admin_overview, admin_product_action, admin_products,
    admin_reports, admin_review_delete, admin_reviews, admin_seller_action,
    admin_seller_detail, admin_sellers, admin_settings, admin_user_action, admin_users,
    admin_product_edit, admin_review_report_action, admin_activation_action, admin_tickets,
    admin_ticket_action, admin_soft_license_action, admin_security_events, dashboard_home,
    admin_manual_payments, admin_manual_payment_detail, admin_manual_payment_action, admin_payments,
    admin_chat_history, customer_chat, admin_direct_messages, admin_refunds, admin_refund_action,
    admin_record_payout, admin_payout_action,
)
from .license_management_views import admin_license_manage, admin_license_sample, admin_revoke_catalog_license

app_name = 'dashboard'

urlpatterns = [
    path('dashboard/', dashboard_home, name='home'),
    path('dashboard/chat/', customer_chat, name='customer_chat'),
    path('admin-panel/messages/', admin_direct_messages, name='admin_direct_messages'),

    # admin
    path('admin-panel/', admin_overview, name='admin_overview'),

    # users
    path('admin-panel/users/', admin_users, name='admin_users'),
    path('admin-panel/users/<int:user_id>/action/', admin_user_action, name='admin_user_action'),

    # customers
    path('admin-panel/customers/', admin_customers, name='admin_customers'),
    path('admin-panel/customers/<int:user_id>/', admin_customer_detail, name='admin_customer_detail'),
    path('admin-panel/customers/<int:user_id>/action/', admin_customer_action, name='admin_customer_action'),

    # sellers
    path('admin-panel/sellers/', admin_sellers, name='admin_sellers'),
    path('admin-panel/sellers/<int:user_id>/', admin_seller_detail, name='admin_seller_detail'),
    path('admin-panel/sellers/<int:user_id>/action/', admin_seller_action, name='admin_seller_action'),

    # products
    path('admin-panel/products/', admin_products, name='admin_products'),
    path('admin-panel/products/<int:product_id>/action/', admin_product_action, name='admin_product_action'),
    path('admin-panel/products/<int:product_id>/edit/', admin_product_edit, name='admin_product_edit'),

    # orders
    path('admin-panel/orders/', admin_orders, name='admin_orders'),
    path('admin-panel/orders/<int:order_id>/', admin_order_detail, name='admin_order_detail'),
    path('admin-panel/orders/<int:order_id>/action/', admin_order_action, name='admin_order_action'),
    path('admin-panel/payment-management/', admin_manual_payments, name='admin_manual_payments'),
    path('admin-panel/payments/', admin_payments, name='admin_payments'),
    path('admin-panel/payouts/', admin_record_payout, name='admin_record_payout'),
    path('admin-panel/payouts/<int:payout_id>/action/', admin_payout_action, name='admin_payout_action'),
    path('admin-panel/payment-management/<int:payment_id>/', admin_manual_payment_detail, name='admin_manual_payment_detail'),
    path('admin-panel/payment-management/<int:payment_id>/action/', admin_manual_payment_action, name='admin_manual_payment_action'),
    path('admin-panel/refunds/', admin_refunds, name='admin_refunds'),
    path('admin-panel/refunds/<int:refund_id>/action/', admin_refund_action, name='admin_refund_action'),
    path('admin-panel/software-orders/<int:purchase_id>/action/', admin_soft_order_action, name='admin_soft_order_action'),
    path('admin-panel/software-orders/<int:purchase_id>/', admin_soft_order_detail, name='admin_soft_order_detail'),

    path('admin-panel/tickets/', admin_tickets, name='admin_tickets'),
    path('admin-panel/tickets/<int:ticket_id>/action/', admin_ticket_action, name='admin_ticket_action'),
    path('admin-panel/chat-history/', admin_chat_history, name='admin_chat_history'),

    # licenses
    path('admin-panel/licenses/', admin_licenses, name='admin_licenses'),
    path('admin-panel/license-management/', admin_license_manage, name='admin_license_manage'),
    path('admin-panel/license-management/sample.csv', admin_license_sample, name='admin_license_sample'),
    path('admin-panel/license-management/<int:license_id>/revoke/', admin_revoke_catalog_license, name='admin_revoke_catalog_license'),
    path('admin-panel/licenses/<int:license_id>/action/', admin_license_action, name='admin_license_action'),
    path('admin-panel/activations/<int:activation_id>/action/', admin_activation_action, name='admin_activation_action'),
    path('admin-panel/software-licenses/<int:purchase_id>/action/', admin_soft_license_action, name='admin_soft_license_action'),

    # categories
    path('admin-panel/categories/', admin_categories, name='admin_categories'),
    path('admin-panel/categories/add/', admin_category_add, name='admin_category_add'),
    path('admin-panel/categories/<int:category_id>/edit/', admin_category_edit, name='admin_category_edit'),
    path('admin-panel/categories/<int:category_id>/delete/', admin_category_delete, name='admin_category_delete'),

    # reviews
    path('admin-panel/reviews/', admin_reviews, name='admin_reviews'),
    path('admin-panel/reviews/<int:review_id>/delete/', admin_review_delete, name='admin_review_delete'),
    path('admin-panel/reviews/<int:review_id>/clear-report/', admin_review_report_action, name='admin_review_report_action'),

    # reports
    path('admin-panel/reports/', admin_reports, name='admin_reports'),

    # settings
    path('admin-panel/settings/', admin_settings, name='admin_settings'),

    # activity log
    path('admin-panel/activity-log/', admin_activity_log, name='admin_activity_log'),
    path('admin-panel/security-events/', admin_security_events, name='admin_security_events'),

    # notify
    path('admin-panel/notify/', admin_notify_all, name='admin_notify'),
]
