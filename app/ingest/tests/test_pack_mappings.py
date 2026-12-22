"""Group mappings from a data pack are shown row by row, privileged
rows need their own tick, names ignore capitals, and every written row is audited."""
import io

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import AuditEvent, GroupMapping
from accounts.services import resolve_access
from accounts.testing import make_user, all_features
from ingest.datapack import SCHEMA, apply_data_pack, plan_group_mappings
from ingest.models import ImportJob


def pack(*rows):
    return {"schema": SCHEMA, "group_mappings": [
        {"external_group": g, "tier": t, "is_supervisor": s, "is_coordinator": False} for g, t, s in rows]}


@all_features
class PlanTests(TestCase):
    def test_rows_are_classified(self):
        GroupMapping.objects.create(external_group="trn-batch-a", tier="student")
        rows = plan_group_mappings(pack(
            ("trn-batch-a", "student", False), ("TRN-BATCH-A ", "super_admin", False),
            ("trn-new", "instructor", False), ("trn-sup", "instructor", True), ("trn-bad", "king", False)))
        self.assertEqual([r["status"] for r in rows], ["unchanged", "error", "new", "new", "error"])
        self.assertIn("more than once", rows[1]["problem"])
        self.assertEqual([r["privileged"] for r in rows], [False, False, False, True, False])

    def test_duplicate_case_row_changes_the_existing_row(self):
        GroupMapping.objects.create(external_group="trn-batch-a", tier="student")
        (row,) = plan_group_mappings(pack(("TRN-BATCH-A", "super_admin", False)))
        self.assertEqual((row["status"], row["privileged"]), ("changed", True))
        self.assertEqual(row["before"]["tier"], "student")
        self.assertEqual(row["after"]["external_group"], "trn-batch-a")


@all_features
class ApplyTests(TestCase):
    def setUp(self):
        self.admin = make_user("root.admin", tier="super_admin")

    def test_super_admin_mapping_is_held_back_unless_ticked(self):
        summary = apply_data_pack(pack(("Domain Users", "super_admin", False)), actor=self.admin)
        self.assertEqual(summary["errors"], [])
        self.assertFalse(GroupMapping.objects.exists())
        self.assertIsNone(resolve_access(["Domain Users"]))
        self.assertEqual(summary["group_mappings"][0]["outcome"], "held")
        event = AuditEvent.objects.get(action="datapack.apply")
        self.assertEqual(event.after["group_mappings_held_back"], ["Domain Users"])

    def test_flag_mapping_is_held_back_unless_ticked(self):
        apply_data_pack(pack(("trn-sup", "instructor", True), ("trn-ins", "instructor", False)), actor=self.admin)
        self.assertEqual(list(GroupMapping.objects.values_list("external_group", flat=True)), ["trn-ins"])

    def test_ticked_row_is_applied_and_audited_with_before_and_after(self):
        GroupMapping.objects.create(external_group="trn-batch-a", tier="student")
        apply_data_pack(pack(("TRN-BATCH-A", "super_admin", False), ("trn-new", "student", False)),
                        actor=self.admin, grant={0})
        self.assertEqual(GroupMapping.objects.count(), 2, "no second row beside the existing one")
        self.assertEqual(GroupMapping.objects.get(external_group="trn-batch-a").tier, "super_admin")
        update = AuditEvent.objects.get(action="groupmapping.update")
        self.assertEqual((update.before["tier"], update.after["tier"]), ("student", "super_admin"))
        self.assertEqual(update.actor, self.admin)
        self.assertTrue(AuditEvent.objects.filter(action="groupmapping.create", summary__contains="trn-new").exists())
        rows = AuditEvent.objects.get(action="datapack.apply").after["group_mappings"]
        self.assertEqual({r["group"] for r in rows}, {"TRN-BATCH-A", "trn-new"})

    def test_duplicate_case_row_cannot_out_rank_the_existing_one(self):
        GroupMapping.objects.create(external_group="trn-batch-a", tier="student")
        apply_data_pack(pack(("TRN-BATCH-A", "super_admin", False)), actor=self.admin)
        self.assertEqual(GroupMapping.objects.count(), 1)
        self.assertEqual(resolve_access(["trn-batch-a"])[0], "student")

    def test_lowering_a_mapping_needs_no_tick(self):
        GroupMapping.objects.create(external_group="trn-x", tier="super_admin")
        apply_data_pack(pack(("trn-x", "student", False)), actor=self.admin)
        self.assertEqual(GroupMapping.objects.get().tier, "student")

    def test_load_sample_holds_privileged_mappings_unless_asked(self):
        out = io.StringIO()
        call_command("load_sample", stdout=out)
        self.assertFalse(GroupMapping.objects.filter(tier="super_admin").exists())
        self.assertIn("--with-privileged-mappings", out.getvalue())
        call_command("load_sample", "--with-privileged-mappings", stdout=io.StringIO())
        self.assertTrue(GroupMapping.objects.filter(tier="super_admin").exists())


@all_features
class PreviewPageTests(TestCase):
    def setUp(self):
        self.admin = make_user("root.admin", tier="super_admin")
        self.client.force_login(self.admin)

    def job(self, data):
        return ImportJob.objects.create(kind="data_pack", filename="setup.json", uploaded_by=self.admin, result={
            "pack": data, "preview": apply_data_pack(data, actor=self.admin, dry_run=True), "warnings": []})

    def test_preview_lists_each_mapping_and_asks_for_a_tick(self):
        GroupMapping.objects.create(external_group="trn-batch-a", tier="student")
        job = self.job(pack(("Domain Users", "super_admin", False), ("trn-batch-a", "student", False)))
        html = self.client.get(reverse("ingest:job", args=[job.pk])).content.decode()
        self.assertIn("Domain Users", html)
        self.assertIn("trn-batch-a", html)
        self.assertIn('name="grant" value="0"', html)
        self.assertNotIn('value="1"', html)
        self.assertIn("Super Admin", html)
        self.assertIn("Apply ticked mappings", html)

    def test_apply_without_tick_leaves_the_mapping_out(self):
        job = self.job(pack(("Domain Users", "super_admin", False)))
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        self.assertFalse(GroupMapping.objects.exists())

    def test_apply_with_tick_includes_it(self):
        job = self.job(pack(("Domain Users", "super_admin", False)))
        self.client.post(reverse("ingest:job_apply", args=[job.pk]), {"grant": ["0"]})
        self.assertEqual(GroupMapping.objects.get().tier, "super_admin")
        self.assertTrue(AuditEvent.objects.filter(action="groupmapping.create", actor=self.admin).exists())
