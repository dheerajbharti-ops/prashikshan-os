import datetime
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.template import Context, Template
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse

from accounts.testing import make_user
from org.models import Department, LeaveEntry, SiteSettings
from org.nav import nav_for
from org.terms import DEFAULT_TERMS, role_label, term


class SiteSettingsTests(TestCase):
    def test_get_creates_one_row_with_defaults(self):
        site = SiteSettings.get()
        self.assertEqual((site.pk, site.product_name, site.theme), (1, "Prashikshan OS", "aurora"))
        self.assertEqual(site.week_pattern["mon"], 8)
        self.assertFalse(site.setup_done)

    def test_there_is_only_ever_one_row(self):
        SiteSettings.get()
        SiteSettings(product_name="Second").save()
        self.assertEqual(SiteSettings.objects.count(), 1)
        self.assertEqual(SiteSettings.get().product_name, "Second")
        with self.assertRaises(RuntimeError):
            SiteSettings.get().delete()

    def test_branding_reaches_the_page(self):
        site = SiteSettings.get()
        site.product_name, site.short_name, site.theme = "Northfield Academy", "Northfield", "slate"
        site.save()
        html = self.client.get(reverse("login")).content.decode()
        self.assertIn("Northfield Academy", html)
        self.assertIn('data-theme="slate"', html)


class TermTests(TestCase):
    def test_defaults(self):
        self.assertEqual(term("task.target_date"), "Target date")
        self.assertEqual(term("period.d"), "Demonstration")
        self.assertEqual(term("senior_instructor"), "Lead teacher")
        self.assertEqual(term("leave.lab_duty"), "Lab supervision")
        self.assertEqual(term("lab"), "Practice lab")
        for key in ("tier.student", "tier.instructor", "tier.super_admin", "flag.supervisor", "flag.coordinator",
                    "department", "batch", "period.t", "period.p", "period.e", "syllabus", "assistant_instructor",
                    "leave.duty_away", "leave.course_away"):
            self.assertIn(key, DEFAULT_TERMS)

    def test_site_overrides_win_and_blank_overrides_are_ignored(self):
        site = SiteSettings.get()
        site.terminology = {"task.target_date": "Due date", "batch": ""}
        site.save()
        self.assertEqual(term("task.target_date"), "Due date")
        self.assertEqual(term("batch"), "Batch")

    def test_unknown_key_comes_back_unchanged(self):
        self.assertEqual(term("no.such.key"), "no.such.key")

    def test_template_tag(self):
        site = SiteSettings.get()
        site.terminology = {"batch": "Cohort"}
        site.save()
        template = Template('{% load org_tags %}{% term "batch" %}|{% term "syllabus" %}')
        self.assertEqual(template.render(Context({})), "Cohort|Syllabus plan")
        self.assertEqual(template.render(Context({"terms": {"batch": "Group"}})), "Group|Syllabus plan")

    def test_role_label(self):
        self.assertEqual(role_label(make_user("a", is_supervisor=True, is_coordinator=True)),
                         "Teacher · Supervisor · Coordinator")
        self.assertEqual(role_label(make_user("b", tier="student", is_supervisor=True)), "Student")
        self.assertEqual(role_label(make_user("c", tier="")), "")


class NavTests(TestCase):
    def labels(self, user, path="/"):
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        return [(i["label"], i["current"]) for i in nav_for(user, SiteSettings.get(), request)]

    def test_items_by_tier(self):
        names = lambda user: [label for label, _ in self.labels(user)]  # noqa: E731
        self.assertEqual(names(make_user("s", tier="student")), ["Home", "Courses", "Help"])
        staff = ["Home", "Planner", "Tasks", "Courses", "Capacity", "Batches", "Help"]
        self.assertEqual(names(make_user("i")), staff)
        self.assertEqual(names(make_user("a", tier="super_admin")), staff + ["Admin"])
        self.assertEqual(names(make_user("n", tier="")), [])

    def test_student_portal_switch_hides_courses(self):
        site = SiteSettings.get()
        site.student_portal_enabled = False
        site.save()
        self.assertEqual([label for label, _ in self.labels(make_user("s", tier="student"))], ["Home", "Help"])

    def test_current_item_follows_the_page(self):
        user = make_user("a", tier="super_admin")
        current = lambda path: [label for label, on in self.labels(user, path) if on]  # noqa: E731
        self.assertEqual(current("/"), ["Home"])
        self.assertEqual(current("/tasks/"), ["Tasks"])
        self.assertEqual(current("/batches/"), ["Batches"])
        self.assertEqual(current("/import/"), ["Admin"])
        self.assertEqual(current("/notifications/"), [])

    def test_rail_marks_the_current_page(self):
        self.client.force_login(make_user("i"))
        html = self.client.get(reverse("planner:index")).content.decode()
        self.assertEqual(html.count('aria-current="page"'), 1)
        self.assertRegex(html, r'href="/planner/"[^>]*aria-current="page"')
        self.assertNotIn("/admin-console/", html)


class ReferenceDataTests(TestCase):
    def test_department_code_is_upper_case_and_checked(self):
        self.assertEqual(Department.objects.create(code=" ops ", name="Operations").code, "OPS")
        with self.assertRaises(ValidationError):
            Department(code="A-B", name="Bad").full_clean()

    def test_leave_cannot_end_before_it_starts(self):
        user = make_user("asha")
        day = datetime.date(2026, 3, 10)
        entry = LeaveEntry.objects.create(user=user, start=day, end=day, status="duty_away")
        self.assertTrue(entry.is_away)
        self.assertIn("Away on other work", str(entry))
        with self.assertRaises(IntegrityError), transaction.atomic():
            LeaveEntry.objects.create(user=user, start=day, end=day - datetime.timedelta(days=1))


class LoadSampleTests(TestCase):
    def test_missing_pack_is_not_an_error(self):
        out = mock.Mock()
        call_command("load_sample", path="Z:/nowhere/sample-pack.json", stdout=out)
        self.assertIn("Nothing loaded", out.write.call_args[0][0])
