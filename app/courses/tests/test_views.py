import datetime
import json
import re
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from accounts.testing import make_user
from capacity.models import Batch, Enrollment
from courses.models import Course, CourseVersion, TopicRow, Week
from ingest.datapack import apply_data_pack

SAMPLE = Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json"
INLINE = re.compile(r"<script(?![^>]*\bsrc=)(?![^>]*\btype=\"application/json\")[^>]*>|\sstyle=|\son[a-z]+=\"", re.I)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        apply_data_pack(json.loads(SAMPLE.read_text(encoding="utf-8")))
        cls.admin = make_user("root", tier="super_admin")
        cls.teacher = make_user("teacher")
        cls.student = make_user("pupil", tier="student")
        cls.version = Course.objects.get(code="SCI07").current_version
        today = timezone.localdate()
        cls.batch = Batch.objects.create(code="SCI-A", course_version=cls.version, start_date=today,
                                         end_date=today + datetime.timedelta(days=20),
                                         senior_instructor=cls.teacher,  # timetables: batches one leads
                                         status="live")  # students see confirmed batches only
        cls.other = Batch.objects.create(code="SCI-B", course_version=cls.version, start_date=today,
                                         end_date=today + datetime.timedelta(days=20))
        Enrollment.objects.create(batch=cls.batch, student=cls.student, username="pupil", status="active")

    def get_ok(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        self.assertIsNone(INLINE.search(response.content.decode()), f"inline script or style in {url}")
        return response


class ReadingPagesTests(Base):
    def test_staff_pages(self):
        self.client.force_login(self.teacher)
        page = self.get_ok(reverse("courses:index"))
        self.assertContains(page, "Class 7 Science")
        self.assertNotContains(page, "Add course")
        page = self.get_ok(reverse("courses:detail", args=["SCI07"]))
        self.assertContains(page, 'data-tour="course-weeks"')
        self.assertContains(page, 'data-tour="course-version"')
        self.assertContains(page, "Course total")
        self.assertContains(page, "Class science monitor")  # job roles shown when present
        self.assertNotContains(page, "Edit course")
        old = self.get_ok(reverse("courses:detail", args=["SCI07"]) + "?v=2025")
        self.assertContains(old, "not the current version")
        self.assertNotContains(self.get_ok(reverse("courses:detail", args=["MAT08"])), "Job roles")
        compare = self.get_ok(reverse("courses:compare", args=["SCI07"]))
        self.assertContains(compare, "Removed")
        self.assertContains(compare, "Electric current and circuits")
        domains = self.get_ok(reverse("courses:domains", args=["SCI07"]) + "?unit=hours")
        self.assertContains(domains, "data-pct=")
        self.assertContains(domains, "Practical science")
        pathway = self.get_ok(reverse("courses:pathway"))
        self.assertContains(pathway, "<svg")
        self.assertContains(pathway, reverse("courses:detail", args=["ENG10"]))
        frameworks = self.get_ok(reverse("courses:frameworks"))
        self.assertContains(frameworks, "School Learning Outcomes")
        self.assertContains(frameworks, "Yes (")
        self.assertContains(self.get_ok(reverse("courses:frameworks") + "?course=SCI07"), "Topics that cover it")
        self.assertEqual(self.client.get(reverse("courses:detail", args=["NOPE"])).status_code, 404)

    def test_timetable_pages(self):
        self.client.force_login(self.teacher)
        self.get_ok(reverse("courses:timetable"))
        week = self.get_ok(reverse("courses:timetable") + "?batch=SCI-A")
        self.assertContains(week, "Week 1")
        self.assertContains(week, "Nutrition in plants")
        month = self.get_ok(reverse("courses:timetable") + "?batch=SCI-A&view=month")
        self.assertContains(month, 'class="cal"')
        trial = self.get_ok(reverse("courses:timetable") + "?course=ENG10&start=2027-02-01")
        self.assertContains(trial, "Reading for meaning")

    def test_empty_courses_page(self):
        self.client.force_login(self.admin)
        TopicRow.objects.all().delete()
        Week.objects.all().delete()
        Batch.objects.all().delete()
        CourseVersion.objects.all().delete()
        Course.objects.all().delete()
        page = self.get_ok(reverse("courses:index"))
        self.assertContains(page, "No courses yet")
        self.assertContains(page, "Import a syllabus")


class StudentTests(Base):
    def test_student_sees_only_own_timetable(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("courses:index"))
        self.assertRedirects(response, reverse("courses:timetable") + "?batch=SCI-A")
        response = self.client.get(reverse("courses:timetable"))
        self.assertRedirects(response, reverse("courses:timetable") + "?batch=SCI-A")
        self.get_ok(reverse("courses:timetable") + "?batch=SCI-A")
        self.assertEqual(self.client.get(reverse("courses:timetable") + "?batch=SCI-B").status_code, 403)
        for url in (reverse("courses:detail", args=["SCI07"]), reverse("courses:pathway"),
                    reverse("courses:frameworks"), reverse("courses:compare", args=["SCI07"])):
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_student_home_shows_the_week(self):
        self.client.force_login(self.student)
        home = self.client.get(reverse("home"))
        self.assertContains(home, "SCI-A")
        self.assertContains(home, "Full timetable")

    def test_student_without_batch(self):
        self.client.force_login(make_user("loner", tier="student"))
        self.assertContains(self.client.get(reverse("courses:timetable")), "No timetable yet")


class EditingTests(Base):
    def test_only_super_admin_edits(self):
        row = TopicRow.objects.filter(week__version=self.version).first()
        urls = [reverse("courses:course_new"), reverse("courses:course_edit", args=["SCI07"]),
                reverse("courses:version_new", args=["SCI07"]), reverse("courses:row_edit", args=[row.pk]),
                reverse("courses:week_edit", args=[row.week_id]), reverse("courses:row_new", args=[row.week_id])]
        self.client.force_login(make_user("boss", is_supervisor=True))
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(self.client.post(reverse("courses:row_delete", args=[row.pk])).status_code, 403)
        self.assertTrue(TopicRow.objects.filter(pk=row.pk).exists())

    def test_admin_edits_and_is_audited(self):
        self.client.force_login(self.admin)
        self.get_ok(reverse("courses:course_new"))
        response = self.client.post(reverse("courses:course_new"), {
            "code": "art 1", "title": "Carpentry", "subtitle": "", "track": "", "end_goals": ""})
        self.assertContains(response, "without spaces")
        response = self.client.post(reverse("courses:course_new"), {
            "code": "art09", "title": "Carpentry basics", "subtitle": "", "track": "", "end_goals": "Make a stool\nFinish it"})
        self.assertRedirects(response, reverse("courses:detail", args=["ART09"]))
        course = Course.objects.get(code="ART09")
        self.assertEqual([g.text for g in course.end_goals.all()], ["Make a stool", "Finish it"])
        version = course.current_version
        self.client.post(reverse("courses:week_new", args=["ART09", version.label]), {"number": 1, "title": "Start"})
        week = version.weeks.get(number=1)
        domain = TopicRow.objects.first().domain
        data = {"day": 1, "order": 1, "topic": "Hello wood", "detail": "", "domain": domain.pk, "sub_domain": "",
                "t_periods": 2, "d_periods": 0, "p_periods": 1, "e_periods": 0, "certifications": "", "job_roles": ""}
        self.client.post(reverse("courses:row_new", args=[week.pk]), data)
        row = week.rows.get()
        self.assertEqual(row.total_periods, 3)
        clash = self.client.post(reverse("courses:row_new", args=[week.pk]), {**data, "topic": "Second"})
        self.assertContains(clash, "already has a topic in place 1")
        self.client.post(reverse("courses:row_edit", args=[row.pk]), {**data, "topic": "Hello again"})
        row.refresh_from_db()
        self.assertEqual(row.topic, "Hello again")
        # A new version copied from the current one.
        self.client.post(reverse("courses:version_new", args=["ART09"]),
                         {"label": "2099", "copy_from": version.pk, "make_current": "on"})
        course.refresh_from_db()
        self.assertEqual(course.current_version.label, "2099")
        self.assertEqual(TopicRow.objects.filter(week__version=course.current_version).count(), 1)
        self.client.post(reverse("courses:version_make_current", args=["ART09", version.label]))
        self.assertEqual(Course.objects.get(code="ART09").current_version, version)
        self.client.post(reverse("courses:row_delete", args=[row.pk]))
        self.assertFalse(TopicRow.objects.filter(pk=row.pk).exists())
        actions = set(AuditEvent.objects.values_list("action", flat=True))
        self.assertTrue({"course.create", "week.create", "topic_row.create", "topic_row.update",
                         "course_version.create", "course_version.make_current", "topic_row.delete"} <= actions)
