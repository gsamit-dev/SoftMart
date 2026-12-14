from .models import UserActivityLog


def log_user_activity(user, action, target='', request=None):
    if not user or not user.is_authenticated or user.role not in {'customer', 'seller'}:
        return
    address = request.META.get('REMOTE_ADDR') if request else None
    UserActivityLog.objects.create(
        user=user,
        role=user.role,
        action=action[:40],
        target=target[:255],
        ip_address=address if address and address != 'unknown' else None,
    )
