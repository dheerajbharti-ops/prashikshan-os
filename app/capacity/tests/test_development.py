"""Assigned duties and capability development in the load; development items and qualified
domains over a year; the brief beside a person picker."""
import csv
import datetime
import io

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from accounts.testing import make_user
from capacity import dashboard as dash
from capacity import development as dev
from capacity import services as svc
from capacity.models import InstructorProfile, QualificationChange
from courses.models import Domain
from org.models import Department, Holiday, SiteSettings
from planner.models import Activity, Category, Subtask, Task

ONE = datetime.timedelta(days=1)
MON = datetime.date(2026, 3, 2)  # a Monday


def weekdays(day):
    return day.weekday() < 5


class SpreadingTests(SimpleTestCase):
    def test_hours_are_shared_evenly_over_working_days(self):
        duty = svc.Duty(1, "task", "Write", MON, MON + 4 * ONE, 10)
        spread = svc.spread_duty(duty, weekdays)
        self.assertEqual(len(spread), 5)
        self.assertEqual(set(spread.values()), {2.0})

    def test_closed_days_take_nothing(self):
        holiday = MON + 2 * ONE
        duty = svc.Duty(1, "task", "Write", MON, MON + 4 * ONE, 8)
        spread = svc.spread_duty(duty, lambda d: weekdays(d) and d != holiday)
        self.assertNotIn(holiday, spread)
        self.assertEqual(sum(spread.values()), 8)

    def test_no_working_day_puts_everything_on_the_end_date(self):
        sat = MON + 5 * ONE
        self.assertEqual(svc.spread_duty(svc.Duty(1, "task", "x", sat, sat + ONE, 3), weekdays), {sat + ONE: 3.0})

    def test_completion_stops_the_count(self):
        duty = svc.Duty(1, "task", "Write", MON, MON + 4 * ONE, 10, finished_on=MON + ONE)
        self.assertEqual(sorted(svc.spread_duty(duty, weekdays)), [MON, MON + ONE])

    def test_periods_by_week_with_the_period_length(self):
        duties = [svc.Duty(1, "task", "Write", MON, MON + 4 * ONE, 10)]
        self.assertEqual(svc.duty_periods(duties, weekdays, 60), {(1, MON): 10.0})
        self.assertEqual(svc.duty_periods(duties, weekdays, 40), {(1, MON): 15.0})

    def test_development_counts_apart_from_duties(self):
        duties = [svc.Duty(1, "task", "Course", MON, MON, 2, development=True)]
        self.assertEqual(svc.duty_periods(duties, weekdays, 60), {})
        self.assertEqual(svc.duty_periods(duties, weekdays, 60, development=True), {(1, MON): 2.0})

    def test_real_load_adds_duties_and_development(self):
        profile = svc.Profile(user_id=1, name="A", max_periods=30, prep_pct=50, admin_periods=2, qualified=set(),
                              dev_periods=2)
        wl = svc.week_load(profile, MON, 10, 80, 100, duties=4, dev_items=3)
        self.assertEqual(wl.load, 10 + 5 + 2 + 4 + 5)
        self.assertEqual(wl.prep_dev, 10)
        self.assertEqual(svc.real_load(10, 0, 0), 10)

    def test_items_without_hours_are_counted(self):
        duties = [svc.Duty(1, "task", "a", MON, MON, None), svc.Duty(1, "task", "b", MON, MON, None),
                  svc.Duty(1, "activity", "c", MON, MON, None), svc.Duty(1, "task", "d", MON, MON, 3)]
        self.assertEqual(svc.without_hours(duties, 1, MON, MON + 6 * ONE),
                         "2 tasks and 1 activity without planned hours")

    def test_assign_hint_wording(self):
        wl = svc.WeekLoad(1, MON, 20, 0, 0, 26, 30, 87, svc.HIGH)
        self.assertEqual(dash.hint_text("Asha", wl), "Asha: 26 of 30 periods that week (87%)")


class DutyBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        site = SiteSettings.get()
        site.week_pattern = {"mon": 6, "tue": 6, "wed": 6, "thu": 6, "fri": 6, "sat": 0, "sun": 0}
        site.closed_day_rules = []
        site.period_minutes = 60
        site.default_dev_periods = 2
        site.save()
        cls.dept = Department.objects.create(code="OPS", name="Operations")
        cls.dom = Domain.objects.create(code="ENG", name="English")
        cls.other = Domain.objects.create(code="SCI", name="Science")
        cls.sup = make_user("sup", is_supervisor=True, display_name="Sam Lead")
        cls.coord = make_user("coord", is_coordinator=True, display_name="Cora Plan")
        cls.asha = make_user("asha", display_name="Asha Rao")
        cls.ben = make_user("ben", display_name="Ben Ito")
        cls.student = make_user("kiran", tier="student")
        cls.pa = InstructorProfile.objects.create(user=cls.asha, max_periods_per_week=30, prep_pct=0,
                                                  admin_periods_per_week=0)
        cls.pa.qualified_domains.add(cls.other)
        cls.pb = InstructorProfile.objects.create(user=cls.ben, max_periods_per_week=30, prep_pct=0,
                                                  admin_periods_per_week=0, dev_periods_per_week=0)
        cls.today = timezone.localdate()
        cls.monday = svc.week_start(cls.today)

    def task(self, **extra):
        values = {"title": "Write the handbook", "department": self.dept, "originator": self.sup,
                  "assignee": self.asha, "start_date": self.monday, "target_date": self.monday + 4 * ONE,
                  "description": "x"}
        values.update(extra)
        return Task.objects.create(**values)


class DutyLoadTests(DutyBase):
    def test_allowance_default_and_override(self):
        site = SiteSettings.get()
        snap = svc.Snapshot(site)
        self.assertEqual(snap.profiles[self.asha.pk].dev_periods, 2)  # the site default
        self.assertEqual(snap.profiles[self.ben.pk].dev_periods, 0)  # their own setting
        self.assertEqual(snap.loads(self.monday)[self.asha.pk].load, 2)

    def test_task_hours_count_in_the_week(self):
        self.task(planned_hours=10)
        wl = svc.Snapshot(SiteSettings.get()).loads(self.monday)[self.asha.pk]
        self.assertEqual(wl.duties, 10)
        self.assertEqual(wl.load, 12)

    def test_subtask_hours_go_to_its_assignee_and_not_twice(self):
        task = self.task(planned_hours=10)
        Subtask.objects.create(task=task, title="Chapter", assignee=self.ben, planned_hours=4)
        loads = svc.Snapshot(SiteSettings.get()).loads(self.monday)
        self.assertEqual(loads[self.asha.pk].duties, 6)
        self.assertEqual(loads[self.ben.pk].duties, 4)

    def test_finished_items_stop_counting(self):
        self.task(planned_hours=10, status="completed", finished_on=self.monday - ONE)
        self.assertEqual(svc.Snapshot(SiteSettings.get()).loads(self.monday)[self.asha.pk].duties, 0)

    def test_holidays_take_no_duty(self):
        Holiday.objects.create(date=self.monday, name="Rest day")
        self.task(planned_hours=8)
        snap = svc.Snapshot(SiteSettings.get())
        days = svc.duty_periods_for(SiteSettings.get(), snap.duties, by="day")
        self.assertNotIn((self.asha.pk, self.monday), days)
        self.assertEqual(sum(days.values()), 8)

    def test_activity_hours_count_for_its_owner(self):
        cat = Category.objects.create(key="w", label="Workshop", colour_token="cat-2")
        Activity.objects.create(title="Open day", category=cat, start_date=self.monday, end_date=self.monday,
                                owner=self.ben, planned_hours=3)
        self.assertEqual(svc.Snapshot(SiteSettings.get()).loads(self.monday)[self.ben.pk].duties, 3)

    def test_development_items_count_with_preparation(self):
        self.task(development=True, target_domain=self.dom, planned_hours=5)
        wl = svc.Snapshot(SiteSettings.get()).loads(self.monday)[self.asha.pk]
        self.assertEqual(wl.duties, 0)
        self.assertEqual(wl.development, 7)  # allowance 2 + item 5

    def test_a_week_with_duties_and_no_teaching_is_checked(self):
        self.task(planned_hours=40)
        issues = svc.Snapshot(SiteSettings.get()).issues()
        self.assertTrue(any(i.kind == "overload" for i in issues))


class QualifyTests(DutyBase):
    def test_one_click_qualification_by_a_supervisor(self):
        task = self.task(development=True, target_domain=self.dom, planned_hours=5, status="completed",
                         finished_on=self.today)
        self.client.force_login(self.asha)
        self.assertEqual(self.client.post(reverse("tasks:mark_qualified", args=[task.code])).status_code, 403)
        self.client.force_login(self.sup)
        self.client.post(reverse("tasks:mark_qualified", args=[task.code]))
        self.assertTrue(self.pa.qualified_domains.filter(pk=self.dom.pk).exists())
        change = QualificationChange.objects.get(user=self.asha, domain=self.dom, kind="gained")
        self.assertEqual((change.task_id, change.by_id), (task.pk, self.sup.pk))
        self.assertTrue(AuditEvent.objects.filter(action="instructor.qualify").exists())

    def test_not_before_it_is_done(self):
        task = self.task(development=True, target_domain=self.dom)
        self.client.force_login(self.sup)
        self.assertEqual(self.client.post(reverse("tasks:mark_qualified", args=[task.code])).status_code, 403)

    def test_an_instructors_own_item_needs_a_supervisor_to_complete(self):
        from planner.permissions import can_move_task

        task = self.task(development=True, originator=self.asha, status="pending_approval")
        self.assertFalse(can_move_task(self.asha, task, "completed"))
        self.assertTrue(can_move_task(self.sup, task, "completed"))

    def test_history_records_gains_and_removals(self):
        self.pa.qualified_domains.add(self.dom)
        self.pa.qualified_domains.remove(self.other)
        kinds = set(QualificationChange.objects.filter(user=self.asha).values_list("kind", "domain__code"))
        self.assertIn(("gained", "ENG"), kinds)
        self.assertIn(("removed", "SCI"), kinds)
        self.assertIn(("baseline", "SCI"), kinds)  # her first domains start the history


class MatrixMarkingTests(DutyBase):
    def test_domains_in_development_are_marked(self):
        matrix = dash.domain_matrix([], {self.asha.pk}, {self.dom.pk: "English"}, {self.asha.pk: "Asha"},
                                    [self.asha.pk], developing={(self.asha.pk, self.dom.pk)})
        self.assertTrue(any(c.get("developing") for r in matrix["rows"] for c in r["cells"]))
        self.assertIn(self.dom.pk, [c["id"] for c in matrix["columns"]])


class YearTests(DutyBase):
    def setUp(self):
        year = self.today.year
        self.done = self.task(title="Writing skills course", development=True, target_domain=self.dom, planned_hours=10,
                              start_date=datetime.date(year, 1, 5), target_date=datetime.date(year, 1, 16),
                              status="completed", finished_on=datetime.date(year, 1, 16))
        self.last_year = self.task(title="Old course", development=True, planned_hours=6,
                                   start_date=datetime.date(year - 1, 3, 2), target_date=datetime.date(year - 1, 3, 6),
                                   status="completed", finished_on=datetime.date(year - 1, 3, 6))
        self.pa.qualified_domains.add(self.dom)
        QualificationChange.objects.filter(user=self.asha, domain=self.dom).update(
            on=datetime.date(year, 1, 17), task=self.done)

    def test_year_filtering_and_rows(self):
        data = dev.Year(SiteSettings.get(), self.today.year, today=self.today)
        row = data.row(self.asha.pk)
        self.assertEqual(row["items"], 1)
        self.assertEqual(row["done"], 10)
        self.assertEqual([g[0] for g in row["gained"]], ["English"])
        rows, summary = data.team()
        self.assertIn("Ben Ito", summary["none"])  # no development: flagged, not hidden
        self.assertEqual(len(rows), len(data.profiles))  # every instructor, with or without development
        before = dev.Year(SiteSettings.get(), self.today.year - 1, today=self.today)
        self.assertEqual(before.row(self.asha.pk)["done"], 6)
        self.assertEqual(before.row(self.asha.pk)["gained"], [])

    def test_qualified_at_the_start_of_the_year(self):
        data = dev.Year(SiteSettings.get(), self.today.year, today=self.today)
        self.assertNotIn(self.dom.pk, data.start[self.asha.pk])
        self.assertIn(self.dom.pk, data.now[self.asha.pk])
        self.assertIn(self.other.pk, data.start[self.asha.pk])

    def test_export_columns(self):
        self.client.force_login(self.sup)
        r = self.client.get(reverse("capacity:development_export") + f"?year={self.today.year}")
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["instructor", "item", "domain", "planned_hours", "done_hours", "start_date",
                                   "target_date", "outcome", "finished_on", "qualified_on"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], "Asha Rao")
        self.assertEqual(rows[1][-1], f"{self.today.year}-01-17")

    def test_access(self):
        team, mine = reverse("capacity:development"), reverse("capacity:development_person", args=[self.asha.pk])
        for user in (self.sup, self.coord):
            self.client.force_login(user)
            self.assertEqual(self.client.get(team + "?detail=1").status_code, 200)
            self.assertContains(self.client.get(mine), "Capability profile")
        self.client.force_login(self.asha)
        self.assertRedirects(self.client.get(team), mine + "?", fetch_redirect_response=False)
        self.assertEqual(self.client.get(mine).status_code, 200)
        self.assertEqual(self.client.get(reverse("capacity:development_person", args=[self.ben.pk])).status_code, 403)
        r = self.client.get(reverse("capacity:development_export"))
        self.assertNotIn("Ben Ito", r.content.decode())
        self.client.force_login(self.student)
        for url in (team, mine, reverse("capacity:development_export")):
            self.assertEqual(self.client.get(url).status_code, 403)


class BriefTests(DutyBase):
    def test_brief_content_and_fit(self):
        site = SiteSettings.get()
        self.task(title="Food course", development=True, target_domain=self.dom, planned_hours=4,
                  target_date=self.monday + 20 * ONE)
        brief = dev.person_brief(self.asha.pk, self.today, site, self.dom.pk)
        self.assertIn("Asha Rao:", brief["load_text"])
        self.assertIn("periods that week", brief["load_text"])
        self.assertEqual(brief["qualified"], ["Science"])
        self.assertEqual([d["domain"] for d in brief["developing"]], ["English"])
        self.assertTrue(brief["fit"][0].startswith("Developing in this domain"))
        self.assertEqual(dev.person_brief(self.asha.pk, self.today, site, self.other.pk)["fit"][0],
                         "Qualified in this domain")
        self.assertTrue(dev.person_brief(self.ben.pk, self.today, site, self.dom.pk)["fit"][0]
                        .startswith("Not qualified in this domain"))

    def test_picker_order(self):
        site = SiteSettings.get()
        cara = make_user("cara", display_name="Cara Ash")
        InstructorProfile.objects.create(user=cara, max_periods_per_week=30).qualified_domains.add(self.dom)
        self.task(title="Food course", development=True, target_domain=self.dom, assignee=self.ben)
        snap = svc.Snapshot(site)
        groups = dev.ordered_people(snap, dev.Year(site, self.today.year, today=self.today), self.dom.pk, self.monday)
        self.assertEqual([g[0] for g in groups], ["Qualified in this domain", "Developing in this domain", "Others"])
        ids = [[uid for uid, _ in people] for _, people in groups]
        self.assertEqual(ids[:2], [[cara.pk], [self.ben.pk]])
        self.assertIn(self.asha.pk, ids[2])
        self.assertIn("%", groups[0][1][0][1])

    def test_endpoint_only_for_those_who_allot(self):
        url = reverse("capacity:person_brief") + f"?person={self.asha.pk}&domain={self.dom.pk}"
        for user in (self.asha, self.student):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 403)
        for user in (self.sup, self.coord):
            self.client.force_login(user)
            r = self.client.get(url)
            self.assertContains(r, "periods that week")
            self.assertContains(r, "Not qualified in this domain")

    def test_brief_on_the_task_form_without_script(self):
        self.client.force_login(self.sup)
        r = self.client.post(reverse("tasks:new"), {"refresh": "1", "assignee": self.asha.pk, "title": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Asha Rao:")
        self.assertContains(r, "data-brief-url")
        self.assertFalse(Task.objects.filter(title="x").exists())
