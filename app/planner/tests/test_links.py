"""Links between activities, batches and tasks (the things that make it one product)."""
from accounts.testing import all_features
import datetime

from django.urls import reverse

from capacity.models import Batch, Enrollment
from courses.models import Course, CourseVersion
from org.models import SiteSettings
from planner.models import Activity, Category, Task

from .test_views import ViewBase


class LinkBase(ViewBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        course = Course.objects.create(code="SCI07", title="Class 7 Science")
        version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        cls.batch = Batch.objects.create(
            code="SCI07-A", course_version=version, start_date=cls.today, senior_instructor=cls.asha,
            end_date=cls.today + datetime.timedelta(days=20), status="pending_approval")
        cls.closed = Batch.objects.create(
            code="SCI07-OLD", course_version=version, start_date=cls.today - datetime.timedelta(days=90),
            end_date=cls.today - datetime.timedelta(days=60), status="closed")


class ActivityBatchFieldTests(LinkBase):
    def post(self, **extra):
        data = {"title": "Lab day", "category": self.cat.pk, "start_date": self.today.isoformat()}
        data.update(extra)
        return self.client.post(reverse("planner:activity_new"), data)

    def test_form_offers_open_batches_and_the_field_is_optional(self):
        self.client.force_login(self.asha)
        page = self.client.get(reverse("planner:activity_new"))
        self.assertContains(page, 'name="batch"')
        self.assertContains(page, "SCI07-A")
        self.assertNotContains(page, "SCI07-OLD")
        self.assertRedirects(self.post(), reverse("planner:activity", args=[Activity.objects.get().pk]))
        self.assertIsNone(Activity.objects.get().batch)

    def test_activity_saved_with_a_batch_links_both_ways(self):
        self.client.force_login(self.asha)
        self.post(batch=self.batch.pk)
        activity = Activity.objects.get()
        self.assertEqual(activity.batch, self.batch)
        batch_url = reverse("batches:detail", args=["SCI07-A"])
        self.assertContains(self.client.get(reverse("planner:activity", args=[activity.pk])), f'href="{batch_url}"')
        page = self.client.get(batch_url)
        self.assertContains(page, "Lab day")
        self.assertContains(page, reverse("planner:activity", args=[activity.pk]))

    def test_a_closed_batch_cannot_be_chosen(self):
        self.client.force_login(self.asha)
        self.assertContains(self.post(batch=self.closed.pk), "Select a valid choice")
        self.assertFalse(Activity.objects.exists())

    def test_add_activity_from_a_batch_fills_the_batch_and_a_course_category(self):
        course = Category.objects.create(key="course", label="Course", colour_token="cat-1")
        self.client.force_login(self.lead)
        page = self.client.get(reverse("planner:activity_new") + "?batch=SCI07-A")
        self.assertEqual(page.context["form"].initial, {"batch": self.batch.pk, "category": course.pk})
        self.assertContains(self.client.get(reverse("batches:detail", args=["SCI07-A"])),
                            reverse("planner:activity_new") + "?batch=SCI07-A")

    def test_someone_who_cannot_open_the_batch_sees_its_name_without_a_link(self):
        activity = self.activity(owner=self.ravi, batch=self.batch)
        self.client.force_login(self.ravi)
        page = self.client.get(reverse("planner:activity", args=[activity.pk]))
        self.assertContains(page, "SCI07-A")
        self.assertNotContains(page, reverse("batches:detail", args=["SCI07-A"]))


class BatchPageTests(LinkBase):
    def test_batch_page_shows_upcoming_activities_and_open_tasks_only(self):
        ahead = self.activity(title="Orientation morning", batch=self.batch)
        self.activity(title="Last month's visit", batch=self.batch,
                      start_date=self.today - datetime.timedelta(days=30), end_date=self.today - datetime.timedelta(days=30))
        self.activity(title="Unrelated meeting")
        self.task(title="Print name cards", activity=ahead)
        self.task(title="Old finished job", activity=ahead, status="closed")
        self.task(title="Nothing to do with it")
        self.client.force_login(self.lead)
        page = self.client.get(reverse("batches:detail", args=["SCI07-A"])).content.decode()
        for shown in ("Orientation morning", "Print name cards"):
            self.assertIn(shown, page)
        for hidden in ("Last month&#x27;s visit", "Unrelated meeting", "Old finished job", "Nothing to do with it"):
            self.assertNotIn(hidden, page)

    def test_instructor_sees_only_their_own_tasks_on_the_batch_page(self):
        ahead = self.activity(title="Orientation morning", batch=self.batch)
        self.task(title="Mine to do", activity=ahead, assignee=self.asha)
        self.task(title="Someone else's", activity=ahead, assignee=self.ravi, originator=self.lead)
        self.client.force_login(self.asha)
        page = self.client.get(reverse("batches:detail", args=["SCI07-A"]))
        self.assertContains(page, "Mine to do")
        self.assertNotContains(page, "Someone else")

    def test_import_students_goes_to_the_students_import_not_the_import_home(self):
        self.client.force_login(self.root)
        page = self.client.get(reverse("batches:detail", args=["SCI07-A"]))
        students = reverse("ingest:kind", args=["students"])
        self.assertContains(page, f'href="{students}">Import students</a>')
        self.assertNotContains(page, f'href="{reverse("ingest:index")}"')
        self.assertEqual(self.client.get(students).status_code, 200)
        self.client.force_login(self.coord)  # manages students but cannot import
        self.assertNotContains(self.client.get(reverse("batches:detail", args=["SCI07-A"])), "Import students")

    def test_approve_button_carries_the_tour_key(self):
        from capacity.models import Batch, CourseLead

        CourseLead.objects.create(batch=Batch.objects.get(code="SCI07-A"), user=self.lead)
        self.client.force_login(self.lead)
        page = self.client.get(reverse("batches:detail", args=["SCI07-A"])).content.decode()
        self.assertRegex(page, r'<button[^>]*btn-primary[^>]*data-tour="batch-approve"[^>]*>Approve and go live')
        self.assertEqual(page.count("btn-primary"), 1)


class TaskReturnsToActivityTests(LinkBase):
    def test_task_created_from_an_activity_returns_there(self):
        activity = self.activity()
        self.client.force_login(self.asha)
        url = reverse("tasks:new") + f"?activity={activity.pk}"
        back = reverse("planner:activity", args=[activity.pk])
        page = self.client.get(url)
        self.assertContains(page, f'href="{back}"')
        response = self.client.post(url, {
            "title": "Book the hall", "description": "Ask the office.", "department": self.ops.pk,
            "target_date": self.today.isoformat(), "priority": "normal", "activity": activity.pk})
        self.assertRedirects(response, back + "#tasks", fetch_redirect_response=False)
        self.assertEqual(Task.objects.get().activity, activity)

    def test_task_created_elsewhere_or_unlinked_opens_the_task(self):
        activity = self.activity()
        self.client.force_login(self.asha)
        data = {"title": "Book the hall", "description": "Ask the office.", "department": self.ops.pk,
                "target_date": self.today.isoformat(), "priority": "normal"}
        response = self.client.post(reverse("tasks:new") + f"?activity={activity.pk}", data)  # link removed in the form
        task = Task.objects.get()
        self.assertRedirects(response, reverse("tasks:detail", args=[task.code]))
        response = self.client.post(reverse("tasks:new"), {**data, "title": "Another", "activity": activity.pk})
        self.assertRedirects(response, reverse("tasks:detail", args=[Task.objects.get(title="Another").code]))

    def test_task_opened_from_an_activity_has_a_way_back(self):
        activity = self.activity()
        task = self.task(activity=activity)
        self.client.force_login(self.asha)
        back = reverse("planner:activity", args=[activity.pk]) + "#tasks"
        page = self.client.get(reverse("planner:activity", args=[activity.pk]))
        self.assertContains(page, reverse("tasks:detail", args=[task.code]) + "?from=activity")
        self.assertContains(self.client.get(reverse("tasks:detail", args=[task.code]) + "?from=activity"),
                            f'class="back-link" href="{back}"')
        self.assertNotContains(self.client.get(reverse("tasks:detail", args=[task.code])), f'class="back-link" href="{back}"')
        other = self.task(title="No activity")
        self.assertContains(self.client.get(reverse("tasks:detail", args=[other.code]) + "?from=activity"),
                            f'class="back-link" href="{reverse("tasks:index")}"')


class StudentHomeTests(LinkBase):
    @all_features
    def test_one_set_of_launch_buttons_then_guide_then_timetable(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "/vault/", "chat_url": "/chat/", "lab_url": "/lab/"}
        site.save()
        Batch.objects.filter(pk=self.batch.pk).update(status="live")
        Enrollment.objects.create(batch=self.batch, student=self.student, username="stu", status="active")
        self.student.source = "sso"  # the vault and chat buttons are for directory students
        self.student.save()
        self.client.force_login(self.student)
        page = self.client.get(reverse("home")).content.decode()
        for url, key in (("/vault/", "student-vault"), ("/chat/", "student-chat"), ("/lab/", "student-lab")):
            self.assertEqual(page.count(f'href="{url}"'), 1, url)
            self.assertEqual(page.count(f'data-tour="{key}"'), 1, key)
        self.assertEqual(page.count('class="launch"'), 1)
        self.assertEqual(page.count("First time here?"), 1)
        self.assertEqual(page.count('data-tour="student-timetable"'), 1)
        self.assertLess(page.index('class="launch"'), page.index("First time here?"))
        self.assertLess(page.index("First time here?"), page.index('data-tour="student-timetable"'))
        self.assertEqual(page.count("SCI07-A</h2>"), 1, "one timetable heading, not two")


class DailyJobRecordTests(ViewBase):
    def test_command_records_its_run_for_the_health_page(self):
        import io
        import shutil
        import tempfile
        from pathlib import Path

        from django.core.management import call_command
        from django.test import override_settings

        from ops import health, jobs

        tmp = Path(tempfile.mkdtemp(prefix="pos-test-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        with override_settings(DATA_DIR=tmp):
            self.assertIsNone(jobs.last_run("run_daily"))
            call_command("run_daily", "--today", "2026-01-05", stdout=io.StringIO())
            self.assertIsNone(jobs.last_run("run_daily"), "a dated rehearsal is not recorded")
            call_command("run_daily", stdout=io.StringIO())
            self.assertIsNotNone(jobs.last_run("run_daily"))
            self.assertEqual(health.check_daily_job().state, "ok")


class TourTargetTests(LinkBase):
    """The walkthrough points at the real controls, not the left menu."""

    def test_approvals_stale_and_batch_pages_carry_their_tour_keys(self):
        from planner.models import StaleAlert, TransferRequest

        self.client.force_login(self.lead)
        self.assertContains(self.client.get(reverse("tasks:approvals")), 'data-tour="task-approvals"', count=1)
        self.assertContains(self.client.get(reverse("tasks:stale")), 'data-tour="task-stale"', count=1)
        first, second = self.task(), self.task(title="Second")
        for task in (first, second):
            TransferRequest.objects.create(task=task, from_user=self.asha, to_user=self.ravi)
            StaleAlert.objects.create(task=task)
        self.assertContains(self.client.get(reverse("tasks:approvals")), 'data-tour="task-approvals"', count=1)
        self.assertContains(self.client.get(reverse("tasks:stale")), 'data-tour="task-stale"', count=1)
        self.assertContains(self.client.get(reverse("batches:index")), 'data-tour="batch-list"', count=1)

    def test_sample_walkthrough_uses_those_keys(self):
        from guide import tours
        from guide.content import seed_standard_help

        seed_standard_help()
        steps = {s["title"]: s for s in tours.tour_steps(self.lead, "supervisor")}
        self.assertEqual(steps["Approve a hand-over"]["target"], "task-approvals")
        self.assertEqual(steps["Approve a batch"]["target"], "batch-approve")
        self.assertEqual(steps["Approve a batch"]["url"], reverse("batches:detail", args=["SCI07-A"]))
        self.batch.status = "live"
        self.batch.save()
        steps = {s["title"]: s for s in tours.tour_steps(self.lead, "supervisor")}
        self.assertEqual((steps["Approve a batch"]["url"], steps["Approve a batch"]["target"]),
                         (reverse("batches:index"), "batch-list"))
        steps = {s["title"]: s for s in tours.tour_steps(self.coord, "coordinator")}
        self.assertEqual(steps["The stale queue"]["target"], "task-stale")
        every = [s["target"] for a in tours.ALL_AUDIENCES for s in tours.tour_steps(self.root, a)]
        self.assertFalse([t for t in every if t in ("nav-tasks", "nav-batches")])
