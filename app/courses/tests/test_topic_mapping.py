"""The catalogue mapping sheet: suggestions, export, the "topic_links" import and the command."""
import csv
import io
import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import AuditEvent
from accounts.testing import make_user
from courses import catalogue as cat
from courses.models import CatalogueGroup, CatalogueTopic, Course, CourseVersion, Domain, TopicRow, Week
from ingest.apply import run_import
from ingest.kinds import KINDS
from ingest.models import ImportJob
from ingest.parsers import parse

HEAD = ",".join(KINDS["topic_links"].column_names)


def read_csv(text):
    return list(csv.reader(io.StringIO(text.lstrip("﻿"))))


def sheet(*rows):
    """A filled sheet with only the two columns that are read."""
    return "row id,catalogue topic\n" + "".join(f"{r},{t}\n" for r, t in rows)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        domain = Domain.objects.create(code="GEN", name="General")
        course = Course.objects.create(code="C1", title="Course one")
        cls.version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        week = Week.objects.create(version=cls.version, number=1)
        titles = ["Knots and splices",            # exact title: auto-link would take it
                  "Splices and knots",            # same words, other order: high
                  "Rescue drills",  # shares a word with one topic: check
                  "Lunch break",                  # nothing: none
                  "Safety at height",             # two topics share this title: check, never high
                  "Linked already"]
        cls.rows = [TopicRow.objects.create(week=week, day=1 + n // 3, order=1 + n % 3, domain=domain, topic=t)
                    for n, t in enumerate(titles)]
        ropes = CatalogueGroup.objects.create(name="Ropes", order=1)
        work = CatalogueGroup.objects.create(name="Work at height", order=2)
        cls.knots = CatalogueTopic.objects.create(group=ropes, title="Knots and splices", order=1)
        cls.rescue = CatalogueTopic.objects.create(group=ropes, title="Rope rescue", order=2)
        cls.safe_ropes = CatalogueTopic.objects.create(group=ropes, title="Safety at height", order=3)
        cls.safe_work = CatalogueTopic.objects.create(group=work, title="Safety at height", order=1)
        cls.twin_a = CatalogueTopic.objects.create(group=work, title="Ladders", order=2)
        cls.twin_b = CatalogueTopic.objects.create(group=work, title="Ladders", order=3)
        TopicRow.objects.filter(pk=cls.rows[5].pk).update(catalogue_topic=cls.rescue)
        cls.admin = make_user("root", tier="super_admin")
        cls.supervisor = make_user("sup", tier="instructor", is_supervisor=True)
        cls.teacher = make_user("teach", tier="instructor")
        cls.student = make_user("stu", tier="student")


class SuggestionTests(Base):
    def test_names_are_unique_and_say_the_group_only_when_needed(self):
        index = cat.TopicIndex()
        self.assertEqual(index.name(self.knots.pk), "Knots and splices")
        self.assertEqual(index.name(self.safe_ropes.pk), "Ropes / Safety at height")
        self.assertEqual(index.name(self.safe_work.pk), "Work at height / Safety at height")
        self.assertEqual(index.name(self.twin_b.pk), "Work at height / Ladders (2)")
        self.assertEqual(len(set(index.names.values())), CatalogueTopic.objects.count())

    def test_ranking_high_check_and_none(self):
        index = cat.TopicIndex()
        self.assertEqual(index.suggest("Knots & splices"), (self.knots.pk, "high"))
        self.assertEqual(index.suggest("Splices and knots"), (self.knots.pk, "high"))
        self.assertEqual(index.suggest("Rescue drills"), (self.rescue.pk, "check"))
        self.assertEqual(index.suggest("Lunch break"), (None, "none"))
        topic, sure = index.suggest("Safety at height")
        self.assertEqual((topic, sure), (self.safe_ropes.pk, "check"))  # a tie: first in catalogue order

    def test_ranking_is_deterministic_and_best_first(self):
        index = cat.TopicIndex()
        first = index.ranked("Rope rescue and knots")
        self.assertEqual(first, cat.TopicIndex().ranked("Rope rescue and knots"))
        self.assertEqual(first[0][2], self.rescue.pk)
        self.assertEqual([r[2] for r in first], [self.rescue.pk, self.knots.pk])
        self.assertTrue(first[0][0] > first[1][0])

    def test_rare_words_weigh_more_than_common_ones(self):
        index = cat.TopicIndex()
        # "height" is in two titles, "rescue" in one: the row shares one word with each.
        self.assertEqual(index.ranked("Height rescue")[0][2], self.rescue.pk)

    def test_finding_written_names(self):
        index = cat.TopicIndex()
        self.assertEqual(index.find("  KNOTS and   splices ")[0], self.knots.pk)
        self.assertEqual(index.find("work at height/safety at height")[0], self.safe_work.pk)
        self.assertEqual(index.find("Work at height / Ladders (2)")[0], self.twin_b.pk)
        none, why = index.find("Safety at height")
        self.assertIsNone(none)
        self.assertIn("fits 2", why)
        none, why = index.find("Knots and splice")
        self.assertIsNone(none)
        self.assertIn("did you mean “Knots and splices”", why)


class ExportTests(Base):
    def test_columns_and_unlinked_rows_by_default(self):
        text, counts = cat.mapping_csv()
        self.assertTrue(text.startswith("﻿"))
        rows = read_csv(text)
        self.assertEqual(rows[0], ["row id", "course", "version", "week", "row order", "row title",
                                   "currently linked to", "suggested topic", "confidence", "catalogue topic"])
        self.assertEqual(len(rows) - 1, 5)  # the linked row is left out
        self.assertEqual(counts, {"rows": 5, "high": 2, "check": 2, "none": 1})
        first = rows[1]
        self.assertEqual(first, [str(self.rows[0].pk), "C1", "2026", "1", "1", "Knots and splices", "",
                                 "Knots and splices", "high", "Knots and splices"])
        by_title = {r[5]: r for r in rows[1:]}
        self.assertEqual(by_title["Rescue drills"][7:], ["Rope rescue", "check", ""])
        self.assertEqual(by_title["Lunch break"][7:], ["", "none", ""])
        self.assertEqual(by_title["Safety at height"][7:], ["Ropes / Safety at height", "check", ""])
        self.assertEqual([r[4] for r in rows[1:]], ["1", "2", "3", "4", "5"])  # place in the week

    def test_all_rows_shows_the_current_link_and_never_moves_it(self):
        rows = read_csv(cat.mapping_csv(all_rows=True)[0])
        self.assertEqual(len(rows) - 1, 6)
        linked = rows[-1]
        self.assertEqual(linked[5:], ["Linked already", "Rope rescue", "", "none", ""])

    def test_formula_like_titles_are_made_safe(self):
        TopicRow.objects.filter(pk=self.rows[3].pk).update(topic="=1+1")
        rows = read_csv(cat.mapping_csv()[0])
        self.assertIn("'=1+1", [r[5] for r in rows])

    def test_topic_list(self):
        rows = read_csv(cat.topic_list_csv())
        self.assertEqual(rows[0], ["subject group", "topic", "write in the sheet as"])
        self.assertIn(["Work at height", "Ladders", "Work at height / Ladders (2)"], rows)

    def test_downloads_for_editors_only(self):
        url = reverse("courses:catalogue_mapping")
        for user in (self.teacher, self.student):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.get(reverse("courses:catalogue_topics")).status_code, 403)
        self.client.force_login(self.supervisor)
        response = self.client.get(url + "?rows=all")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        body = response.content.decode("utf-8")
        self.assertTrue(body.startswith("﻿"))
        self.assertEqual(len(read_csv(body)), 7)
        self.assertEqual(self.client.get(reverse("courses:catalogue_topics")).status_code, 200)

    def test_catalogue_page_points_to_the_sheet_for_editors(self):
        self.client.force_login(self.supervisor)
        html = self.client.get(reverse("courses:catalogue")).content.decode()
        self.assertIn("1 of 6 course topics linked", html)
        self.assertIn(reverse("courses:catalogue_mapping"), html)
        self.assertIn(reverse("ingest:kind", args=["topic_links"]), html)
        self.client.force_login(self.teacher)
        self.assertNotIn(reverse("courses:catalogue_mapping"), self.client.get(reverse("courses:catalogue")).content.decode())

    def test_command_writes_the_same_sheet_and_the_topic_list(self):
        with tempfile.TemporaryDirectory() as folder:
            out, topics = Path(folder) / "sheet.csv", Path(folder) / "topics.csv"
            said = io.StringIO()
            call_command("export_topic_links", "--all", "--out", str(out), "--topics", str(topics), stdout=said)
            self.assertEqual(out.read_bytes().decode("utf-8"), cat.mapping_csv(all_rows=True)[0])
            self.assertTrue(out.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertIn(b"\r\n", out.read_bytes())
            self.assertEqual(topics.read_bytes().decode("utf-8"), cat.topic_list_csv())
            self.assertIn("6 rows: 2 high, 2 check, 2 none.", said.getvalue())

    def test_exported_sheet_imports_back_unchanged_except_high_rows(self):
        text = cat.mapping_csv(all_rows=True)[0]
        parsed = parse("topic_links", text)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(parsed.unknown, [])
        out = run_import("topic_links", parsed.rows, self.admin, commit=False)
        self.assertEqual(out["counts"]["link"], 2)  # the two high rows are filled in
        self.assertEqual(out["counts"]["blank"], 4)


class ImportTests(Base):
    def run_sheet(self, text, commit=False):
        parsed = parse("topic_links", text)
        return parsed, run_import("topic_links", parsed.rows, self.admin, commit=commit)

    def test_dry_run_counts_and_nothing_is_kept(self):
        r = self.rows
        parsed, out = self.run_sheet(sheet((r[0].pk, "Knots and splices"),        # link
                                           (r[5].pk, "knots AND splices"),        # change
                                           (r[1].pk, ""),                         # blank
                                           (r[2].pk, "-"),                        # clear of nothing: same
                                           (r[4].pk, "Work at height / Safety at height")))  # link
        self.assertEqual(parsed.errors, [])
        c = out["counts"]
        self.assertEqual((c["link"], c["change"], c["clear"], c["same"], c["blank"], c["error"]), (2, 1, 0, 1, 1, 0))
        self.assertEqual((c["new"], c["changed"], c["unchanged"]), (2, 1, 2))
        self.assertFalse(TopicRow.objects.filter(pk=r[0].pk, catalogue_topic__isnull=False).exists())
        change = next(o for o in out["outcomes"] if o.get("action") == "change")
        self.assertEqual(change["changes"], [{"field": "Linked to", "old": "Rope rescue", "new": "Knots and splices"}])

    def test_clear_removes_a_link(self):
        _, out = self.run_sheet(sheet((self.rows[5].pk, "-")), commit=True)
        self.assertEqual(out["counts"]["clear"], 1)
        self.assertIsNone(TopicRow.objects.get(pk=self.rows[5].pk).catalogue_topic_id)

    def test_safe_cell_mark_is_read_as_clear(self):
        parsed = parse("topic_links", sheet((self.rows[5].pk, "'-")))
        self.assertEqual(parsed.rows[0]["values"]["catalogue topic"], "-")

    def test_errors_name_sheet_rows(self):
        r = self.rows
        parsed, out = self.run_sheet(sheet((r[0].pk, "Knots and splices"),
                                           (999999, "Knots and splices"),      # row 3: unknown row id
                                           (r[1].pk, "No such topic"),         # row 4: unknown topic
                                           (r[2].pk, "Safety at height"),      # row 5: ambiguous
                                           ("abc", "Rope rescue"),             # row 6: not a number
                                           (r[0].pk, "Rope rescue")))          # row 7: repeated row id
        self.assertEqual(sorted((e["line"], e["column"]) for e in parsed.errors), [(6, "row id"), (7, "row id")])
        problems = {o["line"]: o["errors"][0] for o in out["outcomes"] if o["status"] == "error"}
        self.assertEqual(sorted(problems), [3, 4, 5])
        self.assertEqual(problems[3]["column"], "row id")
        self.assertEqual(problems[4]["column"], "catalogue topic")
        self.assertIn("Ropes / Safety at height", problems[5]["expected"])

    def test_apply_is_all_or_nothing(self):
        r = self.rows
        _, out = self.run_sheet(sheet((r[0].pk, "Knots and splices"), (r[1].pk, "No such topic")), commit=True)
        self.assertTrue(out["refused"])
        self.assertFalse(TopicRow.objects.filter(pk=r[0].pk, catalogue_topic__isnull=False).exists())
        _, out = self.run_sheet(sheet((r[0].pk, "Knots and splices"), (r[1].pk, "Knots and splices")), commit=True)
        self.assertNotIn("refused", out)
        self.assertEqual(TopicRow.objects.filter(catalogue_topic=self.knots).count(), 2)

    def test_importing_twice_changes_nothing(self):
        text = sheet((self.rows[0].pk, "Knots and splices"))
        self.run_sheet(text, commit=True)
        _, out = self.run_sheet(text, commit=True)
        self.assertEqual(out["counts"]["same"], 1)
        self.assertEqual(out["counts"]["new"] + out["counts"]["changed"], 0)


class ScreenTests(Base):
    def upload(self, text, name="sheet.csv"):
        return self.client.post(reverse("ingest:kind", args=["topic_links"]),
                                {"file": SimpleUploadedFile(name, ("﻿" + text).encode("utf-8"))})

    def test_supervisor_uploads_checks_and_applies_with_an_audit_entry(self):
        self.client.force_login(self.supervisor)
        page = self.client.get(reverse("ingest:kind", args=["topic_links"]))
        self.assertContains(page, "Download the mapping sheet")
        response = self.upload(sheet((self.rows[0].pk, "Knots and splices"), (self.rows[5].pk, "-")))
        job = ImportJob.objects.get(kind="topic_links")
        self.assertRedirects(response, reverse("ingest:job", args=[job.pk]))
        check = self.client.get(reverse("ingest:job", args=[job.pk]))
        self.assertContains(check, "Will link")
        self.assertContains(check, "Will clear")
        self.assertContains(check, "Apply 2 changes")
        self.assertIsNone(TopicRow.objects.get(pk=self.rows[0].pk).catalogue_topic_id)
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        self.assertEqual(TopicRow.objects.get(pk=self.rows[0].pk).catalogue_topic_id, self.knots.pk)
        self.assertIsNone(TopicRow.objects.get(pk=self.rows[5].pk).catalogue_topic_id)
        event = AuditEvent.objects.filter(action="import.apply").latest("pk")
        self.assertEqual(event.actor, self.supervisor)
        self.assertEqual((event.after["kind"], event.after["link"], event.after["clear"]), ("topic_links", 1, 1))

    def test_a_sheet_with_problems_cannot_be_applied(self):
        self.client.force_login(self.supervisor)
        self.upload(sheet((self.rows[0].pk, "Knots and splices"), (424242, "Rope rescue")))
        job = ImportJob.objects.get(kind="topic_links")
        check = self.client.get(reverse("ingest:job", args=[job.pk]))
        self.assertContains(check, "saved in full or not at all")
        self.assertNotContains(check, "Apply 1 change")
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.PREVIEW)
        self.assertFalse(TopicRow.objects.filter(pk=self.rows[0].pk, catalogue_topic__isnull=False).exists())
        self.assertFalse(AuditEvent.objects.filter(action="import.apply").exists())
        problems = self.client.get(reverse("ingest:job_errors", args=[job.pk])).content.decode()
        self.assertIn("Row 3:", problems)

    def test_refused_for_people_who_do_not_edit_the_catalogue(self):
        for user in (self.teacher, self.student):
            self.client.force_login(user)
            self.assertIn(self.client.get(reverse("ingest:kind", args=["topic_links"])).status_code, (302, 403))
            self.assertIn(self.upload(sheet((self.rows[0].pk, "Rope rescue"))).status_code, (302, 403))
        self.assertFalse(ImportJob.objects.exists())
        # A job a supervisor checked cannot be applied by someone without the right.
        self.client.force_login(self.supervisor)
        self.upload(sheet((self.rows[0].pk, "Rope rescue")))
        job = ImportJob.objects.get()
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.post(reverse("ingest:job_apply", args=[job.pk])).status_code, 403)
        self.assertIsNone(TopicRow.objects.get(pk=self.rows[0].pk).catalogue_topic_id)

    def test_listed_on_the_import_screen_with_its_template(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("ingest:index")), reverse("ingest:kind", args=["topic_links"]))
        response = self.client.get(reverse("ingest:download", args=["topic_links", "template"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content).decode().splitlines()[0], HEAD)
