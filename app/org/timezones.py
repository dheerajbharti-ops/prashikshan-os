"""One time zone for the whole site.

Times are stored in UTC and shown in the site's zone: the `time_zone` setting in the admin
console, or the server's TIME_ZONE when that is empty (UTC unless the installer set it).
`SiteTimeZoneMiddleware` switches it on for every page; jobs run from the command line call
`activate_site_zone()` first, so "today" means the same day everywhere.
"""
import datetime
import zoneinfo

from django.conf import settings
from django.utils import timezone


def zone_names():
    """Every zone name this server knows, sorted, for the settings list."""
    return sorted(n for n in zoneinfo.available_timezones() if "/" in n and not n.startswith(("Etc/", "posix/", "right/")))


def is_zone(name):
    try:
        zoneinfo.ZoneInfo(str(name))
    except (KeyError, ValueError, OSError):
        return False
    return True


def site_zone_name(site=None):
    """The zone in use: the site's own, else the server's, else UTC."""
    if site is None:
        from .models import SiteSettings

        site = SiteSettings.get()
    for name in (site.time_zone, settings.TIME_ZONE):
        if name and is_zone(name):
            return name
    return "UTC"


def activate_site_zone(site=None):
    name = site_zone_name(site)
    timezone.activate(zoneinfo.ZoneInfo(name))
    return name


def offset_text(name, when=None):
    """"UTC+01:00" for a zone at a moment (now by default)."""
    when = when or timezone.now()
    offset = when.astimezone(zoneinfo.ZoneInfo(name)).utcoffset() or datetime.timedelta()
    minutes = int(offset.total_seconds() // 60)
    if minutes == 0:
        return "UTC"
    sign = "+" if minutes > 0 else "-"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def zone_note(site=None):
    """One plain line for pages where the exact time matters."""
    name = site_zone_name(site)
    if name == "UTC":
        return "Times are shown in UTC."
    return f"Times are shown in {name.replace('_', ' ')} time ({offset_text(name)})."


class SiteTimeZoneMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        activate_site_zone()
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
