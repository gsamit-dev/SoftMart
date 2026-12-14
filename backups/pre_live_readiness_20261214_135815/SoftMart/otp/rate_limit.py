import hashlib

from django.core.cache import cache


def increment_window(key, *, window_seconds=900):
    """Atomically increment a counter, starting its expiry on first use."""
    if cache.add(key, 1, timeout=window_seconds):
        return 1
    try:
        return cache.incr(key)
    except ValueError:
        if cache.add(key, 1, timeout=window_seconds):
            return 1
        return cache.incr(key)


def ip_rate_limited(request, *, action, limit, window_seconds=900):
    """Apply a shared-cache fixed-window limit to an endpoint by client IP."""
    remote_ip = request.META.get('REMOTE_ADDR', 'unknown')
    ip_digest = hashlib.sha256(remote_ip.encode('utf-8')).hexdigest()[:24]
    key = f'softmart:rate-limit:{action}:{ip_digest}'
    if cache.add(key, 1, timeout=window_seconds):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:
        # The key may have expired between add() and incr().
        return increment_window(key, window_seconds=window_seconds) > limit
