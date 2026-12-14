from django.contrib.admin.apps import AdminConfig


class SoftMartAdminConfig(AdminConfig):
    default_site = 'SoftMart.admin_site.SoftMartAdminSite'
