from .models import SiteSettings


def site_settings(request):
    """Expose the single configured site row without creating data on reads."""
    return {'site_settings': SiteSettings.objects.first()}
