"""Topic catalogue: model, linking, pack, import (CSV and .xlsx), permissions and the page."""
import copy
import datetime
import io
import json
import zipfile
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.testing import make_user
from capacity.models import Batch, CourseLead
from courses import catalogue as cat
from courses.models import CatalogueGroup, CatalogueTopic, Course, CourseVersion, Domain, TopicRow, Week
from ingest.apply import run_import
from ingest.datapack import SCHEMA, apply_data_pack, export_data_pack
from ingest.models import ImportJob
from ingest.parsers import parse
from ingest.xlsx import XlsxError, xlsx_to_csv

SAMPLE = Path(settings.BASE_DIR) / "sample_data"


def sample_pack():
    return json.loads((SAMPLE / "sample-pack.json").read_text(encoding="utf-8"))


def make_xlsx(rows):
    """A minimal .xlsx with inline-string cells (numbers as numbers)."""
    def cell(ref, value):
        if isinstance(value, (int, float)):
            return f'<c r="{ref}"><v>{value}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'

    body = "".join(
        f'<row r="{i + 1}">' + "".join(cell(f"{chr(65 + j)}{i + 1}", v) for j, v in enumerate(r) if v != "") + "</row>"
        for i, r in enumerate(rows))
    from ingest.xlsx import NS

    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="' + NS.strip("{}") + '">'
             f'<sheetData>{body}</sheetData></worksheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.domain = Domain.objects.create(code="GEN", name="General")
        cls.course = Course.objects.create(code="C1", title="Course one")
        cls.version = CourseVersion.objects.create(course=cls.course, label="2026", is_current=True)
        week = Week.objects.create(version=cls.version, number=1)
        cls.rows = {
            title: TopicRow.objects.create(week=week, day=1, order=n, domain=cls.domain, topic=title, t_periods=p)
            for n, (title, p) in enumerate([("Knots & splices", 4), ("Basic knots for beginners", 2),
                                             ("Something else", 3), ("Safety", 1)], start=1)}
        cls.group = CatalogueGroup.objects.create(name="Ropes", order=1)
        cls.knots = CatalogueTopic.objects.create(group=cls.group, title="Knots and splices", order=1,
                                                  planned_hours=Decimal("4"), sub_topics=["Reef knot", "Bowline"])
        cls.basic = CatalogueTopic.objects.create(group=cls.group, title="Basic knots", order=2)


class ModelTests(Base):
    def test_key_is_made_once_and_numbered_when_taken(self):
        self.assertEqual(self.knots.key, "knots-and-splices")
        again = CatalogueTopic.objects.create(group=self.group, title="Knots and splices", order=3)
        self.assertEqual(again.key, "knots-and-splices-2")
        again.title = "Renamed"
        again.save()
        again.refresh_from_db()
        self.assertEqual(again.key, "knots-and-splices-2")

    def test_deleting_a_topic_unlinks_rows(self):
        row = self.rows["Something else"]
        row.catalogue_topic = self.basic
        row.save()
        self.basic.delete()
        row.refresh_from_db()
        self.assertIsNone(row.catalogue_topic)

    def test_norm_and_split(self):
        self.assertEqual(cat.norm_title("  Knots & Splices! "), "knots and splices")
        self.assertEqual(cat.split_sub_topics("a; b;; c\nd"), ["a", "b", "c", "d"])


class AutoLinkTests(Base):
    def test_exact_then_contained_and_rates(self):
        counts = cat.auto_link()
        self.assertEqual(counts["rows"], 4)
        self.assertEqual(counts["exact"], 1)  # "Knots & splices"
        self.assertEqual(counts["contained"], 1)  # "Basic knots for beginners" holds "Basic knots"
        self.assertEqual(counts["unmatched"], 2)
        self.rows["Knots & splices"].refresh_from_db()
        self.assertEqual(self.rows["Knots & splices"].catalogue_topic, self.knots)
        self.assertEqual(TopicRow.objects.get(topic="Basic knots for beginners").catalogue_topic, self.basic)
        self.assertIn("2 of 4 course topics linked", cat.link_words(counts))

    def test_links_already_made_are_kept_and_duplicates_are_ambiguous(self):
        row = self.rows["Knots & splices"]
        row.catalogue_topic = self.basic
        row.save()
        CatalogueTopic.objects.create(group=self.group, title="Safety", order=3)
        CatalogueTopic.objects.create(group=self.group, title="Safety", order=4)
        counts = cat.auto_link()
        self.assertEqual(counts["already"], 1)
        self.assertEqual(counts["ambiguous"], 1)
        row.refresh_from_db()
        self.assertEqual(row.catalogue_topic, self.basic)
        self.assertIsNone(TopicRow.objects.get(topic="Safety").catalogue_topic)

    def test_copied_version_keeps_links(self):
        from courses.plan_changes import copy_weeks

        cat.auto_link()
        new = CourseVersion.objects.create(course=self.course, label="2027")
        copy_weeks(self.version, new)
        self.assertEqual(TopicRow.objects.filter(week__version=new, catalogue_topic=self.knots).count(), 1)


class PackTests(TestCase):
    def test_sample_pack_loads_catalogue_links_and_reloads_unchanged(self):
        summary = apply_data_pack(sample_pack())
        self.assertEqual(summary["errors"], [])
        self.assertEqual(CatalogueGroup.objects.count(), 3)
        self.assertEqual(CatalogueTopic.objects.count(), 10)
        links = summary["catalogue_links"]
        self.assertGreater(links["linked"], 5)
        knife = CatalogueTopic.objects.get(title="Using a microscope")
        self.assertEqual(knife.sub_topics[0], "Carrying a microscope safely")
        self.assertEqual(knife.planned_hours, Decimal("6.0"))
        self.assertTrue(knife.rows.exists())
        again = apply_data_pack(sample_pack())
        self.assertEqual(again["sections"]["catalogue"]["new"], 0)
        self.assertEqual(again["sections"]["catalogue"]["changed"], 0)
        self.assertEqual(again["catalogue_links"]["linked"], 0)

    def test_dry_run_keeps_nothing(self):
        summary = apply_data_pack(sample_pack(), dry_run=True)
        self.assertEqual(summary["sections"]["catalogue"]["new"], 13)  # 3 groups + 10 topics
        self.assertEqual(CatalogueTopic.objects.count(), 0)

    def test_reload_keeps_edits_the_pack_does_not_carry(self):
        apply_data_pack(sample_pack())
        first_aid = CatalogueTopic.objects.get(title="Writing skills")
        first_aid.planned_hours = Decimal("8")
        first_aid.save()
        apply_data_pack(sample_pack())
        first_aid.refresh_from_db()
        self.assertEqual(first_aid.planned_hours, Decimal("8.0"))

    def test_duplicate_titles_in_a_group_stay_separate(self):
        pack = {"schema": SCHEMA, "catalogue": [{"group": "G", "topics": [
            {"title": "Same", "sub_topics": ["a"], "reference": "Module X", "reference_hours": 12},
            {"title": "Same", "sub_topics": ["b"]}]}]}
        self.assertEqual(apply_data_pack(pack)["errors"], [])
        self.assertEqual(apply_data_pack(pack)["sections"]["catalogue"]["changed"], 0)
        topics = list(CatalogueTopic.objects.order_by("order"))
        self.assertEqual([t.sub_topics for t in topics], [["a"], ["b"]])
        self.assertEqual(topics[0].reference_hours, Decimal("12.0"))

    def test_unknown_instructor_is_reported_but_the_topic_loads(self):
        pack = {"schema": SCHEMA, "catalogue": [{"group": "G", "topics": [{"title": "T", "instructor": "nobody"}]}]}
        summary = apply_data_pack(pack)
        self.assertTrue(any("nobody" in e for e in summary["errors"]))
        self.assertTrue(CatalogueTopic.objects.filter(title="T").exists())

    def test_export_round_trip_keeps_row_links_by_key(self):
        apply_data_pack(sample_pack())
        first = export_data_pack()
        self.assertTrue(first["catalogue"])
        rows = [r for c in first["courses"] for v in c["versions"] for w in v["weeks"] for r in w["rows"]]
        self.assertTrue(any(r.get("catalogue_topic") for r in rows))
        TopicRow.objects.update(catalogue_topic=None)
        CatalogueTopic.objects.update(planned_hours=None)
        pack = copy.deepcopy(first)
        pack.pop("help", None)
        self.assertEqual(apply_data_pack(pack)["errors"], [])
        self.assertEqual(export_data_pack()["catalogue"], first["catalogue"])
        self.assertEqual(export_data_pack()["courses"], first["courses"])

    def test_bad_row_key_is_a_problem(self):
        pack = sample_pack()
        pack["courses"][0]["versions"][0]["weeks"][0]["rows"][0]["catalogue_topic"] = "no-such-topic"
        summary = apply_data_pack(pack)
        self.assertTrue(any("no-such-topic" in e for e in summary["errors"]))


class ImportTests(TestCase):
    HEAD = "group,topic,sub_topics,planned_hours,instructor,notes\n"

    def setUp(self):
        self.admin = make_user("root", tier="super_admin")
        make_user("pat.lee", tier="instructor")
        make_user("stu", tier="student")

    def test_parse_and_dry_run_then_apply(self):
        text = (self.HEAD + 'G1,Alpha,"One, with comma; Two",6,pat.lee,\n'
                "G1,Alpha,,7.5,,second one\nG2,Beta,,,,\n")
        parsed = parse("catalogue", text)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(parsed.rows[0]["values"]["sub_topics"], ["One, with comma", "Two"])
        self.assertEqual([r["values"]["occurrence"] for r in parsed.rows], [1, 2, 1])
        preview = run_import("catalogue", parsed.rows, self.admin, commit=False)
        self.assertEqual(preview["counts"]["new"], 3)
        self.assertEqual(CatalogueTopic.objects.count(), 0)
        run_import("catalogue", parsed.rows, self.admin, commit=True)
        alpha = list(CatalogueTopic.objects.filter(title="Alpha").order_by("order"))
        self.assertEqual(len(alpha), 2)
        self.assertEqual(alpha[0].lead_instructor.username, "pat.lee")
        self.assertEqual(alpha[1].planned_hours, Decimal("7.5"))
        again = run_import("catalogue", parse("catalogue", text).rows, self.admin, commit=True)
        self.assertEqual(again["counts"]["unchanged"], 3)
        changed = run_import("catalogue", parse("catalogue", self.HEAD + "G1,Alpha,,8,,\n").rows, self.admin,
                             commit=True)
        self.assertEqual(changed["counts"]["changed"], 1)
        alpha[0].refresh_from_db()
        self.assertEqual(alpha[0].sub_topics, ["One, with comma", "Two"])  # empty cell kept what was saved

    def test_problems(self):
        parsed = parse("catalogue", self.HEAD + "G,T,,lots,,\n,T2,,,,\n")
        self.assertEqual({e["column"] for e in parsed.errors}, {"planned_hours", "group"})
        rows = parse("catalogue", self.HEAD + "G,T,,,stu,\nG,U,,,ghost,\n").rows
        out = run_import("catalogue", rows, self.admin, commit=True)
        self.assertEqual(out["counts"]["error"], 2)

    def test_xlsx_reader(self):
        data = make_xlsx([["group", "topic", "planned_hours"], ["G", "From a sheet", 6], ["G", "Half", 2.5]])
        self.assertEqual(xlsx_to_csv(data), "group,topic,planned_hours\nG,From a sheet,6\nG,Half,2.5\n")
        with self.assertRaises(XlsxError):
            xlsx_to_csv(b"not a zip")
        evil = io.BytesIO()
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr("xl/worksheets/sheet1.xml", '<!DOCTYPE x [<!ENTITY a "b">]><worksheet/>')
        with self.assertRaises(XlsxError):
            xlsx_to_csv(evil.getvalue())

    def test_import_screen_takes_xlsx_and_links_after_apply(self):
        domain = Domain.objects.create(code="GEN", name="General")
        version = CourseVersion.objects.create(course=Course.objects.create(code="C1", title="C"), label="1",
                                               is_current=True)
        row = TopicRow.objects.create(week=Week.objects.create(version=version, number=1), day=1, order=1,
                                      domain=domain, topic="From a sheet")
        self.client.force_login(self.admin)
        page = self.client.get(reverse("ingest:kind", args=["catalogue"]))
        self.assertContains(page, "sub_topics")
        self.assertContains(page, ".xlsx")
        upload = SimpleUploadedFile("cat.xlsx", make_xlsx([["group", "topic"], ["G", "From a sheet"]]))
        response = self.client.post(reverse("ingest:kind", args=["catalogue"]), {"file": upload})
        job = ImportJob.objects.latest("id")
        self.assertRedirects(response, reverse("ingest:job", args=[job.pk]))
        self.assertEqual(job.kind, "catalogue")
        self.assertEqual(CatalogueTopic.objects.count(), 0)  # preview only
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        row.refresh_from_db()
        self.assertEqual(row.catalogue_topic.title, "From a sheet")
        job.refresh_from_db()
        self.assertEqual(job.result["applied"]["links"]["exact"], 1)

    def test_template_download_and_index_listing(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("ingest:index")), reverse("ingest:kind", args=["catalogue"]))
        response = self.client.get(reverse("ingest:download", args=["catalogue", "template"]))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"group,topic,sub_topics", b"".join(response.streaming_content))

    def test_only_super_admin_imports(self):
        self.client.force_login(make_user("sup", tier="instructor", is_supervisor=True))
        self.assertEqual(self.client.get(reverse("ingest:kind", args=["catalogue"])).status_code, 403)


class PageTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = make_user("root", tier="super_admin")
        cls.supervisor = make_user("sup", tier="instructor", is_supervisor=True)
        cls.lead = make_user("lead", tier="instructor")
        cls.course_lead = make_user("clead", tier="instructor")
        cls.teacher = make_user("teach", tier="instructor")
        cls.student = make_user("stu", tier="student")
        today = timezone.localdate()
        batch = Batch.objects.create(code="C1-A", course_version=cls.version, start_date=today,
                                     end_date=today + datetime.timedelta(days=10), senior_instructor=cls.lead)
        CourseLead.objects.create(batch=batch, user=cls.course_lead)
        cat.auto_link()

    def test_plain_table_first(self):
        self.client.force_login(self.teacher)
        page = self.client.get(reverse("courses:catalogue"))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        for head in ("Subject group", "Topic", "Planned h", "Taught in", "Teacher"):
            self.assertIn(f">{head}</th>", html)
        self.assertNotIn(">Taught h</th>", html)
        self.assertContains(page, 'name="coverage" value="1" aria-pressed="false"')
        self.assertContains(page, "Reef knot")  # sub-topics in the expandable row
        self.assertContains(page, reverse("courses:detail", args=["C1"]))
        self.assertContains(page, 'data-tour="catalogue-table"')
        self.assertNotContains(page, reverse("courses:catalogue_topic_edit", args=[self.knots.pk]))

    def test_coverage_switch_adds_numbers_and_is_remembered(self):
        self.client.force_login(self.teacher)
        page = self.client.get(reverse("courses:catalogue") + "?coverage=1")
        self.assertContains(page, ">Taught h</th>")
        self.assertContains(page, "1.3 h short")  # 4 periods of 40 minutes against 4 planned hours
        self.assertContains(self.client.get(reverse("courses:catalogue")), ">Taught h</th>")
        self.assertNotContains(self.client.get(reverse("courses:catalogue") + "?coverage=0"), ">Taught h</th>")

    def test_student_cannot_open_it(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse("courses:catalogue")).status_code, 403)

    def test_supervisor_edits_everything(self):
        self.client.force_login(self.supervisor)
        url = reverse("courses:catalogue_topic_edit", args=[self.knots.pk])
        self.assertContains(self.client.get(url), "sub_topics_text")
        response = self.client.post(url, {"group": self.group.pk, "title": "Knots and splices", "order": 1,
                                          "sub_topics_text": "Bowline\nSheet bend", "planned_hours": "5",
                                          "lead_instructor": self.teacher.pk, "notes": "n"})
        self.assertRedirects(response, reverse("courses:catalogue"))
        self.knots.refresh_from_db()
        self.assertEqual(self.knots.sub_topics, ["Bowline", "Sheet bend"])
        self.assertEqual(self.knots.lead_instructor, self.teacher)
        response = self.client.post(reverse("courses:catalogue_group_new"), {"name": "Sails", "order": 2})
        group = CatalogueGroup.objects.get(name="Sails")
        self.client.post(reverse("courses:catalogue_topic_new"), {"group": group.pk, "title": "Trim"})
        self.assertEqual(group.topics.get().order, 1)
        self.client.post(reverse("courses:catalogue_topic_delete", args=[self.basic.pk]))
        self.assertFalse(CatalogueTopic.objects.filter(pk=self.basic.pk).exists())
        self.client.post(reverse("courses:catalogue_link"))

    def test_leads_change_hours_and_instructor_of_their_topics_only(self):
        for person in (self.lead, self.course_lead):
            self.client.force_login(person)
            page = self.client.get(reverse("courses:catalogue"))
            self.assertContains(page, reverse("courses:catalogue_topic_edit", args=[self.knots.pk]))
            url = reverse("courses:catalogue_topic_edit", args=[self.knots.pk])
            form = self.client.get(url)
            self.assertNotContains(form, "sub_topics_text")
            self.client.post(url, {"planned_hours": "9", "lead_instructor": person.pk, "title": "Hacked"})
            self.knots.refresh_from_db()
            self.assertEqual(self.knots.planned_hours, Decimal("9"))
            self.assertEqual(self.knots.title, "Knots and splices")
            self.assertEqual(self.client.post(reverse("courses:catalogue_topic_delete", args=[self.knots.pk])).status_code, 403)
        unlinked = CatalogueTopic.objects.create(group=self.group, title="Not taught", order=9)
        self.assertEqual(self.client.get(reverse("courses:catalogue_topic_edit", args=[unlinked.pk])).status_code, 403)

    def test_teacher_without_a_batch_cannot_edit(self):
        self.client.force_login(self.teacher)
        for url in (reverse("courses:catalogue_topic_edit", args=[self.knots.pk]), reverse("courses:catalogue_topic_new"),
                    reverse("courses:catalogue_group_new")):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(reverse("courses:catalogue_link")).status_code, 403)

    def test_row_form_links_a_catalogue_topic(self):
        self.client.force_login(self.admin)
        row = self.rows["Something else"]
        page = self.client.get(reverse("courses:row_edit", args=[row.pk]))
        self.assertContains(page, "In the topic catalogue")
        self.assertContains(page, "Ropes · Basic knots")
