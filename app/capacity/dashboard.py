"""Dashboard: classes today, planned commitment over the year, and planned load by course and
by domain.

Everything here is planned: a class is a syllabus row placed on a date by the course timetable's
rule (`services.place_row`); nothing records what was taught. Loads come from the same
`Snapshot` and thresholds as Capacity (teaching, preparation and admin, assigned duties), so a
load here is the load there. The unit is the period.

Who sees what is decided here, on the server: Super Admin, supervisors and coordinators see
everyone; an instructor sees only their own classes, commitment and load (their standby's name
on their own classes included). Students never reach this module's screens.

Pure builders first (plain data in, plain dicts out; tested directly), then `build()`, which
reads the database with a fixed number of queries whatever the number of people.
"""
import calendar
import datetime
from collections import defaultdict
from dataclasses import dataclass, replace

from . import services as svc

ONE_DAY = datetime.timedelta(days=1)
STEPS = 4  # heat steps 1 to 4 are quarters of capacity; above it is "over"
COURSE_COLOURS = 8  # --cat-1 .. --cat-8 name a course; every further course is "Other" (--cat-9)
TOP_LOADED = 5  # people listed under the flagged ones in the plain view
STEP_WORDS = {0: "nothing planned", 1: "up to 25%", 2: "26 to 50%", 3: "51 to 75%", 4: "76 to 100%",
              "over": "over capacity"}

# Heatmap geometry (SVG user units). One square per day: weeks are columns, Monday to Sunday rows.
CELL, GAP, LEFT, TOP = 11, 2, 30, 16
PITCH = CELL + GAP


# --- Pure rules ----------------------------------------------------------------------------------


def heat_step(periods, capacity):
    """0 when nothing is planned; 1 to 4 for each quarter of capacity used; "over" above
    capacity, or for anything planned on a day with no capacity (a holiday, a closed day,
    everyone away)."""
    if periods <= 0:
        return 0
    if capacity <= 0 or periods > capacity:
        return "over"
    return max(1, min(STEPS, -(-periods * STEPS // capacity)))


def matrix_step(periods):
    """Shade of one instructor x domain cell (planned periods in a week): 0, 1-2, 3-4, 5-7, 8+."""
    if periods <= 0:
        return 0
    if periods <= 2:
        return 1
    if periods <= 4:
        return 2
    if periods <= 7:
        return 3
    return 4


def top_domain(slot):
    return slot.domain_parent_id or slot.domain_id


def away_by_day(absences, first, last, people=None):
    """{date: {user_id: label}} for every away day between first and last."""
    out = defaultdict(dict)
    for a in absences:
        if people is not None and a.user_id not in people:
            continue
        day, end = max(a.start, first), min(a.end, last)
        while day <= end:
            out[day][a.user_id] = a.label
            day += ONE_DAY
    return out


def slot_matches(slot, course_of, course_id=None, domain_id=None):
    """The one filter of the page: a course, or a domain (top-level or sub-domain), or none."""
    if course_id:
        return course_of.get(slot.batch_id, (None,))[0] == course_id
    if domain_id:
        return domain_id in slot.domain_ids
    return True


def month_bounds(day):
    first = day.replace(day=1)
    return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])


def shift_month(first, months):
    index = first.year * 12 + first.month - 1 + months
    return datetime.date(index // 12, index % 12 + 1, 1)


@dataclass
class Cell:
    """One day of the commitment heatmap."""

    date: datetime.date
    periods: int = 0
    capacity: int = 0
    holiday: str = ""
    away: int = 0
    off_day: int = 0  # periods planned on a day without teaching (holiday or closed day)
    today: datetime.date = None
    x: int = 0
    y: int = 0

    @property
    def step(self):
        return heat_step(self.periods, self.capacity)

    @property
    def pct(self):
        return svc.load_pct(self.periods, self.capacity) if self.periods else 0

    @property
    def css(self):
        names = [f"heat-{self.step}"]
        if self.holiday and not self.periods:
            names.append("is-holiday")
        if self.today and self.date > self.today:
            names.append("is-future")
        if self.today and self.date == self.today:
            names.append("is-today")
        return " ".join(names)

    @property
    def words(self):
        if not self.periods and not self.capacity:
            return self.holiday or "no teaching"
        return STEP_WORDS[self.step]

    @property
    def title(self):
        text = f"{self.date:%a %d %b}: {self.periods} of {self.capacity} planned periods ({self.words})"
        if self.holiday:
            text += f". Holiday: {self.holiday}"
        if self.off_day:
            text += f". {self.off_day} planned on a day without teaching"
        if self.away:
            text += f". {self.away} away"
        return text


def heat_cells(first, last, contact_day, people, budget_of, away, holidays, off_day, today=None):
    """One Cell per date from `first` to `last` for the people counted.

    `contact_day` is {(user_id, date): periods} (main only, as Capacity counts load);
    `budget_of(date)` the periods one person can teach that day (0 on a holiday or closed day);
    `away` {date: {user_id: label}}; `holidays` {date: name}; `off_day` {(user_id, date): periods}
    planned on a day without teaching. Capacity is per person present: a person away that day
    adds nothing, so the square shows the team's average share of what was there to give.
    """
    planned, off = defaultdict(int), defaultdict(int)
    for (uid, day), periods in contact_day.items():
        if uid in people:
            planned[day] += periods
    for (uid, day), periods in off_day.items():
        if uid in people:
            off[day] += periods
    origin = svc.week_start(first)
    cells = []
    day = first
    while day <= last:
        gone = sum(1 for uid in away.get(day, {}) if uid in people)
        col = (day - origin).days // 7
        cells.append(Cell(
            date=day, periods=planned.get(day, 0), capacity=budget_of(day) * max(len(people) - gone, 0),
            holiday=holidays.get(day, ""), away=gone, off_day=off.get(day, 0), today=today,
            x=LEFT + col * PITCH, y=TOP + day.weekday() * PITCH,
        ))
        day += ONE_DAY
    return cells


def month_labels(cells):
    """[(x, "Jan"), ...] at the column holding the 1st of each month."""
    return [(c.x, f"{c.date:%b}") for c in cells if c.date.day == 1]


def month_summary(cells, first, last):
    inside = [c for c in cells if first <= c.date <= last]
    periods = sum(c.periods for c in inside)
    capacity = sum(c.capacity for c in inside)
    return {
        "first": first, "last": last, "periods": periods, "capacity": capacity,
        "pct": svc.load_pct(periods, capacity) if periods else 0,
        "days": sum(1 for c in inside if c.periods), "off_day": sum(c.off_day for c in inside),
        "holidays": sum(1 for c in inside if c.holiday),
    }


def day_card(slots, day, names, course_of, colours, away, holiday="", budget=None, today=None):
    """The classes planned on one day, grouped by course; courses with a gap come first.

    Each class: topic, batch, periods, main and standby names and its flags: no standby (none,
    or the same person as main), nobody assigned, main away that day, and planned on a day
    without teaching. `counts` is the line under the card's title.

    A syllabus row with no periods in any column is not a class: it is left out of the list and
    counted as "no periods set" (a gap in the syllabus to fill in). With the day's teaching
    periods (`budget`), `over_day` says when more is planned on one batch than the day holds,
    which is what a syllabus that puts a whole week's topics on its first day looks like.

    A row whose periods run over several days (more than its day holds) shows on each of them
    with that day's share: `periods` is the share, `total` the row's whole count.
    """
    gone = away.get(day, {})
    groups = {}
    mains = set()
    counts = {"classes": 0, "no_standby": 0, "unassigned": 0, "away": 0, "off_day": 0, "periods": 0,
              "no_periods": 0, "over_day": []}
    per_batch = defaultdict(int)
    for s in slots:
        if not any(d == day for d, _ in s.day_shares):
            continue
        if not s.periods:
            counts["no_periods"] += 1
            continue
        share = s.periods_on(day)
        per_batch[s.batch_code] += share
        course_id, title = course_of.get(s.batch_id, (None, ""))
        group = groups.setdefault(course_id, {"course": title, "colour": colours.get(course_id, 9), "classes": [],
                                              "gaps": 0})
        no_standby = bool(s.main_id) and (not s.standby_id or s.standby_id == s.main_id)
        entry = {
            "batch_code": s.batch_code, "topic": s.topic, "periods": share, "total": s.periods,
            "main": names.get(s.main_id, "") if s.main_id else "", "main_id": s.main_id,
            "standby": names.get(s.standby_id, "") if s.standby_id and s.standby_id != s.main_id else "",
            "no_standby": no_standby, "unassigned": not s.main_id,
            "main_away": gone.get(s.main_id, "") if s.main_id else "",
            "off_day": not s.placed,
        }
        group["classes"].append(entry)
        gap = no_standby or entry["unassigned"] or bool(entry["main_away"]) or entry["off_day"]
        group["gaps"] += 1 if gap else 0
        counts["classes"] += 1
        counts["periods"] += share
        counts["no_standby"] += no_standby
        counts["unassigned"] += entry["unassigned"]
        counts["away"] += bool(entry["main_away"])
        counts["off_day"] += entry["off_day"]
        if s.main_id:
            mains.add(s.main_id)
    for group in groups.values():
        group["classes"].sort(key=lambda c: (not (c["unassigned"] or c["no_standby"] or c["main_away"]),
                                             c["batch_code"], c["topic"]))
    ordered = sorted(groups.values(), key=lambda g: (g["gaps"] == 0, g["course"].lower()))
    counts["instructors"] = len(mains)
    if budget is not None:
        counts["over_day"] = [{"batch_code": code, "periods": p, "budget": budget}
                              for code, p in sorted(per_batch.items()) if p > budget]
    return {"date": day, "holiday": holiday, "groups": ordered, "counts": counts,
            "is_today": today is not None and day == today}


def ranked_loads(loads, names, limit=TOP_LOADED):
    """(flagged, others): everyone above the amber threshold, worst first, all of them; then the
    most loaded of the rest, so the plain list never hides an over-loaded person."""
    ranked = sorted(loads.values(), key=lambda w: (-w.pct, names.get(w.user_id, "").lower()))
    flagged = [w for w in ranked if w.level != svc.OK]
    others = [w for w in ranked if w.level == svc.OK and w.contact][:max(limit - len(flagged), 0)]
    return flagged, others


def course_bars(slots, people, loads, course_of, colours, names, month_totals=None, extras=True):
    """Instructor x course stacked bars for one week, in periods: a "Teaching" segment per course,
    then "Preparation and development", "Admin" and "Assigned duties", against the person's capacity (dashed
    mark). Widths are shares of one common scale, so bars compare across people. With a course
    or domain filter on (`extras` False) only that teaching is drawn; the pill keeps the whole load."""
    per = defaultdict(lambda: defaultdict(int))
    for s in slots:
        if s.main_id in people:
            per[s.main_id][course_of.get(s.batch_id, (None, ""))[0]] += s.periods
    rows = [(uid, loads[uid]) for uid in people if uid in loads]
    if not rows:
        return []
    scale = max(max(wl.load, wl.capacity, sum(per[uid].values())) for uid, wl in rows) or 1
    titles = {cid: title for cid, title in course_of.values()}
    out = []
    for uid, wl in sorted(rows, key=lambda r: (-r[1].pct, names.get(r[0], "").lower())):
        segments = []
        for cid, periods in sorted(per[uid].items(), key=lambda kv: (colours.get(kv[0], 9), titles.get(kv[0], ""))):
            title = titles.get(cid, "")
            segments.append({"label": title, "letter": (title[:1] or "?").upper(), "periods": periods,
                             "colour": colours.get(cid, 9), "kind": "teaching", "pct": round(periods * 100 / scale, 2)})
        if extras:
            for label, kind, value in (("Preparation and development", "prep", wl.prep_dev),
                                       ("Admin", "admin", wl.admin), ("Assigned duties", "duties", wl.duties)):
                if value:
                    segments.append({"label": label, "letter": "", "periods": value, "colour": 0, "kind": kind,
                                     "pct": round(value * 100 / scale, 2)})
        out.append({"user_id": uid, "name": names.get(uid, ""), "load": wl, "segments": segments,
                    "contact": sum(per[uid].values()), "mark": round(wl.capacity * 100 / scale, 2),
                    "month": (month_totals or {}).get(uid, 0)})
    return out


def domain_matrix(slots, people, domains, names, order, developing=None):
    """Instructor x top-level domain: planned contact periods in one week, every cell numbered.
    Rows follow `order` (most loaded first); columns are the domains with any periods, or that
    someone is developing towards. `developing` is {(user_id, top_domain_id)}: those cells are
    marked "in development" (an outline and the words)."""
    developing = {k for k in (developing or ()) if k[0] in people}
    cells = defaultdict(int)
    for s in slots:
        if s.main_id in people:
            cells[(s.main_id, top_domain(s))] += s.periods
    columns = sorted({d for (_, d) in cells} | {d for (_, d) in developing}, key=lambda d: domains.get(d, ""))
    rows = []
    for uid in order:
        values = [{"periods": cells.get((uid, d), 0), "step": matrix_step(cells.get((uid, d), 0)),
                   "developing": (uid, d) in developing} for d in columns]
        rows.append({"user_id": uid, "name": names.get(uid, ""), "cells": values,
                     "total": sum(v["periods"] for v in values)})
    return {"columns": [{"id": d, "name": domains.get(d, "")} for d in columns], "rows": rows}


def hint_text(name, wl):
    """The assign-time hint, such as "Name: 26 of 30 periods that week (87%)"."""
    return f"{name}: {wl.load:g} of {wl.capacity} periods that week ({wl.pct}%)"


# --- Reading the database --------------------------------------------------------------------------


def dashboard_batches(first, last):
    """Every batch Capacity counts (not closed), plus closed batches that overlap [first, last],
    so past months keep what was planned in them."""
    from django.db.models import Q

    from .models import Batch

    return (Batch.objects.filter(~Q(status=Batch.Status.CLOSED) | Q(start_date__lte=last, end_date__gte=first))
            .select_related("course_version__course"))


def course_maps(batches):
    """({batch_id: (course_id, title)}, {course_id: colour 1-9}): a course keeps its colour
    whatever is filtered; the ninth course onwards share the "Other" colour."""
    course_of = {}
    courses = {}
    for b in batches:
        course = b.course_version.course
        course_of[b.pk] = (course.pk, course.title)
        courses[course.pk] = course
    ordered = sorted(courses.values(), key=lambda c: (c.code, c.pk))
    colours = {c.pk: (i + 1 if i < COURSE_COLOURS else 9) for i, c in enumerate(ordered)}
    return course_of, colours, ordered


class Visibility:
    """Whose data this person may see. Built from the user only; every list on the page is cut
    through it, so an instructor's page cannot carry anybody else's classes or load."""

    def __init__(self, user, everyone):
        self.user, self.everyone = user, everyone

    def people(self, profiles):
        return set(profiles) if self.everyone else {self.user.pk}

    def slot(self, slot):
        return self.everyone or self.user.pk in (slot.main_id, slot.standby_id)


def build(user, site, today, month=None, who=None, course_id=None, domain_id=None, day=None, week=None,
          detail=False, everyone=False, scope="all"):
    """Everything the dashboard shows, for one person. `who` must already be allowed (the view
    checks it). Queries: a fixed handful (batches, rows, assignments, people, profiles, leave,
    holidays, domains), whatever the number of people or batches."""
    from courses.models import Domain
    from org.models import Holiday

    month = month or today.replace(day=1)
    year_first, year_last = datetime.date(month.year, 1, 1), datetime.date(month.year, 12, 31)
    span_first, span_last = min(year_first, svc.week_start(today)), max(year_last, today + 7 * ONE_DAY)
    batches = list(dashboard_batches(span_first, span_last))
    snap = svc.Snapshot(site, batches=batches)
    view = Visibility(user, everyone)
    profiles = snap.profiles
    if user.pk not in profiles and not everyone:
        profiles = dict(profiles, **{user.pk: svc.profile_for(user, site)})
    names = {uid: p.name for uid, p in profiles.items()}
    people = view.people(profiles)
    if who:
        people = {who} & people
    course_of, colours, courses = course_maps(batches)
    domain_rows = list(Domain.objects.values_list("pk", "name", "parent_id"))
    domains = {pk: name for pk, name, _ in domain_rows}
    top_of = {pk: parent or pk for pk, _, parent in domain_rows}
    holidays = dict(Holiday.objects.filter(date__gte=span_first, date__lte=span_last).values_list("date", "name"))
    live_ids = {b.pk for b in batches if b.status != "closed"}

    shown = [s for s in snap.slots if view.slot(s) and slot_matches(s, course_of, course_id, domain_id)
             and (not who or who in (s.main_id, s.standby_id))]
    contact_day = svc.contact_by_day(shown)
    teaching_day = dict(contact_day)
    # "All commitments" adds assigned duties per day; a course or domain filter is about teaching.
    with_duties = scope != "teaching" and not (course_id or domain_id)
    if with_duties:
        mine = [d for d in snap.duties if everyone or d.user_id == user.pk]
        for key, periods in svc.duty_periods_for(site, mine, by="day").items():
            contact_day[key] = round(contact_day.get(key, 0) + periods, 1)
    off_day = svc.contact_by_day([s for s in shown if not s.placed])
    away = away_by_day(snap.absences, span_first, span_last, set(profiles) if everyone else {user.pk})

    def budget_of(d):
        return svc.day_budget(d, site.week_pattern, site.closed_day_rules, holidays)

    cells = heat_cells(year_first, year_last, contact_day, people, budget_of, away, holidays, off_day, today)
    month_first, month_last = month_bounds(month)
    selected_day = day if day and year_first <= day <= year_last else None

    # This week's load: Capacity's own numbers (batches that are not closed, every course).
    this_week = svc.week_start(today)
    live = [s for s in snap.slots if s.batch_id in live_ids]
    visible_people = view.people(profiles)
    # The load is the whole real load (teaching, preparation and development, admin, assigned
    # duties); "Teaching only" leaves the assigned duties and development items out.
    extra = (snap.duty_weeks, snap.dev_weeks) if with_duties else (None, None)
    loads = {uid: wl for uid, wl in svc.loads_for_week(profiles, live, this_week, snap.amber, snap.red, *extra).items()
             if uid in visible_people}
    flagged, others = ranked_loads(loads, names)
    # Capability development: open development items with a target domain, and this month's periods.
    developing = {(d.user_id, top_of.get(d.domain_id, d.domain_id)) for d in snap.duties
                  if d.development and d.domain_id and not d.finished_on}
    dev_items = [d for d in snap.duties if d.development and d.user_id in people]
    dev_planned = svc.duty_periods_for(site, dev_items, by="day", development=True)
    dev_done = svc.duty_periods_for(site, [d for d in dev_items if d.finished_on], by="day", development=True)
    month_first_, month_last_ = month_bounds(month)

    def month_sum(totals):
        return round(sum(v for (_, d), v in totals.items() if month_first_ <= d <= month_last_), 1)

    development = {"planned": month_sum(dev_planned), "done": month_sum(dev_done)}
    sunday = this_week + 6 * ONE_DAY
    no_hours = {uid: svc.without_hours(snap.duties, uid, this_week, sunday) for uid in loads}

    data = {
        "today": today, "everyone": everyone, "names": names,
        "today_card": day_card(shown, today, names, course_of, colours, away, holidays.get(today, ""),
                               budget_of(today), today=today),
        "flagged": [{"wl": w, "name": names.get(w.user_id, ""), "note": no_hours.get(w.user_id, "")} for w in flagged],
        "others": [{"wl": w, "name": names.get(w.user_id, ""), "note": no_hours.get(w.user_id, "")} for w in others],
        "loads": loads, "no_hours": no_hours,
        "week_rows": [{"wl": w, "name": names.get(w.user_id, "")}
                      for w in sorted(loads.values(), key=lambda w: (-w.pct, names.get(w.user_id, "").lower()))],
        "scope": "all" if with_duties else "teaching", "scope_asked": scope,
        "cells": [c for c in cells], "months": month_labels(cells),
        "grid_width": LEFT + ((year_last - svc.week_start(year_first)).days // 7 + 1) * PITCH,
        "grid_height": TOP + 7 * PITCH, "cell": CELL,
        "weekdays": [(TOP + i * PITCH + CELL - 2, name) for i, name in ((0, "Mon"), (2, "Wed"), (4, "Fri"))],
        "year": month.year, "month": month_summary(cells, month_first, month_last),
        "prev_month": shift_month(month_first, -1), "next_month": shift_month(month_first, 1),
        "day_card": day_card(shown, selected_day, names, course_of, colours, away, holidays.get(selected_day, ""),
                             budget_of(selected_day), today=today)
        if selected_day else None,
        "selected_day": selected_day,
        "courses": [{"id": c.pk, "title": c.title, "colour": colours[c.pk]} for c in courses],
        "domains": sorted(({"id": pk, "name": name} for pk, name in domains.items()
                           if pk in {top_domain(s) for s in snap.slots}), key=lambda d: d["name"].lower()),
        "people_choices": sorted(((uid, names[uid]) for uid in view.people(profiles)), key=lambda p: p[1].lower())
        if everyone else [],
        "who": who, "who_name": names.get(who, "") if who else "",
        "course_id": course_id, "domain_id": domain_id,
        "has_closed": any(b.status == "closed" for b in batches),
        "development": development,
        "has_data": bool(snap.slots),
        "single": len(people) == 1,
    }
    if detail:
        week = week or this_week
        week_loads = {uid: wl for uid, wl in svc.loads_for_week(profiles, live, week, snap.amber, snap.red,
                                                                 *extra).items()
                      if uid in visible_people}
        # Each row with the periods that fall in this week (a row can run on into the next one).
        week_slots = [replace(s, periods=s.periods_in_week(week)) for s in live if week in s.weeks and view.slot(s)
                      and slot_matches(s, course_of, course_id, domain_id)]
        month_totals = defaultdict(int)
        for (uid, d), periods in teaching_day.items():
            if month_first <= d <= month_last:
                month_totals[uid] += periods
        bars = course_bars(week_slots, visible_people, week_loads, course_of, colours, names, month_totals,
                           extras=not (course_id or domain_id))
        data.update({
            "week": week, "week_end": week + 6 * ONE_DAY, "prev_week": week - 7 * ONE_DAY,
            "next_week": week + 7 * ONE_DAY, "this_week": this_week, "bars": bars,
            "matrix": domain_matrix(week_slots, visible_people, domains, names, [b["user_id"] for b in bars],
                                    developing),
        })
    return data


def load_hints(day, site=None):
    """Each instructor's planned load (teaching, preparation and admin, assigned duties) in the
    week of `day`, for the person picker of whoever allots work. The caller checks the role.
    {"week": monday, "people": [{"user_id", "name", "text", "word", "css"}], "chosen": None}."""
    from org.models import SiteSettings

    site = site or SiteSettings.get()
    snap = svc.Snapshot(site)
    week = svc.week_start(day)
    loads = snap.loads(week)
    people = []
    for uid, prof in sorted(snap.profiles.items(), key=lambda kv: kv[1].name.lower()):
        wl = loads[uid]
        people.append({"user_id": uid, "name": prof.name, "text": hint_text(prof.name, wl), "word": wl.word,
                       "css": wl.css})
    return {"week": week, "people": people, "chosen": None}
