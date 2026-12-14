from django.urls import path

from . import views
from . import inventory_views
from . import customer_views
from . import license_management_views
from .views import payment_settings

app_name = 'sellers'

urlpatterns = [
    path('seller/payment-settings/', payment_settings, name='payment_settings'),
    path('seller/inventory/', inventory_views.inventory_dashboard, name='inventory_dashboard'),
    path('seller/inventory/products/', inventory_views.inventory_products, name='inventory_products'),
    path('seller/inventory/products/add/', inventory_views.inventory_product_form, name='inventory_product_add'),
    path('seller/inventory/products/<str:product_type>/<int:product_id>/edit/', inventory_views.inventory_product_form, name='inventory_product_edit'),
    path('seller/inventory/products/<str:product_type>/<int:product_id>/delete/', inventory_views.inventory_product_delete, name='inventory_product_delete'),
    path('seller/inventory/licenses/sample.csv', inventory_views.inventory_license_sample, name='inventory_license_sample'),
    path('seller/inventory/categories/', inventory_views.inventory_categories, name='inventory_categories'),
    path('seller/inventory/stock/', inventory_views.inventory_stock, name='inventory_stock'),
    path('seller/inventory/stock/licenses/<int:license_id>/remove/', inventory_views.inventory_remove_license, name='inventory_remove_license'),
    path('seller/inventory/licenses/', inventory_views.inventory_licenses, name='inventory_licenses'),
    path('seller/inventory/licenses/manage/', license_management_views.manage_catalog_licenses, name='inventory_license_manage'),
    path('seller/inventory/licenses/<int:license_id>/revoke/', license_management_views.revoke_catalog_license, name='inventory_license_revoke'),
    path('seller/inventory/sales/', inventory_views.inventory_sales, name='inventory_sales'),
    path('seller/inventory/sales/<str:product_type>/<int:record_id>/', inventory_views.inventory_sales_detail, name='inventory_sales_detail'),
    path('seller/inventory/orders/', inventory_views.inventory_orders, name='inventory_orders'),
    path('seller/inventory/orders/<int:order_id>/archive/', inventory_views.inventory_order_archive, name='inventory_order_archive'),
    path('seller/inventory/orders/<int:order_id>/', inventory_views.inventory_order_detail, name='inventory_order_detail'),
    path('seller/inventory/orders/<int:order_id>/payment-action/', inventory_views.inventory_confirm_order_payment, name='inventory_confirm_order_payment'),
    path('seller/inventory/software-purchases/<int:purchase_id>/payment-action/', inventory_views.inventory_confirm_soft_payment, name='inventory_confirm_soft_payment'),
    path('seller/inventory/download-requests/<int:order_item_id>/approve/', inventory_views.approve_download_request, name='approve_download_request'),
    path('seller/inventory/reports/', inventory_views.inventory_reports, name='inventory_reports'),
    path('seller/inventory/payment-verification/', inventory_views.inventory_payment_reviews, name='inventory_payment_reviews'),
    path('seller/customers/', customer_views.seller_customers, name='seller_customers'),
    path('seller/customers/<int:buyer_id>/', customer_views.seller_customer_detail, name='seller_customer_detail'),
    path('seller/products/', views.product_list, name='products'),
    path('seller/products/add/', views.product_create, name='product_add'),
    path('seller/products/<int:product_id>/edit/', views.product_edit, name='product_edit'),
    path('seller/products/<int:product_id>/archive/', views.product_archive, name='product_archive'),
]
