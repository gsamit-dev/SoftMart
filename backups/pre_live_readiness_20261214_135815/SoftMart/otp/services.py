from django.contrib.auth.hashers import check_password
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import OTP


def consume_otp(*, user, purpose, code, otp_id=None, activation=None):
    """Validate and atomically consume an OTP, or atomically charge a bad try.

    The conditional UPDATE is a compare-and-set operation: even on databases
    without SELECT FOR UPDATE support, only one concurrent request can change
    an unused OTP to used. Expiry and attempt limits are rechecked in SQL.
    """
    filters = {'user': user, 'purpose': purpose, 'is_used': False}
    if otp_id is not None:
        filters['pk'] = otp_id
    if activation is not None:
        filters['activation'] = activation

    otp = OTP.objects.filter(**filters).order_by('-created_at').first()
    if otp is None:
        return None, 'missing'

    now = timezone.now()
    if otp.expires_at <= now:
        return None, 'expired'
    if otp.attempts >= OTP.MAX_ATTEMPTS:
        return None, 'attempts'

    valid_code = check_password(code, otp.code)
    with transaction.atomic():
        current = OTP.objects.filter(
            pk=otp.pk, user=user, purpose=purpose, activation=activation,
            is_used=False, expires_at__gt=now, attempts__lt=OTP.MAX_ATTEMPTS,
        )
        if valid_code:
            changed = current.update(is_used=True)
            if changed == 1:
                return otp, None
            return None, 'consumed'

        changed = current.update(attempts=F('attempts') + 1)
        if changed == 1:
            return None, 'invalid'

    # A concurrent request may have consumed/expired the code or reached the
    # attempt limit while this request was checking the password hash.
    latest = OTP.objects.filter(pk=otp.pk).first()
    if latest is None or latest.is_used:
        return None, 'consumed'
    if latest.expires_at <= timezone.now():
        return None, 'expired'
    if latest.attempts >= OTP.MAX_ATTEMPTS:
        return None, 'attempts'
    return None, 'invalid'
