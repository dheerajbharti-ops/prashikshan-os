"""Local sign-in rules (lockout) and sign-on group mapping. Pure logic, no HTTP."""
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import authenticate
from django.utils import timezone

from .audit import audit
from .models import TIER_ORDER, GroupMapping, User



def sign_in_error():
    """The one answer to every failed local sign-in. It is the same whether the name exists,
    the password is wrong or the account is locked, so the page never tells an outsider
    which user names are real; the lock rule is stated every time instead."""
    return ("That user name and password do not match. Check both and try again. "
            f"After {settings.LOCKOUT_ATTEMPTS} wrong passwords in a row an account is locked for "
            f"{settings.LOCKOUT_MINUTES} minutes; an administrator can unlock it sooner.")


# Session key holding the directory groups from the last sign-on or silent renewal.
SSO_GROUPS_SESSION_KEY = "sso_groups"
OIDC_BACKEND_PATH = "accounts.backends.GroupMappingOIDCBackend"


def local_authenticate(request, username, password):
    """Return (user, "") on success or (None, message). Applies the lockout rule:
    LOCKOUT_ATTEMPTS failures in a row lock the account for LOCKOUT_MINUTES."""
    username = (username or "").strip()
    known = User.objects.filter(username__iexact=username, source=User.Source.LOCAL).first()
    if known and known.is_locked:
        audit(None, "login.blocked", known, request=request, summary=f"Locked account: {known.username}")
        return None, sign_in_error()
    user = authenticate(request, username=known.username if known else username, password=password)
    if user is not None and user.source == User.Source.LOCAL:
        if user.failed_logins or user.locked_until:
            user.failed_logins, user.locked_until = 0, None
            user.save(update_fields=["failed_logins", "locked_until"])
        return user, ""
    if known:
        known.failed_logins += 1
        if known.failed_logins >= settings.LOCKOUT_ATTEMPTS:
            known.failed_logins = 0
            known.locked_until = timezone.now() + timedelta(minutes=settings.LOCKOUT_MINUTES)
        known.save(update_fields=["failed_logins", "locked_until"])
    audit(None, "login.failed", known, request=request, summary=f"Failed sign-in: {username[:100]}")
    return None, sign_in_error()


def _norm_group(name):
    return str(name).strip().lstrip("/").lower()


def resolve_access(groups):
    """Match directory groups against GroupMapping.

    Returns (tier, is_supervisor, is_coordinator), or None when no group is mapped.
    The highest mapped tier wins; flags from every matching row are combined and
    only apply to instructors."""
    wanted = {_norm_group(g) for g in (groups or [])}
    rows = [m for m in GroupMapping.objects.all() if _norm_group(m.external_group) in wanted]
    if not rows:
        return None
    tier = max((m.tier for m in rows), key=lambda t: TIER_ORDER.get(t, 0))
    is_instructor = tier == "instructor"
    return (
        tier,
        is_instructor and any(m.is_supervisor for m in rows),
        is_instructor and any(m.is_coordinator for m in rows),
    )


def keep_nomination(user, access):
    """A supervisor nominated in the app by a Super Admin stays one while their groups still make
    them an instructor: (tier, is_supervisor, is_coordinator) with the nomination folded in."""
    tier, supervisor, coordinator = access
    if tier == "instructor" and getattr(user, "supervisor_nominated_at", None) is not None:
        supervisor = True
    return tier, supervisor, coordinator


def apply_access(user, groups):
    """Set tier and flags on a sign-on user from their groups. Returns True if changed."""
    access = keep_nomination(user, resolve_access(groups) or ("", False, False))
    current = (user.tier, user.is_supervisor, user.is_coordinator)
    user.tier, user.is_supervisor, user.is_coordinator = access
    return current != access


def provider_logout_url(request):
    """Address that also ends the sign-on session, or "" for local sessions."""
    id_token = request.session.get("oidc_id_token")
    endpoint = getattr(settings, "OIDC_OP_LOGOUT_ENDPOINT", "")
    if not (settings.FEATURES.get("sso") and id_token and endpoint):
        return ""
    back = request.build_absolute_uri("/login/")
    return f"{endpoint}?{urlencode({'id_token_hint': id_token, 'post_logout_redirect_uri': back})}"
