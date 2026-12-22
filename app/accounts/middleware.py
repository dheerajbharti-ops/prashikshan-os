import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import BACKEND_SESSION_KEY, SESSION_KEY, logout
from django.shortcuts import redirect

from .audit import audit
from .services import OIDC_BACKEND_PATH, SSO_GROUPS_SESSION_KEY, apply_access


class SecurityHeadersMiddleware:
    """Adds the content security policy. (Frame, referrer and sniffing headers come
    from Django's own middleware, configured in settings.)"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault("Content-Security-Policy", settings.CSP_POLICY)
        return response


# Pages a signed-in user can always reach, whatever their state.
ALWAYS_OPEN = {"login", "login_local", "logout", "password_change", "password_forgotten", "no_access", "healthz",
               "brand_media", "appearance_css"}
SIGN_ON_PAGES = {"oidc_authentication_init", "oidc_authentication_callback"}


def _silent_renewal(get_response):
    """mozilla-django-oidc's SessionRefresh, limited to routes this app has."""
    from django.urls import reverse
    from django.utils.functional import cached_property
    from mozilla_django_oidc.middleware import SessionRefresh

    class Renewal(SessionRefresh):
        @cached_property
        def exempt_urls(self):  # the library default also names an "oidc_logout" route we do not have
            return {reverse(name) for name in SIGN_ON_PAGES | {"login", "logout", "healthz"}}

    return Renewal(get_response)


class SignOnRecheckMiddleware:
    """Keeps a single sign-on session's role in step with the directory.

    - Every request: tier and flags are re-derived from the groups stored at sign-on against
      the current group mappings, so a mapping that is deleted or lowered takes effect at once.
    - Every SSO_RECHECK_MINUTES (setting OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS): the next page
      load renews the session silently with the sign-on server (prompt=none). The fresh groups
      claim replaces the stored groups, so removal from a directory group takes effect then.
      If the sign-on server refuses (person disabled, session ended), the person is signed out.
    - A sign-on session without stored groups (made before this check existed) is renewed at
      once; when single sign-on is switched off it is ended instead.
    Local (break-glass) sessions are not touched."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.renewal = _silent_renewal(get_response) if settings.FEATURES.get("sso") else None

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        session = request.session
        if not user.is_authenticated or session.get(BACKEND_SESSION_KEY) != OIDC_BACKEND_PATH:
            return None
        name = request.resolver_match.view_name if request.resolver_match else ""
        if name in SIGN_ON_PAGES or name in ("logout", "healthz", "brand_media", "appearance_css"):
            return None
        groups = session.get(SSO_GROUPS_SESSION_KEY)
        if groups is None:
            if self.renewal is not None and request.method == "GET":
                session.pop("oidc_id_token_expiration", None)
                return self.renewal.process_request(request)
            logout(request)
            messages.info(request, "Please sign in again.")
            return redirect("login")
        before = {"tier": user.tier, "is_supervisor": user.is_supervisor, "is_coordinator": user.is_coordinator}
        if apply_access(user, groups):
            user.save(update_fields=["tier", "is_supervisor", "is_coordinator"])
            after = {"tier": user.tier, "is_supervisor": user.is_supervisor, "is_coordinator": user.is_coordinator}
            audit(None, "user.role_change", user, before, after, request,
                  summary=f"Role re-checked against group mappings: {user.username}"[:255])
        if self.renewal is not None:
            return self.renewal.process_request(request)  # only acts on GET once the interval is up
        return None


class AccessMiddleware:
    """For signed-in users: session time limits, forced password change, and the
    no-access page for accounts without a role."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # A session whose account no longer signs in (deactivated or removed) is thrown
        # away, so it cannot come back to life if the account is switched on again.
        if SESSION_KEY in request.session and not request.user.is_authenticated:
            request.session.flush()
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not user.is_authenticated:
            return None
        if not user.is_active:
            # Deactivated while signed in (whichever way they signed in): end the session now.
            logout(request)
            messages.info(request, "This account has been deactivated. Ask an administrator if that is a mistake.")
            return redirect("login")
        now = time.time()
        session = request.session
        started, seen = session.get("login_at", now), session.get("seen_at", now)
        if now - started > settings.SESSION_ABSOLUTE_SECONDS or now - seen > settings.SESSION_IDLE_SECONDS:
            logout(request)
            messages.info(request, "You were signed out after a period of inactivity. Sign in again to continue.")
            return redirect("login")
        if "login_at" not in session or now - seen > 60:
            session.setdefault("login_at", now)
            session["seen_at"] = now
        match = request.resolver_match
        name = match.view_name if match else ""
        if name in ALWAYS_OPEN:
            return None
        if user.must_change_password and user.source == "local":
            return redirect("password_change")
        if not user.tier:
            return redirect("no_access")
        return None
