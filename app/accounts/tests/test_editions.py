"""Editions: feature switches, and the accounts and passwords kept inside the app."""
import io
import json
import logging
import re

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import Http404, HttpResponse
from django.template import Context, Template
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.models import AuditEvent, Notification, PasswordRequest, User
from accounts.passwords import ALPHABET, Slip, issue_temporary_password, temporary_password, waiting_for_first_password
from accounts.testing import PASSWORD, all_features, make_user, needs_sign_on_loaded, no_features, with_features
from config.features import enabled, feature_required, flags, shown

GOOD = "plum-kettle-orbit-seven"


class SwitchTests(SimpleTestCase):
    def test_edition_sets_the_defaults(self):
        self.assertIn(settings.EDITION, ("standalone", "full"))
        self.assertEqual(set(settings.FEATURES), {"sso", "chat", "vault"})
        self.assertFalse(hasattr(settings, "OIDC_ENABLED"), "single sign-on has one switch: FEATURE_SSO")

    def test_settings_follow_the_environment(self):
        import os
        import subprocess
        import sys

        def read(**env):
            code = ("import django;from django.conf import settings as s;django.setup();"
                    "print(s.EDITION, int(s.FEATURES['sso']), int(s.FEATURES['chat']), int(s.FEATURES['vault']),"
                    "int('mozilla_django_oidc' in s.INSTALLED_APPS), int(any('SignOnRecheck' in m for m in s.MIDDLEWARE)),"
                    "len(s.AUTHENTICATION_BACKENDS))")
            base = {k: v for k, v in os.environ.items() if not k.startswith(("FEATURE_", "EDITION", "OIDC_"))}
            base.update(DJANGO_SETTINGS_MODULE="config.settings", **env)
            out = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=base, capture_output=True,
                                 text=True, timeout=120)
            return out.stdout.split() or [out.stderr[-300:]]

        self.assertEqual(read(), ["standalone", "0", "0", "0", "0", "0", "1"])
        self.assertEqual(read(EDITION="full"), ["full", "1", "1", "1", "1", "1", "2"])
        self.assertEqual(read(EDITION="standalone", FEATURE_CHAT="true"), ["standalone", "0", "1", "0", "0", "0", "1"])
        self.assertEqual(read(EDITION="full", FEATURE_SSO="false"), ["full", "0", "1", "1", "0", "0", "1"])
        self.assertNotEqual(read(EDITION="deluxe")[0], "deluxe", "an unknown edition refuses to start")

    @with_features(sso=False, chat=True, vault=False)
    def test_helper_and_tags(self):
        self.assertTrue(enabled("chat"))
        self.assertFalse(enabled("vault"))
        with self.assertRaises(ValueError):
            enabled("nothing-like-this")
        self.assertEqual(flags(), {"sso": False, "chat": True, "vault": False})
        self.assertEqual([shown(t) for t in ("", None, "chat", "vault", "!vault", "!chat", "bogus")],
                         [True, True, True, False, True, False, False])

    @with_features(sso=False, chat=True, vault=False)
    def test_template_tag(self):
        def render(text):
            return Template(text).render(Context({}))

        self.assertEqual(render('{% feature "chat" %}yes{% endfeature %}'), "yes")
        self.assertEqual(render('{% feature "vault" %}yes{% endfeature %}'), "")
        self.assertEqual(render('{% feature "vault" %}yes{% else %}no{% endfeature %}'), "no")
        self.assertEqual(render('{% feature "!sso" %}local{% endfeature %}'), "local")

    def test_decorator_gives_404(self):
        view = feature_required("vault")(lambda request: HttpResponse("ok"))
        request = RequestFactory().get("/")
        with with_features(vault=True):
            self.assertEqual(view(request).status_code, 200)
        with with_features(vault=False):
            with self.assertRaises(Http404):
                view(request)


class SignOnLoadingTests(TestCase):
    def test_routes_exist_only_when_loaded(self):
        if settings.SSO_LOADED:
            self.assertTrue(reverse("oidc_authentication_init"))
            self.assertIn("mozilla_django_oidc", settings.INSTALLED_APPS)
        else:
            with self.assertRaises(NoReverseMatch):
                reverse("oidc_authentication_init")
            self.assertNotIn("mozilla_django_oidc", settings.INSTALLED_APPS)
            self.assertEqual(settings.AUTHENTICATION_BACKENDS, ["django.contrib.auth.backends.ModelBackend"])
            self.assertFalse([m for m in settings.MIDDLEWARE if "SignOn" in m or "oidc" in m.lower()])
            self.assertEqual(self.client.get("/oidc/authenticate/").status_code, 404)

    @needs_sign_on_loaded
    def test_full_edition_landing_has_sign_on_first_and_local_beneath(self):
        page = self.client.get(reverse("login")).content.decode()
        first, second = page.find(reverse("oidc_authentication_init")), page.find(reverse("login_local"))
        self.assertTrue(0 < first < second, "the sign-on button comes first, local sign-in beneath it")

    @no_features
    def test_standalone_sign_in_pages_have_no_sign_on(self):
        for name in ("login", "login_local", "password_forgotten"):
            page = self.client.get(reverse(name)).content.decode().lower()
            for word in ("sign-on", "single sign", "organisation account", "directory", "oidc"):
                self.assertNotIn(word, page, f"{name}: {word}")
        self.assertContains(self.client.get(reverse("login_local")), "Forgotten your password?")


class PasswordRuleTests(TestCase):
    def setUp(self):
        self.user = make_user("kiran.das", display_name="Kiran Das")

    def problems(self, password):
        try:
            validate_password(password, self.user)
        except ValidationError as error:
            return " ".join(error.messages)
        return ""

    def test_rules_in_plain_words(self):
        self.assertEqual(settings.PASSWORD_MIN_LENGTH, 12)
        self.assertIn("at least 12 characters", self.problems("short-one"))
        self.assertIn("user name", self.problems("kiran.das-and-more"))
        self.assertIn("user name", self.problems("XXKIRAN.DASxx-1234"))
        self.assertIn("most used passwords", self.problems("1q2w3e4r5t6y"))
        self.assertIn("letters as well as digits", self.problems("839201746502918"))
        self.assertEqual(self.problems(GOOD), "")

    def test_change_refuses_the_current_password_and_explains(self):
        self.client.force_login(self.user)
        url = reverse("password_change")
        self.assertContains(self.client.get(url), "At least 12 characters")
        same = self.client.post(url, {"old_password": PASSWORD, "new_password1": PASSWORD, "new_password2": PASSWORD})
        self.assertContains(same, "this is the one you have now")
        wrong = self.client.post(url, {"old_password": "nope", "new_password1": GOOD, "new_password2": GOOD})
        self.assertContains(wrong, "That is not your current password")
        self.assertRedirects(self.client.post(url, {"old_password": PASSWORD, "new_password1": GOOD,
                                                    "new_password2": GOOD}), reverse("account"))
        self.assertTrue(AuditEvent.objects.filter(action="user.password_change").exists())


class TemporaryPasswordTests(TestCase):
    def setUp(self):
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def test_shape_and_randomness(self):
        made = {temporary_password() for _ in range(200)}
        self.assertEqual(len(made), 200)
        for password in made:
            self.assertRegex(password, rf"^([{ALPHABET}]{{4}}-){{3}}[{ALPHABET}]{{4}}$")
        self.assertGreaterEqual(len(next(iter(made))), settings.PASSWORD_MIN_LENGTH)
        self.assertNotIn("secret-value", repr(Slip("N", "u", "secret-value")))

    def test_first_sign_in_with_a_slip_forces_a_change_and_the_temporary_one_cannot_stay(self):
        response = self.client.post(reverse("ops:user_new"), {"username": "mira", "display_name": "Mira Rao",
                                                              "tier": "student"})
        temporary = response.context["slips"][0].password
        self.assertContains(response, temporary, count=1)
        mira = User.objects.get(username="mira")
        self.assertNotIn(temporary, mira.password)
        self.client.logout()
        self.client.post(reverse("login_local"), {"username": "mira", "password": temporary})
        self.assertRedirects(self.client.get(reverse("home")), reverse("password_change"))
        url = reverse("password_change")
        kept = self.client.post(url, {"old_password": temporary, "new_password1": temporary, "new_password2": temporary})
        self.assertContains(kept, "this is the one you have now")
        self.client.post(url, {"old_password": temporary, "new_password1": GOOD, "new_password2": GOOD})
        mira.refresh_from_db()
        self.assertFalse(mira.must_change_password)
        self.assertFalse(mira.check_password(temporary))
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)

    def test_never_logged_or_audited_or_kept_in_the_session(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setLevel(logging.DEBUG)
        root_logger = logging.getLogger()
        old_level = root_logger.level
        root_logger.addHandler(handler)
        root_logger.setLevel(logging.DEBUG)
        try:
            made = self.client.post(reverse("ops:user_new"), {"username": "one", "tier": "instructor"})
            again = self.client.post(reverse("ops:user_reset_password", args=[User.objects.get(username="one").pk]))
        finally:
            root_logger.removeHandler(handler)
            root_logger.setLevel(old_level)
        secrets_shown = [made.context["slips"][0].password, again.context["slips"][0].password]
        self.assertNotEqual(*secrets_shown)
        everything = stream.getvalue() + json.dumps(list(AuditEvent.objects.values("summary", "before", "after")), default=str)
        everything += json.dumps(dict(self.client.session.items()), default=str)
        everything += json.dumps(list(Notification.objects.values("text", "link")), default=str)
        for secret in secrets_shown:
            self.assertNotIn(secret, everything)
        self.assertIn("no-store", again["Cache-Control"])
        self.assertEqual(self.client.get(reverse("ops:user_reset_password", args=[self.root.pk])).status_code, 405)

    def test_only_a_super_admin_can_issue(self):
        asha = make_user("asha", is_supervisor=True, is_coordinator=True)
        target = make_user("target")
        self.client.force_login(asha)
        for name, args in (("ops:user_reset_password", [target.pk]), ("ops:user_unlock", [target.pk]), ("ops:slips", [])):
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 403, name)
        self.assertEqual(self.client.get(reverse("ops:slips")).status_code, 403)
        self.assertTrue(User.objects.get(pk=target.pk).check_password(PASSWORD))

    def test_directory_account_cannot_be_given_a_password(self):
        person = User(username="dir.person", tier="instructor", source=User.Source.SSO)
        person.set_unusable_password()
        person.save()
        with self.assertRaises(ValueError):
            issue_temporary_password(person, self.root)
        self.client.post(reverse("ops:user_reset_password", args=[person.pk]))
        person.refresh_from_db()
        self.assertFalse(person.has_usable_password())

    def test_unlock_without_changing_the_password(self):
        asha = make_user("asha", failed_logins=5, locked_until=timezone.now() + timezone.timedelta(minutes=10))
        self.assertContains(self.client.get(reverse("ops:user", args=[asha.pk])), "Unlock now")
        self.assertRedirects(self.client.post(reverse("ops:user_unlock", args=[asha.pk])), reverse("ops:user", args=[asha.pk]))
        asha.refresh_from_db()
        self.assertFalse(asha.is_locked)
        self.assertTrue(asha.check_password(PASSWORD))
        self.assertTrue(AuditEvent.objects.filter(action="user.unlock", entity_id=str(asha.pk)).exists())
        self.assertEqual(self.client.get(reverse("ops:user_unlock", args=[asha.pk])).status_code, 405)


class SlipTests(TestCase):
    def setUp(self):
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def imported(self, name):
        person = User(username=name, display_name=name.title(), tier="student", source=User.Source.LOCAL)
        person.set_unusable_password()
        person.save()
        return person

    @no_features
    def test_slips_for_everyone_waiting(self):
        people = [self.imported(n) for n in ("anil", "bela", "chand")]
        self.assertEqual(waiting_for_first_password().count(), 3)
        self.assertContains(self.client.get(reverse("ops:users")), "Make first sign-in slips")
        confirm = self.client.get(reverse("ops:slips"))
        self.assertContains(confirm, "Bela")
        self.assertEqual(waiting_for_first_password().count(), 3, "looking changes nothing")
        page = self.client.post(reverse("ops:slips"))
        slips = page.context["slips"]
        self.assertEqual([s.username for s in slips], ["anil", "bela", "chand"])
        self.assertEqual(len({s.password for s in slips}), 3, "never a shared password")
        html = page.content.decode()
        self.assertIn("no-store", page["Cache-Control"])
        self.assertIn("Print slips", html)
        self.assertIn("data-slips-download", html)
        self.assertIn("http://testserver" + reverse("login_local"), html)
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>\s*[^<\s]|\sstyle=|\son[a-z]+=")
        for person, slip in zip(people, slips):
            person.refresh_from_db()
            self.assertTrue(person.check_password(slip.password) and person.must_change_password)
        event = AuditEvent.objects.get(action="password.slips")
        self.assertIn("3", event.summary)
        for slip in slips:
            self.assertNotIn(slip.password, json.dumps(list(AuditEvent.objects.values("summary", "before", "after")), default=str))
        # The page cannot be opened again: a second visit finds nobody waiting.
        self.assertRedirects(self.client.post(reverse("ops:slips")), reverse("ops:users"))
        self.assertEqual(self.client.get(reverse("ops:slips")).context["count"], 0)

    @no_features
    def test_batch_slips_from_onboarding_make_missing_accounts(self):
        call_command("load_sample", verbosity=0, stdout=io.StringIO())
        call_command("load_demo", verbosity=0, stdout=io.StringIO())
        from capacity.models import Batch, Enrollment

        batch = Batch.objects.filter(enrollments__isnull=False).order_by("code").first()
        rows = list(batch.enrollments.exclude(status=Enrollment.Status.LEFT))
        onboarding = self.client.get(reverse("batches:onboarding", args=[batch.code]))
        self.assertContains(onboarding, "Make first sign-in slips")
        page = self.client.post(reverse("ops:slips"), {"batch": batch.code})
        self.assertEqual(len(page.context["slips"]), len(rows))
        for row in batch.enrollments.exclude(status=Enrollment.Status.LEFT):
            self.assertIsNotNone(row.student)
            self.assertEqual((row.student.tier, row.student.source), ("student", "local"))
        # An instructor sees the page but is told to ask; the button is the Super Admin's.
        instructor = User.objects.filter(tier="instructor", is_active=True).first()
        self.client.force_login(instructor)
        self.assertEqual(self.client.post(reverse("ops:slips"), {"batch": batch.code}).status_code, 403)

    @all_features
    def test_with_sign_on_the_onboarding_page_offers_no_slips(self):
        call_command("load_sample", verbosity=0, stdout=io.StringIO())
        call_command("load_demo", verbosity=0, stdout=io.StringIO())
        from capacity.models import Batch

        batch = Batch.objects.order_by("code").first()
        page = self.client.get(reverse("batches:onboarding", args=[batch.code]))
        self.assertNotContains(page, "Make first sign-in slips")
        self.assertContains(page, "Download directory group list")


class ForgottenPasswordTests(TestCase):
    def setUp(self):
        self.root = make_user("root", tier="super_admin")
        self.asha = make_user("asha", display_name="Asha Verma")

    def ask(self, name):
        return self.client.post(reverse("password_forgotten"), {"username": name})

    def test_request_reaches_the_queue_and_is_answered(self):
        self.assertContains(self.client.get(reverse("password_forgotten")), "Ask an administrator")
        page = self.ask("ASHA")
        self.assertContains(page, "Your request is in")
        asked = PasswordRequest.objects.get()
        self.assertEqual((asked.user, asked.status), (self.asha, "open"))
        self.assertTrue(AuditEvent.objects.filter(action="password.request", entity_id=str(self.asha.pk)).exists())
        self.assertTrue(Notification.objects.filter(user=self.root).exists())
        self.ask("asha")
        self.assertEqual(PasswordRequest.objects.count(), 1, "one open request per person")
        self.assertTrue(User.objects.get(pk=self.asha.pk).check_password(PASSWORD), "asking changes nothing")

        self.client.force_login(self.root)
        self.assertContains(self.client.get(reverse("home")), "asked for a new password")
        users = self.client.get(reverse("ops:users"))
        self.assertContains(users, "Give new password")
        slip_page = self.client.post(reverse("ops:user_reset_password", args=[self.asha.pk]))
        self.assertTrue(User.objects.get(pk=self.asha.pk).check_password(slip_page.context["slips"][0].password))
        asked.refresh_from_db()
        self.assertEqual((asked.status, asked.handled_by), ("done", self.root))
        self.assertIn("after a request", AuditEvent.objects.filter(action="user.password_reset").first().summary)
        self.assertNotContains(self.client.get(reverse("ops:users")), "Give new password")
        self.assertNotContains(self.client.get(reverse("home")), "asked for a new password")

    def test_same_answer_for_unknown_inactive_and_directory_names(self):
        known = self.ask("asha").content.decode()
        PasswordRequest.objects.all().delete()
        make_user("gone", is_active=False)
        make_user("dir.person", source="sso")
        for name in ("nobody.here", "gone", "dir.person"):
            page = self.ask(name).content.decode()
            strip = lambda text: re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "", text)  # noqa: E731
            self.assertEqual(strip(page), strip(known), name)
        self.assertFalse(PasswordRequest.objects.exists())

    def test_dismiss_leaves_the_password_alone(self):
        self.ask("asha")
        asked = PasswordRequest.objects.get()
        self.client.force_login(self.root)
        self.assertRedirects(self.client.post(reverse("ops:password_request_dismiss", args=[asked.pk])), reverse("ops:users"))
        asked.refresh_from_db()
        self.assertEqual(asked.status, "dismissed")
        self.assertTrue(User.objects.get(pk=self.asha.pk).check_password(PASSWORD))
        self.assertTrue(AuditEvent.objects.filter(action="password.request_dismiss").exists())

    def test_page_is_open_while_signed_out_and_while_a_change_is_forced(self):
        self.assertEqual(self.client.get(reverse("password_forgotten")).status_code, 200)
        self.client.force_login(self.asha)
        self.assertRedirects(self.client.get(reverse("password_forgotten")), reverse("account"))


class MyAccountTests(TestCase):
    def test_recent_sign_ins_and_the_way_to_change_the_password(self):
        asha = make_user("asha", display_name="Asha Verma")
        make_user("other")
        self.client.post(reverse("login_local"), {"username": "asha", "password": "wrong-password-here"})
        self.client.post(reverse("login_local"), {"username": "other", "password": PASSWORD})
        self.client.post(reverse("logout"))
        self.client.post(reverse("login_local"), {"username": "asha", "password": PASSWORD})
        page = self.client.get(reverse("account"))
        self.assertContains(page, "Asha Verma")
        self.assertEqual([e.words for e in page.context["sign_ins"]], ["Signed in", "Wrong password"])
        self.assertContains(page, reverse("password_change"))
        self.assertContains(self.client.get(reverse("home")), 'data-tour="account"')
        self.assertEqual(asha.pk, int(page.context["sign_ins"][0].entity_id))

    def test_directory_account_is_not_offered_a_password_change(self):
        person = make_user("dir.person", source="sso")
        self.client.force_login(person)
        self.assertNotContains(self.client.get(reverse("account")), reverse("password_change"))


class ConsoleRecoveryTests(TestCase):
    def test_reset_admin_password(self):
        with self.assertRaises(CommandError):
            call_command("reset_admin_password", stdout=io.StringIO())
        root = make_user("root", tier="super_admin", is_active=False, failed_logins=5,
                         locked_until=timezone.now() + timezone.timedelta(minutes=10))
        out = io.StringIO()
        call_command("reset_admin_password", stdout=out)
        root.refresh_from_db()
        temporary = out.getvalue().splitlines()[1].strip()
        self.assertTrue(root.check_password(temporary))
        self.assertTrue(root.is_active and root.must_change_password and not root.is_locked)
        event = AuditEvent.objects.filter(action="user.password_reset").first()
        self.assertIn("server console", event.summary)
        self.assertNotIn(temporary, json.dumps(list(AuditEvent.objects.values("summary", "before", "after")), default=str))
        make_user("second", tier="super_admin")
        with self.assertRaises(CommandError):
            call_command("reset_admin_password", stdout=io.StringIO())
        call_command("reset_admin_password", "second", stdout=io.StringIO())
        with self.assertRaises(CommandError):
            call_command("reset_admin_password", "asha", stdout=io.StringIO())
