import datetime

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from accounts.testing import make_user
from org.models import Department
from planner.models import Activity, Category, Phase, StaleAlert, Tag, Task, TaskUpdate, TransferRequest


class PlannerCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ops = Department.objects.create(code="OPS", name="Operations")
        cls.lab = Department.objects.create(code="LAB", name="Laboratory")
        cls.lead = make_user("lead", is_supervisor=True)
        cls.asha = make_user("asha")

    def task(self, department=None, **extra):
        values = {
            "title": "Prepare the lab",
            "department": department or self.ops,
            "originator": self.lead,
            "assignee": self.asha,
            "target_date": timezone.localdate() + datetime.timedelta(days=7),
        }
        return Task.objects.create(**{**values, **extra})


class TaskCodeTests(PlannerCase):
    def test_codes_count_up_per_department(self):
        self.assertEqual([self.task().code for _ in range(3)], ["OPS-001", "OPS-002", "OPS-003"])
        self.assertEqual(self.task(self.lab).code, "LAB-001")
        self.assertEqual(self.task().code, "OPS-004")

    def test_code_never_changes(self):
        task = self.task()
        task.department = self.lab
        task.title = "Moved"
        task.save()
        self.assertEqual(Task.objects.get(pk=task.pk).code, "OPS-001")

    def test_numbers_are_not_reused_after_a_gap(self):
        self.task()
        second = self.task()
        self.task()
        second.delete()
        self.assertEqual(self.task().code, "OPS-004")

    def test_numbers_grow_past_three_digits(self):
        self.task(code="OPS-999")
        self.assertEqual(self.task().code, "OPS-1000")

    def test_str(self):
        self.assertEqual(str(self.task()), "OPS-001 Prepare the lab")


class TaskStateTests(PlannerCase):
    HAPPY_PATH = ["acknowledged", "in_progress", "pending_approval", "completed", "closed"]

    def test_new_task_is_assigned(self):
        self.assertEqual(self.task().status, "assigned")

    def test_happy_path(self):
        task = self.task()
        for status in self.HAPPY_PATH:
            task.move_to(status)
            self.assertEqual(Task.objects.get(pk=task.pk).status, status)
        self.assertEqual(task.progress, 100)
        self.assertEqual(task.next_statuses, [])

    def test_hold_and_resume(self):
        task = self.task(status="in_progress")
        task.move_to("on_hold")
        self.assertEqual(task.next_statuses, ["in_progress"])
        task.move_to("in_progress")
        self.assertEqual(task.status, "in_progress")

    def test_every_other_move_is_rejected(self):
        allowed = {
            ("assigned", "acknowledged"), ("acknowledged", "in_progress"), ("in_progress", "pending_approval"),
            ("in_progress", "on_hold"), ("on_hold", "in_progress"), ("pending_approval", "completed"),
            ("completed", "closed"),
        }
        task = self.task()
        for start in Task.Status.values:
            for end in Task.Status.values:
                task.status = start
                self.assertEqual(task.can_move_to(end), (start, end) in allowed, f"{start} to {end}")
                if (start, end) not in allowed:
                    with self.assertRaises(ValidationError):
                        task.move_to(end, save=False)
                    self.assertEqual(task.status, start)

    def test_unknown_status_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.task().move_to("done")

    def test_rejected_move_is_not_saved(self):
        task = self.task()
        with self.assertRaises(ValidationError):
            task.move_to("completed")
        self.assertEqual(Task.objects.get(pk=task.pk).status, "assigned")


class TaskDerivedTests(PlannerCase):
    def test_overdue(self):
        yesterday = timezone.localdate() - datetime.timedelta(days=1)
        self.assertTrue(self.task(target_date=yesterday).is_overdue)
        self.assertFalse(self.task(target_date=timezone.localdate()).is_overdue)
        self.assertFalse(self.task(target_date=yesterday, status="completed").is_overdue)
        self.assertFalse(self.task(target_date=yesterday, status="closed").is_overdue)
        self.assertTrue(self.task(target_date=yesterday, status="on_hold").is_overdue)

    def test_last_update_is_the_newest(self):
        task = self.task()
        self.assertIsNone(task.last_update)
        TaskUpdate.objects.create(task=task, author=self.asha, text="Started")
        newest = TaskUpdate.objects.create(task=task, author=self.asha, text="Half done")
        self.assertEqual(task.last_update, newest)

    def test_progress_cannot_pass_100(self):
        with self.assertRaises(ValidationError):
            Task(title="x", department=self.ops, originator=self.lead, assignee=self.asha, code="OPS-001",
                 target_date=timezone.localdate(), progress=101).full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.task(progress=101)

    def test_tags_are_lower_case(self):
        self.assertEqual(Tag.objects.create(name="  Lab   Setup ").name, "lab setup")

    def test_only_one_open_stale_alert_per_task(self):
        task = self.task()
        first = StaleAlert.objects.create(task=task)
        with self.assertRaises(IntegrityError), transaction.atomic():
            StaleAlert.objects.create(task=task)
        first.resolved_at = timezone.now()
        first.save()
        self.assertTrue(StaleAlert.objects.create(task=task).is_open)

    def test_transfer_must_go_to_someone_else(self):
        task = self.task()
        TransferRequest.objects.create(task=task, from_user=self.asha, to_user=self.lead)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TransferRequest.objects.create(task=task, from_user=self.asha, to_user=self.asha)


class ActivityTests(PlannerCase):
    def test_dates_and_times_are_checked(self):
        category = Category.objects.create(key="visit", label="Visit", colour_token="cat-2")
        day = datetime.date(2026, 4, 6)
        values = {"title": "Open day", "category": category, "owner": self.asha, "start_date": day, "end_date": day}
        activity = Activity.objects.create(**values)
        self.assertEqual(str(activity), "Open day")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Activity.objects.create(**{**values, "end_date": day - datetime.timedelta(days=1)})
        clash = Activity(**{**values, "start_time": datetime.time(11), "end_time": datetime.time(10)})
        with self.assertRaises(ValidationError):
            clash.full_clean()

    def test_phases_sort_by_order(self):
        Phase.objects.create(key="after", label="After", order=3)
        Phase.objects.create(key="before", label="Before", order=1)
        self.assertEqual([p.key for p in Phase.objects.all()], ["before", "after"])
