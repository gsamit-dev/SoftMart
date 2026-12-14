from .models import Wishlist


def wishlist_count(request):
    """Expose the signed-in user's saved product count to the site navbar."""
    if not request.user.is_authenticated:
        return {'wishlist_count': 0}
    return {'wishlist_count': Wishlist.objects.filter(user=request.user).count()}
