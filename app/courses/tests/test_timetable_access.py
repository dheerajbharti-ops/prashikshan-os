"""A batch timetable is open to staff who lead, assist or teach in the
batch, and to those who see everything; not to every instructor."""
import datetime

from django.test import TestCase
from django.urls import reverse

from accounts.testing import make_user
from capacity.models import Assignment, Batch
from courses.models import Course, CourseVersion, Domain, TopicRow, Week


class TimetableAccessTests(TestCase):
    def setUp(self):
        course = Course.objects.create(code="X1", title="Course X")
        version = CourseVersion.objects.create(course=course, label="v1", is_current=True)
        week = Week.objects.create(version=version, number=1)
        domain = Domain.objects.create(code="SCI", name="Science")
        self.row = TopicRow.objects.create(week=week, day=1, order=1, domain=domain, topic="Intro", t_periods=1)
        self.lead = make_user("lead.one")
        today = datetime.date.today()
        self.batch = Batch.objects.create(code="X1-A", course_version=version, start_date=today,
                                          end_date=today + datetime.timedelta(days=20), senior_instructor=self.lead)
        self.url = reverse("courses:timetable") + "?batch=X1-A"

    def status_for(self, user):
        self.client.force_login(user)
        return self.client.get(self.url).status_code

    def test_unrelated_instructor_is_refused_and_not_offered_the_batch(self):
        other = make_user("other.one")
        self.assertEqual(self.status_for(other), 403)
        page = self.client.get(reverse("courses:timetable")).content.decode()
        self.assertNotIn("X1-A", page)

    def test_lead_teacher_supervisor_and_admin_can_open_it(self):
        teacher = make_user("teach.one")
        Assignment.objects.create(batch=self.batch, topic_row=self.row, main_instructor=teacher)
        for user in (self.lead, teacher, make_user("sup.one", is_supervisor=True),
                     make_user("root.one", tier="super_admin")):
            self.assertEqual(self.status_for(user), 200, user.username)


class StudentSeesOnlyConfirmedBatchesTests(TimetableAccessTests):
    """No timetable for a student until the batch is live (or closed)."""

    def setUp(self):
        super().setUp()
        from capacity.models import Enrollment

        self.student = make_user("stu.one", tier="student")
        Enrollment.objects.create(batch=self.batch, student=self.student, username="stu.one")
        # Someone else who left must not hide the batch from those still in it.
        gone = make_user("stu.gone", tier="student")
        Enrollment.objects.create(batch=self.batch, student=gone, username="stu.gone", status="left")

    def set_status(self, status):
        self.batch.status = status
        self.batch.save()

    def test_draft_and_pending_batches_show_no_timetable(self):
        self.client.force_login(self.student)
        for status in ("draft", "pending_approval"):
            self.set_status(status)
            self.assertEqual(self.client.get(self.url).status_code, 403, status)
            page = self.client.get(reverse("courses:timetable"))
            self.assertContains(page, "Not confirmed yet")
            self.assertNotContains(page, "Intro")
            home = self.client.get(reverse("home"))
            self.assertContains(home, "not confirmed yet")
            self.assertNotContains(home, "Coming up in")
            self.assertNotContains(home, "This week in")

    def test_live_and_closed_batches_show_it(self):
        self.client.force_login(self.student)
        for status in ("live", "closed"):
            self.set_status(status)
            self.assertContains(self.client.get(self.url), "Intro")
        self.set_status("live")
        self.assertContains(self.client.get(reverse("home")), "X1-A")

    def test_a_student_who_left_sees_nothing(self):
        self.set_status("live")
        self.client.force_login(make_user("stu.gone2", tier="student"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
