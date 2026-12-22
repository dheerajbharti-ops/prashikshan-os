from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.views import View

from accounts import permissions as perms
from accounts.testing import make_user


def ok(request):
    return HttpResponse("ok")


class DecoratorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.student = make_user("stu", tier="student")
        cls.instructor = make_user("ins")
        cls.supervisor = make_user("sup", is_supervisor=True)
        cls.coordinator = make_user("coo", is_coordinator=True)
        cls.admin = make_user("adm", tier="super_admin")
        # Flags only count on instructors.
        cls.flagged_student = make_user("odd", tier="student", is_supervisor=True, is_coordinator=True)

    def allowed(self, guard, user):
        request = RequestFactory().get("/x/")
        request.user = user
        try:
            return guard(ok)(request).status_code == 200
        except PermissionDenied:
            return False

    def check(self, guard, allowed_users):
        everyone = [self.student, self.instructor, self.supervisor, self.coordinator, self.admin, self.flagged_student]
        for user in everyone:
            self.assertEqual(self.allowed(guard, user), user in allowed_users, user.username)

    def test_tier_required(self):
        self.check(perms.tier_required("instructor"), [self.instructor, self.supervisor, self.coordinator, self.admin])
        self.check(perms.tier_required("student"), [self.student, self.flagged_student, self.admin])
        everyone = [self.student, self.instructor, self.supervisor, self.coordinator, self.admin, self.flagged_student]
        self.check(perms.tier_required("student", "instructor"), everyone)

    def test_flag_and_admin_guards(self):
        self.check(perms.supervisor_required, [self.supervisor, self.admin])
        self.check(perms.coordinator_required, [self.coordinator, self.admin])
        self.check(perms.super_admin_required, [self.admin])

    def test_signed_out_user_goes_to_sign_in(self):
        request = RequestFactory().get("/x/")
        request.user = AnonymousUser()
        response = perms.super_admin_required(ok)(request)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response.url)

    def test_mixins(self):
        class Base(View):
            def get(self, request):
                return HttpResponse("ok")

        cases = [
            (type("V1", (perms.TierRequiredMixin, Base), {"tiers": ("instructor",)}), self.instructor, self.student),
            (type("V2", (perms.SupervisorRequiredMixin, Base), {}), self.supervisor, self.instructor),
            (type("V3", (perms.CoordinatorRequiredMixin, Base), {}), self.coordinator, self.supervisor),
            (type("V4", (perms.SuperAdminRequiredMixin, Base), {}), self.admin, self.supervisor),
        ]
        for view, yes, no in cases:
            request = RequestFactory().get("/x/")
            request.user = yes
            self.assertEqual(view.as_view()(request).status_code, 200)
            request.user = no
            with self.assertRaises(PermissionDenied):
                view.as_view()(request)

    def test_object_checks(self):
        activity = SimpleNamespace(owner_id=self.instructor.pk)
        self.assertTrue(perms.can_edit_activity(self.instructor, activity))
        self.assertTrue(perms.can_edit_activity(self.supervisor, activity))
        self.assertTrue(perms.can_edit_activity(self.coordinator, activity))
        self.assertFalse(perms.can_edit_activity(make_user("other"), activity))
        self.assertFalse(perms.can_edit_activity(self.student, activity))

        task = SimpleNamespace(originator_id=self.supervisor.pk, assignee_id=self.instructor.pk)
        self.assertTrue(perms.can_view_task(self.instructor, task))
        self.assertTrue(perms.can_edit_task(self.instructor, task))
        self.assertTrue(perms.can_view_task(self.coordinator, task))
        self.assertFalse(perms.can_edit_task(self.coordinator, task))
        self.assertFalse(perms.can_view_task(self.student, task))
        self.assertTrue(perms.can_edit_task(self.admin, task))

        self.assertTrue(perms.can_view_audit(self.supervisor))
        self.assertTrue(perms.can_view_audit(self.admin))
        self.assertFalse(perms.can_view_audit(self.coordinator))


class StubPageAccessTests(TestCase):
    """Each stub index opens for the roles in the access table and is refused for the rest."""

    PAGES = {
        "planner:index": ("instructor", "super_admin"),
        "tasks:index": ("instructor", "super_admin"),
        "capacity:index": ("instructor", "super_admin"),
        "batches:index": ("instructor", "super_admin"),
        "courses:index": ("student", "instructor", "super_admin"),
        "guide:index": ("student", "instructor", "super_admin"),
        "ingest:index": ("super_admin",),
        "ops:index": ("super_admin",),
    }

    def test_pages_by_tier(self):
        for tier in ("student", "instructor", "super_admin"):
            self.client.force_login(make_user(f"user-{tier}", tier=tier))
            for name, tiers in self.PAGES.items():
                expected = 200 if tier in tiers else 403
                self.assertEqual(self.client.get(reverse(name)).status_code, expected, f"{tier} {name}")
