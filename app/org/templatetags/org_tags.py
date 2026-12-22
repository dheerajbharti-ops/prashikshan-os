from django import template

import itertools

from org import roles
from org.terms import all_terms, form_of
from org.terms import resolve_terms as _resolve

register = template.Library()


def _terms(context):
    terms = context.get("terms")
    return all_terms() if terms is None else terms


@register.simple_tag(takes_context=True)
def term(context, key, form=""):
    """{% term "task.target_date" %} → the site's label for that key.
    {% term "batch" "plural" %}: also "lower", "plural_lower" and "a" (with a/an)."""
    return form_of(_terms(context), key, form)


@register.filter
def mapping_role(mapping):
    """A group mapping's role in the site's own words: "Instructor · Supervisor"."""
    parts = [form_of(all_terms(), f"tier.{mapping.tier}", "")]
    if mapping.is_supervisor:
        parts.append(form_of(all_terms(), "flag.supervisor", ""))
    if mapping.is_coordinator:
        parts.append(form_of(all_terms(), "flag.coordinator", ""))
    return " · ".join(parts)


@register.inclusion_tag("partials/role_marker.html", takes_context=True)
def role_marker(context, person):
    """{% role_marker person %}: the role marker (glyph in the role's tone, the role's name,
    then Supervisor / Coordinator as quiet text). `person` is a user, a group mapping or a slip."""
    return roles.marker(person, _terms(context))


@register.simple_tag(takes_context=True)
def role_scope(context, person):
    """What this person's role can do, as the end of "you can ...". Empty when there is no role."""
    return roles.scope_line(person, _terms(context))


@register.simple_tag
def scope_help_url(person):
    """Address of the "What you can and cannot do here" help page for this person's role,
    or "" when that page is not stored."""
    from django.urls import reverse

    from guide.models import HelpTopic

    audiences = getattr(person, "audiences", None) or []
    if not audiences or not HelpTopic.objects.filter(slug="scope", audience__in=audiences).exists():
        return ""
    return reverse("guide:topic", args=["scope"])


_lock_ids = itertools.count(1)


@register.inclusion_tag("partials/locked.html", takes_context=True)
def locked(context, label, *needs, small=False):
    """{% locked "New project" "supervisor" %}: a control the person can see but may not use.
    It shows a lock and the action's name, and says who can use it when pointed at or focused."""
    from org.terms import resolve_terms

    terms = _terms(context)
    who = roles.needs_words(needs, terms, article=True)
    return {
        "label": resolve_terms(label, terms=terms),
        "reason": f"Only {who} can do this." if who else "Your role does not include this.",
        "id": f"lock-{next(_lock_ids)}",
        "small": small,
    }


@register.simple_tag
def time_zone_note():
    """One line naming the zone times are shown in, for pages where the exact time matters."""
    from org.timezones import zone_note

    return zone_note()


@register.filter
def resolve_terms(text):
    """Stored text with {term:batch} placeholders → the site's own words."""
    return _resolve(text)
