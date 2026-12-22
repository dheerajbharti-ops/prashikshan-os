from django import template

from ops import integrity

register = template.Library()


@register.simple_tag(takes_context=True)
def integrity_alert(context):
    """True when a Super Admin should see the "program files changed" banner."""
    user = context.get("user")
    if not getattr(user, "is_authenticated", False) or not user.is_super_admin:
        return False
    return integrity.status()["status"] == "mismatch"
