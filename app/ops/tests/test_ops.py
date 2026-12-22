import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, GroupMapping, User
from accounts.testing import PASSWORD, all_features, make_user, no_features, with_features


def no_features_now():
    return with_features(sso=False, chat=False, vault=False)


def all_features_now():
    return with_features(sso=True, chat=True, vault=True)
from guide.models import HelpTopic
from ops import backup, health, integrity, jobs
from ops import setup as setup_flow
from ops.forms import parse_closed_rules
from ops.logo import check_logo
from ops.models import BackupRecord
from org.models import Holiday, SiteSettings

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><circle cx="4" cy="4" r="3"/></svg>'


class TempData(TestCase):
    """Runs with its own data folder so nothing touches the real one."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pos-test-"))
        override = override_settings(DATA_DIR=self.tmp, MEDIA_ROOT=self.tmp / "media")
        override.enable()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(override.disable)
        self.addCleanup(integrity.clear_cache)
        integrity.clear_cache()
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)


class AccessTests(TempData):
    @all_features
    def test_admin_console_is_for_super_admin_only(self):
        names = ["ops:index", "ops:setup", "ops:settings", "ops:users", "ops:user_new", "ops:groups", "ops:health",
                 "ops:backup", "ops:updates"]
        for who in (make_user("asha"), make_user("meera", is_supervisor=True), make_user("kiran", tier="student")):
            self.client.force_login(who)
            for name in names:
                self.assertEqual(self.client.get(reverse(name)).status_code, 403, f"{who} {name}")
        self.client.logout()
        self.assertEqual(self.client.get(reverse("ops:index")).status_code, 302)

    @no_features
    def test_index_without_sign_on_has_no_group_mapping(self):
        page = self.client.get(reverse("ops:index")).content.decode()
        self.assertNotIn("Group mapping", page)
        self.assertEqual(self.client.get(reverse("ops:groups")).status_code, 404)
        self.assertEqual(self.client.post(reverse("ops:groups"), {"action": "add", "external_group": "g",
                                                                  "tier": "super_admin"}).status_code, 404)
        self.assertFalse(GroupMapping.objects.exists())

    @all_features
    def test_index_lists_the_areas(self):
        page = self.client.get(reverse("ops:index")).content.decode()
        for words in ("Settings", "Users", "Group mapping", "Import", "Audit", "Health", "Backup", "Help content",
                      'data-tour="admin-backup"', "Finish setting up"):
            self.assertIn(words, page)
        self.assertEqual(page.count("btn-primary"), 1)


class SetupTests(TempData):
    @no_features
    def test_standalone_has_four_steps_and_never_mentions_sign_on(self):
        self.assertEqual([s["key"] for s in setup_flow.steps()], ["name", "data", "people", "links"])
        self.client.post(reverse("ops:setup_step", args=[1]), {
            "action": "save", "product_name": "Northfield Institute", "short_name": "Northfield", "theme": "slate"})
        self.client.post(reverse("ops:setup_step", args=[2]), {"action": "skip"})
        self.assertRedirects(self.client.get(reverse("ops:setup")), reverse("ops:setup_step", args=[3]))
        for n in (1, 2, 3, 4):
            page = self.client.get(reverse("ops:setup_step", args=[n])).content.decode().lower()
            self.assertEqual(page.count("btn-primary"), 1, f"step {n}")
            for word in ("sign-on", "directory", "vault", "chat", "group"):
                # Whole words: the time zone list has place names such as Pacific/Chatham.
                self.assertNotRegex(page, rf"\b{word}\b", f"step {n}")
        self.assertContains(self.client.get(reverse("ops:setup_step", args=[3])), "Add one person by hand")
        self.client.post(reverse("ops:setup_step", args=[3]), {"action": "save"})
        page = self.client.get(reverse("ops:setup_step", args=[4]))
        self.assertContains(page, "Link the practice lab")
        self.assertContains(page, 'name="lab_url"')
        self.assertNotContains(page, 'name="chat_url"')
        self.assertContains(self.client.post(reverse("ops:setup_step", args=[4]),
                                             {"action": "save", "lab_url": "javascript:x"}), "Write a full address")
        done = self.client.post(reverse("ops:setup_step", args=[4]), {"action": "save", "lab_url": "/lab/"})
        self.assertRedirects(done, reverse("home"))
        site = SiteSettings.get()
        self.assertTrue(site.setup_done)
        self.assertEqual(site.links, {"lab_url": "/lab/"})
        self.assertEqual(self.client.get(reverse("ops:setup_step", args=[5])).status_code, 404)

    def test_progress_recorded_by_number_before_editions_still_counts(self):
        for number in ("1", "2", "3"):
            AuditEvent.objects.create(actor=self.root, action="setup.step", entity_type="setup", entity_id=number,
                                      after={"result": "done"}, summary="old")
        self.assertEqual(setup_flow.finished_keys(), {"name": "done", "data": "done", "signin": "done"})
        with no_features_now():
            self.assertEqual(setup_flow.progress(SiteSettings.get())["current"], 3)   # add people
        with all_features_now():
            self.assertEqual(setup_flow.progress(SiteSettings.get())["current"], 4)   # map groups

    @all_features
    def test_five_steps_resume_skip_and_finish(self):
        self.assertContains(self.client.get(reverse("home")), "Start setup")
        self.assertRedirects(self.client.get(reverse("ops:setup")), reverse("ops:setup_step", args=[1]))
        response = self.client.post(reverse("ops:setup_step", args=[1]), {
            "action": "save", "product_name": "Northfield Institute", "short_name": "Northfield", "tagline": "Learn by doing",
            "theme": "slate"})
        self.assertRedirects(response, reverse("ops:setup_step", args=[2]))
        self.assertEqual(SiteSettings.get().product_name, "Northfield Institute")
        # Leave and come back: it resumes at the first unfinished step.
        self.assertRedirects(self.client.get(reverse("ops:setup")), reverse("ops:setup_step", args=[2]))
        self.assertContains(self.client.get(reverse("home")), "Continue setup")
        self.client.post(reverse("ops:setup_step", args=[2]), {"action": "skip"})
        self.assertTrue(HelpTopic.objects.exists(), "help pages are loaded even when the data step is skipped")
        self.assertContains(self.client.get(reverse("ops:setup_step", args=[3])), "Local Super Admin")
        self.client.post(reverse("ops:setup_step", args=[3]), {"action": "save"})
        response = self.client.post(reverse("ops:setup_step", args=[4]), {
            "action": "add_mapping", "external_group": "training-instructors", "tier": "instructor"})
        self.assertRedirects(response, reverse("ops:setup_step", args=[4]))
        self.assertTrue(GroupMapping.objects.filter(external_group="training-instructors").exists())
        self.client.post(reverse("ops:setup_step", args=[4]), {"action": "save"})
        self.assertEqual(setup_flow.progress(SiteSettings.get())["current"], 5)
        self.assertEqual(setup_flow.finished_steps(), {1: "done", 2: "skipped", 3: "done", 4: "done"})
        self.assertRedirects(self.client.post(reverse("ops:setup_step", args=[5]), {"action": "save"}),
                             reverse("ops:setup_step", args=[6]))
        page = self.client.get(reverse("ops:setup_step", args=[6]))
        self.assertContains(page, "Link the other systems")
        for name in ("vault_url", "chat_url", "lab_url"):
            self.assertContains(page, f'name="{name}"')
        self.assertRedirects(self.client.post(reverse("ops:setup_step", args=[6]), {"action": "skip"}), reverse("home"))
        self.assertTrue(SiteSettings.get().setup_done)
        self.assertNotContains(self.client.get(reverse("home")), "Finish setting up")
        self.assertEqual(self.client.get(reverse("ops:setup_step", args=[9])).status_code, 404)

    def test_each_step_has_one_primary_button(self):
        for n in range(1, len(setup_flow.steps()) + 1):
            page = self.client.get(reverse("ops:setup_step", args=[n])).content.decode()
            self.assertEqual(page.count("btn-primary"), 1, f"step {n}")

    def test_load_sample_data_step(self):
        response = self.client.post(reverse("ops:setup_step", args=[2]), {"action": "load_sample"})
        self.assertRedirects(response, reverse("ops:setup_step", args=[3]))
        self.assertTrue(HelpTopic.objects.filter(audience="super_admin", slug="backup").exists())
        self.assertTrue(AuditEvent.objects.filter(action="datapack.apply", actor=self.root).exists())

    def test_invalid_name_step_stays_put(self):
        response = self.client.post(reverse("ops:setup_step", args=[1]), {"action": "save", "product_name": ""})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(setup_flow.finished_steps(), {})


class LogoTests(TempData):
    def check(self, name, data):
        return check_logo(SimpleUploadedFile(name, data))

    def test_accepts_png_and_plain_svg(self):
        self.assertEqual(self.check("mark.PNG", PNG)[0], "logo.png")
        self.assertEqual(self.check("mark.svg", SVG)[0], "logo.svg")

    def test_rejections(self):
        from django.core.exceptions import ValidationError

        bad = {
            "not a picture type": ("logo.gif", b"GIF89a"),
            "png in name only": ("logo.png", b"<html>"),
            "too large": ("logo.png", PNG + b"\x00" * (512 * 1024)),
            "script": ("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
            "event handler": ("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="x()"></svg>'),
            "outside link": ("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.org/a.png"/></svg>'),
            "embedded page": ("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><p>x</p></foreignObject></svg>'),
            "style import": ("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(//x.example/a.css)</style></svg>'),
            "script address": ("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:x()">x</a></svg>'),
            "not svg": ("logo.svg", b"plain text"),
        }
        for why, (name, data) in bad.items():
            with self.assertRaises(ValidationError, msg=why):
                self.check(name, data)

    def test_upload_through_settings(self):
        url = reverse("ops:settings_section", args=["branding"])
        base = {"product_name": "Northfield", "short_name": "NF", "tagline": "", "theme": "aurora"}
        bad = self.client.post(url, {**base, "logo_file": SimpleUploadedFile(
            "logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>')})
        self.assertContains(bad, "scripts, links or embedded content")
        self.assertFalse(SiteSettings.get().logo)
        self.assertRedirects(self.client.post(url, {**base, "logo_file": SimpleUploadedFile("logo.png", PNG)}), url)
        site = SiteSettings.get()
        self.assertTrue(site.logo.name.startswith("brand/logo"))
        self.assertTrue((self.tmp / "media" / site.logo.name).is_file())
        self.assertRedirects(self.client.post(url, {**base, "remove_logo": "on"}), url)
        self.assertFalse(SiteSettings.get().logo)


class SettingsTests(TempData):
    def test_terminology_table(self):
        url = reverse("ops:settings_section", args=["terminology"])
        page = self.client.get(url).content.decode()
        self.assertIn("task.target_date", page)
        self.assertIn("Your label", page)
        self.assertRedirects(self.client.post(url, {"t_batch": "Cohort", "t_task__target_date": " "}), url)
        self.assertEqual(SiteSettings.get().terminology, {"batch": "Cohort"})
        event = AuditEvent.objects.filter(action="settings.update").first()
        self.assertEqual(event.actor, self.root)
        self.assertEqual(event.after["terminology"], {"batch": "Cohort"})
        self.assertEqual(event.before["terminology"], {})

    def test_calendar_and_holidays(self):
        url = reverse("ops:settings_section", args=["calendar"])
        days = {"mon": 6, "tue": 6, "wed": 6, "thu": 6, "fri": 5, "sat": 3, "sun": 0}
        bad = self.client.post(url, {"period_minutes": 45, **days, "closed_day_rules": "someday: 2"})
        self.assertContains(bad, "should start with a weekday")
        self.assertRedirects(self.client.post(url, {"period_minutes": 45, **days, "closed_day_rules": "sat: 1, 3\nsun"}), url)
        site = SiteSettings.get()
        self.assertEqual((site.period_minutes, site.week_pattern["fri"]), (45, 5))
        self.assertEqual(site.closed_day_rules, [{"weekday": "sat", "weeks": [1, 3]}, {"weekday": "sun", "weeks": []}])
        self.assertRedirects(self.client.post(url, {"action": "add_holiday", "date": "2026-12-25", "name": "Winter break"}), url)
        holiday = Holiday.objects.get()
        self.assertEqual(SiteSettings.get().period_minutes, 45, "adding a holiday leaves the calendar alone")
        self.client.post(reverse("ops:holiday_delete", args=[holiday.pk]))
        self.assertFalse(Holiday.objects.exists())
        self.assertEqual(AuditEvent.objects.filter(action__startswith="holiday.").count(), 2)
        with self.assertRaises(Exception):
            parse_closed_rules("sat: 9")

    def test_limits_must_make_sense(self):
        url = reverse("ops:settings_section", args=["thresholds"])
        data = {"overload_amber_pct": 100, "overload_red_pct": 90, "stale_days": 7, "stale_escalate_hours": 48,
                "default_prep_pct": 25, "default_admin_periods": 4}
        self.assertContains(self.client.post(url, data), "High level must be lower")
        self.assertRedirects(self.client.post(url, {**data, "overload_amber_pct": 80}), url)
        self.assertEqual(SiteSettings.get().overload_amber_pct, 80)

    @all_features
    def test_links_and_student_portal(self):
        url = reverse("ops:settings_section", args=["links"])
        self.assertContains(self.client.post(url, {"vault_url": "javascript:alert(1)"}), "Write a full address")
        ok = {"vault_url": "https://vault.training.example", "chat_url": "/chat/", "student_portal_enabled": "on"}
        self.assertRedirects(self.client.post(url, ok), url)
        site = SiteSettings.get()
        self.assertEqual(site.links, {"vault_url": "https://vault.training.example", "chat_url": "/chat/"})
        self.assertTrue(site.student_portal_enabled)
        self.assertEqual(self.client.get(reverse("ops:settings_section", args=["nope"])).status_code, 404)


class UserTests(TempData):
    def test_create_local_user_with_temporary_password(self):
        response = self.client.post(reverse("ops:user_new"), {"username": "kiran.das", "display_name": "Kiran Das",
                                                              "tier": "instructor", "is_coordinator": "on"})
        self.assertContains(response, "shown only once")
        self.assertIn("no-store", response["Cache-Control"])
        (slip,) = response.context["slips"]
        password = slip.password
        self.assertNotIn(password, repr(slip))
        person = User.objects.get(username="kiran.das")
        self.assertTrue(person.check_password(password))
        self.assertTrue(person.must_change_password and person.is_coordinator and person.source == "local")
        event = AuditEvent.objects.get(action="user.create")
        self.assertEqual(event.actor, self.root)
        self.assertNotIn(password, json.dumps([event.before, event.after, event.summary]))
        self.assertNotIn("password", event.after)
        self.assertFalse(AuditEvent.objects.filter(action="user.password_reset").exists(), "a first password is not a reset")
        self.assertContains(self.client.post(reverse("ops:user_new"), {"username": "KIRAN.DAS", "tier": "student"}),
                            "already has this user name")

    def test_role_change_and_deactivation_are_audited(self):
        asha = make_user("asha")
        url = reverse("ops:user", args=[asha.pk])
        self.client.post(url, {"display_name": "Asha", "tier": "instructor", "is_supervisor": "on", "is_active": "on"})
        asha.refresh_from_db()
        self.assertTrue(asha.is_supervisor)
        event = AuditEvent.objects.filter(action="user.role_change").first()
        self.assertEqual((event.before["is_supervisor"], event.after["is_supervisor"]), (False, True))
        self.client.post(url, {"display_name": "Asha", "tier": "student", "is_supervisor": "on"})
        asha.refresh_from_db()
        self.assertEqual((asha.tier, asha.is_supervisor, asha.is_active), ("student", False, False))
        self.assertEqual(AuditEvent.objects.filter(action="user.role_change").count(), 2)
        self.assertContains(self.client.get(reverse("ops:users"), {"q": "ash"}), "Deactivated")
        self.assertContains(self.client.get(reverse("ops:users"), {"q": "zzz"}), "Nobody matches")

    def test_last_super_admin_is_protected(self):
        url = reverse("ops:user", args=[self.root.pk])
        response = self.client.post(url, {"display_name": "Root", "tier": "instructor", "is_active": "on"})
        self.assertContains(response, "cannot remove your own Super Admin access")
        other = make_user("second", tier="super_admin")
        self.client.post(reverse("ops:user", args=[other.pk]), {"tier": "super_admin"})
        other.refresh_from_db()
        self.assertFalse(other.is_active)
        self.root.refresh_from_db()
        self.assertTrue(self.root.is_super_admin and self.root.is_active)

    def test_reset_password_forces_change_and_unlocks(self):
        asha = make_user("asha", failed_logins=3, locked_until=timezone.now() + timezone.timedelta(minutes=10))
        response = self.client.post(reverse("ops:user_reset_password", args=[asha.pk]))
        asha.refresh_from_db()
        self.assertTrue(asha.check_password(response.context["slips"][0].password))
        self.assertFalse(asha.check_password(PASSWORD))
        self.assertTrue(asha.must_change_password)
        self.assertFalse(asha.is_locked)
        self.assertTrue(AuditEvent.objects.filter(action="user.password_reset", entity_id=str(asha.pk)).exists())
        self.assertEqual(self.client.get(reverse("ops:user_reset_password", args=[asha.pk])).status_code, 405)

    @all_features
    def test_directory_users_keep_their_mapped_role(self):
        dev = make_user("dev", source="sso")
        url = reverse("ops:user", args=[dev.pk])
        self.assertContains(self.client.get(url), "comes from Group mapping")
        self.client.post(url, {"display_name": "Dev", "tier": "super_admin", "is_active": "on"})
        dev.refresh_from_db()
        self.assertEqual(dev.tier, "instructor")
        self.client.post(reverse("ops:user_reset_password", args=[dev.pk]))
        dev.refresh_from_db()
        self.assertTrue(dev.check_password(PASSWORD))


@all_features
class GroupMappingTests(TempData):
    def test_add_test_and_remove(self):
        url = reverse("ops:groups")
        self.client.post(url, {"action": "add", "external_group": "/Training-Instructors", "tier": "instructor"})
        self.client.post(url, {"action": "add", "external_group": "training-supervisors", "tier": "instructor",
                               "is_supervisor": "on"})
        self.client.post(url, {"action": "add", "external_group": "training-students", "tier": "student",
                               "is_supervisor": "on"})
        self.assertFalse(GroupMapping.objects.get(external_group="training-students").is_supervisor)
        self.assertEqual(AuditEvent.objects.filter(action="groupmapping.create", actor=self.root).count(), 3)
        again = self.client.post(url, {"action": "add", "external_group": "TRAINING-instructors", "tier": "student"})
        self.assertContains(again, "already mapped")
        page = self.client.post(url, {"action": "test", "groups": "training-instructors, Training-Supervisors, staff-all"})
        self.assertContains(page, "would sign in as <strong>Teacher · Supervisor</strong>", html=False)
        self.assertEqual(page.context["result"]["unmatched"], ["staff-all"])
        self.assertContains(page, "the highest role wins")
        none = self.client.post(url, {"action": "test", "groups": "visitors"})
        self.assertContains(none, "None of these groups is mapped")
        mapping = GroupMapping.objects.get(external_group="training-supervisors")
        self.client.post(reverse("ops:group_delete", args=[mapping.pk]))
        self.assertFalse(GroupMapping.objects.filter(pk=mapping.pk).exists())
        event = AuditEvent.objects.get(action="groupmapping.delete")
        self.assertEqual(event.before["external_group"], "training-supervisors")


class AuditTests(TempData):
    def setUp(self):
        super().setUp()
        site = SiteSettings.get()
        self.client.post(reverse("ops:settings_section", args=["thresholds"]), {
            "overload_amber_pct": 70, "overload_red_pct": site.overload_red_pct, "stale_days": 9,
            "stale_escalate_hours": 48, "default_prep_pct": 25, "default_admin_periods": 4})
        self.event = AuditEvent.objects.get(action="settings.update")

    def test_supervisor_may_view_but_instructor_may_not(self):
        urls = [reverse("ops:audit"), reverse("ops:audit_detail", args=[self.event.pk]), reverse("ops:audit_export")]
        self.client.force_login(make_user("asha"))
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(make_user("meera", is_supervisor=True))
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertNotContains(self.client.get(urls[0]), "← Admin")

    def test_search_detail_and_export(self):
        self.assertContains(self.client.get(reverse("ops:audit"), {"q": "limits"}), "Settings changed: limits")
        self.assertContains(self.client.get(reverse("ops:audit"), {"q": "root"}), "Settings changed")
        self.assertContains(self.client.get(reverse("ops:audit"), {"q": "zebra"}), "Nothing matches")
        detail = self.client.get(reverse("ops:audit_detail", args=[self.event.pk]))
        changed = [f["name"] for f in detail.context["fields"] if f["changed"]]
        self.assertEqual(sorted(changed), ["Overload amber pct", "Stale days"])
        self.assertContains(detail, "Before and after")
        AuditEvent.objects.create(action="note", summary="=cmd|' /C calc'!A0")
        export = self.client.get(reverse("ops:audit_export")).content.decode("utf-8-sig")
        self.assertTrue(export.startswith("when,who,action"))
        self.assertIn("'=cmd", export)
        self.assertIn("settings.update", export)
        self.assertTrue(AuditEvent.objects.filter(action="audit.export").exists())


class HealthTests(TempData):
    @all_features
    def test_all_checks_in_plain_words(self):
        with mock.patch("ops.health.can_connect", return_value=True):
            page = self.client.get(reverse("ops:health"))
        names = [c.name for c in page.context["checks"]]
        self.assertEqual(names, ["Database", "Disk space", "Memory", "Processor load", "Daily job", "Last backup",
                                 "Program files", "Password vault", "Chat", "Sign-in service",
                                 "Vault organisation owner"])
        for check in page.context["checks"]:
            self.assertIn(check.word, ("OK", "Note", "Warning", "Problem", "Not set"))
            self.assertTrue(check.detail.endswith("."))
        self.assertContains(page, "No backup has been made yet")

    def test_vault_owner_check_says_who_owns_it(self):
        from ops.health import check_vault_owner

        found = {"app_role": "administrator", "owners": ["Root Admin"], "waiting": [], "note": ""}
        with mock.patch("capacity.integrations.sync.vault_owner_status", return_value=found):
            check = check_vault_owner()
        self.assertEqual(check.state, "ok")
        self.assertIn("Owned by Root Admin; the app's own account is administrator.", check.detail)
        with mock.patch("capacity.integrations.sync.vault_owner_status",
                        return_value={**found, "app_role": "owner", "owners": [], "waiting": ["Root Admin"]}):
            check = check_vault_owner()
        # A new server where no Super Admin has signed in to the vault yet: a Note with the next step.
        self.assertEqual((check.state, check.word, check.pill), ("note", "Note", "is-info"))
        self.assertIn("waiting: Root Admin", check.detail)
        self.assertIn("sign in to the vault once as a Super Admin with single sign-on", check.detail)
        self.assertIn("ownership moves automatically", check.detail)
        with mock.patch("capacity.integrations.sync.vault_owner_status",
                        return_value={**found, "app_role": "owner", "owners": [], "waiting": []}):
            check = check_vault_owner()
        self.assertEqual(check.state, "warn", "no directory Super Admin at all: nobody can take it over")
        self.assertIn("Give a directory group the Super Admin role", check.detail)
        with mock.patch("capacity.integrations.sync.vault_owner_status",
                        return_value={**found, "app_role": "owner", "owners": ["Root Admin"], "waiting": [],
                                      "note": "lower the app's own vault account to Admin in the vault (Members)"}):
            check = check_vault_owner()
        self.assertEqual(check.state, "warn")
        self.assertIn("To do: lower the app's own vault account", check.detail)

    def test_a_note_does_not_change_the_health_headline(self):
        from ops.health import NOTE, OK, WARN, Check, overall

        self.assertEqual(overall([Check("a", "A", OK, "."), Check("b", "B", NOTE, ".")]), OK)
        self.assertEqual(overall([Check("a", "A", NOTE, "."), Check("b", "B", WARN, ".")]), WARN)
        checks = [Check("db", "Database", OK, "Answers."),
                  Check("vault_owner", "Vault organisation owner", NOTE, "Next step.")]
        with mock.patch("ops.health.run_checks", return_value=checks):
            page = self.client.get(reverse("ops:health"))
        self.assertContains(page, "Everything is working.")
        self.assertContains(page, '<span class="pill is-info">Note</span>', html=False)

    @all_features
    def test_failing_dependency_is_a_problem(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "https://vault.training.example", "chat_url": "/chat/"}
        site.save()
        with mock.patch("ops.health.can_connect", return_value=False) as probe:
            page = self.client.get(reverse("ops:health"))
        probe.assert_called_once_with("vault.training.example", 443)
        checks = {c.key: c for c in page.context["checks"]}
        self.assertEqual(checks["vault_url"].state, "problem")
        self.assertIn("does not answer", checks["vault_url"].detail)
        self.assertEqual(checks["chat_url"].state, "ok")
        self.assertEqual(checks["sso_account_url"].state, "off")
        self.assertEqual(page.context["state"], "problem")
        self.assertContains(page, "Something needs fixing now")

    def test_daily_job_and_backup_age(self):
        self.assertEqual(health.check_daily_job().state, "warn")
        jobs.record_run("run_daily")
        self.assertEqual(health.check_daily_job().state, "ok")
        with self.assertRaises(ValueError):
            jobs.record_run("../escape")
        record = BackupRecord.objects.create(path="backup-20260101-000000-abcdef.zip")
        self.assertEqual(health.check_backup().state, "ok")
        BackupRecord.objects.filter(pk=record.pk).update(created_at=timezone.now() - timezone.timedelta(days=30))
        self.assertEqual(health.check_backup().state, "warn")

    def test_healthz_says_only_ok_or_not(self):
        self.client.logout()
        response = self.client.get("/healthz")
        self.assertEqual((response.status_code, json.loads(response.content)), (200, {"status": "ok"}))
        with mock.patch("ops.health.alive", return_value=False):
            response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(list(json.loads(response.content)), ["status"])
        self.assertNotIn(b"ok", response.content)
        with mock.patch("org.models.SiteSettings.objects.exists", side_effect=RuntimeError("db down: secret-host")):
            self.assertFalse(health.alive())


class IntegrityTests(TempData):
    def make_app(self):
        app = self.tmp / "app"
        (app / "pkg" / "__pycache__").mkdir(parents=True)
        (app / "templates").mkdir()
        (app / "pkg" / "views.py").write_text("x = 1\n", encoding="utf-8")
        (app / "pkg" / "__pycache__" / "views.pyc").write_bytes(b"\x00")
        (app / "templates" / "page.html").write_text("<p>hi</p>\n", encoding="utf-8")
        return app

    def test_write_then_check_then_detect_changes(self):
        app = self.make_app()
        manifest = self.tmp / "integrity.sha256"
        self.assertEqual(integrity.check_manifest(manifest, app)["status"], "missing")
        self.assertEqual(integrity.write_manifest(manifest, app), 2)
        self.assertEqual(integrity.check_manifest(manifest, app)["status"], "ok")
        (app / "pkg" / "views.py").write_text("x = 2\n", encoding="utf-8")
        (app / "templates" / "page.html").unlink()
        (app / "pkg" / "extra.py").write_text("y = 1\n", encoding="utf-8")
        result = integrity.check_manifest(manifest, app)
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual((result["changed"], result["removed"], result["added"]),
                         (["pkg/views.py"], ["templates/page.html"], ["pkg/extra.py"]))

    def test_reads_a_manifest_with_absolute_paths_and_refuses_outside_lines(self):
        app = self.make_app()
        target = app / "pkg" / "views.py"
        manifest = self.tmp / "integrity.sha256"
        manifest.write_text(f"{integrity.file_hash(target)}  {target}\n", encoding="utf-8")
        self.assertEqual(integrity.check_manifest(manifest, app)["status"], "ok")
        outside = self.tmp / "other.py"
        outside.write_text("z = 1\n", encoding="utf-8")
        manifest.write_text(f"{integrity.file_hash(outside)}  {outside}\n", encoding="utf-8")
        self.assertEqual(integrity.check_manifest(manifest, app)["status"], "mismatch")

    def test_command(self):
        manifest = str(self.tmp / "list.sha256")
        with self.assertRaises(CommandError):
            call_command("integrity", "--check", "--path", manifest, stdout=io.StringIO())
        out = io.StringIO()
        call_command("integrity", "--write", "--path", manifest, stdout=out)
        self.assertIn("Wrote", out.getvalue())
        out = io.StringIO()
        call_command("integrity", "--check", "--path", manifest, stdout=out)
        self.assertIn("match", out.getvalue())
        with open(manifest, "a", encoding="utf-8") as fh:
            fh.write("0" * 64 + "  manage.py\n")
        with self.assertRaises(CommandError):
            call_command("integrity", "--check", "--path", manifest, stdout=io.StringIO())

    def test_banner_for_super_admin_only(self):
        bad = {"status": "mismatch", "changed": ["config/urls.py"], "removed": [], "added": [], "files": 3}
        with mock.patch("ops.integrity.status", return_value=bad):
            self.assertContains(self.client.get(reverse("home")), "Program files have changed")
            page = self.client.get(reverse("ops:health"))
            self.assertContains(page, "config/urls.py")
            self.assertEqual({c.key: c for c in page.context["checks"]}["integrity"].state, "problem")
            self.client.force_login(make_user("meera", is_supervisor=True))
            self.assertNotContains(self.client.get(reverse("home")), "Program files have changed")
        self.client.force_login(self.root)
        with mock.patch("ops.integrity.status", return_value={**bad, "status": "ok", "changed": []}):
            self.assertNotContains(self.client.get(reverse("home")), "Program files have changed")


class BackupSafetyTests(TempData):
    def test_names_cannot_leave_the_backups_folder(self):
        for name in ("../dev.sqlite3", "..\\x.zip", "/etc/passwd", "backup-20260101-000000-abcdef.zip/../x",
                     "C:\\x.zip", "backup.zip", "", None, "backup-20260101-000000-ABCDEF.zip"):
            with self.assertRaises(backup.BackupError, msg=repr(name)):
                backup.safe_path(name)
        good = backup.safe_path("backup-20260101-000000-abcdef.zip")
        self.assertEqual(good.parent, (self.tmp / "backups").resolve())

    def test_media_members_cannot_leave_the_media_folder(self):
        for name in ("media/../../evil.txt", "media/../dev.sqlite3", "/media/x", "media/C:/x", "media\\..\\x", "other/x"):
            self.assertIsNone(backup._media_target(name), name)
        self.assertIsNotNone(backup._media_target("media/brand/logo.png"))

    def test_download_and_restore_pages_are_guarded(self):
        record = BackupRecord.objects.create(path="../../dev.sqlite3")
        self.assertEqual(self.client.get(reverse("ops:backup_download", args=[record.pk])).status_code, 404)
        page = self.client.get(reverse("ops:backup_restore", args=[record.pk]))
        self.assertContains(page, "cannot be restored")
        self.client.post(reverse("ops:backup_restore", args=[record.pk]), {"confirm": "RESTORE"})
        self.assertFalse(AuditEvent.objects.filter(action="backup.restore").exists())


@override_settings()
class BackupRoundTripTests(TransactionTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pos-test-"))
        override = override_settings(DATA_DIR=self.tmp, MEDIA_ROOT=self.tmp / "media")
        override.enable()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(override.disable)
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)
        site = SiteSettings.get()
        site.product_name = "Before"
        site.save()
        (self.tmp / "media" / "brand").mkdir(parents=True)
        (self.tmp / "media" / "brand" / "logo.png").write_bytes(PNG)

    def change_things(self):
        site = SiteSettings.get()
        site.product_name = "After"
        site.save()
        make_user("later")
        (self.tmp / "media" / "brand" / "logo.png").write_bytes(b"changed")
        (self.tmp / "media" / "brand" / "extra.svg").write_bytes(SVG)

    def assert_restored(self):
        self.assertEqual(SiteSettings.get().product_name, "Before")
        self.assertFalse(User.objects.filter(username="later").exists())
        self.assertEqual((self.tmp / "media" / "brand" / "logo.png").read_bytes(), PNG)
        self.assertFalse((self.tmp / "media" / "brand" / "extra.svg").exists())

    def test_back_up_now_then_restore_with_typed_confirmation(self):
        self.assertRedirects(self.client.post(reverse("ops:backup")), reverse("ops:backup"))
        record = BackupRecord.objects.get()
        archive = self.tmp / "backups" / record.path
        self.assertTrue(archive.is_file())
        self.assertEqual((self.tmp / "backups" / (record.path + ".sha256")).read_text().split()[0], backup.sha256_of(archive))
        self.assertEqual(record.created_by, self.root)
        self.assertTrue(AuditEvent.objects.filter(action="backup.create").exists())
        download = self.client.get(reverse("ops:backup_download", args=[record.pk]))
        with zipfile.ZipFile(io.BytesIO(b"".join(download.streaming_content))) as z:
            self.assertEqual(sorted(z.namelist()), ["db.sqlite3", "manifest.json", "media/brand/logo.png"])

        self.change_things()
        url = reverse("ops:backup_restore", args=[record.pk])
        self.assertContains(self.client.get(url), "Type RESTORE to confirm")
        self.assertEqual(self.client.post(url, {"confirm": ""}).status_code, 200)
        for wrong in ("restore", "yes"):
            self.assertContains(self.client.post(url, {"confirm": wrong}), "Type the word RESTORE")
        self.assertEqual(SiteSettings.get().product_name, "After")

        self.assertRedirects(self.client.post(url, {"confirm": "RESTORE"}), reverse("login") + "?restored=1",
                             fetch_redirect_response=False)
        self.assert_restored()
        kinds = sorted(BackupRecord.objects.values_list("kind", flat=True))
        self.assertEqual(len(kinds), 2, "the safety copy and the original are both listed after the restore")
        self.assertTrue(AuditEvent.objects.filter(action="backup.restore").exists())
        safety = sorted(p.name for p in (self.tmp / "backups").glob("backup-*.zip"))
        self.assertEqual(len(safety), 2)

    def test_damaged_or_foreign_archives_are_refused(self):
        record = backup.create_backup(self.root)
        archive = backup.safe_path(record.path)
        self.change_things()
        with open(archive, "ab") as fh:
            fh.write(b"tampered")
        with self.assertRaisesMessage(backup.BackupError, "does not match its SHA-256"):
            backup.restore_backup(record.path)
        self.assertEqual(SiteSettings.get().product_name, "After")

        evil = self.tmp / "backups" / "backup-20260101-000000-abcdef.zip"
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr("manifest.json", json.dumps({"database": "db.sqlite3", "mode": "sqlite"}))
            z.writestr("db.sqlite3", b"")
            z.writestr("media/../../evil.txt", b"x")
        backup.sha_path(evil).write_text(backup.sha256_of(evil) + "  x\n", encoding="utf-8")
        with self.assertRaisesMessage(backup.BackupError, "outside the expected folders"):
            backup.restore_backup(evil.name)
        self.assertFalse((self.tmp / "evil.txt").exists())
        self.assertEqual(SiteSettings.get().product_name, "After")

    def test_portable_dump_round_trip(self):
        record = backup.create_backup(self.root, db_mode="json")
        self.change_things()
        backup.restore_backup(record.path, self.root)
        self.assert_restored()
        self.assertTrue(User.objects.filter(username="root").exists())

    def test_portable_copy_is_versioned_and_complete(self):
        """The path used on PostgreSQL without pg_dump: every record of a full demo system
        comes back, and the archive says which release and tables it belongs to."""
        import django
        from django.apps import apps

        call_command("load_sample", stdout=io.StringIO())
        call_command("load_demo", stdout=io.StringIO())
        SiteSettings.objects.update(product_name="Before")

        def census():
            skip = {"sessions.session", "contenttypes.contenttype", "auth.permission", "ops.backuprecord",
                    "accounts.auditevent"}
            return {m._meta.label_lower: m.objects.count() for m in apps.get_models() if m._meta.label_lower not in skip}

        before = census()
        self.assertGreater(before["planner.task"], 10)
        with mock.patch("ops.backup._engine", return_value="postgresql"), mock.patch("shutil.which", return_value=None):
            self.assertEqual(backup.current_mode(), "json")
            record = backup.create_backup(self.root)
        with zipfile.ZipFile(backup.safe_path(record.path)) as z:
            info = json.loads(z.read("manifest.json"))
            self.assertIn("db.json", z.namelist())
            rows = json.loads(z.read("db.json"))
        self.assertEqual((info["format"], info["mode"]), ("prashikshan-backup/1", "json"))
        self.assertEqual(info["logical"]["format"], "django-json/1")
        self.assertEqual(info["logical"]["django"], django.get_version())
        self.assertEqual(info["logical"]["migrations"], backup.migration_state())
        self.assertIn("planner", info["logical"]["migrations"])
        self.assertFalse([r for r in rows if r["model"] in ("sessions.session", "contenttypes.contenttype")])

        from planner.models import Task

        task = Task.objects.order_by("code").first()
        kept = (task.code, task.title, task.assignee.username, list(task.tags.values_list("name", flat=True)))
        Task.objects.exclude(pk=task.pk).delete()
        self.change_things()
        backup.restore_backup(record.path, self.root)
        self.assertEqual(census(), before)
        task = Task.objects.get(code=kept[0])
        self.assertEqual((task.code, task.title, task.assignee.username, list(task.tags.values_list("name", flat=True))), kept)
        self.assertEqual(SiteSettings.get().product_name, "Before")
        # New rows still get fresh numbers after a restore.
        new = make_user("after-restore")
        self.assertFalse(User.objects.exclude(pk=new.pk).filter(pk__gte=new.pk).exists())

    def test_portable_copy_from_another_release_is_refused(self):
        record = backup.create_backup(self.root, db_mode="json")
        self.change_things()
        with mock.patch("ops.backup.migration_state", return_value={"planner": "0009_something_newer"}):
            with self.assertRaisesMessage(backup.BackupError, "different version"):
                backup.restore_backup(record.path, self.root)
        self.assertEqual(SiteSettings.get().product_name, "After")
        self.assertFalse(BackupRecord.objects.filter(kind="pre_restore").exists(), "refused before anything is touched")

        odd = self.tmp / "backups" / "backup-20260101-000000-abcdef.zip"
        with zipfile.ZipFile(odd, "w") as z:
            z.writestr("manifest.json", json.dumps({"format": "prashikshan-backup/9", "database": "db.json", "mode": "json"}))
            z.writestr("db.json", "[]")
        backup.sha_path(odd).write_text(backup.sha256_of(odd) + "  x\n", encoding="utf-8")
        with self.assertRaisesMessage(backup.BackupError, "format this version does not know"):
            backup.restore_backup(odd.name)

    def test_backup_page_says_what_is_included(self):
        page = self.client.get(reverse("ops:backup"))
        self.assertContains(page, "What a backup holds")
        self.assertContains(page, "a file copy of the database")
        self.assertContains(page, "Not included")
        with mock.patch("ops.backup._engine", return_value="postgresql"), mock.patch("shutil.which", return_value=None):
            page = self.client.get(reverse("ops:backup"))
        self.assertContains(page, "a portable copy of every record")
        self.assertContains(page, "same version of the system")

    def test_commands(self):
        out = io.StringIO()
        call_command("backup", "--scheduled", stdout=out)
        call_command("backup", "--scheduled", "--keep", "1", stdout=out)
        self.assertEqual(BackupRecord.objects.filter(kind="scheduled").count(), 1)
        self.assertEqual(len(list((self.tmp / "backups").glob("backup-*.zip"))), 1)
        name = BackupRecord.objects.get().path
        self.change_things()
        with self.assertRaises(CommandError):
            call_command("restore", name, stdout=out)
        with self.assertRaises(CommandError):
            call_command("restore", "../../dev.sqlite3", "--confirm", "RESTORE", stdout=out)
        self.assertEqual(SiteSettings.get().product_name, "After")
        call_command("restore", name, "--confirm", "RESTORE", stdout=out)
        self.assert_restored()
        call_command("restore", stdout=out)
        self.assertIn(name, out.getvalue())


class SetupKeepsSavedSettingsTests(TestCase):
    """Step 2 of setup must not undo step 1."""

    def setUp(self):
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def step_one(self):
        self.client.post(reverse("ops:setup_step", args=[1]), {
            "action": "save", "product_name": "Northfield Training Institute", "short_name": "Northfield",
            "tagline": "Learn by doing", "theme": "ledger"})

    def assert_branding_kept(self):
        site = SiteSettings.get()
        self.assertEqual((site.product_name, site.short_name, site.tagline, site.theme),
                         ("Northfield Training Institute", "Northfield", "Learn by doing", "ledger"))

    def test_load_sample_keeps_the_name_and_look_saved_in_step_one(self):
        self.step_one()
        page = self.client.post(reverse("ops:setup_step", args=[2]), {"action": "load_sample"}, follow=True)
        self.assert_branding_kept()
        self.assertContains(page, "Name, logo and look were left as you saved them")
        from planner.models import Category

        self.assertTrue(Category.objects.exists(), "the rest of the sample data is loaded")

    def test_load_sample_keeps_renamed_words_and_saved_limits(self):
        self.client.post(reverse("ops:settings_section", args=["terminology"]), {"t_batch": "Cohort"})
        self.client.post(reverse("ops:settings_section", args=["thresholds"]), {
            "overload_amber_pct": 70, "overload_red_pct": 90, "stale_days": 3, "stale_escalate_hours": 24,
            "default_prep_pct": 10, "default_admin_periods": 2})
        self.client.post(reverse("ops:setup_step", args=[2]), {"action": "load_sample"})
        site = SiteSettings.get()
        self.assertEqual(site.terminology.get("batch"), "Cohort")
        self.assertEqual((site.overload_amber_pct, site.stale_days), (70, 3))

    def test_untouched_settings_still_come_from_the_pack(self):
        self.client.post(reverse("ops:setup_step", args=[2]), {"action": "load_sample"})
        self.assertEqual(SiteSettings.get().period_minutes, 40, "nobody saved a calendar, so the sample's is used")

    def test_own_data_pack_during_setup_keeps_branding_and_returns_to_the_wizard(self):
        import json as _json

        self.step_one()
        pack = {"schema": "training-os-datapack/1", "branding": {"product_name": "From the pack", "theme": "slate"},
                "departments": [{"code": "OPS", "name": "Operations"}]}
        page = self.client.post(reverse("ingest:pack"), {"text": _json.dumps(pack)}, follow=True)
        self.assertContains(page, "Name, logo and look were left as you saved them")
        job = page.context["job"]
        done = self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        self.assertRedirects(done, reverse("ops:setup_step", args=[3]), fetch_redirect_response=False)
        self.assert_branding_kept()

    def test_after_setup_a_pack_may_change_the_branding(self):
        import json as _json

        self.step_one()
        site = SiteSettings.get()
        site.setup_done = True
        site.save()
        pack = {"schema": "training-os-datapack/1", "branding": {"product_name": "From the pack"}}
        page = self.client.post(reverse("ingest:pack"), {"text": _json.dumps(pack)}, follow=True)
        self.client.post(reverse("ingest:job_apply", args=[page.context["job"].pk]))
        self.assertEqual(SiteSettings.get().product_name, "From the pack")

    def test_step_two_says_when_data_is_already_there(self):
        from django.core.management import call_command

        call_command("load_sample", verbosity=0, stdout=io.StringIO())
        page = self.client.get(reverse("ops:setup_step", args=[2]))
        self.assertContains(page, "Starting data is already loaded")
        self.assertContains(page, "Continue")
