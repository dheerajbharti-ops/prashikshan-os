"""Pure rules: calendar budget, load and the five checks. No database."""
import datetime
from unittest import TestCase

from capacity import services as svc

D = datetime.date
PATTERN = {"mon": 8, "tue": 8, "wed": 8, "thu": 8, "fri": 8, "sat": 4, "sun": 0}
WEEK = D(2026, 3, 2)  # a Monday


def slot(row_id, main=None, standby=None, week=WEEK, periods=6, domain=1, batch="A", parent=None):
    return svc.Slot(batch_id=1 if batch == "A" else 2, batch_code=batch, row_id=row_id, topic=f"Topic {row_id}",
                    domain_id=domain, week=week, date=week, periods=periods, main_id=main, standby_id=standby,
                    domain_parent_id=parent)


def prof(uid, qualified=(1,), max_periods=30, prep=0, admin=0, name=None):
    return svc.Profile(uid, name or f"User {uid}", max_periods, prep, admin, set(qualified))


class CalendarTests(TestCase):
    def test_row_placement_follows_the_course_timetable(self):
        # A batch starting on a Wednesday: week 1 is the seven days from that Wednesday, as on
        # the course timetable; the row counts in the calendar week that holds its date.
        start = D(2026, 3, 4)
        self.assertEqual(svc.row_date(start, 1, 1), D(2026, 3, 4))
        self.assertEqual(svc.row_date(start, 2, 5), D(2026, 3, 15))
        self.assertEqual(svc.row_week(start, 1), D(2026, 3, 2))
        self.assertEqual(svc.row_week(start, 3, 1), D(2026, 3, 16))

    def test_holidays_move_a_row_to_the_next_teaching_day_of_its_week(self):
        holiday = D(2026, 3, 3)
        weekdays = lambda d: d.weekday() < 5 and d != holiday  # noqa: E731
        self.assertEqual(svc.place_row(WEEK, 1, 1, weekdays), (D(2026, 3, 2), True))
        self.assertEqual(svc.place_row(WEEK, 1, 2, weekdays), (D(2026, 3, 4), True))
        self.assertEqual(svc.place_row(WEEK, 1, 4, weekdays), (D(2026, 3, 6), True))
        # Only four teaching days that week: day 5 has none left and is marked not placed.
        self.assertEqual(svc.place_row(WEEK, 1, 5, weekdays), (D(2026, 3, 6), False))

    def test_contact_by_day_counts_main_only(self):
        slots = [slot(1, main=7, periods=4), slot(2, main=7, standby=8, periods=2), slot(3, periods=5)]
        self.assertEqual(svc.contact_by_day(slots), {(7, WEEK): 6})

    def test_full_week_budget(self):
        self.assertEqual(svc.week_budget(WEEK, PATTERN), 44)

    def test_saturday_closed_in_chosen_weeks(self):
        rules = [{"weekday": "sat", "weeks": [1, 3]}]
        self.assertTrue(svc.is_closed_by_rule(D(2026, 3, 7), rules))  # 1st Saturday
        self.assertFalse(svc.is_closed_by_rule(D(2026, 3, 14), rules))  # 2nd Saturday
        self.assertEqual(svc.week_budget(WEEK, PATTERN, rules), 40)  # week of the 1st Saturday
        self.assertEqual(svc.week_budget(D(2026, 3, 9), PATTERN, rules), 44)

    def test_rule_without_weeks_closes_every_week(self):
        self.assertEqual(svc.week_budget(WEEK, PATTERN, [{"weekday": "saturday"}]), 40)

    def test_holidays_remove_their_periods(self):
        self.assertEqual(svc.week_budget(WEEK, PATTERN, [], {D(2026, 3, 3), D(2026, 3, 4)}), 28)

    def test_holiday_on_closed_day_is_not_counted_twice(self):
        rules = [{"weekday": "sat"}]
        self.assertEqual(svc.week_budget(WEEK, PATTERN, rules, {D(2026, 3, 7)}), 40)

    def test_bad_pattern_values_count_as_zero(self):
        self.assertEqual(svc.week_budget(WEEK, {"mon": "x", "tue": -3, "wed": 2}), 2)


class MultiDayRowTests(TestCase):
    def test_periods_count_on_the_days_and_weeks_they_fall_in(self):
        # A row from Friday to the next Monday: 8 + 8 + 4 periods, two calendar weeks.
        fri, sat, mon = D(2026, 3, 6), D(2026, 3, 7), D(2026, 3, 9)
        s = svc.Slot(batch_id=1, batch_code="A", row_id=1, topic="Lab", domain_id=1, week=WEEK, date=fri,
                     periods=20, main_id=7, shares=((fri, 8), (sat, 8), (mon, 4)))
        self.assertEqual(svc.contact_by_day([s]), {(7, fri): 8, (7, sat): 8, (7, mon): 4})
        self.assertEqual(svc.contact_by_week([s]), {(7, WEEK): 16, (7, mon): 4})
        self.assertEqual((s.periods_on(sat), s.periods_on(mon + datetime.timedelta(days=1))), (8, 0))
        self.assertEqual(s.periods_in_week(mon), 4)
        self.assertEqual(s.weeks, {WEEK, mon})

    def test_a_slot_without_shares_is_all_on_its_date(self):
        s = slot(1, main=7, periods=6)
        self.assertEqual(s.day_shares, ((WEEK, 6),))
        self.assertEqual(svc.contact_by_week([s]), {(7, WEEK): 6})


class LoadTests(TestCase):
    def test_real_load_formula(self):
        self.assertEqual(svc.real_load(20, 25, 4), 29)
        self.assertEqual(svc.real_load(0, 25, 4), 4)
        self.assertEqual(svc.real_load(3, 10, 0), 3.3)

    def test_levels_use_thresholds(self):
        self.assertEqual(svc.load_level(25, 30, 85, 100), svc.OK)  # 83%
        self.assertEqual(svc.load_level(27, 30, 85, 100), svc.HIGH)  # 90%
        self.assertEqual(svc.load_level(30, 30, 85, 100), svc.HIGH)  # exactly full is not over
        self.assertEqual(svc.load_level(31, 30, 85, 100), svc.OVER)
        self.assertEqual(svc.load_level(1, 0, 85, 100), svc.OVER)

    def test_contact_only_counts_main_rows(self):
        slots = [slot(1, main=7, standby=8, periods=4), slot(2, main=7, periods=3), slot(3, main=8, standby=7)]
        self.assertEqual(svc.contact_by_week(slots), {(7, WEEK): 7, (8, WEEK): 6})

    def test_load_adds_up_across_overlapping_batches(self):
        slots = [slot(1, main=7, periods=10, batch="A"), slot(2, main=7, periods=12, batch="B"),
                 slot(3, main=7, periods=9, batch="B", week=WEEK + datetime.timedelta(weeks=1))]
        loads = svc.loads_for_week({7: prof(7, prep=50, admin=2)}, slots, WEEK, 85, 100)
        wl = loads[7]
        self.assertEqual((wl.contact, wl.prep, wl.admin, wl.load), (22, 11, 2, 35))
        self.assertEqual((wl.level, wl.word, wl.bar_pct), (svc.OVER, "Over", 100))


class CheckTests(TestCase):
    def setUp(self):
        self.profiles = {7: prof(7), 8: prof(8), 9: prof(9, qualified=(2,))}

    def kinds(self, issues):
        return [(i.level, i.kind) for i in issues]

    def run_checks(self, slots, absences=()):
        return svc.run_checks(slots, self.profiles, list(absences), 85, 100)

    def test_clean_row_has_no_issues(self):
        self.assertEqual(self.run_checks([slot(1, main=7, standby=8)]), [])

    def test_unassigned_is_red(self):
        self.assertEqual(self.kinds(self.run_checks([slot(1)])), [(svc.RED, "unassigned")])

    def test_no_standby_is_amber(self):
        self.assertEqual(self.kinds(self.run_checks([slot(1, main=7)])), [(svc.AMBER, "no_standby")])

    def test_standby_same_as_main_is_flagged_and_rejected(self):
        self.assertEqual(self.kinds(self.run_checks([slot(1, main=7, standby=7)])), [(svc.AMBER, "same_standby")])
        self.assertIn("different person", svc.validate_pair(7, 7))
        self.assertEqual(svc.validate_pair(7, 8), "")
        self.assertEqual(svc.validate_pair(None, None), "")

    def test_overload_amber_and_red(self):
        high = self.run_checks([slot(1, main=7, standby=8, periods=27)])
        self.assertEqual(self.kinds(high), [(svc.AMBER, "overload")])
        self.assertIn("90%", high[0].message)
        over = self.run_checks([slot(1, main=7, standby=8, periods=20), slot(2, main=7, standby=8, periods=12,
                                                                          batch="B")])
        self.assertEqual(self.kinds(over), [(svc.RED, "overload")])

    def test_main_away_with_free_standby_is_amber(self):
        away = [svc.Absence(7, WEEK, WEEK + datetime.timedelta(days=4))]
        issues = self.run_checks([slot(1, main=7, standby=8)], away)
        self.assertEqual(self.kinds(issues), [(svc.AMBER, "away")])
        self.assertIn("use the standby", issues[0].message)

    def test_both_away_is_red(self):
        away = [svc.Absence(7, WEEK, WEEK), svc.Absence(8, WEEK + datetime.timedelta(days=5), WEEK + datetime.timedelta(days=9))]
        self.assertEqual(self.kinds(self.run_checks([slot(1, main=7, standby=8)], away)), [(svc.RED, "both_away")])

    def test_main_away_without_standby_is_red(self):
        away = [svc.Absence(7, WEEK, WEEK)]
        kinds = self.kinds(self.run_checks([slot(1, main=7)], away))
        self.assertEqual(kinds, [(svc.RED, "both_away"), (svc.AMBER, "no_standby")])

    def test_partial_week_overlap_counts_as_away(self):
        # Leave from the previous Friday to this Monday touches this week.
        away = [svc.Absence(7, WEEK - datetime.timedelta(days=3), WEEK)]
        self.assertEqual(self.kinds(self.run_checks([slot(1, main=7, standby=8)], away)), [(svc.AMBER, "away")])
        # Leave that ends the Sunday before does not.
        before = [svc.Absence(7, WEEK - datetime.timedelta(days=7), WEEK - datetime.timedelta(days=1))]
        self.assertEqual(self.run_checks([slot(1, main=7, standby=8)], before), [])

    def test_cross_domain_cover_is_amber(self):
        issues = self.run_checks([slot(1, main=9, standby=8)])
        self.assertEqual(self.kinds(issues), [(svc.AMBER, "cross_domain")])
        self.assertIn("(main)", issues[0].message)
        self.assertEqual(self.kinds(self.run_checks([slot(1, main=7, standby=9)])), [(svc.AMBER, "cross_domain")])

    def test_qualified_in_parent_domain_counts(self):
        issues = self.run_checks([slot(1, main=7, standby=8, domain=5, parent=1)])
        self.assertEqual(issues, [])

    def test_worst_first(self):
        issues = self.run_checks([slot(1, main=7), slot(2), slot(3, main=9, standby=8)])
        self.assertEqual(issues[0].kind, "unassigned")
        self.assertTrue(all(i.level == svc.AMBER for i in issues[1:]))
        self.assertEqual(svc.count_levels(issues), {svc.RED: 1, svc.AMBER: 2})


class CoverageTests(TestCase):
    def test_periods_by_domain_and_sub_domain(self):
        slots = [slot(1, periods=4, domain=1), slot(2, periods=6, domain=5), slot(3, periods=2, domain=2)]
        tops = {1: (1, None), 5: (1, 5), 2: (2, None)}
        result = svc.coverage(slots, lambda s: tops[s.domain_id])
        self.assertEqual(result[1]["periods"], 10)
        self.assertEqual(dict(result[1]["subs"]), {5: 6})
        self.assertEqual(result[2]["periods"], 2)
        self.assertEqual(svc.periods_to_hours(9, 40), 6)


class LifecycleAndExportTests(TestCase):
    def test_allowed_moves_only(self):
        self.assertEqual(svc.allowed_moves("draft"), [("pending_approval", "submit")])
        self.assertEqual({k for _, k in svc.allowed_moves("pending_approval")}, {"approve", "return"})
        self.assertEqual(svc.allowed_moves("live"), [("closed", "close")])
        self.assertEqual(svc.allowed_moves("closed"), [])
        self.assertFalse(svc.can_move("draft", "live"))
        self.assertFalse(svc.can_move("closed", "live"))

    def test_default_names_from_code(self):
        self.assertEqual(svc.default_names(" SCI 101/A "), {
            "external_group": "batch-sci-101-a", "vault_collection": "Batch SCI 101/A",
            "chat_channel": "batch-sci-101-a"})

    def test_export_rows(self):
        names = svc.default_names("ART-1")
        members = [{"username": "kiran", "display_name": "Kiran Das", "external_id": "S1"},
                   {"username": "=cmd", "display_name": "+x", "external_id": "@y"}]
        self.assertEqual(svc.export_rows("directory", names, members), [
            ["group", "username", "display_name"], ["batch-art-1", "kiran", "Kiran Das"],
            ["batch-art-1", "'=cmd", "'+x"]])
        vault = svc.export_rows("vault", names, members)
        self.assertEqual(vault[0], ["collection", "username", "display_name", "external_id"])
        self.assertEqual(vault[1], ["Batch ART-1", "kiran", "Kiran Das", "S1"])
        self.assertEqual(vault[2][3], "'@y")
        self.assertEqual(svc.export_rows("chat", names, members[:1])[1], ["batch-art-1", "kiran", "Kiran Das"])
