"""The dashboard: who sees what, the Today card's flags, the date rule, thresholds, the load
list, the query bound and the plain / detail / print rendering."""
import datetime
import re

from django.db import connection
from django.test import TestCase
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.testing import make_user
from capacity import dashboard as dash
from capacity import services as svc
from capacity.models import Assignment, Batch, InstructorProfile
from courses.models import Course, CourseVersion, Domain, TopicRow, Week
from courses.services import timetable
from org.models import Holiday, SiteSettings

ONE = datetime.timedelta(days=1)


class DashBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        cls.monday = svc.week_start(cls.today)
        course = Course.objects.create(code="SCI07", title="Cooking from the ground up")
        cls.version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        cls.cul = Domain.objects.create(code="SCI", name="Science")
        cls.saf = Domain.objects.create(code="ENG", name="English")
        cls.week = Week.objects.create(version=cls.version, number=1)
        # One row for every day of the seven-day window, so whatever today is, a class is on it.
        cls.rows = [TopicRow.objects.create(week=cls.week, day=d, order=1, domain=cls.cul, topic=f"Topic {d}",
                                            t_periods=2) for d in range(1, 8)]
        cls.asha = make_user("asha", display_name="Asha Rao")
        cls.ben = make_user("ben", display_name="Ben Ito")
        cls.sup = make_user("sup", is_supervisor=True, display_name="Sam Lead")
        cls.coord = make_user("coord", is_coordinator=True, display_name="Cora Plan")
        cls.root = make_user("root", tier="super_admin")
        cls.student = make_user("kiran", tier="student")
        for u in (cls.asha, cls.ben):
            p = InstructorProfile.objects.create(user=u, max_periods_per_week=30, prep_pct=0,
                                                admin_periods_per_week=0, dev_periods_per_week=0)
            p.qualified_domains.add(cls.cul)
        site = SiteSettings.get()
        site.week_pattern = {k: 8 for k in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
        site.closed_day_rules = []
        site.save()
        cls.batch = Batch.objects.create(code="SCI07-A", course_version=cls.version, senior_instructor=cls.asha,
                                         start_date=cls.today, end_date=cls.today + 6 * ONE, status="live")

    def get(self, user, url):
        self.client.force_login(user)
        return self.client.get(url)


class AccessTests(DashBase):
    def setUp(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[0], main_instructor=self.asha,
                                  standby_instructor=self.ben)
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[1], main_instructor=self.ben)

    def test_students_see_nothing(self):
        self.assertEqual(self.get(self.student, reverse("capacity:dashboard")).status_code, 403)
        self.assertNotContains(self.get(self.student, reverse("home")), "Today (planned)")

    def test_everyone_roles_see_everyone(self):
        for user in (self.sup, self.coord, self.root):
            r = self.get(user, reverse("capacity:dashboard"))
            self.assertEqual(r.status_code, 200, user)
            self.assertContains(r, "Asha Rao")
            self.assertContains(r, "Ben Ito")
            self.assertContains(r, "team average")

    def test_an_instructor_sees_only_their_own(self):
        r = self.get(self.asha, reverse("capacity:dashboard") + "?detail=1")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Asha Rao")
        self.assertContains(r, "Topic 1")
        self.assertNotContains(r, "Topic 2")  # Ben's class, not hers
        self.assertNotContains(r, "team average")

    def test_an_instructor_cannot_ask_for_someone_else(self):
        r = self.get(self.asha, reverse("capacity:dashboard") + f"?who={self.ben.pk}")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.get(self.asha, reverse("capacity:dashboard") + f"?who={self.asha.pk}").status_code, 200)

    def test_a_supervisor_can_look_at_one_person(self):
        extra = TopicRow.objects.create(week=self.week, day=1, order=2, domain=self.cul, topic="Ben today", t_periods=1)
        Assignment.objects.create(batch=self.batch, topic_row=extra, main_instructor=self.ben)
        cora = make_user("cora", display_name="Cora Ng")
        InstructorProfile.objects.create(user=cora, max_periods_per_week=30)
        Assignment.objects.filter(topic_row=self.rows[0]).update(main_instructor=cora, standby_instructor=self.asha)
        r = self.get(self.sup, reverse("capacity:dashboard") + f"?who={self.ben.pk}")
        self.assertContains(r, "Ben today")
        self.assertNotContains(r, "Topic 1")


class TodayCardTests(DashBase):
    def card(self):
        snap = svc.Snapshot(SiteSettings.get())
        course_of, colours, _ = dash.course_maps(snap.batches)
        names = {uid: p.name for uid, p in snap.profiles.items()}
        return dash.day_card(snap.slots, self.today, names, course_of, colours, {})

    def test_standby_flags_and_count_line(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[0], main_instructor=self.asha)
        card = self.card()
        entry = card["groups"][0]["classes"][0]
        self.assertTrue(entry["no_standby"])
        self.assertEqual(entry["standby"], "")
        self.assertEqual(card["counts"]["no_standby"], 1)
        self.assertEqual(card["counts"]["classes"], 1)
        self.assertEqual(card["counts"]["periods"], 2)

    def test_with_a_standby_there_is_no_flag(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[0], main_instructor=self.asha,
                                  standby_instructor=self.ben)
        entry = self.card()["groups"][0]["classes"][0]
        self.assertFalse(entry["no_standby"])
        self.assertEqual(entry["standby"], "Ben Ito")

    def test_unassigned_class_is_flagged_and_shown(self):
        card = self.card()
        self.assertEqual(card["counts"]["unassigned"], 1)
        self.assertTrue(card["groups"][0]["classes"][0]["unassigned"])
        self.assertContains(self.get(self.sup, reverse("capacity:dashboard")), "Topic 1")


class SyllabusShapeTests(DashBase):
    """A row with no periods is not a class; a day planned beyond what it holds is flagged."""

    def card(self):
        snap = svc.Snapshot(SiteSettings.get())
        course_of, colours, _ = dash.course_maps(snap.batches)
        names = {uid: p.name for uid, p in snap.profiles.items()}
        return dash.day_card(snap.slots, self.today, names, course_of, colours, {}, budget=8)

    def test_a_row_with_no_periods_is_counted_not_listed(self):
        TopicRow.objects.create(week=self.week, day=1, order=2, domain=self.cul, topic="Revision, no periods")
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[0], main_instructor=self.asha)
        card = self.card()
        topics = [c["topic"] for g in card["groups"] for c in g["classes"]]
        self.assertEqual(topics, ["Topic 1"])
        self.assertEqual((card["counts"]["classes"], card["counts"]["no_periods"]), (1, 1))
        r = self.get(self.sup, reverse("capacity:dashboard"))
        self.assertNotContains(r, "Revision, no periods")
        self.assertContains(r, "1 syllabus row with no periods set (not counted)")

    def test_the_count_matches_capacity_and_the_timetable(self):
        """Periods on the card are the row's share of the day, on the dates the timetable gives it:
        an 8-period row after a 2-period one on an 8-period day has 6 today and 2 tomorrow."""
        big = TopicRow.objects.create(week=self.week, day=1, order=3, domain=self.cul, topic="Big lab",
                                      t_periods=3, d_periods=1, p_periods=4)
        Assignment.objects.create(batch=self.batch, topic_row=big, main_instructor=self.asha)
        entry = next(c for g in self.card()["groups"] for c in g["classes"] if c["topic"] == "Big lab")
        self.assertEqual((entry["periods"], entry["total"]), (6, 8))
        days = {d.date: d for d in timetable(self.batch).days}
        self.assertEqual(days[self.today].share(big), 6)
        self.assertEqual(days[self.today + ONE].share(big), 2)
        snap = svc.Snapshot(SiteSettings.get())
        by_day = svc.contact_by_day(snap.slots)
        self.assertEqual(by_day[(self.asha.pk, self.today)], 6)
        self.assertEqual(by_day[(self.asha.pk, self.today + ONE)], 2)
        self.assertEqual(sum(snap.loads(w)[self.asha.pk].contact for w in {self.monday, svc.week_start(self.today + ONE)}), 8)
        r = self.get(self.sup, reverse("capacity:dashboard"))
        self.assertContains(r, "6 of 8 periods today")

    def test_a_long_row_runs_on_over_the_week(self):
        """A 49-period row on an 8-period day: 8 today, the rest on the following days."""
        lab = TopicRow.objects.create(week=self.week, day=1, order=4, domain=self.cul, topic="Long lab", p_periods=49)
        snap = svc.Snapshot(SiteSettings.get())
        slot = next(s for s in snap.slots if s.row_id == lab.pk)
        # Each day keeps its own 2-period topic first; the lab takes what is left (6 today, 6 on the next days).
        self.assertEqual([p for _, p in slot.day_shares], [6, 6, 6, 6, 6, 6, 13])
        self.assertEqual(sum(p for _, p in slot.day_shares), 49)
        tt = {d.date: d.share(lab) for d in timetable(self.batch).days if lab in d.rows}
        self.assertEqual(tt, dict(slot.day_shares))

    def test_more_than_the_week_holds_is_flagged(self):
        last = self.today + 6 * ONE
        TopicRow.objects.create(week=self.week, day=1, order=4, domain=self.cul, topic="Whole week lab", p_periods=50)
        self.assertEqual(self.card()["counts"]["over_day"], [])  # today holds its 8
        snap = svc.Snapshot(SiteSettings.get())
        course_of, colours, _ = dash.course_maps(snap.batches)
        card = dash.day_card(snap.slots, last, {}, course_of, colours, {}, budget=8)
        # 14 + 50 = 64 periods in a 56-period week: the last day carries the 8 over.
        self.assertEqual(card["counts"]["over_day"], [{"batch_code": "SCI07-A", "periods": 16, "budget": 8}])
        html = render_to_string("capacity/_dash_day.html", {"card": card, "heading": "Day"})
        self.assertIn("SCI07-A: 16 periods planned on this day, which has 8.", html)
        self.assertIn("of 50 periods on this day", html)


class DateRuleTests(TestCase):
    """The dashboard and Capacity place a class on the same day as the course timetable."""

    @classmethod
    def setUpTestData(cls):
        course = Course.objects.create(code="ENG10", title="Safety")
        cls.version = CourseVersion.objects.create(course=course, label="1", is_current=True)
        dom = Domain.objects.create(code="ENG", name="English")
        for n in (1, 2):
            week = Week.objects.create(version=cls.version, number=n)
            for d in (1, 2, 3, 4, 5):
                TopicRow.objects.create(week=week, day=d, order=1, domain=dom, topic=f"W{n}D{d}", t_periods=1)

    def test_dates_match_the_course_timetable_with_holidays(self):
        start = datetime.date(2026, 3, 4)  # a Wednesday
        Holiday.objects.create(date=datetime.date(2026, 3, 5), name="Spring day")
        Holiday.objects.create(date=datetime.date(2026, 3, 12), name="Second day")
        batch = Batch.objects.create(code="ENG-A", course_version=self.version, start_date=start,
                                     end_date=start + 20 * ONE, status="live")
        site = SiteSettings.get()
        expected = {(d.week, d.day): d.date for d in timetable(batch, site).days}
        slots = svc.gather_slots([batch], site)
        got = {(int(s.topic[1]), int(s.topic[3])): s.date for s in slots if s.placed}
        self.assertEqual(got, expected)
        self.assertTrue(expected)
        for s in slots:
            self.assertEqual(s.week, svc.week_start(s.date))

    def test_a_row_with_no_teaching_day_left_is_flagged(self):
        start = datetime.date(2026, 3, 2)  # a Monday; close the whole week
        for i in range(7):
            Holiday.objects.create(date=start + i * ONE, name="Break")
        batch = Batch.objects.create(code="ENG-B", course_version=self.version, start_date=start,
                                     end_date=start + 13 * ONE, status="live")
        slots = svc.gather_slots([batch], SiteSettings.get())
        week1 = [s for s in slots if s.topic.startswith("W1")]
        self.assertTrue(week1)
        self.assertTrue(all(not s.placed for s in week1))
        self.assertTrue(all(s.placed for s in slots if s.topic.startswith("W2")))


class ThresholdAndListTests(DashBase):
    def test_heat_steps(self):
        self.assertEqual(dash.heat_step(0, 8), 0)
        self.assertEqual(dash.heat_step(1, 8), 1)
        self.assertEqual(dash.heat_step(8, 8), 4)
        self.assertEqual(dash.heat_step(9, 8), "over")
        self.assertEqual(dash.heat_step(1, 0), "over")  # planned on a day with nothing to give

    def test_thresholds_come_from_settings(self):
        site = SiteSettings.get()
        site.overload_amber_pct, site.overload_red_pct = 50, 60
        site.save()
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[0], main_instructor=self.asha)
        profile = InstructorProfile.objects.get(user=self.asha)
        profile.max_periods_per_week = 3  # 2 of 3 = 67 %: over the red line at 60
        profile.save()
        data = dash.build(self.sup, SiteSettings.get(), self.today, everyone=True)
        self.assertEqual([r["wl"].level for r in data["flagged"]], [svc.OVER])

    def test_every_overloaded_person_is_listed(self):
        people = []
        for i in range(8):
            u = make_user(f"busy{i}", display_name=f"Busy {i}")
            InstructorProfile.objects.create(user=u, max_periods_per_week=1, prep_pct=0, admin_periods_per_week=0,
                                             dev_periods_per_week=0)
            batch = Batch.objects.create(code=f"B-{i}", course_version=self.version, start_date=self.today,
                                         end_date=self.today + 6 * ONE, status="live")
            Assignment.objects.create(batch=batch, topic_row=self.rows[0], main_instructor=u)  # today, 2 of 1
            people.append(u)
        data = dash.build(self.sup, SiteSettings.get(), self.today, everyone=True)
        flagged = {r["wl"].user_id for r in data["flagged"]}
        self.assertEqual(flagged, {u.pk for u in people})  # more than the five of the short list
        self.assertGreater(len(flagged), dash.TOP_LOADED)
        r = self.get(self.sup, reverse("capacity:dashboard"))
        for u in people:
            self.assertContains(r, u.display_name)


class QueryBoundTests(DashBase):
    def count(self, user, detail=True):
        with CaptureQueriesContext(connection) as ctx:
            dash.build(user, SiteSettings.get(), self.today, detail=detail, everyone=True)
        return len(ctx.captured_queries)

    def test_queries_do_not_grow_with_people(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[0], main_instructor=self.asha)
        few = self.count(self.sup)
        for i in range(12):
            u = make_user(f"more{i}")
            InstructorProfile.objects.create(user=u, max_periods_per_week=30)
            batch = Batch.objects.create(code=f"M-{i}", course_version=self.version, start_date=self.today,
                                         end_date=self.today + 6 * ONE, status="live")
            Assignment.objects.create(batch=batch, topic_row=self.rows[i % 7], main_instructor=u)
        self.assertEqual(self.count(self.sup), few)


class RenderingTests(DashBase):
    def setUp(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.rows[0], main_instructor=self.asha,
                                  standby_instructor=self.ben)

    def test_plain_view(self):
        r = self.get(self.sup, reverse("capacity:dashboard") + "?detail=0")
        html = r.content.decode()
        self.assertContains(r, "Today (planned)")
        self.assertContains(r, "planned")
        self.assertRegex(html, r'class="heat-[0-4]')
        self.assertIn("<title>", html)
        self.assertNotIn("dash-bars", html)
        # Server-side drawing within the strict content policy: no inline script or style.
        self.assertNotRegex(html, r"<script>(?!\s*</script>)|style=\"")

    def test_detail_view(self):
        r = self.get(self.sup, reverse("capacity:dashboard") + "?detail=1")
        html = r.content.decode()
        self.assertIn("data-pct", html)
        self.assertContains(r, "Preparation and development")
        self.assertContains(r, "Science")

    def test_print_table_fallback_and_stylesheet(self):
        html = self.get(self.sup, reverse("capacity:dashboard")).content.decode()
        self.assertIn("dashboard.css", html)
        self.assertIn("print-only", html)

    def test_day_view(self):
        r = self.get(self.sup, reverse("capacity:dashboard") + f"?day={self.today:%Y-%m-%d}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Topic 1")

    def test_home_section(self):
        r = self.get(self.sup, reverse("home"))
        self.assertContains(r, "Today (planned)")

    def test_heatmap_is_small(self):
        html = self.get(self.sup, reverse("capacity:dashboard")).content.decode()
        svg = re.search(r"<svg class=\"heat-svg\".*?</svg>", html, re.S).group(0)
        self.assertLess(len(svg), 120_000)

    def test_today_rows_never_squeeze_the_topic(self):
        """The topic has its own full-width line (chips below it), and Today | Load stacks when
        the content area, not the window, is under 64 rem."""
        from pathlib import Path

        from django.conf import settings

        css = (Path(settings.BASE_DIR) / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
        rule = re.search(r"\.dash-class \{(.*?)\}", css, re.S).group(1)
        self.assertIn("flex-direction: column", rule)
        self.assertNotIn("overflow-wrap: anywhere", css)
        self.assertIn("@container (min-width: 64rem)", css)
        html = self.get(self.sup, reverse("capacity:dashboard")).content.decode()
        self.assertIn('class="dash-frame"', html)
        row = html[html.index('class="dash-class"'):]
        self.assertLess(row.index('class="dash-topic"'), row.index('class="dash-who"'))
