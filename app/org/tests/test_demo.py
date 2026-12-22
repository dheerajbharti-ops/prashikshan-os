"""`load_demo`: complete, relative to today, repeatable, and careful about real data."""
import io
from collections import Counter

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from capacity import services as svc
from capacity.models import Assignment, Batch, Enrollment, InstructorProfile
from org.management.commands import load_demo
from org.models import LeaveEntry, SiteSettings
from planner.models import Activity, ChecklistItem, StaleAlert, Task, TransferRequest
from planner.services import clashes_for, run_daily


def counts():
    return {m.__name__: m.objects.count() for m in (
        User, InstructorProfile, Batch, Assignment, Enrollment, LeaveEntry, Activity, ChecklistItem, Task,
        StaleAlert, TransferRequest)}


class LoadDemoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_sample", stdout=io.StringIO())
        call_command("load_demo", stdout=io.StringIO())

    def test_people_batches_and_students(self):
        people = User.objects.filter(tier="instructor")
        self.assertEqual(people.count(), 10)
        self.assertEqual(InstructorProfile.objects.count(), 10)
        self.assertTrue(all(p.qualified_domains.exists() for p in InstructorProfile.objects.all()))
        self.assertTrue(people.filter(is_supervisor=True).exists() and people.filter(is_coordinator=True).exists())
        self.assertFalse(any(u.has_usable_password() for u in people), "demo people get no password")
        self.assertEqual(sorted(Batch.objects.values_list("status", flat=True)), ["draft", "live", "pending_approval"])
        live = Batch.objects.get(status="live")
        today = timezone.localdate()
        self.assertTrue(live.start_date <= today <= live.end_date, "the live batch is running today")
        self.assertGreaterEqual(live.enrollments.filter(status="active").count(), 6)
        self.assertTrue(Enrollment.objects.filter(batch__status="pending_approval", status="invited").exists())

    def test_every_capacity_warning_appears_at_least_once(self):
        kinds = Counter((i.level, i.kind) for i in svc.Snapshot(SiteSettings.get()).issues())
        for wanted in (("red", "unassigned"), ("amber", "no_standby"), ("amber", "overload"), ("red", "overload"),
                       ("amber", "away"), ("red", "both_away"), ("amber", "cross_domain")):
            self.assertGreater(kinds[wanted], 0, wanted)

    def test_leave_activities_checklists_and_tasks(self):
        today = timezone.localdate()
        self.assertEqual(LeaveEntry.objects.count(), 5)
        self.assertTrue(LeaveEntry.objects.filter(start__lte=today, end__gte=today).exists(), "someone is away today")
        activities = Activity.objects.all()
        self.assertEqual(activities.count(), 15)
        self.assertTrue(all(today <= a.start_date <= today + timezone.timedelta(days=45) for a in activities))
        self.assertTrue(all(a.start_date.weekday() < 5 for a in activities))
        self.assertEqual(sum(1 for a in activities if clashes_for(a)), 2, "exactly one clashing pair")
        self.assertTrue(activities.filter(batch__isnull=False).exists())
        self.assertTrue(ChecklistItem.objects.filter(done=True).exists() and ChecklistItem.objects.filter(done=False).exists())
        self.assertEqual(Task.objects.count(), 20 + len(load_demo.DEVELOPMENT))
        self.assertEqual(Task.objects.filter(development=True).count(), len(load_demo.DEVELOPMENT))
        self.assertEqual(set(Task.objects.values_list("status", flat=True)), set(Task.Status.values))
        self.assertTrue(any(t.is_overdue for t in Task.objects.all()))
        self.assertEqual(StaleAlert.objects.filter(resolved_at__isnull=True).count(), 1)
        self.assertEqual(TransferRequest.objects.filter(status="pending").count(), 1)

    def test_daily_job_agrees_with_the_demo_stale_task(self):
        done = run_daily()
        self.assertEqual(done["raised"], 0, "the one stale task already has its alert; nothing else is stale")
        self.assertEqual(StaleAlert.objects.filter(resolved_at__isnull=True).count(), 1)

    def test_running_again_adds_nothing(self):
        before = counts()
        codes = sorted(Task.objects.values_list("code", "title"))
        out = io.StringIO()
        call_command("load_demo", stdout=out)
        self.assertEqual(counts(), before)
        self.assertEqual(sorted(Task.objects.values_list("code", "title")), codes)
        self.assertIn("10 teachers", out.getvalue())

    def test_refuses_on_a_set_up_system_with_real_records_unless_forced(self):
        site = SiteSettings.get()
        site.setup_done = True
        site.save()
        call_command("load_demo", stdout=io.StringIO())  # set up, but only demo records: allowed
        live = Batch.objects.get(status="live")
        Batch.objects.create(code="REAL-1", course_version=live.course_version, start_date=live.start_date,
                             end_date=live.end_date)
        before = counts()
        with self.assertRaisesMessage(CommandError, "real records"):
            call_command("load_demo", stdout=io.StringIO())
        self.assertEqual(counts(), before)
        call_command("load_demo", "--force", stdout=io.StringIO())
        self.assertEqual(counts(), before)

    def test_demo_records_use_only_the_demo_lists(self):
        """Everything the command creates comes from its own invented lists."""
        names = {row[1] for row in load_demo.PEOPLE}
        self.assertEqual(set(User.objects.filter(tier="instructor").values_list("display_name", flat=True)), names)
        self.assertEqual(set(Batch.objects.values_list("code", flat=True)), {row[0] for row in load_demo.BATCHES})
        self.assertEqual(set(Activity.objects.values_list("title", flat=True)), {row[0] for row in load_demo.ACTIVITIES})
        self.assertEqual(set(Task.objects.values_list("title", flat=True)),
                         {row[0] for row in load_demo.TASKS} | {row[0] for row in load_demo.DEVELOPMENT})
        students = {name for people in load_demo.STUDENTS.values() for _, name in people}
        self.assertEqual(set(Enrollment.objects.values_list("display_name", flat=True)), students)


class LoadDemoNeedsSampleTests(TestCase):
    def test_says_to_load_the_sample_pack_first(self):
        with self.assertRaisesMessage(CommandError, "load_sample"):
            call_command("load_demo", stdout=io.StringIO())
        self.assertFalse(User.objects.exists())


class CoachingDemoTests(TestCase):
    """The second sample: a coaching institute with exam-prep batches."""

    @classmethod
    def setUpTestData(cls):
        from django.conf import settings

        cls.pack = str(settings.BASE_DIR / "sample_data" / "coaching-pack.json")
        call_command("load_sample", "--path", cls.pack, stdout=io.StringIO())
        call_command("load_demo", "--profile", "coaching", stdout=io.StringIO())

    def test_people_batches_and_students(self):
        coaching = load_demo.COACHING
        self.assertEqual(set(User.objects.filter(tier="instructor").values_list("display_name", flat=True)),
                         {row[1] for row in coaching["PEOPLE"]})
        self.assertEqual(sorted(Batch.objects.values_list("code", flat=True)),
                         sorted(row[0] for row in coaching["BATCHES"]))
        live = Batch.objects.get(status="live")
        today = timezone.localdate()
        self.assertTrue(live.start_date <= today <= live.end_date, "the live batch is running today")
        self.assertEqual(Enrollment.objects.count(), sum(len(p) for p in coaching["STUDENTS"].values()))
        self.assertEqual(SiteSettings.get().period_minutes, 60)

    def test_capacity_warnings_and_one_stale_task(self):
        kinds = Counter((i.level, i.kind) for i in svc.Snapshot(SiteSettings.get()).issues())
        for wanted in (("red", "unassigned"), ("amber", "no_standby"), ("red", "overload"), ("amber", "away"),
                       ("amber", "cross_domain")):
            self.assertGreater(kinds[wanted], 0, wanted)
        self.assertEqual(StaleAlert.objects.filter(resolved_at__isnull=True).count(), 1)
        self.assertEqual(TransferRequest.objects.filter(status="pending").count(), 1)

    def test_running_again_adds_nothing(self):
        before = counts()
        call_command("load_demo", "--profile", "coaching", stdout=io.StringIO())
        self.assertEqual(counts(), before)

    def test_without_the_coaching_pack_it_says_which_pack_to_load(self):
        Batch.objects.all().delete()
        from courses.models import Course

        Course.objects.filter(code="JEE11").delete()
        with self.assertRaisesMessage(CommandError, "coaching-pack.json"):
            call_command("load_demo", "--profile", "coaching", stdout=io.StringIO())
