import datetime

from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.permissions import can_view_batch
from accounts.testing import make_user
from capacity.models import Assignment, Batch, Enrollment, InstructorProfile
from courses.models import Course, CourseVersion, Domain, TopicRow, Week
from org.models import SiteSettings


class CapacityModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        course = Course.objects.create(code="SCI07", title="Cooking from the ground up")
        version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        week = Week.objects.create(version=version, number=1)
        cls.domain = Domain.objects.create(code="SCI", name="Science")
        cls.row = TopicRow.objects.create(week=week, day=1, order=1, domain=cls.domain, topic="Knife skills")
        cls.asha, cls.ben = make_user("asha"), make_user("ben")
        cls.batch = Batch.objects.create(
            code="SCI07-A", course_version=version, senior_instructor=cls.asha,
            start_date=datetime.date(2026, 1, 5), end_date=datetime.date(2026, 3, 27),
        )

    def test_batch_defaults_and_dates(self):
        self.assertEqual((self.batch.status, str(self.batch)), ("draft", "SCI07-A"))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Batch.objects.create(
                code="BAD", course_version=self.batch.course_version,
                start_date=datetime.date(2026, 2, 1), end_date=datetime.date(2026, 1, 1),
            )

    def test_one_assignment_per_batch_and_row(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.row, main_instructor=self.asha)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Assignment.objects.create(batch=self.batch, topic_row=self.row)

    def test_standby_must_differ_from_main(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Assignment.objects.create(
                batch=self.batch, topic_row=self.row, main_instructor=self.asha, standby_instructor=self.asha
            )
        Assignment.objects.create(
            batch=self.batch, topic_row=self.row, main_instructor=self.asha, standby_instructor=self.ben
        )

    def test_profile_falls_back_to_site_defaults(self):
        site = SiteSettings.get()
        profile = InstructorProfile.objects.create(user=self.asha)
        profile.qualified_domains.add(self.domain)
        self.assertEqual(profile.effective_prep_pct(site), site.default_prep_pct)
        self.assertEqual(profile.effective_admin_periods(site), site.default_admin_periods)
        profile.prep_pct, profile.admin_periods_per_week = 0, 6
        self.assertEqual((profile.effective_prep_pct(site), profile.effective_admin_periods(site)), (0, 6))

    def test_enrollment_is_unique_per_batch(self):
        Enrollment.objects.create(batch=self.batch, username="kiran", display_name="Kiran Das")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Enrollment.objects.create(batch=self.batch, username="kiran")

    def test_who_can_see_a_batch(self):
        student, outsider = make_user("kiran", tier="student"), make_user("zed", tier="student")
        Enrollment.objects.create(batch=self.batch, student=student, username="kiran", status="active")
        self.assertTrue(can_view_batch(self.asha, self.batch))
        self.assertFalse(can_view_batch(self.ben, self.batch))
        self.assertTrue(can_view_batch(make_user("sup", is_supervisor=True), self.batch))
        self.assertTrue(can_view_batch(make_user("root", tier="super_admin"), self.batch))
        self.assertTrue(can_view_batch(student, self.batch))
        self.assertFalse(can_view_batch(outsider, self.batch))
