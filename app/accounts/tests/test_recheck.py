"""A sign-on session follows the group mappings and the directory,
not only the state at sign-in."""
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from accounts.backends import GroupMappingOIDCBackend
from accounts.models import AuditEvent, GroupMapping, User
from accounts.services import OIDC_BACKEND_PATH, SSO_GROUPS_SESSION_KEY
from accounts.testing import make_user, sign_on_settings, sso_login, urls_with_sign_on_stubs

PROVIDER = {f"OIDC_OP_{name}_ENDPOINT": f"/sso-for-tests/{name.lower()}" for name in ("TOKEN", "USER", "JWKS", "AUTHORIZATION")}
PROVIDER.update(OIDC_RP_CLIENT_ID="app", OIDC_RP_CLIENT_SECRET="not-a-secret", OIDC_RP_SIGN_ALGO="RS256")

# Used as ROOT_URLCONF when single sign-on is switched on in a test: the same in both editions.
urlpatterns = urls_with_sign_on_stubs()


def sso_user(username, tier, **extra):
    user = User(username=username, tier=tier, source=User.Source.SSO, **extra)
    user.set_unusable_password()
    user.save()
    return user


@override_settings(**sign_on_settings(sso=False), **PROVIDER)
class MappingChangesReachOpenSessions(TestCase):
    def setUp(self):
        self.admins = GroupMapping.objects.create(external_group="trn-admins", tier="super_admin")
        self.user = sso_user("sso.admin", "super_admin")
        sso_login(self.client, self.user, ["trn-admins"])

    def test_deleted_mapping_ends_access_at_the_next_request(self):
        self.assertEqual(self.client.get(reverse("ops:users")).status_code, 200)
        self.admins.delete()
        response = self.client.get(reverse("ops:users"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("no_access"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.tier, "")
        event = AuditEvent.objects.get(action="user.role_change", entity_id=str(self.user.pk))
        self.assertEqual((event.before["tier"], event.after["tier"]), ("super_admin", ""))

    def test_lowered_mapping_takes_effect_at_the_next_request(self):
        GroupMapping.objects.filter(pk=self.admins.pk).update(tier="student")
        self.assertEqual(self.client.get(reverse("ops:users")).status_code, 403)
        self.user.refresh_from_db()
        self.assertEqual(self.user.tier, "student")

    def test_session_without_stored_groups_is_ended_when_sign_on_is_off(self):
        other = sso_user("sso.other", "super_admin")
        self.client.force_login(other, backend=OIDC_BACKEND_PATH)   # no groups recorded
        response = self.client.get(reverse("ops:users"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_local_sessions_are_not_touched(self):
        local = make_user("root.admin", tier="super_admin")
        self.client.force_login(local)
        self.admins.delete()
        self.assertEqual(self.client.get(reverse("ops:users")).status_code, 200)


@override_settings(**sign_on_settings(), ROOT_URLCONF=__name__, OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS=300, **PROVIDER)
class SilentRenewal(TestCase):
    def setUp(self):
        GroupMapping.objects.create(external_group="trn-instructors", tier="instructor")
        self.user = sso_user("mira", "instructor")
        sso_login(self.client, self.user, ["trn-instructors"])

    def expire(self):
        session = self.client.session
        session["oidc_id_token_expiration"] = time.time() - 1
        session.save()

    def test_within_the_interval_pages_load_normally(self):
        self.assertEqual(self.client.get(reverse("planner:index")).status_code, 200)

    def test_after_the_interval_the_next_page_renews_silently(self):
        self.expire()
        response = self.client.get(reverse("planner:index"))
        self.assertEqual(response.status_code, 302)
        url = urlsplit(response.url)
        self.assertEqual(url.path, "/sso-for-tests/authorization")
        self.assertEqual(parse_qs(url.query)["prompt"], ["none"])
        self.assertEqual(self.client.session["oidc_login_next"], reverse("planner:index"))

    def test_session_without_stored_groups_is_renewed_at_once(self):
        session = self.client.session
        del session[SSO_GROUPS_SESSION_KEY]
        session.save()
        response = self.client.get(reverse("planner:index"))
        self.assertEqual(urlsplit(response.url).path, "/sso-for-tests/authorization")

    def test_sign_on_pages_and_sign_out_are_never_redirected(self):
        self.expire()
        self.assertEqual(self.client.get("/oidc/callback/").status_code, 200)
        self.assertEqual(self.client.post(reverse("logout")).status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_renewal_stores_the_fresh_groups(self):
        """What the sign-on callback does on renewal: the new claim replaces the stored groups."""
        request = RequestFactory().get("/oidc/callback/")
        request.session = self.client.session
        backend = GroupMappingOIDCBackend.__new__(GroupMappingOIDCBackend)
        backend.request = request
        backend.update_user(self.user, {"preferred_username": "mira", "groups": ["other"]})
        self.assertEqual(request.session[SSO_GROUPS_SESSION_KEY], ["other"])
        self.user.refresh_from_db()
        self.assertEqual(self.user.tier, "")


class SignInStoresGroups(TestCase):
    def test_login_signal_keeps_the_groups_after_the_session_is_reset(self):
        from django.contrib.auth.signals import user_logged_in

        user = sso_user("mira", "instructor")
        user._sso_groups = ["trn-instructors"]
        request = SimpleNamespace(session={}, META={})
        user_logged_in.send(sender=User, request=request, user=user)
        self.assertEqual(request.session[SSO_GROUPS_SESSION_KEY], ["trn-instructors"])


ENDPOINT = "https://sso.example.test/realms/training/protocol/openid-connect/logout"


@override_settings(**sign_on_settings(), **PROVIDER, OIDC_OP_LOGOUT_ENDPOINT=ENDPOINT, ROOT_URLCONF=__name__)
class DirectorySignOut(TestCase):
    """Signing out of the app also ends the directory session (RP-initiated logout)."""

    def test_sign_out_goes_through_the_sign_on_service_with_the_token(self):
        person = sso_user("dir.person", "student")
        sso_login(self.client, person, ["students"])
        session = self.client.session
        session["oidc_id_token"] = "header.payload.signature"
        session.save()
        response = self.client.post(reverse("logout"))
        target = urlsplit(response["Location"])
        self.assertEqual(f"{target.scheme}://{target.netloc}{target.path}", ENDPOINT)
        query = parse_qs(target.query)
        self.assertEqual(query["id_token_hint"], ["header.payload.signature"])
        self.assertEqual(query["post_logout_redirect_uri"], ["http://testserver/login/"])
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_local_sign_out_stays_here(self):
        self.client.force_login(make_user("local.person"))
        self.assertRedirects(self.client.post(reverse("logout")), reverse("login"), fetch_redirect_response=False)
