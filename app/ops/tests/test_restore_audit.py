"""Restoring an older backup does not take the audit trail back in time."""
import shutil
import tempfile
from pathlib import Path

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from accounts.audit import audit
from accounts.models import AuditEvent
from accounts.testing import make_user
from ops import backup


class RestoreKeepsAuditTrailTests(TransactionTestCase):
    """A real transaction is needed: the safety copy reads the live database."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pos-test-"))
        override = override_settings(DATA_DIR=self.tmp, MEDIA_ROOT=self.tmp / "media")
        override.enable()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(override.disable)
        self.root = make_user("root", tier="super_admin")

    def test_events_after_the_backup_survive_the_restore(self):
        record = backup.create_backup(self.root, db_mode="json")
        later = make_user("later.person")
        first = audit(self.root, "settings.update", summary="Changed after the backup")
        second = audit(later, "task.create", summary="Done by someone the backup does not know")
        backup.restore_backup(record.path, self.root)

        kept = AuditEvent.objects.get(summary="Changed after the backup")
        self.assertEqual(kept.created_at, first.created_at, "the event keeps its own time")
        self.assertEqual(kept.actor.username, "root")
        orphan = AuditEvent.objects.get(summary__startswith="Done by someone the backup does not know")
        self.assertIsNone(orphan.actor, "the person is not in the restored data")
        self.assertIn("by later.person", orphan.summary, "their user name is kept in words")
        self.assertEqual(orphan.created_at, second.created_at)
        restore = AuditEvent.objects.get(action="backup.restore")
        self.assertGreaterEqual(restore.after["audit_events_kept"], 2)
        self.assertTrue(AuditEvent._meta.get_field("created_at").auto_now_add)

    def test_file_copy_restore_keeps_later_events_too(self):
        """The promise on the restore page holds for the SQLite file copy as well."""
        record = backup.create_backup(self.root, db_mode="sqlite")
        audit(self.root, "login", summary="Signed in after the backup")
        audit(None, "login.failed", summary="Failed sign-in after the backup")
        before = AuditEvent.objects.count()
        backup.restore_backup(record.path, self.root)
        self.assertTrue(AuditEvent.objects.filter(summary="Signed in after the backup").exists())
        self.assertTrue(AuditEvent.objects.filter(summary="Failed sign-in after the backup").exists())
        self.assertTrue(AuditEvent.objects.filter(action="backup.create", after__file=record.path).exists(),
                        "the 'backup made' event itself is newer than the copy and is kept")
        # Everything from before, plus the safety copy's event and the restore event; nothing twice.
        self.assertEqual(AuditEvent.objects.count(), before + 2)

    def test_an_event_already_in_the_backup_is_not_added_twice(self):
        record = backup.create_backup(self.root, db_mode="json")
        event = audit(self.root, "settings.update", summary="Only once")
        rows = backup._audit_events_after((event.created_at - __import__("datetime").timedelta(seconds=1)).isoformat())
        self.assertEqual(backup._put_back_audit_events(rows), 0, "all of these rows are still in the database")
        self.assertEqual(AuditEvent.objects.filter(summary="Only once").count(), 1)
        self.assertTrue(record.path)

    def test_safety_copy_is_listed_as_one_after_the_restore(self):
        """The copy made just before a restore can be told apart in the list."""
        from ops.models import BackupRecord

        record = backup.create_backup(self.root, db_mode="sqlite")
        safety = backup.restore_backup(record.path, self.root)
        self.assertEqual(BackupRecord.objects.get(path=safety.path).kind, BackupRecord.Kind.PRE_RESTORE)
        self.assertEqual(BackupRecord.objects.get(path=record.path).kind, BackupRecord.Kind.MANUAL)

    def test_restore_through_the_page_says_so_on_the_sign_in_page(self):
        from django.urls import reverse

        record = backup.create_backup(self.root, db_mode="sqlite")
        self.client.force_login(self.root)
        audit(self.root, "task.create", summary="Made after the backup")
        response = self.client.post(reverse("ops:backup_restore", args=[record.pk]), {"confirm": "RESTORE"})
        self.assertRedirects(response, reverse("login") + "?restored=1", fetch_redirect_response=False)
        page = self.client.get(response["Location"])
        self.assertContains(page, "The backup was restored")
        self.assertTrue(AuditEvent.objects.filter(summary="Made after the backup").exists())

    def test_the_list_still_says_who_made_each_backup_after_a_restore(self):
        """A restore replaces the list of backups; who made each one is read back from the
        archive (or, for an older archive, from the audit trail)."""
        import json
        import zipfile

        from ops.models import BackupRecord

        first = backup.create_backup(self.root, db_mode="sqlite")
        second = backup.create_backup(self.root, db_mode="sqlite")
        with zipfile.ZipFile(backup.safe_path(second.path)) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["made_by"], "root")
        safety = backup.restore_backup(first.path, self.root)
        makers = {r.path: r.created_by for r in BackupRecord.objects.select_related("created_by")}
        self.assertEqual(makers[second.path], self.root, "made after the restored copy: read from the archive")
        self.assertEqual(makers[safety.path], self.root)
        # An archive written before the name was kept in it: the audit trail still knows.
        self.assertEqual(backup._maker_of(second.path, {}), self.root)
        self.assertIsNone(backup._maker_of("backup-20200101-000000-abcdef.zip", {}))
        self.client.force_login(self.root)
        page = self.client.get(reverse("ops:backup"))
        self.assertNotContains(page, ">System<")

