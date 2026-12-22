"""The left rail. At most seven plain nouns, plus Admin for a Super Admin.

A new page normally needs nothing here. To add or change an item call
`register_nav_item` from your app's `ready()`.
"""
from django.urls import NoReverseMatch, reverse

from .terms import all_terms, form_of

_items = {}


def register_nav_item(key, label, url_name, test, order):
    """`key` is the URL namespace the item lights up for; `test(user, site)` decides who sees it.
    `label` is plain words, or (term key, form) for a word the organisation may rename."""
    _items[key] = {"key": key, "label": label, "url_name": url_name, "test": test, "order": order}


def _staff(user, site):
    return user.is_staff_tier


def _everyone(user, site):
    return bool(user.tier)


def _courses(user, site):
    return user.is_staff_tier or (user.is_student and site.student_portal_enabled)


register_nav_item("home", "Home", "home", _everyone, 10)
register_nav_item("planner", "Planner", "planner:index", _staff, 20)
register_nav_item("tasks", "Tasks", "tasks:index", _staff, 30)
register_nav_item("courses", "Courses", "courses:index", _courses, 40)
register_nav_item("capacity", "Capacity", "capacity:index", _staff, 50)
register_nav_item("batches", ("batch", "plural"), "batches:index", _staff, 60)
register_nav_item("guide", "Help", "guide:index", _everyone, 70)
register_nav_item("ops", "Admin", "ops:index", lambda user, site: user.is_super_admin, 80)

# Namespaces that light up another item (imports live under Admin).
ALIASES = {"ingest": "ops"}


def ordered_items(site):
    """Every registered item in rail order: the order saved in Settings first, then the rest by
    their own `order`."""
    from .appearance import nav_rank

    rank = nav_rank(site)
    return sorted(_items.values(), key=lambda i: (rank.get(i["key"], len(rank)), i["order"]))


def nav_for(user, site, request=None):
    """Items this user may use: [{"key", "label", "url", "current"}]. An item the Super Admin hid
    for this tier (Settings, Home and menu) is left out of the rail; its pages stay as open or as
    shut as before, because permissions live in the views."""
    if not user.is_authenticated or not user.tier:
        return []
    from .appearance import nav_hidden_for

    match = getattr(request, "resolver_match", None)
    active = "home"
    if match and match.namespace:
        active = ALIASES.get(match.namespaces[0], match.namespaces[0])
    elif match and match.url_name != "home":
        active = ""
    found, terms = [], all_terms(site)
    hidden = nav_hidden_for(site, user.tier)
    for item in ordered_items(site):
        if item["key"] in hidden or not item["test"](user, site):
            continue
        try:
            url = reverse(item["url_name"])
        except NoReverseMatch:
            continue
        label = item["label"]
        if isinstance(label, tuple):
            label = form_of(terms, *label)
        found.append({"key": item["key"], "label": label, "url": url, "current": item["key"] == active})
    return found
