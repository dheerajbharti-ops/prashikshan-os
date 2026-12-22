"""Giving a week's topics their days, in place (rows keep their ids, links and assignments).

    plan = plan_course(course, site)      # [Move]: which rows go to which (day, order)
    apply_moves(plan)                     # two-phase update in one transaction
    reslot_week(week, wanted)             # the data-pack loader: match rows by topic first

A row's identity on a version is (week, day, order). Changing a day therefore never deletes and
re-creates a row: the row is updated where it stands, so catalogue links, framework links and
teaching assignments (which point at the row's id) stay with it.
"""
from collections import defaultdict
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from .dayspread import SPREAD_NOTE, number_orders, spread_days, start_day_caps
from .models import TopicRow

TEMP_ORDER = 1000  # out of the way of real orders (1 to 99) during the first phase


@dataclass
class Move:
    row: TopicRow
    day: int
    order: int
    note: bool = False  # add the "Day spread automatically" line to the detail

    @property
    def before(self):
        return [self.row.day, self.row.order]

    @property
    def after(self):
        return [self.day, self.order]


def eligible(rows):
    """A week whose topics were all put on its first day: two or more rows on day 1 and none on
    day 2. Rows on later days (an exam on day 6, say) keep their day."""
    days = [r.day for r in rows]
    return days.count(1) >= 2 and 2 not in days


def week_plan(rows, caps):
    """{(day, order): (day, order)} for one week's rows in (day, order) order: day-1 rows are
    spread by `spread_days`, the others keep their day. Empty when the week is not eligible."""
    if not eligible(rows):
        return {}
    days = spread_days([(r.total_periods, None if r.day == 1 else r.day) for r in rows], caps)
    orders = number_orders(days)
    return {(r.day, r.order): (d, o) for r, d, o in zip(rows, days, orders)}


def plan_course(course, site):
    """(moves, problems) for every version of a course.

    For each week the days are worked out once, on the version that holds the most rows in it
    (the full syllabus version, which keeps even removed rows; ties go to the current version),
    with the site's week pattern and closed-day rules. The same (day, order) change is then made
    on every version, so a row keeps one identity across versions (data packs and training-plan
    changes match rows on it). A version whose week holds a row the plan does not know is left
    alone and reported."""
    caps = start_day_caps(site.week_pattern, site.closed_day_rules)
    if not caps:
        return [], []
    grouped = defaultdict(list)
    rows = (TopicRow.objects.filter(week__version__course=course).select_related("week__version")
            .order_by("week__version__label", "week__number", "day", "order"))
    for r in rows:
        grouped[(r.week.version, r.week.number)].append(r)
    plans = {}
    for number in sorted({n for _, n in grouped}):
        candidates = [(v, week_rows) for (v, n), week_rows in grouped.items() if n == number]
        _, ref_rows = max(candidates, key=lambda c: (len(c[1]), c[0].is_current, -c[0].pk))
        plan = week_plan(ref_rows, caps)
        if any(k != v for k, v in plan.items()):
            plans[number] = plan
    moves, problems = [], []
    for (version, number), week_rows in grouped.items():
        plan = plans.get(number)
        if not plan:
            continue
        unknown = [r for r in week_rows if (r.day, r.order) not in plan]
        if unknown:
            problems.append(f"{course.code} {version.label} week {number}: {len(unknown)} row(s) not in the "
                            f"fullest version's week; left as they are.")
            continue
        for r in week_rows:
            day, order = plan[(r.day, r.order)]
            if (day, order) != (r.day, r.order):
                moves.append(Move(r, day, order, note=day != 1 and r.day == 1))
    return moves, problems


def _with_note(detail):
    detail = detail or ""
    if SPREAD_NOTE in detail.splitlines():
        return detail
    return f"{detail}\n{SPREAD_NOTE}" if detail else SPREAD_NOTE


@transaction.atomic
def apply_moves(moves):
    """Update rows' (day, order) in place, in two phases so the unique (week, day, order) rule
    holds at every step: first every moving row to a temporary order, then to its place."""
    now = timezone.now()
    for i, m in enumerate(moves):
        TopicRow.objects.filter(pk=m.row.pk).update(order=TEMP_ORDER + i, updated_at=now)
    for m in moves:
        values = {"day": m.day, "order": m.order, "updated_at": now}
        if m.note:
            values["detail"] = _with_note(m.row.detail)
        TopicRow.objects.filter(pk=m.row.pk).update(**values)
    return len(moves)


def _norm(text):
    return " ".join((text or "").lower().split())


def reslot_week(week, wanted):
    """Before a data pack's rows are matched on (week, day, order): move rows of `week` whose
    topic the pack puts in another place there, keeping their ids. `wanted` is
    [(day, order, topic)] from the pack. Only topics that appear once on both sides move, and
    only when every place they move to is free or being vacated by another moving row; otherwise
    nothing moves and the rows are matched on their place as before. Returns the rows moved."""
    pack_count = defaultdict(int)
    for _, _, topic in wanted:
        pack_count[_norm(topic)] += 1
    rows = list(week.rows.all())
    by_topic = defaultdict(list)
    for r in rows:
        by_topic[_norm(r.topic)].append(r)
    moves = []
    for day, order, topic in wanted:
        key = _norm(topic)
        if pack_count[key] != 1 or len(by_topic.get(key, [])) != 1:
            continue
        r = by_topic[key][0]
        if (r.day, r.order) != (day, order):
            moves.append(Move(r, day, order))
    if not moves:
        return 0
    moving = {m.row.pk for m in moves}
    held = {(r.day, r.order): r.pk for r in rows if r.pk not in moving}
    if any((m.day, m.order) in held for m in moves) or len({(m.day, m.order) for m in moves}) != len(moves):
        return 0
    return apply_moves(moves)
