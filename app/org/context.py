"""Template context available on every page: branding, theme, terms, navigation, unread count."""
from django.conf import settings

from config.features import flags

from .models import SiteSettings
from .nav import nav_for
from .roles import zone_of
from .terms import all_terms, role_label


def site(request):
    settings_row = SiteSettings.get()
    user = getattr(request, "user", None)
    signed_in = bool(user and user.is_authenticated)
    match = getattr(request, "resolver_match", None)
    terms = all_terms(settings_row)
    zone, zone_words = zone_of(request, terms) if signed_in else ("", "")
    from .appearance import ui_for

    return {
        # Mode and density for <html>: the person's own choice, else the site's default.
        "ui": ui_for(user, settings_row),
        "site": settings_row,
        "terms": terms,
        # The zone this screen belongs to ("admin", "restricted" or ""), and who it is for.
        "zone": zone,
        "zone_words": zone_words,
        "nav_items": nav_for(user, settings_row, request) if signed_in else [],
        "unread_count": user.notifications.filter(read_at__isnull=True).count() if signed_in else 0,
        "role_label": role_label(user, settings_row) if signed_in else "",
        "page_key": match.view_name if match else "",
        "features": flags(),
        "edition": settings.EDITION,
        "app_version": settings.APP_VERSION,
    }
