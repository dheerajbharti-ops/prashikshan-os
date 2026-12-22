"""How the site looks: accent, mode, density, landing scene, and which Home sections and rail
items each tier sees.

Visibility here is only visibility. Hiding a rail item or a Home section never changes what a
person may open: every permission stays in the views (accounts/permissions.py).

Accent and density never reach a page as an inline style. The accent is written into a small
generated stylesheet (`/appearance.css?v=<version>`, cached until the settings change);
mode and density are attributes on <html> that tokens.css already understands.
"""
import hashlib

from django.conf import settings

from . import colour

TIERS = ("student", "instructor", "super_admin")
MODES = ("auto", "light", "dark")
DENSITIES = ("comfortable", "compact")
# Rail items that always show: Home, and Admin for the Super Admin (the way back to these settings).
LOCKED_NAV = ("home", "ops")

# Home sections in plain words; a section added later without a line here shows its key.
HOME_SECTION_LABELS = {
    "ops.setup": "Setup progress",
    "ops.next_steps": "What to do next after setup",
    "ops.password_requests": "Requests for a new password",
    "capacity.attention": "Capacity warnings",
    "batches.decisions": "Go-live and training-plan decisions waiting for you",
    "capacity.my_week": "Your teaching load this week",
    "batches.student": "Your {term:batch:lower} and its dates",
    "courses.student_week": "Your timetable this week",
    "tasks.due_soon": "Tasks due soon",
    "tasks.approvals": "Waiting for your approval",
    "tasks.stale": "Stale tasks to pick up",
    "planner.today": "Today and tomorrow in the planner",
}


def tokens_path():
    return settings.BASE_DIR / "static" / "css" / "tokens.css"


def themes():
    return colour.themes_from_file(tokens_path())


# --------------------------------------------------------------------------- accent


def site_accent(site):
    """{"light", "light_ink", "dark", "dark_ink"} for the site's accent, or None for the theme's own."""
    if site.accent == "custom":
        light = (site.accent_custom or "").upper()
        if not colour.HEX.match(light):
            return None
        dark = (site.accent_custom_dark or "").upper()
        if not colour.HEX.match(dark):
            dark = colour.derive_dark(light, themes()) or ""
        if not dark:
            return None
        return {"light": light, "light_ink": colour.best_ink(light, "light"),
                "dark": dark, "dark_ink": colour.best_ink(dark, "dark")}
    found = colour.accent(site.accent)
    return {k: found[k] for k in ("light", "light_ink", "dark", "dark_ink")} if found else None


def check_custom(light, dark=""):
    """Measure a custom accent. Returns {"ok", "light", "dark" (the colours used), "light_ink",
    "dark_ink", "report"}; "dark" is worked out from the light colour when not given."""
    light = (light or "").strip().upper()
    dark = (dark or "").strip().upper()
    found = themes()
    derived = False
    if not dark:
        dark = colour.derive_dark(light, found) or light
        derived = True
    light_ink, dark_ink = colour.best_ink(light, "light"), colour.best_ink(dark, "dark")
    report = colour.check_pair(found, light, light_ink, dark, dark_ink)
    return {"ok": report["ok"], "light": light, "dark": dark, "light_ink": light_ink, "dark_ink": dark_ink,
            "derived": derived, "report": report}


def _vars(values, prefix=""):
    return (f"--brand-accent{prefix}: {values['light' if not prefix else 'dark']}; "
            f"--brand-accent{prefix}-ink: {values['light_ink' if not prefix else 'dark_ink']};")


def stylesheet(site):
    """The generated stylesheet: the site accent on :root, then one rule per offered accent
    for the swatches and the live preview on the Appearance screen."""
    lines = ["/* Site appearance, generated from Settings. Do not edit: change it in Admin, Settings. */"]
    chosen = site_accent(site)
    if chosen:
        lines.append(":root { " + _vars(chosen) + " " + _vars(chosen, "-dark") + " }")
    for row in colour.ACCENTS:
        values = colour.accent(row[0])
        lines.append(f'[data-accent="{row[0]}"] {{ ' + _vars(values) + " " + _vars(values, "-dark") + " }")
    # The theme's own accent: the override is dropped, so each theme falls back to its default.
    lines.append('[data-accent="theme"] { --brand-accent: initial; --brand-accent-ink: initial; '
                 "--brand-accent-dark: initial; --brand-accent-dark-ink: initial; }")
    return "\n".join(lines) + "\n"


def stylesheet_version(site):
    return hashlib.sha256(stylesheet(site).encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------------------------------- mode and density


def ui_for(user, site):
    """{"mode", "density", "personal"} for <html>: the person's own choice where they made one,
    otherwise the site's default."""
    signed_in = bool(user and user.is_authenticated)
    mode = getattr(user, "pref_mode", "") if signed_in else ""
    density = getattr(user, "pref_density", "") if signed_in else ""
    mode = mode if mode in MODES else (site.default_mode if site.default_mode in MODES else "auto")
    density = density if density in DENSITIES else (site.density if site.density in DENSITIES else "comfortable")
    return {"mode": mode, "density": density, "personal": signed_in}


# --------------------------------------------------------------------------- visibility


def _hidden(mapping, tier):
    if not isinstance(mapping, dict):
        return set()
    found = mapping.get(tier) or []
    return {str(k) for k in found} if isinstance(found, list) else set()


def home_hidden_for(site, tier):
    return _hidden(site.home_hidden, tier)


def nav_hidden_for(site, tier):
    return _hidden(site.nav_hidden, tier) - set(LOCKED_NAV)


def nav_rank(site):
    """{key: position} from the saved rail order."""
    order = site.nav_order if isinstance(site.nav_order, list) else []
    return {str(key): i for i, key in enumerate(order)}


def section_label(key, terms=None):
    from .terms import resolve_terms

    return resolve_terms(HOME_SECTION_LABELS.get(key, key), terms=terms)


def _stand_in(tier):
    """An unsaved person of this tier, to ask a rail item's own test who could ever see it."""
    from accounts.models import User

    return User(tier=tier, is_supervisor=True, is_coordinator=True)


def tier_label(tier, terms=None):
    from .terms import all_terms, form_of

    return form_of(terms or all_terms(), f"tier.{tier}", "")


def home_table(site):
    """Rows for the Home sections screen: [{"key", "label", "cells": [{"tier", "name", "shown"}]}],
    with a cell only for the tiers the section is made for."""
    from config.home import registered_sections

    rows = []
    for section in registered_sections():
        cells = [{"tier": tier, "name": f"home__{section['key']}__{tier}",
                  "shown": section["key"] not in home_hidden_for(site, tier)}
                 for tier in TIERS if tier in section["tiers"]]
        if cells:
            rows.append({"key": section["key"], "label": section_label(section["key"]), "cells": cells})
    return rows


def nav_table(site):
    """Rows for the rail screen, in the current order: [{"key", "label", "locked", "position",
    "cells": [{"tier", "name", "shown"}]}], a cell for each tier the item can ever be shown to."""
    from .nav import ordered_items
    from .terms import all_terms, form_of

    terms = all_terms(site)
    rows = []
    for position, item in enumerate(ordered_items(site), start=1):
        tiers = [t for t in TIERS if item["test"](_stand_in(t), site)]
        if not tiers:
            continue
        label = item["label"]
        if isinstance(label, tuple):
            label = form_of(terms, *label)
        locked = item["key"] in LOCKED_NAV
        rows.append({"key": item["key"], "label": label, "locked": locked, "position": position,
                     "cells": [{"tier": t, "name": f"nav__{item['key']}__{t}",
                                "shown": locked or item["key"] not in nav_hidden_for(site, t)} for t in tiers]})
    return rows


def start_choices(user, site):
    """[(key, label)] a person may pick as the page they land on after signing in."""
    from .nav import nav_for

    return [(item["key"], item["label"]) for item in nav_for(user, site) if item["key"] != "ops"]


def start_url(user, site):
    """The address of this person's start page, or "" for Home (or a page they no longer see)."""
    key = getattr(user, "start_page", "") or ""
    if not key or key == "home":
        return ""
    from .nav import nav_for

    for item in nav_for(user, site):
        if item["key"] == key:
            return item["url"]
    return ""


# --------------------------------------------------------------------------- defaults

APPEARANCE_DEFAULTS = {"theme": "aurora", "accent": "", "accent_custom": "", "accent_custom_dark": "",
                       "default_mode": "auto", "density": "comfortable", "landing_scene": True,
                       "landing_headline": "", "landing_subline": ""}
LAYOUT_DEFAULTS = {"home_hidden": {}, "nav_hidden": {}, "nav_order": []}


def restore(site, defaults):
    """Put the given fields back to the product's own values (the caller saves and audits)."""
    for name, value in defaults.items():
        setattr(site, name, value.copy() if isinstance(value, (dict, list)) else value)
