"""Single sign-on backend: the `groups` claim decides tier and flags through GroupMapping."""
from django.conf import settings
from django.core.exceptions import SuspiciousOperation
from mozilla_django_oidc.auth import OIDCAuthenticationBackend

from .audit import audit
from .models import User
from .services import SSO_GROUPS_SESSION_KEY, apply_access


class GroupMappingOIDCBackend(OIDCAuthenticationBackend):
    def get_user(self, user_id):
        """A deactivated person loses their session at the next request."""
        user = super().get_user(user_id)
        return user if user is not None and user.is_active else None

    def get_or_create_user(self, access_token, id_token, payload):
        """A deactivated person cannot sign in, and sign-on does not reactivate or change them."""
        user = super().get_or_create_user(access_token, id_token, payload)
        return user if user is not None and user.is_active else None

    def verify_claims(self, claims):
        return bool(claims.get("preferred_username"))

    def filter_users_by_claims(self, claims):
        username = claims.get("preferred_username")
        if not username:
            return User.objects.none()
        return User.objects.filter(username__iexact=username)

    def _fill(self, user, claims):
        before = (user.tier, user.is_supervisor, user.is_coordinator)
        groups = [str(g) for g in (claims.get(settings.OIDC_GROUPS_CLAIM) or [])]
        apply_access(user, groups)
        # Kept in the session so every request re-checks the role against the current
        # mappings (SignOnRecheckMiddleware); a silent renewal replaces them.
        user._sso_groups = groups
        session = getattr(getattr(self, "request", None), "session", None)
        if session is not None:
            session[SSO_GROUPS_SESSION_KEY] = groups
        user.display_name = (claims.get("name") or user.display_name or user.username)[:150]
        user.email = claims.get("email") or user.email
        user.first_name = (claims.get("given_name") or user.first_name)[:150]
        user.last_name = (claims.get("family_name") or user.last_name)[:150]
        return before != (user.tier, user.is_supervisor, user.is_coordinator)

    def create_user(self, claims):
        user = User(username=claims["preferred_username"], source=User.Source.SSO)
        user.set_unusable_password()
        self._fill(user, claims)
        user.save()
        audit(None, "user.create", user, after={"tier": user.tier, "source": "sso"}, request=getattr(self, "request", None))
        return user

    def update_user(self, user, claims):
        if user.source != User.Source.SSO:
            # A local account (for example the break-glass admin) is never taken over.
            raise SuspiciousOperation("A local account with this user name already exists.")
        if not user.is_active:
            audit(None, "login.failed", user, request=getattr(self, "request", None),
                  summary=f"Sign-on refused: {user.username} is deactivated")
            return user
        before = {"tier": user.tier, "is_supervisor": user.is_supervisor, "is_coordinator": user.is_coordinator}
        changed = self._fill(user, claims)
        user.save()
        if changed:
            after = {"tier": user.tier, "is_supervisor": user.is_supervisor, "is_coordinator": user.is_coordinator}
            audit(None, "user.role_change", user, before, after, getattr(self, "request", None))
        return user
