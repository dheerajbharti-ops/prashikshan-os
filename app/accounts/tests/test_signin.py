from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, User
from accounts.testing import PASSWORD, make_user


class LocalSignInTests(TestCase):
    def setUp(self):
        self.user = make_user("asha")
        self.url = reverse("login_local")

    def post(self, password):
        return self.client.post(self.url, {"username": "asha", "password": password})

    def test_pages_open_without_sign_in(self):
        self.assertEqual(self.client.get(reverse("login")).status_code, 200)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})

    def test_everything_else_needs_sign_in(self):
        for name in ("home", "planner:index", "notifications", "ops:index"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302, name)
            self.assertTrue(response.url.startswith("/login/"), name)

    def test_good_password_signs_in_and_is_audited(self):
        response = self.post(PASSWORD)
        self.assertRedirects(response, reverse("home"))
        self.assertTrue(AuditEvent.objects.filter(action="login", actor=self.user).exists())

    def test_user_name_is_not_case_sensitive(self):
        response = self.client.post(self.url, {"username": "ASHA", "password": PASSWORD})
        self.assertRedirects(response, reverse("home"))

    def test_next_must_be_local(self):
        response = self.client.post(self.url + "?next=//elsewhere.example/x", {"username": "asha", "password": PASSWORD})
        self.assertRedirects(response, reverse("home"))
        self.client.post(reverse("logout"))
        response = self.client.post(self.url + "?next=/notifications/", {"username": "asha", "password": PASSWORD})
        self.assertRedirects(response, "/notifications/")

    def test_bad_password_is_counted_and_audited(self):
        response = self.post("wrong")
        self.assertContains(response, "do not match")
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_logins, 1)
        self.assertTrue(AuditEvent.objects.filter(action="login.failed").exists())

    def test_five_failures_lock_for_fifteen_minutes(self):
        for _ in range(settings.LOCKOUT_ATTEMPTS - 1):
            self.post("wrong")
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_locked)
        response = self.post("wrong")
        self.assertContains(response, "locked")
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_locked)
        remaining = self.user.locked_until - timezone.now()
        self.assertTrue(timedelta(minutes=14) < remaining <= timedelta(minutes=15))
        # The right password does not help while locked.
        self.assertContains(self.post(PASSWORD), "locked")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_answer_never_tells_whether_a_user_name_exists(self):
        """A real name that becomes locked and a name nobody has get the same words every time."""
        def answer(response):
            self.assertEqual(response.status_code, 200)
            return [str(e) for e in response.context["form"].non_field_errors()] or \
                [str(m) for m in response.context["messages"]]

        real, invented = [], []
        for _ in range(settings.LOCKOUT_ATTEMPTS + 2):
            real.append(answer(self.post("wrong")))
            invented.append(answer(self.client.post(self.url, {"username": "nobody.here", "password": "wrong"})))
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_locked)
        self.assertEqual(real, invented)
        self.assertEqual(len({tuple(a) for a in real}), 1, "the same words before, at and after the lock")
        self.assertTrue(real[0] and "locked for 15 minutes" in real[0][0])
        self.assertEqual(answer(self.post(PASSWORD)), real[0], "and for the right password while locked")

    def test_lock_expires(self):
        User.objects.filter(pk=self.user.pk).update(locked_until=timezone.now() - timedelta(seconds=1))
        self.assertRedirects(self.post(PASSWORD), reverse("home"))

    def test_success_resets_the_count(self):
        self.post("wrong")
        self.post(PASSWORD)
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_logins, 0)

    def test_unknown_user_gets_the_same_message(self):
        response = self.client.post(self.url, {"username": "nobody", "password": "x"})
        self.assertContains(response, "do not match")

    def test_sign_out_needs_post(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)


class ForcedPasswordChangeTests(TestCase):
    def setUp(self):
        self.user = make_user("admin", tier="super_admin", must_change_password=True)
        self.client.force_login(self.user)

    def test_every_page_redirects_until_changed(self):
        for name in ("home", "ops:index", "notifications"):
            self.assertRedirects(self.client.get(reverse(name)), reverse("password_change"))

    def test_changing_the_password_clears_the_flag(self):
        new = "a-much-better-passphrase-91"
        response = self.client.post(
            reverse("password_change"), {"old_password": PASSWORD, "new_password1": new, "new_password2": new}
        )
        self.assertRedirects(response, reverse("home"))
        self.user.refresh_from_db()
        self.assertFalse(self.user.must_change_password)
        self.assertTrue(self.user.check_password(new))
        self.assertTrue(AuditEvent.objects.filter(action="user.password_change").exists())

    def test_weak_password_is_refused(self):
        response = self.client.post(
            reverse("password_change"), {"old_password": PASSWORD, "new_password1": "short", "new_password2": "short"}
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.must_change_password)


class SessionAndAccessTests(TestCase):
    def test_no_role_shows_the_no_access_page(self):
        self.client.force_login(make_user("newcomer", tier=""))
        self.assertRedirects(self.client.get(reverse("home")), reverse("no_access"), target_status_code=403)
        self.assertContains(self.client.get(reverse("no_access")), "no role yet", status_code=403)

    def test_idle_session_is_signed_out(self):
        self.client.force_login(make_user("asha"))
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)
        later = timezone.now().timestamp() + settings.SESSION_IDLE_SECONDS + 5
        with mock.patch("accounts.middleware.time.time", return_value=later):
            self.assertRedirects(self.client.get(reverse("home")), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_session_ends_after_the_absolute_limit(self):
        self.client.force_login(make_user("asha"))
        start = timezone.now().timestamp()
        step = settings.SESSION_IDLE_SECONDS - 60
        moment = start
        while moment + step < start + settings.SESSION_ABSOLUTE_SECONDS:
            moment += step
            with mock.patch("accounts.middleware.time.time", return_value=moment):
                self.assertEqual(self.client.get(reverse("home")).status_code, 200)
        with mock.patch("accounts.middleware.time.time", return_value=start + settings.SESSION_ABSOLUTE_SECONDS + 5):
            self.assertRedirects(self.client.get(reverse("home")), reverse("login"))


class SecurityHeaderTests(TestCase):
    def test_headers(self):
        response = self.client.get(reverse("login"))
        csp = response.headers["Content-Security-Policy"]
        for part in ("default-src 'self'", "script-src 'self'", "style-src 'self'", "frame-ancestors 'none'"):
            self.assertIn(part, csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "same-origin")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_built_in_admin_is_not_exposed(self):
        self.client.force_login(make_user("root", tier="super_admin"))
        self.assertEqual(self.client.get("/admin/").status_code, 404)

    def test_pages_have_no_inline_script_or_style(self):
        self.client.force_login(make_user("asha"))
        for name in ("home", "planner:index", "notifications"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertNotIn("style=", html, name)
            self.assertNotIn("<style", html, name)
            self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)", name)
            self.assertNotRegex(html, r"https?://", name)


class BootstrapAdminTests(TestCase):
    def test_creates_admin_once(self):
        env = {"BOOTSTRAP_ADMIN_USER": "breakglass", "BOOTSTRAP_ADMIN_PASSWORD": PASSWORD}
        with mock.patch.dict("os.environ", env):
            call_command("bootstrap_admin", verbosity=0, stdout=mock.Mock())
            call_command("bootstrap_admin", verbosity=0, stdout=mock.Mock())
        user = User.objects.get(username="breakglass")
        self.assertEqual((user.tier, user.source, user.must_change_password), ("super_admin", "local", True))
        self.assertTrue(user.check_password(PASSWORD))
        self.assertEqual(User.objects.count(), 1)

