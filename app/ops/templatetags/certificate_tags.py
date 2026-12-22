"""{% certificate_health as c %}: the certificate card on Health (expiry reminders at 30 and 7 days)."""
from django import template

from ops import certificate

register = template.Library()

PILLS = {"ok": "is-ok", "warn": "is-warn", "problem": "is-danger", "off": "is-muted"}
WORDS = {"ok": "OK", "warn": "Warning", "problem": "Problem", "off": "Not set"}


@register.simple_tag
def certificate_health():
    try:
        card = certificate.health()
    except Exception:
        card = {"state": "off", "title": "Certificate", "detail": "Could not be read."}
    card["pill"] = PILLS.get(card["state"], "is-muted")
    card["word"] = WORDS.get(card["state"], "")
    return card
