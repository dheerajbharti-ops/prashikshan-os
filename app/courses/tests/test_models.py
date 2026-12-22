from django.db import IntegrityError, transaction
from django.test import TestCase

from courses.models import Course, CourseVersion, Domain, PathwayLink, PathwayNode, TopicRow, Week


class CourseModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.course = Course.objects.create(code="SCI07", title="Cooking from the ground up")
        cls.v1 = CourseVersion.objects.create(course=cls.course, label="2026", is_current=True)
        cls.week = Week.objects.create(version=cls.v1, number=1, title="Reading")
        cls.domain = Domain.objects.create(code="SCI", name="Science")

    def test_only_one_current_version(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            CourseVersion.objects.create(course=self.course, label="2027", is_current=True)
        v2 = CourseVersion.objects.create(course=self.course, label="2027")
        v2.make_current()
        self.assertEqual(self.course.current_version, v2)
        self.assertEqual(CourseVersion.objects.filter(course=self.course, is_current=True).count(), 1)

    def test_topic_row_totals_and_slot(self):
        row = TopicRow.objects.create(
            week=self.week, day=1, order=1, domain=self.domain, topic="Knife skills",
            t_periods=2, d_periods=1, p_periods=3, e_periods=1,
        )
        self.assertEqual(row.total_periods, 7)
        self.assertEqual(row.change_status, "same")
        with self.assertRaises(IntegrityError), transaction.atomic():
            TopicRow.objects.create(week=self.week, day=1, order=1, domain=self.domain, topic="Duplicate slot")
        with self.assertRaises(IntegrityError), transaction.atomic():
            TopicRow.objects.create(week=self.week, day=8, order=1, domain=self.domain, topic="No such day")

    def test_week_number_is_unique_per_version(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Week.objects.create(version=self.v1, number=1)

    def test_pathway_links(self):
        a = PathwayNode.objects.create(key="start", title="Start", order=1)
        b = PathwayNode.objects.create(key="core", title="Core", kind="gate", order=2, course=self.course)
        link = PathwayLink.objects.create(source=a, target=b)
        self.assertEqual(str(link), "start → core")
        with self.assertRaises(IntegrityError), transaction.atomic():
            PathwayLink.objects.create(source=a, target=b)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PathwayLink.objects.create(source=a, target=a)

    def test_names(self):
        self.assertEqual(str(self.course), "SCI07 · Cooking from the ground up")
        self.assertEqual(str(self.v1), "SCI07 2026")
        self.assertEqual(str(self.week), "SCI07 2026 week 1")
