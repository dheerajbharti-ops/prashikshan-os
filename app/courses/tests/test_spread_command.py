"""`spread_topic_days`: a week's topics given their days in place, and a data pack that already
has those days loading over the old layout without making new rows."""
import copy
import datetime
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from accounts.models import AuditEvent
from accounts.testing import make_user
from capacity import dashboard as dash
from capacity import services as svc
from capacity.models import Assignment, Batch
from courses.dayspread import SPREAD_NOTE, number_orders, spread_days, start_day_caps
from courses.models import CatalogueGroup, CatalogueTopic, Course, TopicRow
from courses.services import timetable
from ingest.datapack import apply_data_pack
from org.models import SiteSettings

PATTERN = {"mon": 8, "tue": 8, "wed": 8, "thu": 8, "fri": 8, "sat": 8, "sun": 0}
CLOSED = [{"weekday": "sat", "weeks": [1, 3]}]
MONDAY = datetime.date(2026, 3, 9)  # the 2nd week of the month: Saturday is open

# Week 1: five topics with no weekday (all on day 1) and an exam named for Saturday.
WEEK1 = [("Knife skills", 8), ("Filtration", 6), ("Sauces", 6), ("Baking lab", 10), ("Plating", 4)]
EXAM = ("Week exam", 2)
# Week 2: every topic already names its day; nothing changes there.
WEEK2 = [("Pastry", 1, 6), ("Bread", 1, 2), ("Desserts", 2, 8)]


def row(topic, periods, day, order, detail="[label] Detail"):
    return {"topic": topic, "domain": "SCI", "day": day, "order": order, "periods": [periods, 0, 0, 0],
            "detail": detail}


def old_pack():
    """The pack as built before: every unnamed topic on day 1."""
    week1 = [row(t, p, 1, i) for i, (t, p) in enumerate(WEEK1, start=1)] + [row(EXAM[0], EXAM[1], 6, 1)]
    week2 = [row(t, p, d, o) for (t, d, p), o in zip(WEEK2, (1, 2, 1))]
    existing = [dict(r, periods=[2, 0, 0, 0]) for r in week1[:4]]  # an older version: fewer rows
    return {
        "schema": "training-os-datapack/1",
        "calendar": {"period_minutes": 45, "week_pattern": PATTERN, "closed_day_rules": CLOSED, "holidays": []},
        "domains": [{"code": "SCI", "name": "Science"}],
        "courses": [{"code": "SCI07", "title": "Cooking", "versions": [
            {"label": "Existing", "weeks": [{"number": 1, "rows": existing}]},
            {"label": "Revised", "is_current": True, "weeks": [{"number": 1, "rows": week1},
                                                                {"number": 2, "rows": week2}]},
        ]}],
    }


def new_pack():
    """The same pack with the days spread as the pack builder spreads them."""
    pack = copy.deepcopy(old_pack())
    caps = start_day_caps(PATTERN, CLOSED)
    periods = [p for _, p in WEEK1] + [EXAM[1]]
    days = spread_days([(p, None) for p in periods[:-1]] + [(EXAM[1], 6)], caps)
    orders = number_orders(days)
    slots = {(1, i + 1): (d, o) for i, (d, o) in enumerate(zip(days[:-1], orders[:-1]))}
    for version in pack["courses"][0]["versions"]:
        for r in version["weeks"][0]["rows"]:
            if r["day"] == 1:
                r["day"], r["order"] = slots[(1, r["order"])]
                if r["day"] != 1:
                    r["detail"] += "\n" + SPREAD_NOTE
    return pack


EXPECTED = {"Knife skills": (1, 1), "Filtration": (2, 1), "Sauces": (2, 2), "Baking lab": (3, 1), "Plating": (4, 1),
            "Week exam": (6, 1)}


class SpreadCommandTests(TestCase):
    def setUp(self):
        summary = apply_data_pack(old_pack())
        self.assertFalse(summary.get("errors"), summary)
        self.course = Course.objects.get(code="SCI07")
        self.revised = self.course.versions.get(label="Revised")
        self.ids = {(r.week.version.label, r.topic): r.pk for r in TopicRow.objects.select_related("week__version")}
        self.asha = make_user("asha", display_name="Asha Rao")
        self.ben = make_user("ben", display_name="Ben Ito")
        self.batch = Batch.objects.create(code="SCI07-A", course_version=self.revised, start_date=MONDAY,
                                          end_date=MONDAY + datetime.timedelta(days=13), status="live")
        group = CatalogueGroup.objects.create(name="Kitchen")
        self.cat = CatalogueTopic.objects.create(group=group, key="baking", title="Baking")
        TopicRow.objects.filter(topic="Baking lab").update(catalogue_topic=self.cat)
        for r in TopicRow.objects.filter(week__version=self.revised, week__number=1):
            Assignment.objects.create(batch=self.batch, topic_row=r, main_instructor=self.asha,
                                      standby_instructor=self.ben)

    def run_command(self, *args):
        out = StringIO()
        call_command("spread_topic_days", *args, stdout=out)
        return out.getvalue()

    def layout(self, label="Revised", week=1):
        return {r.topic: (r.day, r.order) for r in TopicRow.objects.filter(week__version__label=label,
                                                                           week__number=week)}

    def test_dry_run_changes_nothing(self):
        before = self.layout()
        out = self.run_command("--dry-run")
        self.assertIn("7 row(s) would change", out)
        self.assertIn(f"row {self.ids[('Revised', 'Filtration')]}: week 1 day 1 order 2 -> day 2 order 1", out)
        self.assertEqual(self.layout(), before)
        self.assertFalse(AuditEvent.objects.filter(action="topic_days.spread").exists())

    def test_spreads_in_place_keeping_ids_links_and_assignments(self):
        out = self.run_command()
        self.assertIn("7 row(s) given days", out)
        self.assertEqual(self.layout(), EXPECTED)
        # The older version moves the same way, so a row keeps one identity across versions.
        self.assertEqual(self.layout("Existing"), {k: v for k, v in EXPECTED.items() if k in
                                                   {"Knife skills", "Filtration", "Sauces", "Baking lab"}})
        self.assertEqual(self.layout(week=2), {"Pastry": (1, 1), "Bread": (1, 2), "Desserts": (2, 1)})
        now = {(r.week.version.label, r.topic): r.pk for r in TopicRow.objects.select_related("week__version")}
        self.assertEqual(now, self.ids)
        self.assertEqual(TopicRow.objects.get(topic="Baking lab", week__version=self.revised).catalogue_topic, self.cat)
        self.assertEqual(Assignment.objects.filter(batch=self.batch, main_instructor=self.asha,
                                                   standby_instructor=self.ben).count(), 6)
        stocks = TopicRow.objects.get(pk=self.ids[("Revised", "Filtration")])
        self.assertTrue(stocks.detail.endswith("\n" + SPREAD_NOTE))
        self.assertNotIn(SPREAD_NOTE, TopicRow.objects.get(pk=self.ids[("Revised", "Knife skills")]).detail)
        events = AuditEvent.objects.filter(action="topic_days.spread")
        self.assertEqual(events.count(), 2)  # one per version
        ev = events.get(entity_id=str(self.revised.pk))
        self.assertEqual(ev.before[str(stocks.pk)], [1, 2])
        self.assertEqual(ev.after[str(stocks.pk)], [2, 1])

    def test_a_second_run_changes_nothing(self):
        self.run_command()
        after = self.layout()
        out = self.run_command()
        self.assertIn("0 row(s) given days", out)
        self.assertEqual(self.layout(), after)

    def test_only_the_named_course(self):
        Course.objects.create(code="OTHER", title="Other")
        self.assertIn("0 row(s) would change", self.run_command("--course", "OTHER", "--dry-run"))
        self.assertIn("7 row(s) would change", self.run_command("--course", "SCI07", "--dry-run"))

    def test_the_week_is_no_longer_over_full(self):
        self.run_command()
        site = SiteSettings.get()
        slots = svc.gather_slots([self.batch], site)
        course_of, colours, _ = dash.course_maps([self.batch])
        for offset in range(6):
            day = MONDAY + datetime.timedelta(days=offset)
            card = dash.day_card(slots, day, {}, course_of, colours, {}, budget=8)
            self.assertEqual(card["counts"]["over_day"], [], day)
        tt = timetable(self.batch, site)
        self.assertEqual([r.topic for r in tt.by_date()[MONDAY].rows], ["Knife skills"])
        self.assertEqual(tt.by_date()[MONDAY + datetime.timedelta(days=1)].periods, 8)

    def test_a_pack_with_the_new_days_then_changes_nothing(self):
        self.run_command()
        before = {r.pk: (r.day, r.order, r.detail) for r in TopicRow.objects.all()}
        summary = apply_data_pack(new_pack())
        self.assertFalse(summary.get("errors"), summary)
        self.assertEqual(summary["sections"]["courses"].get("changed", 0), 0, summary)
        self.assertEqual(summary["sections"]["courses"].get("new", 0), 0, summary)
        self.assertEqual({r.pk: (r.day, r.order, r.detail) for r in TopicRow.objects.all()}, before)
        self.assertEqual(TopicRow.objects.get(topic="Baking lab", week__version=self.revised).catalogue_topic, self.cat)


class PackReloadTests(TestCase):
    """Without the command, a pack whose days changed moves the rows instead of adding new ones."""

    def test_rows_are_moved_not_recreated(self):
        apply_data_pack(old_pack())
        ids = {(r.week.version.label, r.topic): r.pk for r in TopicRow.objects.select_related("week__version")}
        summary = apply_data_pack(new_pack())
        self.assertFalse(summary.get("errors"), summary)
        now = {(r.week.version.label, r.topic): r.pk for r in TopicRow.objects.select_related("week__version")}
        self.assertEqual(now, ids)
        got = {r.topic: (r.day, r.order) for r in TopicRow.objects.filter(week__version__label="Revised",
                                                                          week__number=1)}
        self.assertEqual(got, EXPECTED)
        # Loading it again changes nothing.
        again = apply_data_pack(new_pack())
        self.assertEqual(again["sections"]["courses"].get("changed", 0), 0, again)

    def test_a_place_held_by_another_topic_is_matched_on_place_as_before(self):
        apply_data_pack(old_pack())
        pack = old_pack()
        rows = pack["courses"][0]["versions"][1]["weeks"][0]["rows"]
        rows[0]["topic"], rows[1]["topic"] = "Knife skills, revised", "Knife skills"  # moved onto a held place
        apply_data_pack(pack)
        week = {r.order: r.topic for r in TopicRow.objects.filter(week__version__label="Revised", week__number=1,
                                                                  day=1)}
        self.assertEqual(week[1], "Knife skills, revised")
        self.assertEqual(week[2], "Knife skills")
