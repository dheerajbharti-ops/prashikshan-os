import datetime

from django.test import TestCase

from capacity.models import Batch
from courses import services
from courses.models import Course, CourseVersion, Domain, Framework, FrameworkItem, PathwayLink, PathwayNode, TopicRow, Week
from org.models import Holiday, SiteSettings

D = datetime.date


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        site = SiteSettings.get()
        site.week_pattern = {"mon": 6, "tue": 6, "wed": 6, "thu": 6, "fri": 6, "sat": 4, "sun": 0}
        site.closed_day_rules = [{"weekday": "sat", "weeks": [1, 3]}]
        site.period_minutes = 45
        site.save()
        cls.net = Domain.objects.create(code="SCI", name="Science")
        cls.addr = Domain.objects.create(code="SCI-LAB", name="Knife skills", parent=cls.net)
        cls.sec = Domain.objects.create(code="ENG", name="English")
        cls.course = Course.objects.create(code="C1", title="Course one")
        cls.v1 = CourseVersion.objects.create(course=cls.course, label="1", is_current=True)
        cls.w1 = Week.objects.create(version=cls.v1, number=1)
        cls.w2 = Week.objects.create(version=cls.v1, number=2)

    def row(self, week, day, topic, periods=(1, 0, 0, 0), order=1, domain=None, sub=None, version=None):
        if version is not None:
            week = Week.objects.get_or_create(version=version, number=week.number)[0]
        t, d, p, e = periods
        return TopicRow.objects.create(week=week, day=day, order=order, topic=topic, domain=domain or self.net,
                                       sub_domain=sub, t_periods=t, d_periods=d, p_periods=p, e_periods=e)


class TotalsTests(Base):
    def test_summary_and_cards(self):
        self.row(self.w1, 1, "A", (2, 1, 0, 0))
        self.row(self.w1, 2, "B", (0, 0, 3, 1))
        self.row(self.w2, 1, "C", (1, 1, 1, 1))
        summary = services.version_summary(self.v1)
        self.assertEqual(summary["weeks"][0]["totals"], {"t": 2, "d": 1, "p": 3, "e": 1, "total": 7})
        self.assertEqual(summary["totals"]["total"], 11)
        card = services.course_cards()[0]
        self.assertEqual((card["weeks"], card["totals"]["p"]), (2, 4))

    def test_extras(self):
        r = self.row(self.w1, 1, "A")
        r.certifications = "Cert one; Cert two"
        r.job_roles = "Support role"
        r.save()
        self.row(self.w1, 2, "B").save()
        certs, roles = services.course_extras(self.v1)
        self.assertEqual(certs, ["Cert one", "Cert two"])
        self.assertEqual(roles, ["Support role"])


class CompareTests(Base):
    def test_same_changed_added_removed(self):
        v2 = CourseVersion.objects.create(course=self.course, label="2")
        self.row(self.w1, 1, "Same topic")
        self.row(self.w1, 2, "Changed topic", (1, 0, 0, 0))
        self.row(self.w1, 3, "Dropped topic")
        self.row(self.w1, 1, "same TOPIC", version=v2)
        self.row(self.w1, 2, "Changed topic", (2, 0, 1, 0), version=v2)
        self.row(self.w1, 3, "Brand new", version=v2)
        items = services.compare_versions(self.v1, v2)
        status = {(i["new"] or i["old"]).topic: i["status"] for i in items}
        self.assertEqual(status, {"same TOPIC": "same", "Changed topic": "changed", "Brand new": "added",
                                  "Dropped topic": "removed"})
        changed = next(i for i in items if i["status"] == "changed")
        self.assertEqual(changed["what"], ["periods 1 → 3"])
        self.assertEqual(services.compare_counts(items), {"same": 1, "changed": 1, "added": 1, "removed": 1})


class DomainTests(Base):
    def test_breakdown_with_sub_domains_and_hours(self):
        self.row(self.w1, 1, "A", (4, 0, 0, 0), sub=self.addr)
        self.row(self.w1, 2, "B", (2, 0, 0, 0))
        self.row(self.w1, 3, "C", (3, 0, 0, 0), domain=self.sec)
        items = services.domain_breakdown(self.v1, period_minutes=45)
        self.assertEqual([i["domain"].code for i in items], ["SCI", "ENG"])
        net = items[0]
        self.assertEqual((net["periods"], net["hours"], net["pct"]), (6, 4.5, 100))
        self.assertEqual([(c["label"], c["periods"]) for c in net["children"]], [("Knife skills", 4), ("General", 2)])
        self.assertEqual(items[1]["pct"], 50)
        self.assertEqual(items[1]["children"], [])


class FrameworkTests(Base):
    def test_crosswalk_counts_current_version_only(self):
        fw = Framework.objects.create(key="f", name="Framework")
        item = FrameworkItem.objects.create(framework=fw, code="FA1", title="Item")
        other = FrameworkItem.objects.create(framework=fw, code="FA2", title="Other")
        r = self.row(self.w1, 1, "A")
        r.framework_items.add(item)
        old = CourseVersion.objects.create(course=self.course, label="0")
        r_old = self.row(self.w1, 1, "Old", version=old)
        r_old.framework_items.add(other)
        cw = services.crosswalk()[0]
        self.assertEqual([row["cells"] for row in cw["items"]], [[1], [0]])
        mapping = services.course_framework_map(self.v1)
        self.assertEqual([(m["item"].code, [x.topic for x in m["rows"]]) for m in mapping], [("FA1", ["A"])])


class PathwayTests(TestCase):
    def test_layout(self):
        self.assertIsNone(services.pathway_layout())
        a = PathwayNode.objects.create(key="a", title="Start", order=1)
        g = PathwayNode.objects.create(key="g", title="A gate with quite a long title indeed", kind="gate", order=2)
        b = PathwayNode.objects.create(key="b", title="Branch", kind="branch", order=3)
        c = PathwayNode.objects.create(key="c", title="Loose", kind="capsule", order=4)
        PathwayLink.objects.create(source=a, target=g)
        PathwayLink.objects.create(source=g, target=b)
        layout = services.pathway_layout()
        pos = {n["node"].key: (n["x"], n["y"]) for n in layout["nodes"]}
        self.assertEqual(pos["a"][1], pos["g"][1])
        self.assertLess(pos["a"][0], pos["g"][0])
        self.assertEqual(pos["b"][0], pos["g"][0])
        self.assertGreater(pos["b"][1], pos["g"][1])
        self.assertGreater(pos["c"][1], pos["b"][1])
        self.assertEqual(len(layout["links"]), 2)
        gate = next(n for n in layout["nodes"] if n["node"].key == "g")
        self.assertLessEqual(len(gate["lines"]), 2)
        self.assertTrue(all(len(line["text"]) <= 20 for line in gate["lines"]))


class TimetableTests(Base):
    def test_days_skip_weekends_closed_saturdays_and_holidays(self):
        # Week of Mon 2026-03-16: Sat 21 March is the 3rd Saturday (closed).
        Holiday.objects.create(date=D(2026, 3, 18), name="Spring holiday")
        for day in range(1, 7):
            self.row(self.w1, day, f"Week 1 day {day}")
        self.row(self.w2, 1, "Week 2 day 1", (6, 1, 0, 0))
        batch = Batch.objects.create(code="B1", course_version=self.v1, start_date=D(2026, 3, 16),
                                     end_date=D(2026, 3, 27))
        tt = services.timetable(batch)
        placed = {}
        for d in tt.days:
            placed.setdefault(d.rows[0].topic, d.date)  # a row's first day
        self.assertEqual(placed["Week 1 day 1"], D(2026, 3, 16))
        self.assertEqual(placed["Week 1 day 2"], D(2026, 3, 17))
        self.assertEqual(placed["Week 1 day 3"], D(2026, 3, 19))  # Wednesday is a holiday
        self.assertEqual(placed["Week 1 day 4"], D(2026, 3, 20))
        self.assertNotIn("Week 1 day 5", placed)  # Saturday closed, Sunday no teaching: only 4 days
        self.assertEqual([r.topic for r, _ in tt.unplaced], ["Week 1 day 5", "Week 1 day 6"])
        self.assertIn("only 4 teaching days", tt.unplaced[0][1])
        self.assertEqual(tt.closed[D(2026, 3, 18)], "Spring holiday")
        self.assertIn("3rd Saturday", tt.closed[D(2026, 3, 21)])
        self.assertEqual(placed["Week 2 day 1"], D(2026, 3, 23))
        w2 = tt.by_date()[D(2026, 3, 23)]
        # 7 periods on a 6-period day: 6 that day, the last one on the next teaching day.
        self.assertFalse(w2.over)
        self.assertEqual(w2.entries[0]["periods"], 6)
        self.assertTrue(w2.entries[0]["continued"])
        self.assertEqual(tt.by_date()[D(2026, 3, 24)].entries[0]["periods"], 1)
        self.assertFalse(tt.runs_late)

    def test_open_saturday_and_mid_week_start(self):
        # 2nd Saturday of the month is open (4 periods). Start on a Wednesday.
        for day in range(1, 6):
            self.row(self.w1, day, f"D{day}")
        tt = services.timetable_for(self.v1, D(2026, 7, 8))
        dates = [d.date for d in tt.days]
        self.assertEqual(dates, [D(2026, 7, 8), D(2026, 7, 9), D(2026, 7, 10), D(2026, 7, 11), D(2026, 7, 13)])
        self.assertEqual(tt.by_date()[D(2026, 7, 11)].available, 4)

    def test_day_status_and_month_grid(self):
        self.assertFalse(services.day_status(D(2026, 3, 15)).open)  # Sunday
        self.assertTrue(services.day_status(D(2026, 3, 14)).open)  # 2nd Saturday
        self.assertFalse(services.day_status(D(2026, 3, 21)).open)  # 3rd Saturday
        self.row(self.w1, 1, "First")
        tt = services.timetable_for(self.v1, D(2026, 3, 2))
        cells = services.month_grid(2026, 3, tt)
        self.assertEqual(len(cells) % 7, 0)
        self.assertEqual(cells[0]["date"].weekday(), 0)
        first = next(c for c in cells if c["date"] == D(2026, 3, 2))
        self.assertEqual([r.topic for r in first["rows"]], ["First"])
        self.assertTrue(next(c for c in cells if c["date"] == D(2026, 3, 1))["closed"])

    def test_runs_late(self):
        self.row(self.w2, 5, "Last")
        batch = Batch.objects.create(code="B2", course_version=self.v1, start_date=D(2026, 3, 2),
                                     end_date=D(2026, 3, 6))
        self.assertTrue(services.timetable(batch).runs_late)
