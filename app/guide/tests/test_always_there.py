"""Help and tours are part of the product, so they are on every installation; a tour only
shows steps whose control is on the page; and hints in forms never carry a sample subject."""
import io
import json
import re
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import AuditEvent
from accounts.testing import enrol_live, make_user, no_features
from guide import tours
from guide.content import ensure_standard_help, seed_standard_help, standard_help
from guide.models import Faq, HelpTopic, WalkthroughStep
from ingest.datapack import SCHEMA, apply_data_pack
from org.models import SiteSettings

# A pack as an organisation might bring it: its own data, and no help section at all.
PACK_WITHOUT_HELP = {
    "schema": SCHEMA,
    "branding": {"product_name": "Harbour Skills Centre", "short_name": "Harbour"},
    "departments": [{"code": "OPS", "name": "Operations"}],
    "courses": [{"code": "C101", "title": "First course"}],
}


def run_ensure():
    out = io.StringIO()
    call_command("ensure_help", stdout=out)
    return out.getvalue()


class StandardHelpIsAlwaysThereTests(TestCase):
    def test_a_pack_without_help_still_leaves_help_tours_and_the_first_walkthrough(self):
        summary = apply_data_pack(PACK_WITHOUT_HELP)
        self.assertEqual(summary["errors"], [])
        standard = standard_help()
        self.assertEqual(HelpTopic.objects.count(), len(standard["topics"]))
        self.assertEqual(WalkthroughStep.objects.count(), len(standard["walkthrough"]))
        self.assertEqual(Faq.objects.count(), len(standard["faq"]))
        self.assertEqual(summary["standard_help"], HelpTopic.objects.count() + WalkthroughStep.objects.count()
                         + Faq.objects.count())
        self.assertTrue(AuditEvent.objects.filter(action="help.standard").exists())
        # So the first sign-in is offered the walkthrough without anybody pressing a button.
        person = make_user("pat")
        self.assertEqual(tours.offer_for(person)["audience"], "instructor")
        self.client.force_login(person)
        self.assertContains(self.client.get(reverse("home")), 'id="tour-offer"')

    def test_a_preview_loads_nothing(self):
        summary = apply_data_pack(PACK_WITHOUT_HELP, dry_run=True)
        self.assertNotIn("standard_help", summary)
        self.assertFalse(HelpTopic.objects.exists())
        self.assertFalse(WalkthroughStep.objects.exists())

    def test_the_start_up_command_loads_once_and_then_changes_nothing(self):
        self.assertIn("Standard help loaded", run_ensure())
        counts = (HelpTopic.objects.count(), WalkthroughStep.objects.count(), Faq.objects.count())
        self.assertTrue(all(counts))
        stamps = list(HelpTopic.objects.order_by("pk").values_list("pk", "updated_at"))
        self.assertIn("nothing loaded", run_ensure())
        self.assertEqual((HelpTopic.objects.count(), WalkthroughStep.objects.count(), Faq.objects.count()), counts)
        self.assertEqual(list(HelpTopic.objects.order_by("pk").values_list("pk", "updated_at")), stamps)
        self.assertEqual(AuditEvent.objects.filter(action="help.standard").count(), 1)

    def test_the_container_runs_the_command_at_every_start(self):
        script = (Path(settings.BASE_DIR) / "entrypoint.sh").read_text(encoding="utf-8")
        web = script[script.index("  web)"):script.index("  jobs)")]
        self.assertIn("python manage.py ensure_help", web)
        self.assertLess(web.index("migrate --noinput"), web.index("ensure_help"))
        self.assertLess(web.index("ensure_help"), web.index("exec gunicorn"))

    def test_help_an_administrator_edited_or_removed_is_never_put_back(self):
        seed_standard_help()
        topic = HelpTopic.objects.filter(audience="instructor").first()
        topic.title, topic.blocks = "Our own words", [{"type": "paragraph", "text": "Written here."}]
        topic.save()
        gone = HelpTopic.objects.exclude(pk=topic.pk).first()
        gone_key = (gone.audience, gone.slug)
        gone.delete()
        step = WalkthroughStep.objects.first()
        step.body = "Our own step."
        step.save()
        before = HelpTopic.objects.count()
        run_ensure()
        self.assertEqual(ensure_standard_help(), {"new": 0, "changed": 0, "unchanged": 0})
        apply_data_pack(PACK_WITHOUT_HELP)
        topic.refresh_from_db()
        step.refresh_from_db()
        self.assertEqual((topic.title, topic.blocks), ("Our own words", [{"type": "paragraph", "text": "Written here."}]))
        self.assertEqual(step.body, "Our own step.")
        self.assertEqual(HelpTopic.objects.count(), before)
        self.assertFalse(HelpTopic.objects.filter(audience=gone_key[0], slug=gone_key[1]).exists())

    def test_a_pack_with_its_own_help_keeps_it_and_only_the_missing_kind_is_filled(self):
        pack = dict(PACK_WITHOUT_HELP, help={"topics": [
            {"audience": "student", "slug": "our-rules", "title": "Our rules", "order": 1,
             "blocks": [{"type": "paragraph", "text": "Be on time."}]}]})
        apply_data_pack(pack)
        self.assertEqual(list(HelpTopic.objects.values_list("slug", flat=True)), ["our-rules"])
        self.assertTrue(WalkthroughStep.objects.exists(), "the pack had no tours, so the standard ones are there")
        # A pack that carries help after the standard help is in place still changes and adds, as before.
        HelpTopic.objects.all().delete()
        seed_standard_help()
        known = HelpTopic.objects.filter(audience="student").first()
        apply_data_pack({"schema": SCHEMA, "help": {"topics": [
            {"audience": "student", "slug": known.slug, "title": "Replaced by the pack", "order": known.order, "blocks": []},
            {"audience": "student", "slug": "our-rules", "title": "Our rules", "order": 99, "blocks": []}]}})
        known.refresh_from_db()
        self.assertEqual(known.title, "Replaced by the pack")
        self.assertTrue(HelpTopic.objects.filter(slug="our-rules").exists())


class TourStepsNeedTheirControlTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_standard_help()
        cls.student = make_user("sam", tier="student")

    def links(self, **links):
        site = SiteSettings.get()
        site.links = links
        site.save()

    @no_features
    def test_a_launch_button_without_an_address_is_left_out_of_the_student_tour(self):
        self.links()
        steps = tours.tour_steps(self.student, "student")
        self.assertEqual([s["target"] for s in steps], ["student-timetable", "help"])
        self.client.force_login(self.student)
        session = self.client.session
        session["tour_offer"] = True
        session.save()
        page = self.client.get(reverse("home")).content.decode()
        self.assertNotIn('data-tour="student-lab"', page)
        offered = json.loads(re.search(r'<script id="tour-offer-steps" type="application/json">(.*?)</script>',
                                       page, re.S).group(1))
        self.assertEqual(len(offered), 2, "the count on the card is of steps that can be shown")
        self.assertNotIn("student-lab", [s["target"] for s in offered])
        self.links(lab_url="/lab/")
        self.assertEqual([s["target"] for s in tours.tour_steps(self.student, "student")], ["student-timetable", "help"],
                         "a student with no live batch has no launch buttons to point at")
        enrol_live(self.student)
        self.assertEqual([s["target"] for s in tours.tour_steps(self.student, "student")][0], "student-lab")
        self.assertIn('data-tour="student-lab"', self.client.get(reverse("home")).content.decode())

    def test_every_step_of_every_role_says_whether_it_may_show_without_a_control(self):
        self.links(lab_url="/lab/")
        people = {"student": self.student, "instructor": make_user("pat"),
                  "supervisor": make_user("lee", is_supervisor=True),
                  "coordinator": make_user("kim", is_coordinator=True),
                  "super_admin": make_user("root", tier="super_admin")}
        for audience, person in people.items():
            steps = tours.tour_steps(person, audience)
            self.assertTrue(steps, audience)
            for step in steps:
                self.assertIs(type(step["free"]), bool, audience)
                # Only a step moved to a list page for want of an example may show without one.
                self.assertEqual(step["free"], "yet" in step["body"] and step["target"].endswith("-first"), step)
                self.assertTrue(step["target"], "a step that must point at something names it")

    def test_a_step_declared_as_pointing_at_nothing_is_free(self):
        WalkthroughStep.objects.create(audience="student", flow="basics", order=90, url_name="home",
                                       target=tours.NO_TARGET, title="Welcome", body="This is your home page.")
        step = tours.tour_steps(self.student, "student")[-1]
        self.assertEqual((step["target"], step["free"], step["title"]), ("", True, "Welcome"))

    def test_the_engine_leaves_out_steps_whose_control_is_missing(self):
        """The check on the real page is done by the tour engine; these are its parts."""
        script = (Path(settings.BASE_DIR) / "static" / "js" / "ui.js").read_text(encoding="utf-8")
        for part in ("function needsTarget(step)", "return !!step.target && !step.free;", "function tourCheck(s, done)",
                     "s.steps.splice(s.i, 1);", "free: !!s.free"):
            self.assertIn(part, script)
        show = script[script.index("function tourShow()"):script.index("function tourGo(")]
        self.assertLess(show.index("needsTarget(step) && !findTarget(step.target)"), show.index("labels.step.replace"),
                        "a step with no control is dropped before the card and its count are drawn")


class HintsAreNeutralTests(TestCase):
    """Hints and examples in forms, templates and scripts describe what to type. Words from
    the sample school (its subjects, course codes, people and rooms) belong only to the
    sample data, the demo data and tests."""

    THEME = re.compile(
        r"kitchen|knife|knives|\boven|culinar|horticultur|bookkeep|first.aid|carpent|woodwork|hospitality|"
        r"\bcook(?!ie)|ingredient|three-course|garden|northfield|skills room|"
        r"\b(?:CUL|HRT|SAF|ACC|HSP)-?\d{2,3}|\b(?:CUL|HRT|HSP)\b|"
        r"\basha\b|verma|\bravi\b|\bnair\b|leela|fernandes|\bomar\b|siddiqui|priya|\bmenon\b|d.souza|\bkiran\b|"
        r"meera|joshi|kavita|"
        r"\b(?:SCI|SST|ENG|MAT|ART)\d{2}\b|assembly hall|science lab|lab group|"
        r"\b(?:JEE11|NEET12|BRD10)\b|qureshi|kulkarni|saxena|\bzoya\b", re.I)
    KINDS = {".py", ".html", ".js", ".css", ".md", ".sh", ".txt", ".csv"}

    def scanned(self):
        base = Path(settings.BASE_DIR)
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(base).as_posix()
            if not path.is_file() or path.suffix not in self.KINDS:
                continue
            if "/tests/" in f"/{rel}" or rel.endswith("/tests.py") or rel.startswith("static/vendor/"):
                continue
            if "__pycache__" in rel or rel.endswith("commands/load_demo.py"):
                continue
            if rel.startswith("sample_data/") and not rel.endswith("-template.csv"):
                continue  # the sample itself; the blank import templates are part of the product
            yield rel, path

    def test_no_sample_subject_outside_the_sample_and_demo_data(self):
        hits = []
        for rel, path in self.scanned():
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                if self.THEME.search(line):
                    hits.append(f"{rel}:{number}: {line.strip()[:90]}")
        self.assertEqual(hits, [])

    def test_the_forms_people_fill_in_first_read_plainly(self):
        from planner.forms import ActivityForm

        root = make_user("root", tier="super_admin")
        self.client.force_login(root)
        self.assertEqual(ActivityForm.Meta.help_texts["title"], "A short name people will recognise")
        page = self.client.get(reverse("planner:activity_new")).content.decode()
        self.assertIn("A short name people will recognise", page)
        self.assertNotRegex(page, self.THEME)
