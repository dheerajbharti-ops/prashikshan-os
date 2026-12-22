"""Home and Health tell the truth about the installation: setup progress follows what is
really stored, and backups made on the server by its own script count as backups."""
import datetime
from pathlib import Path

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from accounts.testing import all_features, make_user, no_features
from guide.content import seed_standard_help
from ingest.datapack import SCHEMA, apply_data_pack
from ops import backup, health
from ops import setup as setup_flow
from ops.home import next_steps_for
from ops.models import BackupRecord
from org.models import SiteSettings

from .test_ops import TempData

PACK = {
    "schema": SCHEMA,
    "branding": {"product_name": "Harbour Skills Centre", "short_name": "Harbour"},
    "departments": [{"code": "OPS", "name": "Operations"}],
    "courses": [{"code": "C101", "title": "First course"}],
}


def states():
    return {s["key"]: s["state"] for s in setup_flow.progress(SiteSettings.get())["steps"]}


@no_features
class SetupProgressFollowsRealStateTests(TempData):
    def test_a_fresh_installation_has_done_nothing(self):
        self.assertEqual(states(), {"name": "", "data": "", "people": "", "links": ""})
        home = self.client.get(reverse("home"))
        self.assertContains(home, "0 of 4 steps")
        self.assertContains(home, "Start setup")

    def test_a_loaded_pack_and_real_people_count_without_the_wizard(self):
        apply_data_pack(PACK, actor=self.root)
        self.assertEqual(states(), {"name": "done", "data": "done", "people": "", "links": ""})
        make_user("pat")
        self.assertEqual(states()["people"], "done")
        home = self.client.get(reverse("home"))
        self.assertContains(home, "3 of 4 steps")
        self.assertContains(home, "Continue setup")
        self.assertContains(home, reverse("ops:setup_step", args=[4]), msg_prefix="resumes at the step still open")
        self.assertRedirects(self.client.get(reverse("ops:setup")), reverse("ops:setup_step", args=[4]))

    def test_each_step_is_judged_on_its_own_evidence(self):
        seed_standard_help(self.root)  # help alone is not starting data
        self.assertEqual(states()["data"], "")
        site = SiteSettings.get()
        site.links = {"lab_url": "/lab/"}
        site.save()
        self.assertEqual(states()["links"], "done")
        self.assertEqual(states()["name"], "")
        self.client.post(reverse("ops:setup_step", args=[1]), {
            "action": "save", "product_name": "Harbour Skills Centre", "short_name": "Harbour", "theme": "slate"})
        self.assertEqual(states()["name"], "done")
        make_user("gone", is_active=False)
        self.assertEqual(states()["people"], "", "a switched-off account is not a person to count")

    def test_a_skipped_step_stays_skipped_until_its_work_is_done(self):
        self.client.post(reverse("ops:setup_step", args=[4]), {"action": "skip"})
        self.assertEqual(states()["links"], "skipped")
        site = SiteSettings.get()
        site.links = {"lab_url": "/lab/"}
        site.save()
        self.assertEqual(states()["links"], "done")

    def test_the_strip_goes_when_everything_is_done_and_the_next_step_takes_over(self):
        apply_data_pack(PACK, actor=self.root)
        make_user("pat")
        self.client.post(reverse("ops:setup_step", args=[4]), {"action": "skip"})
        site = SiteSettings.get()
        state = setup_flow.progress(site)
        self.assertEqual((state["count"], state["total"], state["current"], state["done"]), (4, 4, None, True))
        home = self.client.get(reverse("home"))
        self.assertNotContains(home, "Finish setting up")
        self.assertContains(home, 'data-tour="home-next-step"')
        self.assertNotContains(self.client.get(reverse("ops:index")), "Finish setting up")

    def test_the_super_admin_can_hide_the_strip(self):
        home = self.client.get(reverse("home"))
        self.assertContains(home, "Finish setting up")
        self.assertContains(home, ">Hide this</button>")
        self.assertEqual(home.content.decode().count("btn-primary"), 1, "one primary button")
        response = self.client.post(reverse("ops:setup_dismiss"), {"from": "home"})
        self.assertRedirects(response, reverse("home"))
        self.assertTrue(SiteSettings.get().setup_done)
        self.assertNotContains(self.client.get(reverse("home")), "Finish setting up")
        self.assertNotContains(self.client.get(reverse("ops:index")), "Finish setting up")
        # Only the Super Admin: nobody else sees the strip or may hide it.
        SiteSettings.objects.update(setup_done=False)
        self.client.force_login(make_user("pat", is_supervisor=True))
        self.assertNotContains(self.client.get(reverse("home")), "Finish setting up")
        self.assertEqual(self.client.post(reverse("ops:setup_dismiss")).status_code, 403)
        self.assertFalse(SiteSettings.get().setup_done)


@all_features
class SetupProgressWithSignOnTests(TempData):
    def test_a_mapped_group_counts_and_the_sign_in_check_is_still_asked(self):
        from accounts.models import GroupMapping

        apply_data_pack(PACK, actor=self.root)
        GroupMapping.objects.create(external_group="trn-instructors", tier="instructor")
        found = states()
        self.assertEqual((found["name"], found["data"], found["groups"], found["signin"]), ("done", "done", "done", ""))
        self.assertEqual(setup_flow.progress(SiteSettings.get())["current"], setup_flow.number_of("signin"))


class ServerBackupTests(TempData):
    def log(self, *lines):
        folder = Path(settings.DATA_DIR) / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / backup.SERVER_LOG).write_text("".join(line + "\n" for line in lines), encoding="utf-8")

    @staticmethod
    def stamp(days_ago):
        return (timezone.now() - datetime.timedelta(days=days_ago)).astimezone(datetime.timezone.utc) \
            .strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_no_log_means_no_server_backups(self):
        self.assertEqual(backup.server_backups(), [])
        self.assertIsNone(backup.latest_backup())
        self.assertEqual(health.check_backup().state, "warn")
        self.assertIn("No backup has been made yet", health.check_backup().detail)

    def test_health_counts_a_backup_made_on_the_server(self):
        self.log(f"{self.stamp(20)}\t1000\tstandalone\t/srv/backups/older",
                 f"{self.stamp(1)}\t52428800\tstandalone\t/srv/backups/newest")
        check = health.check_backup()
        self.assertEqual(check.state, "ok")
        self.assertIn("on the server", check.detail)
        self.assertNotContains(self.client.get(reverse("ops:health")), "No backup has been made yet")
        self.assertNotIn("Make a first backup", [s["title"] for s in next_steps_for(SiteSettings.get())])

    def test_health_reports_the_most_recent_of_either_kind(self):
        self.log(f"{self.stamp(3)}\t1000\tfull\t/srv/backups/a")
        record = BackupRecord.objects.create(path="backup-20260101-000000-abcdef.zip", size=10)
        self.assertNotIn("on the server", health.check_backup().detail)
        BackupRecord.objects.filter(pk=record.pk).update(created_at=timezone.now() - datetime.timedelta(days=30))
        check = health.check_backup()
        self.assertEqual(check.state, "ok")
        self.assertIn("on the server", check.detail)
        self.log(f"{self.stamp(40)}\t1000\tfull\t/srv/backups/a")
        check = health.check_backup()
        self.assertEqual(check.state, "warn")
        self.assertNotIn("on the server", check.detail)
        self.assertIn("more than 7 days old", check.detail)
        # A safety copy made before a restore is not "the last backup" of either kind.
        BackupRecord.objects.all().delete()
        BackupRecord.objects.create(path="backup-20260102-000000-abcdef.zip", kind=BackupRecord.Kind.PRE_RESTORE)
        self.assertIn("on the server", health.check_backup().detail)

    def test_the_backup_page_lists_it_as_made_on_the_server_and_offers_nothing_unsafe(self):
        own = BackupRecord.objects.create(path="backup-20261211-023600-abcdef.zip", size=10, created_by=self.root)
        self.log(f"{self.stamp(2)}\t52428800\tstandalone\t/srv/backups/20261209T010000Z")
        page = self.client.get(reverse("ops:backup"))
        self.assertContains(page, "<td>Made on the server</td>", count=1)
        self.assertContains(page, "/srv/backups/20261209T010000Z")
        self.assertContains(page, "Kept on the server")
        self.assertContains(page, "50.0")
        self.assertContains(page, "cannot be downloaded or restored from this page")
        rows = list(page.context["page_obj"])
        self.assertEqual([getattr(r, "on_server", False) for r in rows], [False, True], "newest first")
        body = page.content.decode()
        self.assertEqual(body.count(">Download</a>"), 1)
        self.assertEqual(body.count(">Restore</a>"), 1)
        self.assertIn(reverse("ops:backup_download", args=[own.pk]), body)
        self.assertEqual(BackupRecord.objects.count(), 1, "the server's copy is listed, not stored as a record")

    def test_a_damaged_log_never_breaks_a_page(self):
        self.log("not a line", "\t\t\t", f"{self.stamp(1)}", "2026-13-45T00:00:00Z\t1\tfull\t/x",
                 f"{self.stamp(5)}\tmany\tfull\t<script>alert(1)</script>", "2026-12-01T10:00:00\t7\t\t")
        found = backup.server_backups()
        self.assertEqual(len(found), 3)
        self.assertEqual(found, sorted(found, key=lambda b: b.created_at, reverse=True))
        self.assertTrue(all(b.created_at.tzinfo is not None for b in found))
        self.assertEqual([b.size for b in found], [0, 0, 7])
        page = self.client.get(reverse("ops:backup"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "<script>alert(1)</script>")
        self.assertContains(page, "&lt;script&gt;")
        self.assertEqual(self.client.get(reverse("ops:health")).status_code, 200)

    def test_the_servers_backup_script_writes_the_line_the_app_reads(self):
        script = Path(settings.BASE_DIR).parent / "scripts" / "backup-data.sh"
        if not script.is_file():
            self.skipTest("the server scripts are not beside the app here")
        text = script.read_text(encoding="utf-8")
        self.assertIn(f'log="$dir/{backup.SERVER_LOG}"', text)
        self.assertIn('dir="$DATA/app/backups"', text)
        self.assertIn(r"printf '%s\t%s\t%s\t%s\n' " + '"$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${size:-0}" "$ED" "$where"', text)
        self.assertLess(text.index("sha256sum db.sql.gz"), text.index("note_backup ||"),
                        "only a finished backup is recorded")
