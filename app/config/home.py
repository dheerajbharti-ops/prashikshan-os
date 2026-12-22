"""Home page sections. Each module app adds its own block without editing shared files.

In your app's `apps.py`:

    def ready(self):
        from config.home import register_home_section
        from . import home
        register_home_section("planner.today", ["instructor"], home.today, order=10)

`render_fn(request)` returns an HTML string (normally `render_to_string(template, ctx, request)`)
or "" to show nothing for this user. `tiers` lists the tiers that see the section; a Super
Admin sees a section only when "super_admin" is listed.
"""
from django.utils.safestring import mark_safe

_sections = {}


def register_home_section(key, tiers, render_fn, order=100):
    _sections[key] = {"key": key, "tiers": frozenset(tiers), "render": render_fn, "order": order}


def registered_sections():
    """Every registered section, in Home order: [{"key", "tiers", "render", "order"}]."""
    return sorted(_sections.values(), key=lambda s: (s["order"], s["key"]))


def show_detail(request):
    """Whether a section shows its lists in full. Home sets `request.home_detail` from its
    "Show detail" switch (plain by default: a count and one link); a section rendered
    anywhere else is shown in full."""
    return getattr(request, "home_detail", True)


def sections_for(request):
    """Rendered HTML blocks for this user, in order. A section the Super Admin has hidden for
    this tier (Settings, Home and menu) is left out; that is visibility only."""
    from org.appearance import home_hidden_for
    from org.models import SiteSettings

    hidden = home_hidden_for(SiteSettings.get(), request.user.tier)
    blocks = []
    for section in registered_sections():
        if request.user.tier in section["tiers"] and section["key"] not in hidden:
            html = section["render"](request)
            if html:
                blocks.append({"key": section["key"], "html": mark_safe(html)})
    return blocks
