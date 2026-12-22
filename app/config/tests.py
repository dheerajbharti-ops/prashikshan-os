import os
import subprocess
import sys
import tempfile

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.testing import make_user, all_features, enrol_live
from config import home
from guide.models import Faq, HelpTopic, WalkthroughStep
from ingest.models import ImportJob
from ops.models import BackupRecord
from org.models import SiteSettings


class HomeTests(TestCase):
    def setUp(self):
        self.saved = dict(home._sections)
        home._sections.clear()

    def tearDown(self):
        home._sections.clear()
        home._sections.update(self.saved)

    def test_empty_home_explains_itself(self):
        self.client.force_login(make_user("asha"))
        response = self.client.get(reverse("home"))
        self.assertContains(response, "<h1>What needs you now</h1>", html=True)
        self.assertContains(response, '<p class="hero-note">asha</p>', html=True)
        self.assertNotContains(response, "Hello,")
        self.assertContains(response, "Nothing needs you right now")
        self.assertContains(response, 'data-hero="home"')

    def test_sections_show_for_their_tiers_in_order(self):
        home.register_home_section("b.later", ["instructor"], lambda r: "<p>Second block</p>", order=20)
        home.register_home_section("a.first", ["instructor", "super_admin"], lambda r: "<p>First block</p>", order=10)
        home.register_home_section("s.only", ["student"], lambda r: "<p>Student block</p>")
        home.register_home_section("x.blank", ["instructor"], lambda r: "")
        self.client.force_login(make_user("asha"))
        html = self.client.get(reverse("home")).content.decode()
        self.assertLess(html.index("<p>First block</p>"), html.index("<p>Second block</p>"))
        self.assertNotIn("Student block", html)
        self.assertNotIn("x.blank", html)
        self.assertNotIn("Nothing needs you", html)
        self.client.force_login(make_user("root", tier="super_admin"))
        html = self.client.get(reverse("home")).content.decode()
        self.assertIn("First block", html)
        self.assertNotIn("Second block", html)

    @all_features
    def test_student_launch_buttons_come_from_settings(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "/vault/", "chat_url": "/chat/"}
        site.save()
        kiran = make_user("kiran", tier="student", source="sso")  # the vault and chat are for directory students
        self.client.force_login(kiran)
        response = self.client.get(reverse("home"))
        self.assertNotContains(response, "Password vault")  # not enrolled yet: no buttons
        self.assertContains(response, "once you are enrolled")
        enrol_live(kiran)
        response = self.client.get(reverse("home"))
        self.assertNotContains(response, "once you are enrolled")
        self.assertContains(response, "Password vault")
        self.assertContains(response, "Chat")
        self.assertNotContains(response, "Practice lab")


class SmallModelTests(TestCase):
    def test_help_models(self):
        topic = HelpTopic.objects.create(audience="instructor", slug="scope", title="What you can do here")
        step = WalkthroughStep.objects.create(
            audience="instructor", order=1, url_name="home", target="nav-planner", title="The planner", body="Open it."
        )
        faq = Faq.objects.create(audience="student", question="Where is my timetable?", answer="On Home.")
        self.assertEqual(str(topic), "What you can do here")
        self.assertEqual(str(step), "instructor/basics 1: The planner")
        self.assertEqual(str(faq), "Where is my timetable?")

    def test_import_job_and_backup_record(self):
        admin = make_user("root", tier="super_admin")
        job = ImportJob.objects.create(kind="roster", filename="people.csv", uploaded_by=admin)
        self.assertEqual((job.status, job.result), ("preview", {}))
        self.assertIn("Roster import", str(job))
        record = BackupRecord.objects.create(path="backups/one.tar", size=1024, created_by=admin)
        self.assertEqual(str(record), "Manual backup backups/one.tar")


class FailClosedSettingsTests(SimpleTestCase):
    """No silent development mode outside a developer's machine."""

    def load(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("DATABASE_HOST", "PRASHIKSHAN_DATA_DIR", "DJANGO_ENV", "DJANGO_SECRET_KEY")}
        env.update(extra)
        code = "import config.settings as s; print('DEBUG', s.DEBUG, s.SECRET_KEY == 'dev-only-not-a-secret')"
        return subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_appliance_folder_without_database_refuses_to_start(self):
        result = self.load()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DATABASE_HOST is not set", result.stderr)
        result = self.load(PRASHIKSHAN_DATA_DIR="/srv/data", DJANGO_ENV="production")
        self.assertIn("DATABASE_HOST is not set", result.stderr)

    def test_developer_machine_still_gets_development_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.load(DJANGO_ENV="dev", PRASHIKSHAN_DATA_DIR=tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("DEBUG True True", result.stdout)
            self.assertNotEqual(self.load(DJANGO_ENV="production", PRASHIKSHAN_DATA_DIR=tmp).returncode, 0)

    def test_full_edition_keeps_secure_cookies_whatever_insecure_cookies_says(self):
        """R2-09: plain-HTTP cookies only in the standalone edition."""
        code = "import config.settings as s; print('SECURE', s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE)"
        for edition, expected in (("full", "SECURE True True"), ("standalone", "SECURE False False")):
            env = {k: v for k, v in os.environ.items() if k not in ("PRASHIKSHAN_DATA_DIR", "DJANGO_ENV")}
            env.update(EDITION=edition, DATABASE_HOST="db", DJANGO_SECRET_KEY="k" * 60, INSECURE_COOKIES="1")
            result = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(expected, result.stdout, edition)
