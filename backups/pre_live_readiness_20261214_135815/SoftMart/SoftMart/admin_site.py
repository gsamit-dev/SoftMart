from django.contrib.admin import AdminSite


class SoftMartAdminSite(AdminSite):
    site_header = 'SoftMart administration'
    site_title = 'SoftMart admin'
    index_title = 'Marketplace administration'

    def has_permission(self, request):
        user = request.user
        return bool(
            user.is_active
            and user.is_staff
            and getattr(user, 'role', None) == 'admin'
        )
