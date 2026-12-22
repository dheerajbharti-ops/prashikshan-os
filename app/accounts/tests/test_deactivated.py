"""A deactivated person cannot sign in by either route, and loses a session they already have."""
from unittest import mock

from django.contrib.auth import BACKEND_SESSION_KEY
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.backends import GroupMappingOIDCBackend
from accounts.models import AuditEvent, GroupMapping, User
from accounts.testing import PASSWORD, make_user, sso_login

OIDC = "accounts.backends.GroupMappingOIDCBackend"
BOTH = ["django.contrib.auth.backends.ModelBackend", OIDC]


class DeactivatedLocalTests(TestCase):
    def test_cannot_sign_in_locally(self):
        make_user("asha", is_active=False)
        response = self.client.post(reverse("login_local"), {"username": "asha", "password": PASSWORD})
        self.assertContains(response, "do not match")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(AuditEvent.objects.filter(action="login.failed").exists())

    def test_existing_local_session_ends_at_the_next_request(self):
        user = make_user("asha")
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("planner:index")).status_code, 200)
        User.objects.filter(pk=user.pk).update(is_active=False)
        response = self.client.get(reverse("planner:index"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))
        response = self.client.post(reverse("tasks:new"), {"title": "x"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))


# Enough provider settings for the backend to be built; nothing is ever contacted.
PROVIDER = {f"OIDC_OP_{name}_ENDPOINT": f"/sso-for-tests/{name.lower()}" for name in ("TOKEN", "USER", "JWKS", "AUTHORIZATION")}
PROVIDER.update(OIDC_RP_CLIENT_ID="app", OIDC_RP_CLIENT_SECRET="not-a-secret", OIDC_RP_SIGN_ALGO="RS256")


@override_settings(AUTHENTICATION_BACKENDS=BOTH, **PROVIDER)
class DeactivatedSignOnTests(TestCase):
    def setUp(self):
        GroupMapping.objects.create(external_group="trn-instructors", tier="instructor")
        self.backend = GroupMappingOIDCBackend.__new__(GroupMappingOIDCBackend)  # no provider settings needed
        self.backend.UserModel = User
        self.claims = {"preferred_username": "mira", "name": "Mira Rao", "groups": ["trn-instructors"]}
        self.user = self.backend.create_user(self.claims)

    def sign_on(self, claims=None):
        with mock.patch.object(GroupMappingOIDCBackend, "get_userinfo", return_value=claims or self.claims):
            return self.backend.get_or_create_user("access", "id", {})

    def test_active_person_signs_on(self):
        self.assertEqual(self.sign_on(), self.user)

    def test_deactivated_person_is_refused_and_not_changed(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False, tier="instructor")
        self.assertIsNone(self.sign_on({**self.claims, "name": "Changed Name", "groups": []}))
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertEqual((self.user.display_name, self.user.tier), ("Mira Rao", "instructor"))
        self.assertTrue(AuditEvent.objects.filter(action="login.failed", entity_id=str(self.user.pk)).exists())
        self.assertEqual(User.objects.count(), 1, "no second account is made for the same name")

    def test_backend_does_not_load_a_deactivated_user_for_a_session(self):
        self.assertEqual(self.backend.get_user(self.user.pk), self.user)
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertIsNone(self.backend.get_user(self.user.pk))

    def test_existing_sign_on_session_ends_at_the_next_request(self):
        sso_login(self.client, self.user, ["trn-instructors"])
        self.assertEqual(self.client.session[BACKEND_SESSION_KEY], OIDC)
        self.assertEqual(self.client.get(reverse("planner:index")).status_code, 200)
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        response = self.client.get(reverse("planner:index"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))
        self.assertNotIn("_auth_user_id", self.client.session)
