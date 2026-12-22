"""Times are stored in UTC and shown in the site's time zone."""
import datetime

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.audit import audit
from accounts.models import AuditEvent
from accounts.testing import make_user
from org.models import SiteSettings
from org.timezones import activate_site_zone, offset_text, site_zone_name, zone_note

UTC = datetime.timezone.utc


class SiteZoneTests(TestCase):
    def setUp(self):
        self.addCleanup(timezone.deactivate)
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def set_zone(self, name):
        site = SiteSettings.get()
        site.time_zone = name
        site.save()

    def test_default_is_the_servers_zone_then_utc(self):
        self.assertEqual(site_zone_name(), "UTC")
        with override_settings(TIME_ZONE="Europe/Paris"):
            self.assertEqual(site_zone_name(), "Europe/Paris")
            self.set_zone("Etc/GMT-5")
            self.assertEqual(site_zone_name(), "Etc/GMT-5", "the site's own setting wins")
        self.set_zone("Not/AZone")
        self.assertEqual(site_zone_name(), "UTC", "a name this server does not know falls back safely")

    def test_note_names_the_zone_and_offset(self):
        self.assertEqual(zone_note(), "Times are shown in UTC.")
        self.set_zone("Etc/GMT-5")
        self.assertEqual(offset_text("Etc/GMT-5"), "UTC+05:00")
        self.assertEqual(zone_note(), "Times are shown in Etc/GMT-5 time (UTC+05:00).")

    def test_calendar_settings_save_the_zone_and_refuse_an_unknown_one(self):
        url = reverse("ops:settings_section", args=["calendar"])
        data = {"period_minutes": 40, "mon": 8, "tue": 8, "wed": 8, "thu": 8, "fri": 8, "sat": 4, "sun": 0,
                "closed_day_rules": "", "time_zone": "Europe/London"}
        self.assertContains(self.client.get(url), "Time zone")
        self.client.post(url, data)
        self.assertEqual(SiteSettings.get().time_zone, "Europe/London")
        page = self.client.post(url, {**data, "time_zone": "Mars/Base"})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(SiteSettings.get().time_zone, "Europe/London")

    def test_audit_page_shows_site_time_and_names_the_zone_once(self):
        self.set_zone("Etc/GMT-5")
        from unittest import mock

        with mock.patch("django.utils.timezone.now", return_value=datetime.datetime(2026, 12, 11, 2, 36, tzinfo=UTC)):
            event = audit(self.root, "task.create", summary="Clock check")
        page = self.client.get(reverse("ops:audit") + "?q=Clock")
        self.assertContains(page, "11 Dec 2026, 07:36")
        self.assertNotContains(page, "02:36")
        self.assertContains(page, "Times are shown in Etc/GMT-5 time (UTC+05:00).", count=1)
        self.assertEqual(AuditEvent.objects.get(pk=event.pk).created_at.utcoffset(), datetime.timedelta(0),
                         "stored in UTC")
        export = self.client.get(reverse("ops:audit_export") + "?q=Clock").content.decode()
        self.assertIn("2026-12-11T07:36:00+05:00", export)

    def test_backup_and_task_pages_name_the_zone(self):
        import tempfile
        from pathlib import Path

        from django.test import override_settings

        folder = tempfile.TemporaryDirectory()  # never the developer's own backups folder
        self.addCleanup(folder.cleanup)
        override = override_settings(DATA_DIR=Path(folder.name))
        override.enable()
        self.addCleanup(override.disable)
        self.set_zone("Etc/GMT-5")
        self.assertContains(self.client.get(reverse("ops:backup")), "No backups yet")
        from ops.models import BackupRecord

        BackupRecord.objects.create(path="backup-20261211-023600-abcdef.zip", size=1)
        self.assertContains(self.client.get(reverse("ops:backup")), "Times are shown in Etc/GMT-5 time")

    def test_today_follows_the_site_zone_near_midnight(self):
        self.set_zone("Etc/GMT-5")
        activate_site_zone()
        late = datetime.datetime(2026, 12, 10, 20, 0, tzinfo=UTC)  # 01:00 on the 11th in the site's zone
        self.assertEqual(timezone.localdate(late), datetime.date(2026, 12, 11))

    def test_zone_is_switched_off_again_after_a_page(self):
        self.set_zone("Etc/GMT-5")
        self.client.get(reverse("home"))
        self.assertEqual(str(timezone.get_current_timezone()), "UTC")

    def test_data_pack_carries_the_zone(self):
        from ingest.datapack import SCHEMA, apply_data_pack, export_data_pack

        apply_data_pack({"schema": SCHEMA, "calendar": {"time_zone": "Etc/GMT-5"}})
        self.assertEqual(SiteSettings.get().time_zone, "Etc/GMT-5")
        self.assertEqual(export_data_pack()["calendar"]["time_zone"], "Etc/GMT-5")
        summary = apply_data_pack({"schema": SCHEMA, "calendar": {"time_zone": "Mars/Base"}})
        self.assertTrue(summary["errors"])


class AuditWordsTests(TestCase):
    """People see words, the export keeps the codes."""

    def setUp(self):
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def test_words_for_codes(self):
        from accounts.audit_words import action_words, field_words, record_words

        self.assertEqual(action_words("login"), "Signed in")
        self.assertEqual(action_words("stale.escalate"), "Stale task passed up")
        self.assertEqual(action_words("holiday.create"), "Holiday added")
        self.assertEqual(action_words("something_new.archive"), "Something new archive")
        self.assertEqual(record_words("accounts.user", "2"), "Account, record 2")
        self.assertEqual(record_words("planner.stalealert", 3), "Stale task notice, record 3")
        self.assertEqual(record_words("planner.task", 7), "Task, record 7")
        self.assertEqual(record_words(""), "")
        self.assertEqual(field_words("department_id"), "Department")

    def test_page_shows_words_not_codes_and_export_keeps_codes(self):
        from planner.models import StaleAlert  # noqa: F401  (the record type named below)

        audit(self.root, "login", self.root, summary="Signed in (local)")
        AuditEvent.objects.create(action="stale.escalate", entity_type="planner.stalealert", entity_id="3",
                                  summary="")
        page = self.client.get(reverse("ops:audit"))
        self.assertContains(page, "Stale task passed up")
        self.assertContains(page, "Stale task notice, record 3")
        self.assertContains(page, "Account, record")
        for code in ("stale.escalate", "planner.stalealert", "accounts.user"):
            self.assertNotContains(page, code)
        export = self.client.get(reverse("ops:audit_export")).content.decode()
        self.assertIn("stale.escalate", export)
        self.assertIn("planner.stalealert", export)

    def test_search_understands_the_words(self):
        AuditEvent.objects.create(action="stale.escalate", summary="")
        AuditEvent.objects.create(action="holiday.create", summary="Founders' Day")
        page = self.client.get(reverse("ops:audit") + "?q=passed+up")
        self.assertContains(page, "Stale task passed up")
        self.assertNotContains(page, "Founders")
