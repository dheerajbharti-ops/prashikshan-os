"""The pure day rules: spreading a week's topics over its days and laying periods on days."""
from unittest import TestCase

from courses.dayspread import lay_week, number_orders, spread_days, start_day_caps

PATTERN = {"mon": 8, "tue": 10, "wed": 8, "thu": 10, "fri": 8, "sat": 8, "sun": 0}
SOME_SATURDAYS = [{"weekday": "sat", "weeks": [1, 3]}]


class StartDayTests(TestCase):
    def test_working_days_in_week_order(self):
        self.assertEqual(start_day_caps(PATTERN), [8, 10, 8, 10, 8, 8])

    def test_closed_days_are_not_start_days(self):
        # Saturday is closed in some weeks of the month: no row starts there.
        self.assertEqual(start_day_caps(PATTERN, SOME_SATURDAYS), [8, 10, 8, 10, 8])
        # A weekday closed every week, and a weekday without periods, are not working days.
        self.assertEqual(start_day_caps(PATTERN, [{"weekday": "wed", "weeks": []}]), [8, 10, 10, 8, 8])
        self.assertEqual(start_day_caps({"mon": 6, "tue": 0, "wed": "x"}), [6])


class SpreadTests(TestCase):
    caps = [8, 10, 8, 10, 8]

    def test_fills_each_day_in_turn(self):
        rows = [(4, None), (4, None), (6, None), (4, None), (10, None), (2, None)]
        # 4+4 fill Monday; 6+4 fill Tuesday; 10 goes on Wednesday (8) and runs into Thursday.
        self.assertEqual(spread_days(rows, self.caps), [1, 1, 2, 2, 3, 4])

    def test_a_row_larger_than_what_is_left_starts_on_that_day(self):
        self.assertEqual(spread_days([(6, None), (30, None), (3, None)], self.caps), [1, 1, 5])

    def test_named_days_are_kept(self):
        rows = [(8, None), (2, 5), (8, None), (1, 1)]
        self.assertEqual(spread_days(rows, self.caps), [1, 5, 2, 1])

    def test_when_every_day_is_full_the_rest_start_on_the_last_day(self):
        self.assertEqual(spread_days([(60, None), (5, None), (0, None)], self.caps), [1, 5, 5])

    def test_rows_without_periods_stay_with_their_neighbours(self):
        self.assertEqual(spread_days([(0, None), (8, None), (0, None), (1, None)], self.caps), [1, 1, 2, 2])

    def test_no_working_days_leaves_day_one(self):
        self.assertEqual(spread_days([(4, None), (4, 3)], []), [1, 3])

    def test_orders_count_within_each_day(self):
        self.assertEqual(number_orders([1, 1, 2, 1, 2, 6]), [1, 2, 1, 3, 2, 1])


class LayWeekTests(TestCase):
    def test_a_row_fits_on_its_day(self):
        self.assertEqual(lay_week([("a", 1, 3), ("b", 1, 5), ("c", 2, 4)], [8, 8]),
                         {"a": [(0, 3)], "b": [(0, 5)], "c": [(1, 4)]})

    def test_a_long_row_runs_on_over_the_following_days(self):
        laid = lay_week([("x", 1, 2), ("lab", 1, 49)], [8, 10, 8, 10, 8, 8])
        self.assertEqual(laid["lab"], [(0, 6), (1, 10), (2, 8), (3, 10), (4, 8), (5, 7)])

    def test_rows_keep_their_own_day_first(self):
        # The lab spills into what Tuesday's own topic leaves.
        laid = lay_week([("lab", 1, 12), ("tue", 2, 6)], [8, 8, 8])
        self.assertEqual(laid, {"lab": [(0, 8), (1, 2), (2, 2)], "tue": [(1, 6)]})

    def test_what_does_not_fit_stays_on_the_last_day(self):
        laid = lay_week([("a", 1, 20), ("b", 2, 5)], [8, 8])
        self.assertEqual(laid, {"a": [(0, 8), (1, 12)], "b": [(1, 5)]})

    def test_rows_without_periods_and_unplaced_rows(self):
        laid = lay_week([("zero", 1, 0), ("late", 4, 3)], [8, 8])
        self.assertEqual(laid, {"zero": [(0, 0)]})

    def test_a_full_own_day_sends_the_row_on(self):
        laid = lay_week([("a", 1, 8), ("b", 1, 4)], [8, 8])
        self.assertEqual(laid["b"], [(1, 4)])

    def test_a_spread_week_has_no_over_full_day(self):
        caps = start_day_caps(PATTERN, SOME_SATURDAYS)
        periods = [4, 4, 6, 4, 10, 2, 3, 5]
        days = spread_days([(p, None) for p in periods], caps)
        laid = lay_week([(i, d, p) for i, (d, p) in enumerate(zip(days, periods))], caps)
        per_day = [0] * len(caps)
        for parts in laid.values():
            for i, p in parts:
                per_day[i] += p
        self.assertTrue(all(p <= c for p, c in zip(per_day, caps)))
        self.assertEqual(sum(per_day), sum(periods))
