import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from accounts.models import AuditEvent, User
from accounts.testing import make_user, no_features
from courses.models import Course
from ingest.kinds import KINDS
from ingest.models import ImportJob
from org.models import Department

ROSTER = "username,display_name,department\nasha,Asha Verma,ACAD\nbad name,X,\n"


class PermissionTests(TestCase):
    def test_only_super_admin(self):
        urls = [reverse("ingest:index"), reverse("ingest:kind", args=["roster"]), reverse("ingest:pack"),
                reverse("ingest:pack_export"), reverse("ingest:download", args=["roster", "template"])]
        for tier, flags in (("student", {}), ("instructor", {"is_supervisor": True, "is_coordinator": True})):
            self.client.force_login(make_user(f"u-{tier}", tier=tier, **flags))
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 403, url)
        self.client.logout()
        self.assertEqual(self.client.get(urls[0]).status_code, 302)


class FlowTests(TestCase):
    def setUp(self):
        self.admin = make_user("root", tier="super_admin")
        self.client.force_login(self.admin)
        Department.objects.create(code="ACAD", name="Academic")

    def test_landing_and_guides(self):
        page = self.client.get(reverse("ingest:index"))
        self.assertContains(page, 'data-tour="import-kind"')
        for kind in KINDS:
            page = self.client.get(reverse("ingest:kind", args=[kind]))
            self.assertContains(page, 'data-tour="import-template"')
            self.assertContains(page, 'data-tour="import-upload"')
            self.assertContains(page, KINDS[kind].columns[0].example)
            for which in ("template", "sample"):
                response = self.client.get(reverse("ingest:download", args=[kind, which]))
                self.assertEqual(response.status_code, 200)
                self.assertIn(b",", b"".join(response.streaming_content))
        self.assertEqual(self.client.get(reverse("ingest:kind", args=["nope"])).status_code, 404)

    def test_upload_preview_apply_and_problem_download(self):
        upload = SimpleUploadedFile("roster.csv", ROSTER.encode("utf-8-sig"), content_type="text/csv")
        response = self.client.post(reverse("ingest:kind", args=["roster"]), {"file": upload})
        job = ImportJob.objects.get()
        self.assertRedirects(response, reverse("ingest:job", args=[job.pk]))
        self.assertFalse(User.objects.filter(username="asha").exists())  # preview saves nothing
        page = self.client.get(reverse("ingest:job", args=[job.pk]))
        self.assertContains(page, 'data-tour="import-preview"')
        self.assertContains(page, 'data-tour="import-apply"')
        self.assertContains(page, "Apply 1 change")
        self.assertContains(page, "no spaces")
        problems = self.client.get(reverse("ingest:job_errors", args=[job.pk]))
        body = problems.content.decode("utf-8-sig")
        self.assertIn("username,display_name,department,problem", body)
        self.assertIn("bad name", body)
        self.assertIn("Row 3", body)
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        job.refresh_from_db()
        self.assertEqual(job.status, "applied")
        self.assertTrue(User.objects.filter(username="asha").exists())
        self.assertTrue(AuditEvent.objects.filter(action="import.apply", entity_id=str(job.pk)).exists())
        # Applying twice does nothing more.
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        self.assertEqual(AuditEvent.objects.filter(action="import.apply").count(), 1)
        history = self.client.get(reverse("ingest:index"))
        self.assertContains(history, "1 new, 0 changed, 1 with problems")

    def test_paste_and_discard(self):
        response = self.client.post(reverse("ingest:kind", args=["roster"]), {"text": ROSTER})
        job = ImportJob.objects.get()
        self.client.post(reverse("ingest:job_discard", args=[job.pk]))
        job.refresh_from_db()
        self.assertEqual(job.status, "discarded")
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        self.assertFalse(User.objects.filter(username="asha").exists())
        self.assertEqual(response.status_code, 302)

    def test_form_problems(self):
        page = self.client.post(reverse("ingest:kind", args=["roster"]), {})
        self.assertContains(page, "Choose a file, or paste the rows")
        upload = SimpleUploadedFile("roster.xlsx", b"PK...", content_type="application/octet-stream")
        page = self.client.post(reverse("ingest:kind", args=["roster"]), {"file": upload})
        self.assertContains(page, "Save as, then choose CSV")
        self.assertEqual(ImportJob.objects.count(), 0)

    def test_markdown_syllabus_upload(self):
        md = "| course_code | version | week | day | domain | topic | theory |\n|---|---|---|---|---|---|---|\n" \
             "| NEW1 | 1 | 1 | 1 | SCI | First | 2 |\n"
        from courses.models import Domain
        Domain.objects.create(code="SCI", name="Science")
        upload = SimpleUploadedFile("plan.md", md.encode(), content_type="text/markdown")
        self.client.post(reverse("ingest:kind", args=["syllabus"]), {"file": upload})
        job = ImportJob.objects.get()
        self.assertEqual(job.result["preview"]["counts"]["new"], 1)
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        self.assertTrue(Course.objects.filter(code="NEW1").exists())


class PackViewTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user("root", tier="super_admin"))

    def test_pack_preview_apply_and_export(self):
        from django.conf import settings
        from pathlib import Path
        text = (Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json").read_text(encoding="utf-8")
        upload = SimpleUploadedFile("sample-pack.json", text.encode(), content_type="application/json")
        self.client.post(reverse("ingest:pack"), {"file": upload})
        job = ImportJob.objects.get(kind="data_pack")
        self.assertEqual(Course.objects.count(), 0)
        page = self.client.get(reverse("ingest:job", args=[job.pk]))
        self.assertContains(page, "Courses")
        self.assertContains(page, 'data-tour="import-apply"')
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        self.assertEqual(Course.objects.count(), 4)
        export = self.client.get(reverse("ingest:pack_export"))
        pack = json.loads(export.content)
        self.assertEqual(pack["schema"], "training-os-datapack/1")
        self.assertEqual(len(pack["courses"]), 4)
        self.assertTrue(AuditEvent.objects.filter(action="datapack.export").exists())

    def test_broken_json_is_explained(self):
        page = self.client.post(reverse("ingest:pack"), {"text": '{"schema": "training-os-datapack/1",}'})
        self.assertContains(page, "missing comma or quote")
        page = self.client.post(reverse("ingest:pack"), {"text": '{"schema": "x"}'})
        self.assertContains(page, "does not say it is a data pack")
        self.assertEqual(ImportJob.objects.count(), 0)


class UnknownHeadingPreviewTests(TestCase):
    """The preview names unrecognised headings and needs a tick to go on."""

    def setUp(self):
        from accounts.testing import make_user

        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def upload(self, text, kind="roster"):
        return self.client.post(reverse("ingest:kind", args=[kind]), {"text": text}, follow=True)

    def test_preview_lists_the_heading_and_apply_needs_the_tick(self):
        from accounts.models import User

        page = self.upload("username,display_name,max_period_per_week\nkiran.das,Kiran Das,20\n")
        self.assertContains(page, "max_period_per_week")
        self.assertContains(page, "Did you mean “max_periods_per_week”?")
        self.assertContains(page, 'name="ignore_columns"')
        job = page.context["job"]
        refused = self.client.post(reverse("ingest:job_apply", args=[job.pk]), follow=True)
        self.assertContains(refused, "were not recognised")
        self.assertFalse(User.objects.filter(username="kiran.das").exists(), "nothing is saved without the tick")
        self.client.post(reverse("ingest:job_apply", args=[job.pk]), {"ignore_columns": "1"})
        self.assertTrue(User.objects.filter(username="kiran.das").exists())

    def test_a_clean_file_needs_no_tick(self):
        page = self.upload("username,display_name\nkiran.das,Kiran Das\n")
        self.assertNotContains(page, 'name="ignore_columns"')
        self.client.post(reverse("ingest:job_apply", args=[page.context["job"].pk]))
        from accounts.models import User

        self.assertTrue(User.objects.filter(username="kiran.das").exists())

    def test_missing_required_column_is_named(self):
        page = self.upload("usernme,display_name\nkiran.das,Kiran Das\n")
        self.assertContains(page, "no column headed “username”")
        self.assertContains(page, "looks like a misspelling")

    def test_leave_problem_is_in_plain_words(self):
        from accounts.testing import make_user

        make_user("a.b", tier="instructor")
        page = self.upload("username,start_date,end_date,status\na.b,2026-04-06,2026-04-08,holiday\n", kind="leave")
        self.assertContains(page, "Away on other work")
        self.assertNotContains(page, "{term:")


class NewAccountsNoticeTests(TestCase):
    """Without single sign-on an imported person has no password,
    and the import now says so."""

    @no_features
    def test_preview_and_result_say_how_new_people_get_a_password(self):
        from accounts.testing import make_user

        self.client.force_login(make_user("root", tier="super_admin"))
        page = self.client.post(reverse("ingest:kind", args=["roster"]),
                                {"text": "username,display_name\nkiran.das,Kiran Das\n"}, follow=True)
        self.assertContains(page, "select Make first sign-in slips")
