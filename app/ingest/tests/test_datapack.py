import base64
import copy
import io
import json
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings

from accounts.models import AuditEvent, GroupMapping
from courses.models import (
    Course, CourseVersion, Domain, EndGoal, Framework, FrameworkItem, PathwayLink, PathwayNode, TopicRow, Week,
)
from guide.models import Faq, HelpTopic, WalkthroughStep
from ingest.datapack import SCHEMA, apply_data_pack, check_pack, decode_logo, export_data_pack
from org.models import Department, Holiday, SiteSettings, Venue
from planner.models import Category, ChecklistTemplate, ChecklistTemplateItem, Phase

SAMPLE = Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def sample_pack():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def wipe():
    """Remove everything a data pack can create, children first."""
    for model in (PathwayLink, PathwayNode, TopicRow, Week, CourseVersion, EndGoal, Course, FrameworkItem, Framework):
        model.objects.all().delete()
    Domain.objects.filter(parent__isnull=False).delete()
    Domain.objects.all().delete()
    for model in (ChecklistTemplateItem, ChecklistTemplate, Phase, Category, Venue, Department, Holiday,
                  HelpTopic, WalkthroughStep, Faq, GroupMapping):
        model.objects.all().delete()
    site = SiteSettings.get()
    site.terminology = {}
    site.week_pattern = {"mon": 8}
    site.closed_day_rules = []
    site.period_minutes = 40
    site.product_name = "Something else"
    site.logo = ""
    site.save()


class SamplePackTests(TestCase):
    def test_sample_pack_loads_cleanly_and_is_complete(self):
        summary = apply_data_pack(sample_pack())
        self.assertEqual(summary["errors"], [])
        self.assertEqual(Department.objects.count(), 2)
        self.assertEqual(Category.objects.count(), 9)
        self.assertEqual(Phase.objects.count(), 6)
        self.assertEqual(Framework.objects.count(), 2)
        self.assertTrue(8 <= Domain.objects.count() <= 10)
        self.assertEqual(Course.objects.count(), 4)
        self.assertEqual(Course.objects.get(code="SCI07").versions.count(), 2)
        for course in Course.objects.all():
            self.assertIsNotNone(course.current_version)
            self.assertTrue(2 <= course.current_version.weeks.count() <= 4)
        site = SiteSettings.get()
        self.assertEqual(site.week_pattern["mon"], 6)
        self.assertEqual(site.week_pattern["sat"], 0)
        self.assertTrue(HelpTopic.objects.filter(slug="scope").count() >= 5)  # help now ships in the pack
        self.assertIn("added", str(summary))

    def test_reimport_changes_nothing(self):
        apply_data_pack(sample_pack())
        again = apply_data_pack(sample_pack())
        totals = again.totals()
        self.assertEqual((totals["new"], totals["changed"]), (0, 0))

    def test_dry_run_keeps_nothing(self):
        summary = apply_data_pack(sample_pack(), dry_run=True)
        self.assertGreater(summary.totals()["new"], 50)
        self.assertEqual(Course.objects.count(), 0)
        self.assertEqual(SiteSettings.get().period_minutes, 40)

    def test_apply_is_audited(self):
        apply_data_pack(sample_pack())
        self.assertTrue(AuditEvent.objects.filter(action="datapack.apply").exists())

    def test_load_sample_command(self):
        out = io.StringIO()
        call_command("load_sample", stdout=out)
        self.assertIn("Sample pack loaded", out.getvalue())
        self.assertEqual(Course.objects.count(), 4)


class RoundTripTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, True)

    def test_export_import_round_trip(self):
        with override_settings(MEDIA_ROOT=self.media):
            pack = sample_pack()
            pack["branding"]["logo"] = "data:image/png;base64," + base64.b64encode(PNG).decode()
            pack["help"] = {
                "topics": [{"audience": "instructor", "slug": "scope", "title": "What you can do", "order": 1,
                            "blocks": [{"type": "p", "text": "Hello"}]}],
                "walkthrough": [{"audience": "instructor", "flow": "basics", "order": 1, "url_name": "home",
                                 "target": "nav-home", "title": "Home", "body": "Start here."}],
                "faq": [{"audience": "student", "question": "Where is my timetable?", "answer": "On Home.", "order": 1}],
            }
            pack["calendar"]["closed_day_rules"] = [{"weekday": "sat", "weeks": [3, 1]}]
            self.assertEqual(apply_data_pack(pack)["errors"], [])
            first = export_data_pack()
            self.assertTrue(first["branding"]["logo"].startswith("data:image/png;base64,"))
            self.assertEqual(first["calendar"]["closed_day_rules"], [{"weekday": "sat", "weeks": [1, 3]}])
            wipe()
            self.assertEqual(Course.objects.count(), 0)
            self.assertEqual(apply_data_pack(copy.deepcopy(first))["errors"], [])
            second = export_data_pack()
            self.assertEqual(first, second)
            # the sample's courses survived intact
            rows = [r for c in first["courses"] for v in c["versions"] for w in v["weeks"] for r in w["rows"]]
            self.assertTrue(any(r["framework_items"] for r in rows))
            self.assertTrue(any(r["change_status"] == "added" for r in rows))


class ProblemTests(TestCase):
    def test_structure_problems_are_plain(self):
        self.assertIn("one JSON object", check_pack([])[0])
        problems = check_pack({"schema": "other", "courses": {}, "mystery": 1})
        self.assertTrue(any("schema" in p for p in problems))
        self.assertTrue(any("“courses” should be a list" in p for p in problems))
        self.assertTrue(any("Unknown sections" in p for p in problems))
        summary = apply_data_pack({"schema": "nope"})
        self.assertTrue(summary["errors"])
        self.assertEqual(summary["sections"], {})

    def test_bad_items_are_skipped_with_a_reason(self):
        pack = {
            "schema": SCHEMA,
            "departments": [{"code": "ok", "name": "Fine"}, {"code": "toolongcode", "name": "Bad"}, {"name": "No code"}],
            "domains": [{"code": "SCI", "name": "Science"}, {"code": "SUB", "name": "Sub", "parent": "MISSING"}],
            "courses": [{"code": "C1", "title": "Course", "versions": [{"label": "1", "weeks": [
                {"number": 1, "rows": [{"day": 1, "domain": "NOPE", "topic": "T"}]}]}]}],
            "pathway": {"nodes": [{"key": "a", "title": "A"}], "links": [["a", "b"]]},
        }
        summary = apply_data_pack(pack)
        text = " ".join(summary["errors"])
        self.assertIn("Departments, item 2", text)
        self.assertIn("Departments, item 3: “code” is missing.", text)
        self.assertIn("parent domain “MISSING”", text)
        self.assertIn("domain “NOPE” does not exist", text)
        self.assertIn("not in the pathway", text)
        self.assertEqual(Department.objects.get().code, "OK")
        self.assertFalse(Course.objects.filter(code="C1").exists())  # the whole course item is skipped

    def test_logo_checks(self):
        ok = "data:image/png;base64," + base64.b64encode(PNG).decode()
        self.assertEqual(decode_logo(ok)[0], "logo.png")
        bad_svg = "data:image/svg+xml;base64," + base64.b64encode(b"<svg onload='x()'></svg>").decode()
        for uri in ("http://example.invalid/logo.png", bad_svg,
                    "data:image/png;base64," + base64.b64encode(b"not a png").decode()):
            with self.assertRaises(Exception):
                decode_logo(uri)
