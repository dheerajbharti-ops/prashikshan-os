import datetime
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounts.models import AuditEvent, Notification
from accounts.testing import make_user
from org.models import Department, LeaveEntry, SiteSettings
from planner import services
from planner.models import (
    Activity, Category, ChecklistItem, ChecklistTemplate, ChecklistTemplateItem, Phase, StaleAlert, Task,
    TransferRequest,
)

D = datetime.date
T = datetime.time


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ops = Department.objects.create(code="OPS", name="Operations")
        cls.cat = Category.objects.create(key="workshop", label="Workshop", colour_token="cat-2")
        cls.lead = make_user("lead", is_supervisor=True)
        cls.coord = make_user("coord", is_coordinator=True)
        cls.asha = make_user("asha")
        cls.ravi = make_user("ravi")
        cls.today = timezone.localdate()

    def activity(self, **extra):
        values = {"title": "Workshop", "category": self.cat, "start_date": D(2027, 1, 10), "end_date": D(2027, 1, 10),
                  "owner": self.asha}
        values.update(extra)
        return Activity.objects.create(**values)

    def task(self, **extra):
        values = {"title": "Prepare the lab", "department": self.ops, "originator": self.lead, "assignee": self.asha,
                  "target_date": self.today + datetime.timedelta(days=14)}
        values.update(extra)
        return Task.objects.create(**values)


class ClashTests(Base):
    def test_same_venue_overlapping_time_clashes_ignoring_case_and_spacing(self):
        a = self.activity(venue="Lab  2", start_time=T(9), end_time=T(12))
        found = services.find_clashes(D(2027, 1, 10), D(2027, 1, 10), T(11), T(13), venue=" lab 2")
        self.assertEqual([c["activity"] for c in found], [a])
        self.assertIn("same venue", found[0]["reasons"][0])

    def test_same_resource_person_across_multi_day_span(self):
        a = self.activity(resource_person="Priya Nair", start_date=D(2027, 1, 8), end_date=D(2027, 1, 12))
        found = services.find_clashes(D(2027, 1, 12), D(2027, 1, 12), resource_person="PRIYA nair")
        self.assertEqual([c["activity"] for c in found], [a])

    def test_no_clash_when_times_do_not_overlap_or_nothing_shared(self):
        self.activity(venue="Lab 2", start_time=T(9), end_time=T(11))
        self.assertEqual(services.find_clashes(D(2027, 1, 10), None, T(11), T(12), venue="Lab 2"), [])
        self.assertEqual(services.find_clashes(D(2027, 1, 10), None, venue="Hall"), [])
        self.assertEqual(services.find_clashes(D(2027, 1, 11), None, venue="Lab 2"), [])
        self.assertEqual(services.find_clashes(D(2027, 1, 10), None), [])

    def test_all_day_overlaps_timed_and_activity_never_clashes_with_itself(self):
        a = self.activity(venue="Lab 2")
        self.assertEqual(len(services.find_clashes(D(2027, 1, 10), None, T(9), T(10), venue="Lab 2")), 1)
        self.assertEqual(services.clashes_for(a), [])


class ChecklistTests(Base):
    def test_template_and_progress_per_phase(self):
        pre = Phase.objects.create(key="before", label="Before", order=1)
        day = Phase.objects.create(key="on-the-day", label="On the day", order=2)
        tpl = ChecklistTemplate.objects.create(name="Standard")
        for i, (phase, text) in enumerate([(pre, "Book hall"), (pre, "Invite"), (day, "Register")]):
            ChecklistTemplateItem.objects.create(template=tpl, phase=phase, text=text, order=i)
        a = self.activity()
        self.assertEqual(services.apply_template(a, tpl), 3)
        ChecklistItem.objects.filter(text="Book hall").update(done=True)
        progress = services.checklist_progress(a)
        self.assertEqual((progress["done"], progress["total"], progress["pct"]), (1, 3, 33))
        self.assertEqual([(p["phase"].label, p["pct"]) for p in progress["phases"]], [("Before", 50), ("On the day", 0)])
        services.apply_template(a, tpl, reset=True)
        self.assertEqual(a.checklist_items.filter(done=True).count(), 0)
        self.assertEqual(a.checklist_items.count(), 3)


class MoveAndUpdateTests(Base):
    def test_move_is_audited_and_notifies_originator(self):
        t = self.task()
        services.move_task(t, "acknowledged", self.asha)
        self.assertTrue(AuditEvent.objects.filter(action="task.status", entity_id=str(t.pk)).exists())
        self.assertTrue(Notification.objects.filter(user=self.lead, kind="task.status").exists())

    def test_overdue_is_derived(self):
        self.assertTrue(self.task(target_date=self.today - datetime.timedelta(days=1)).is_overdue)
        self.assertFalse(self.task(target_date=self.today, status="assigned").is_overdue)


class LeaveCoverTests(Base):
    def test_propose_cover_raises_one_temporary_request_per_open_task(self):
        open_task = self.task()
        self.task(status="completed")
        start, end = self.today, self.today + datetime.timedelta(days=4)
        made = services.propose_cover(self.asha, start, end, self.ravi)
        self.assertEqual([m.task for m in made], [open_task])
        tr = made[0]
        self.assertEqual((tr.kind, tr.status, tr.revert_on), ("temporary", "pending", end + datetime.timedelta(days=1)))
        self.assertTrue(Notification.objects.filter(user=self.lead, kind="transfer.raised").exists())
        self.assertEqual(services.propose_cover(self.asha, start, end, self.ravi), [])  # idempotent
        self.assertEqual(services.propose_cover(self.asha, start, end, None), [])
        self.assertEqual(services.propose_cover(self.asha, start, end, self.asha), [])

    def test_originator_away_sends_request_to_supervisors(self):
        own = self.task(originator=self.asha)
        services.propose_cover(self.asha, self.today, self.today, self.ravi)
        self.assertTrue(Notification.objects.filter(user=self.lead, kind="transfer.raised").exists())
        self.assertEqual(services.deciders_for(own.transfers.get()), [self.lead])

    def test_approve_then_revert_on_the_day(self):
        t = self.task()
        end = self.today + datetime.timedelta(days=2)
        tr = services.propose_cover(self.asha, self.today, end, self.ravi)[0]
        services.decide_transfer(tr, True, self.lead)
        t.refresh_from_db()
        self.assertEqual(t.assignee, self.ravi)
        services.run_daily(today=end)  # still covered
        t.refresh_from_db()
        self.assertEqual(t.assignee, self.ravi)
        done = services.run_daily(today=end + datetime.timedelta(days=1))
        t.refresh_from_db()
        tr.refresh_from_db()
        self.assertEqual((t.assignee, tr.status, done["reverted"]), (self.asha, "reverted", 1))
        self.assertEqual(services.run_daily(today=end + datetime.timedelta(days=1))["reverted"], 0)

    def test_reject_keeps_assignee(self):
        t = self.task()
        tr = services.propose_cover(self.asha, self.today, self.today, self.ravi)[0]
        services.decide_transfer(tr, False, self.lead)
        t.refresh_from_db()
        self.assertEqual((t.assignee, TransferRequest.objects.get().status), (self.asha, "rejected"))


class StaleTests(Base):
    def setUp(self):
        site = SiteSettings.get()
        site.stale_days, site.stale_escalate_hours = 7, 48
        site.save()

    def at(self, day, hour=12):
        return timezone.make_aware(datetime.datetime.combine(day, T(hour)))

    def test_quiet_task_raises_one_alert_and_notifies(self):
        t = self.task(status="in_progress")
        self.assertEqual(services.run_daily(today=self.today + datetime.timedelta(days=6))["raised"], 0)
        day = self.today + datetime.timedelta(days=7)
        self.assertEqual(services.run_daily(today=day)["raised"], 1)
        self.assertEqual(services.run_daily(today=day)["raised"], 0)  # idempotent
        self.assertEqual(StaleAlert.objects.filter(task=t).count(), 1)
        self.assertTrue(Notification.objects.filter(user=self.coord, kind="stale.raised").exists())
        self.assertTrue(Notification.objects.filter(user=self.lead, kind="stale.info").exists())

    def test_on_hold_and_finished_tasks_are_never_stale(self):
        self.task(status="on_hold")
        self.task(status="completed")
        self.assertEqual(services.run_daily(today=self.today + datetime.timedelta(days=30))["raised"], 0)

    def test_escalates_after_the_window_unless_reassigned(self):
        t = self.task()
        raised = self.today + datetime.timedelta(days=7)
        services.run_daily(now=self.at(raised, 9))
        self.assertEqual(services.run_daily(now=self.at(raised + datetime.timedelta(days=1), 9))["escalated"], 0)
        self.assertEqual(services.run_daily(now=self.at(raised + datetime.timedelta(days=2), 9))["escalated"], 1)
        self.assertIsNotNone(StaleAlert.objects.get(task=t).escalated_at)
        self.assertTrue(Notification.objects.filter(user=self.lead, kind="stale.escalated").exists())
        self.assertEqual(services.run_daily(now=self.at(raised + datetime.timedelta(days=3), 9))["escalated"], 0)

    def test_reassigned_in_time_does_not_escalate(self):
        t = self.task()
        raised = self.today + datetime.timedelta(days=7)
        services.run_daily(now=self.at(raised, 9))
        alert = StaleAlert.objects.get(task=t)
        alert.raised_at = timezone.now() - datetime.timedelta(minutes=1)
        alert.save()
        services.set_assignee(t, self.ravi, self.coord)
        later = timezone.now() + datetime.timedelta(days=5)
        self.assertEqual(services.run_daily(now=later)["escalated"], 0)

    def test_assignee_on_leave_escalates_at_once(self):
        day = self.today + datetime.timedelta(days=7)
        LeaveEntry.objects.create(user=self.asha, start=day, end=day + datetime.timedelta(days=3))
        t = self.task()
        done = services.run_daily(today=day)
        self.assertEqual((done["raised"], done["escalated"]), (1, 1))
        self.assertIsNotNone(StaleAlert.objects.get(task=t).escalated_at)

    def test_only_the_current_assignees_update_resolves(self):
        t = self.task()
        services.run_daily(today=self.today + datetime.timedelta(days=7))
        services.set_assignee(t, self.ravi, self.coord)
        services.record_update(t, self.asha, "old assignee note")
        self.assertTrue(StaleAlert.objects.get(task=t).is_open)
        services.record_update(t, self.ravi, "picked it up")
        alert = StaleAlert.objects.get(task=t)
        self.assertEqual((alert.is_open, alert.resolved_by), (False, self.ravi))
        self.assertTrue(Notification.objects.filter(user=self.coord, kind="stale.resolved").exists())

    def test_command_runs_with_a_frozen_day(self):
        self.task()
        out = StringIO()
        call_command("run_daily", "--today", (self.today + datetime.timedelta(days=8)).isoformat(), stdout=out)
        self.assertIn("Stale raised: 1", out.getvalue())


class OverviewTests(Base):
    def test_counts(self):
        self.activity(start_date=self.today, end_date=self.today)
        self.task(target_date=self.today - datetime.timedelta(days=1))
        self.task()
        data = services.overview(self.lead)
        self.assertEqual((data["upcoming"], data["open_tasks"], data["overdue_tasks"]), (1, 2, 1))
        self.assertEqual(services.overview(self.ravi)["open_tasks"], 0)


class StaleNoticeSummaryTests(Base):
    """One stale notice per person per run; stale tasks are offered to instructors only."""

    def make_stale(self, count):
        old = timezone.now() - datetime.timedelta(days=30)
        tasks = [self.task(title=f"Quiet task {n}") for n in range(count)]
        Task.objects.filter(pk__in=[t.pk for t in tasks]).update(created_at=old)
        return tasks

    def test_many_stale_tasks_give_one_notice_per_person(self):
        from accounts.models import Notification
        from planner.services import run_daily

        tasks = self.make_stale(7)
        done = run_daily()
        self.assertEqual(done["raised"], 7)
        notes = Notification.objects.filter(user=self.coord, kind="stale.raised")
        self.assertEqual(notes.count(), 1)
        text = notes.get().text
        self.assertIn("7 tasks have had no update", text)
        self.assertIn(tasks[0].code, text)
        self.assertIn("and 2 more", text)
        self.assertEqual(Notification.objects.filter(user=self.lead, kind="stale.info").count(), 1)
        # Escalation two days later: again one notice, not seven.
        later = run_daily(now=timezone.now() + datetime.timedelta(hours=72))
        self.assertEqual(later["escalated"], 7)
        self.assertEqual(Notification.objects.filter(user=self.lead, kind="stale.escalated").count(), 1)

    def test_a_single_stale_task_keeps_its_own_sentence(self):
        from accounts.models import Notification
        from planner.services import run_daily

        task = self.make_stale(1)[0]
        run_daily()
        note = Notification.objects.get(user=self.coord, kind="stale.raised")
        self.assertIn(f"{task.code} has had no update for", note.text)

    def test_stale_tasks_are_not_offered_to_the_super_admin(self):
        from planner.forms import ReassignForm

        make_user("administrator", tier="super_admin")
        offered = set(ReassignForm(task=self.task()).fields["to_user"].queryset.values_list("username", flat=True))
        self.assertNotIn("administrator", offered)
        self.assertIn("ravi", offered)
        self.assertNotIn("asha", offered, "the present assignee is not offered either")
