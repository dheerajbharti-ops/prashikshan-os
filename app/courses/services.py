"""Course maths with no web code: totals, version comparison, domain split, pathway layout,
framework crosswalk and the timetable.

Other apps use:
    timetable(batch)                         -> Timetable (rows placed on calendar days)
    timetable_for(version, start_date)       -> the same for a course without a batch
    day_status(date, site=None)              -> DayStatus(open, periods, reason)
"""
import datetime
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field

from org.models import WEEKDAYS, Holiday, SiteSettings

from .dayspread import lay_week
from .models import Course, CourseVersion, Domain, Framework, PathwayLink, PathwayNode, TopicRow

PERIOD_KEYS = ("t", "d", "p", "e")
PERIOD_FIELDS = ("t_periods", "d_periods", "p_periods", "e_periods")


# --------------------------------------------------------------------------- totals


def empty_totals():
    return {"t": 0, "d": 0, "p": 0, "e": 0, "total": 0}


def add_row(totals, row):
    for key, name in zip(PERIOD_KEYS, PERIOD_FIELDS):
        totals[key] += getattr(row, name)
    totals["total"] += row.total_periods
    return totals


def version_rows(version):
    return (TopicRow.objects.filter(week__version=version)
            .select_related("week", "domain", "sub_domain").order_by("week__number", "day", "order"))


def version_summary(version):
    """{"weeks": [{"week", "rows", "totals"}], "totals": {...}, "weeks_count"} for one version."""
    weeks = OrderedDict((w.pk, {"week": w, "rows": [], "totals": empty_totals()})
                        for w in version.weeks.order_by("number"))
    totals = empty_totals()
    for row in version_rows(version):
        bucket = weeks.get(row.week_id)
        if bucket is not None:
            bucket["rows"].append(row)
            add_row(bucket["totals"], row)
        add_row(totals, row)
    return {"weeks": list(weeks.values()), "totals": totals, "weeks_count": len(weeks)}


def course_cards():
    """One entry per course for the list page: current version, weeks and period split."""
    cards = []
    for course in Course.objects.prefetch_related("versions"):
        version = next((v for v in course.versions.all() if v.is_current), None)
        if version is None:
            version = next(iter(course.versions.all()), None)
        totals, weeks = empty_totals(), 0
        if version is not None:
            weeks = version.weeks.count()
            for row in TopicRow.objects.filter(week__version=version).only(*PERIOD_FIELDS):
                add_row(totals, row)
        cards.append({"course": course, "version": version, "weeks": weeks, "totals": totals})
    return cards


def course_extras(version):
    """Certifications and job roles named on any row, in first-seen order."""
    certs, roles = OrderedDict(), OrderedDict()
    for row in TopicRow.objects.filter(week__version=version).order_by("week__number", "day", "order"):
        for text, bag in ((row.certifications, certs), (row.job_roles, roles)):
            for part in (text or "").replace(";", "\n").split("\n"):
                part = part.strip()
                if part:
                    bag.setdefault(part.lower(), part)
    return list(certs.values()), list(roles.values())


# --------------------------------------------------------------------------- compare


def _norm(text):
    return " ".join((text or "").lower().split())


def _signature(row):
    return (row.week.number, row.day, row.domain_id, row.t_periods, row.d_periods, row.p_periods, row.e_periods,
            _norm(row.detail))


def compare_versions(old, new):
    """Rows of two versions side by side, matched on the topic title.

    Returns a list of {"status": same|changed|added|removed, "old": row|None, "new": row|None,
    "what": [plain words on what changed]} in the newer version's order, removed rows last.
    """
    old_rows = list(version_rows(old))
    by_topic = defaultdict(list)
    for row in old_rows:
        by_topic[_norm(row.topic)].append(row)
    used = set()
    result = []
    for row in version_rows(new):
        candidates = by_topic.get(_norm(row.topic), [])
        match = next((r for r in candidates if r.pk not in used), None)
        if match is None:
            result.append({"status": "added", "old": None, "new": row, "what": []})
            continue
        used.add(match.pk)
        what = []
        if (match.week.number, match.day) != (row.week.number, row.day):
            what.append(f"moved from week {match.week.number} day {match.day}")
        if match.domain_id != row.domain_id:
            what.append(f"domain {match.domain.code} → {row.domain.code}")
        if [getattr(match, f) for f in PERIOD_FIELDS] != [getattr(row, f) for f in PERIOD_FIELDS]:
            what.append(f"periods {match.total_periods} → {row.total_periods}")
        if _norm(match.detail) != _norm(row.detail):
            what.append("detail reworded")
        result.append({"status": "changed" if what else "same", "old": match, "new": row, "what": what})
    for row in old_rows:
        if row.pk not in used:
            result.append({"status": "removed", "old": row, "new": None, "what": []})
    return result


def compare_counts(items):
    counts = {"same": 0, "changed": 0, "added": 0, "removed": 0}
    for item in items:
        counts[item["status"]] += 1
    return counts


def _version_age(version):
    return (version.created_at, version.pk)


def default_baseline(version, versions):
    """The version the syllabus is compared with when nobody chose one.

    Viewing the current version: the version before it (the latest one made before it, approved
    versions first). Viewing any other version (a draft, an older or newer version): the current
    version. None when the course has no other version.
    """
    others = [v for v in versions if v.pk != version.pk]
    if not others:
        return None
    if not version.is_current:
        current = next((v for v in others if v.is_current), None)
        if current is not None:
            return current
    earlier = [v for v in others if _version_age(v) < _version_age(version)]
    pool = ([v for v in earlier if not v.is_draft] or earlier
            or [v for v in others if not v.is_draft] or others)
    return max(pool, key=_version_age)


CHANGE_LABELS = {"added": "Added", "changed": "Changed", "moved": "Moved", "removed": "Removed"}


def _change_kind(item):
    if item["status"] == "changed" and all(w.startswith("moved from") for w in item["what"]):
        return "moved"
    return item["status"]


def change_overlay(base, version):
    """How `version` differs from `base`, ready to lay over the syllabus of `version`.

    {"tags": {row pk of `version`: {"kind", "label", "what"}} for added, changed and moved rows,
     "removed": [{"row": row of `base`, "tag": {...}}], "counts": compare_counts(...),
     "periods": (base total, version total)}
    "moved" is a changed row whose only difference is its week or day; it is counted as changed.
    """
    items = compare_versions(base, version)
    tags, removed = {}, []
    base_total = new_total = 0
    for item in items:
        kind = _change_kind(item)
        tag = {"kind": kind, "label": CHANGE_LABELS.get(kind, ""), "what": item["what"]}
        if item["old"] is not None:
            base_total += item["old"].total_periods
        if item["new"] is not None:
            new_total += item["new"].total_periods
        if kind == "removed":
            removed.append({"row": item["old"], "tag": tag})
        elif kind != "same":
            tags[item["new"].pk] = tag
    return {"tags": tags, "removed": removed, "counts": compare_counts(items), "periods": (base_total, new_total)}


def domain_strip(items):
    """Shares of the whole for the compact "periods by domain" strip, from `domain_breakdown`.

    [{"domain", "periods", "share" (0-100 of all periods), "cat" (cat-1 ... cat-9)}]
    """
    total = sum(e["periods"] for e in items)
    if not total:
        return []
    return [{"domain": e["domain"], "periods": e["periods"], "share": round(100 * e["periods"] / total, 1),
             "cat": f"cat-{i % 9 + 1}"} for i, e in enumerate(items)]


# --------------------------------------------------------------------------- domains


def domain_breakdown(version, period_minutes=None):
    """Periods per top-level domain, each with its sub-domains, largest first.

    [{"domain", "periods", "hours", "pct", "children": [{"domain"|None, "label", "periods", "hours", "pct"}]}]
    `pct` is relative to the largest domain so the biggest bar is full width.
    """
    minutes = period_minutes or SiteSettings.get().period_minutes
    top = OrderedDict()
    for row in version_rows(version):
        domain = row.domain
        parent = domain.parent if domain.parent_id else domain
        child = row.sub_domain or (domain if domain.parent_id else None)
        entry = top.setdefault(parent.pk, {"domain": parent, "periods": 0, "children": OrderedDict()})
        entry["periods"] += row.total_periods
        child_key = child.pk if child else 0
        c = entry["children"].setdefault(child_key, {"domain": child, "label": child.name if child else "General",
                                                     "periods": 0})
        c["periods"] += row.total_periods
    items = sorted(top.values(), key=lambda e: (-e["periods"], e["domain"].code))
    largest = max((e["periods"] for e in items), default=0) or 1
    for e in items:
        e["hours"] = round(e["periods"] * minutes / 60, 1)
        e["pct"] = round(100 * e["periods"] / largest)
        kids = sorted(e["children"].values(), key=lambda c: -c["periods"])
        for c in kids:
            c["hours"] = round(c["periods"] * minutes / 60, 1)
            c["pct"] = round(100 * c["periods"] / largest)
        e["children"] = kids if not (len(kids) == 1 and kids[0]["domain"] is None) else []
    return items


# --------------------------------------------------------------------------- frameworks


def crosswalk():
    """For each framework: its items and, per course, whether any row of the current version maps to it.

    [{"framework", "courses": [Course], "items": [{"item", "cells": [count per course]}]}]
    """
    courses = list(Course.objects.order_by("code"))
    current = {}
    for v in CourseVersion.objects.filter(is_current=True):
        current[v.course_id] = v.pk
    counts = defaultdict(int)
    through = TopicRow.framework_items.through
    for row_id, item_id, version_id, course_id in through.objects.values_list(
        "topicrow_id", "frameworkitem_id", "topicrow__week__version_id", "topicrow__week__version__course_id"
    ):
        if current.get(course_id) == version_id:
            counts[(item_id, course_id)] += 1
    out = []
    for fw in Framework.objects.prefetch_related("items"):
        items = [{"item": item, "cells": [counts.get((item.pk, c.pk), 0) for c in courses]} for item in fw.items.all()]
        out.append({"framework": fw, "courses": courses, "items": items})
    return out


def course_framework_map(version):
    """[{"item", "rows": [TopicRow]}] for the framework items a version's rows map to."""
    found = OrderedDict()
    rows = version_rows(version).prefetch_related("framework_items__framework")
    for row in rows:
        for item in row.framework_items.all():
            found.setdefault(item.pk, {"item": item, "rows": []})["rows"].append(row)
    return sorted(found.values(), key=lambda e: (e["item"].framework.name, e["item"].code))


# --------------------------------------------------------------------------- pathway

NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 168, 64, 56, 44, 24


def _wrap(title, width=20, lines=2):
    words, out, line = title.split(), [], ""
    for word in words:
        if len(line) + len(word) + (1 if line else 0) <= width:
            line = f"{line} {word}".strip()
        else:
            if line:
                out.append(line)
            line = word[:width]
    if line:
        out.append(line)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][: width - 1].rstrip() + "…"
    return out


def pathway_layout():
    """Positions for an SVG: core steps and gates left to right, branches and short modules below
    the step they come from. Returns {"width", "height", "nodes": [...], "links": [...]} or None."""
    nodes = list(PathwayNode.objects.select_related("course").order_by("order", "key"))
    if not nodes:
        return None
    links = list(PathwayLink.objects.select_related("source", "target"))
    spine = [n for n in nodes if n.kind in ("spine", "gate")]
    below = [n for n in nodes if n.kind not in ("spine", "gate")]
    pos = {}
    for i, n in enumerate(spine):
        pos[n.pk] = (PAD + i * (NODE_W + GAP_X), PAD)
    parents = {}
    for link in links:
        if link.target_id in {n.pk for n in below} and link.source_id in pos:
            parents.setdefault(link.target_id, link.source_id)
    stack = defaultdict(int)  # column x -> rows used below it
    orphans = []
    for n in below:
        parent = parents.get(n.pk)
        if parent is None:
            orphans.append(n)
            continue
        col_x = pos[parent][0]
        stack[col_x] += 1
        pos[n.pk] = (col_x, PAD + stack[col_x] * (NODE_H + GAP_Y))
    base = (max(stack.values(), default=0) + 1) if spine else 0
    for i, n in enumerate(orphans):
        pos[n.pk] = (PAD + i * (NODE_W + GAP_X), PAD + base * (NODE_H + GAP_Y))
    width = max(x for x, _ in pos.values()) + NODE_W + PAD
    height = max(y for _, y in pos.values()) + NODE_H + PAD
    out_nodes = []
    for n in nodes:
        x, y = pos[n.pk]
        lines = _wrap(n.title)
        out_nodes.append({
            "node": n, "x": x, "y": y, "w": NODE_W, "h": NODE_H, "cx": x + NODE_W // 2, "cy": y + NODE_H // 2,
            "lines": [{"text": t, "y": y + NODE_H // 2 + (i - (len(lines) - 1) / 2) * 17 + 5} for i, t in enumerate(lines)],
            "diamond": f"{x + NODE_W // 2},{y - 6} {x + NODE_W + 6},{y + NODE_H // 2} {x + NODE_W // 2},{y + NODE_H + 6} {x - 6},{y + NODE_H // 2}",
        })
    by_pk = {n["node"].pk: n for n in out_nodes}
    out_links = []
    for link in links:
        a, b = by_pk.get(link.source_id), by_pk.get(link.target_id)
        if not a or not b:
            continue
        if a["y"] == b["y"]:  # same row: right edge to left edge
            if b["x"] >= a["x"]:
                d = f"M{a['x'] + NODE_W + 6},{a['cy']} L{b['x'] - 8},{b['cy']}"
            else:
                d = f"M{a['x'] - 6},{a['cy']} L{b['x'] + NODE_W + 8},{b['cy']}"
        elif b["y"] > a["y"]:  # down into a branch: bottom to top
            mid = (a["y"] + NODE_H + b["y"]) // 2
            d = f"M{a['cx']},{a['y'] + NODE_H + 6} C{a['cx']},{mid} {b['cx']},{mid} {b['cx']},{b['y'] - 8}"
        else:
            mid = (b["y"] + NODE_H + a["y"]) // 2
            d = f"M{a['cx']},{a['y'] - 6} C{a['cx']},{mid} {b['cx']},{mid} {b['cx']},{b['y'] + NODE_H + 8}"
        out_links.append({"d": d, "kind": b["node"].kind})
    return {"width": width, "height": height, "nodes": out_nodes, "links": out_links}


# --------------------------------------------------------------------------- calendar


@dataclass
class DayStatus:
    open: bool
    periods: int
    reason: str = ""


def _closed_by_rule(day, rules):
    weekday = WEEKDAYS[day.weekday()]
    nth = (day.day - 1) // 7 + 1
    for rule in rules or []:
        if not isinstance(rule, dict) or rule.get("weekday") != weekday:
            continue
        weeks = rule.get("weeks") or []
        if not weeks or nth in weeks:
            return True
    return False


def _ordinal(n):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


def day_status(day, site=None, holidays=None):
    """Whether teaching happens on `day` and how many periods it has."""
    site = site or SiteSettings.get()
    if holidays is None:
        holidays = dict(Holiday.objects.filter(date=day).values_list("date", "name"))
    if day in holidays:
        return DayStatus(False, 0, holidays[day])
    periods = int((site.week_pattern or {}).get(WEEKDAYS[day.weekday()], 0) or 0)
    if periods <= 0:
        return DayStatus(False, 0, "No teaching on this weekday")
    if _closed_by_rule(day, site.closed_day_rules):
        return DayStatus(False, 0, f"Closed ({_ordinal((day.day - 1) // 7 + 1)} {day:%A})")
    return DayStatus(True, periods)


@dataclass
class TimetableDay:
    date: datetime.date
    week: int
    day: int  # its place among the week's teaching days (1 = the first)
    rows: list = field(default_factory=list)
    available: int = 0
    shares: dict = field(default_factory=dict)  # row pk -> periods on this day (default: all of them)

    def share(self, row):
        return self.shares.get(row.pk, row.total_periods)

    @property
    def periods(self):
        return sum(self.share(r) for r in self.rows)

    @property
    def entries(self):
        """The day's rows with the periods that fall on it. `continued` marks a row whose periods
        run over more than one day (it shows on each, with that day's share)."""
        return [{"row": r, "topic": r.topic, "periods": self.share(r), "total": r.total_periods,
                 "continued": self.share(r) != r.total_periods} for r in self.rows]

    @property
    def over(self):
        return self.periods > self.available


@dataclass
class Timetable:
    version: object
    start: datetime.date
    end: datetime.date
    days: list = field(default_factory=list)  # TimetableDay, in date order
    unplaced: list = field(default_factory=list)  # [(TopicRow, reason)]
    closed: dict = field(default_factory=dict)  # date -> reason, for days of the batch that have no teaching
    batch: object = None

    @property
    def last_day(self):
        return self.days[-1].date if self.days else self.start

    @property
    def runs_late(self):
        return bool(self.days) and self.last_day > self.end

    def by_date(self):
        return {d.date: d for d in self.days}

    def week_numbers(self):
        return sorted({d.week for d in self.days} | {r.week.number for r, _ in self.unplaced})

    def rows_on(self, day):
        found = self.by_date().get(day)
        return found.rows if found else []


def timetable_for(version, start, end=None, batch=None, site=None):
    """Lay a version's rows on calendar days from `start`.

    Week N covers the seven days from start + 7 × (N − 1). Inside that window the teaching days
    are counted in order (weekdays with periods in the week pattern, not closed by a rule, not a
    holiday), and a row's day D goes on the D-th teaching day. Its periods fill what is left of
    that day and continue on the following teaching days of the week (`dayspread.lay_week`, the
    rule Capacity and the dashboard use too). A row whose day has no teaching day left in its
    week is listed as not placed, with the reason.
    """
    site = site or SiteSettings.get()
    weeks = list(version.weeks.order_by("number"))
    last_week = max((w.number for w in weeks), default=1)
    span_end = start + datetime.timedelta(days=7 * last_week - 1)
    end = end or span_end
    holidays = dict(Holiday.objects.filter(date__gte=start, date__lte=max(end, span_end)).values_list("date", "name"))
    rows_by_week = defaultdict(lambda: defaultdict(list))
    for row in version_rows(version):
        rows_by_week[row.week.number][row.day].append(row)
    result = Timetable(version=version, start=start, end=end, batch=batch)
    for n in range(1, last_week + 1):
        window = [start + datetime.timedelta(days=7 * (n - 1) + i) for i in range(7)]
        open_days = []
        for day in window:
            status = day_status(day, site, holidays)
            if status.open:
                open_days.append((day, status.periods))
            else:
                result.closed[day] = status.reason
        week_rows = [row for d in sorted(rows_by_week.get(n, {})) for row in rows_by_week[n][d]]
        laid = lay_week([(row.pk, row.day, row.total_periods) for row in week_rows], [p for _, p in open_days])
        on_day = {}
        for row in week_rows:
            if row.pk not in laid:
                reason = (f"Week {n} has only {len(open_days)} teaching days because of holidays or closed days."
                          if open_days else f"Week {n} has no teaching days.")
                result.unplaced.append((row, reason))
                continue
            for i, periods in laid[row.pk]:
                if i not in on_day:
                    date, available = open_days[i]
                    on_day[i] = TimetableDay(date=date, week=n, day=i + 1, available=available)
                on_day[i].rows.append(row)
                on_day[i].shares[row.pk] = periods
        result.days.extend(on_day.values())
    result.days.sort(key=lambda d: d.date)
    return result


def timetable(batch, site=None):
    """The batch's syllabus laid on its calendar days. See `timetable_for`."""
    return timetable_for(batch.course_version, batch.start_date, batch.end_date, batch=batch, site=site)


def month_grid(year, month, tt, site=None, today=None):
    """Weeks (Monday first) of a month for the `.cal` grid, each day with its rows and state."""
    site = site or SiteSettings.get()
    first = datetime.date(year, month, 1)
    start = first - datetime.timedelta(days=first.weekday())
    next_month = (first.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    last = next_month - datetime.timedelta(days=1)
    end = last + datetime.timedelta(days=6 - last.weekday())
    holidays = dict(Holiday.objects.filter(date__gte=start, date__lte=end).values_list("date", "name"))
    placed = tt.by_date()
    cells = []
    day = start
    while day <= end:
        status = day_status(day, site, holidays)
        entry = placed.get(day)
        cells.append({
            "date": day, "out": day.month != month, "closed": not status.open, "reason": status.reason,
            "rows": entry.rows if entry else [], "today": day == today,
            "holiday": holidays.get(day, ""),
        })
        day += datetime.timedelta(days=1)
    return cells


def domains_in_use():
    return Domain.objects.filter(parent__isnull=True).order_by("code")
