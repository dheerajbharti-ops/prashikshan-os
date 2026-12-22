"""Capability development: how much each instructor developed in a year, in which domains, and
what they gained; plus the short "brief" shown beside a person picker when work is allotted.

A development item is a `planner.Task` with `development` set (optional target domain, planned
hours, start and target dates). Its hours are spread over working days like any assigned duty
(`services.spread_duty`); "done" hours are those of finished items. Qualified domains have a
dated history (`QualificationChange`), so "qualified at the start of the year" is today's state
with the year's changes taken back. Who may see what is decided by the views (everyone-roles see
all; an instructor sees only their own).
"""
import calendar
import datetime
from collections import defaultdict

from . import services as svc

MONTHS = [calendar.month_abbr[m] for m in range(1, 13)]


def year_bounds(year):
    return datetime.date(year, 1, 1), datetime.date(year, 12, 31)


def items(user_ids=None):
    """Development items (tasks marked development), as plain dicts, oldest first."""
    from planner.models import Task

    qs = Task.objects.filter(development=True)
    if user_ids is not None:
        qs = qs.filter(assignee__in=user_ids)
    rows = list(qs.order_by("start_date", "code").values(
        "id", "code", "title", "assignee_id", "target_domain_id", "planned_hours", "start_date", "target_date",
        "status", "finished_on", "updated_at"))
    for r in rows:
        r["finished"] = r["status"] in ("completed", "closed")
        if r["finished"] and not r["finished_on"]:
            r["finished_on"] = r["updated_at"].date()
        r["hours"] = float(r["planned_hours"]) if r["planned_hours"] is not None else None
    return rows


def item_hours(item, is_open, first, last, done=False):
    """Hours of one item that fall in [first, last]: all of them planned, or (with `done`) only
    when the item is finished, up to its completion date."""
    if done and not item["finished"]:
        return 0.0
    duty = svc.Duty(item["assignee_id"], "task", item["title"], item["start_date"], item["target_date"], item["hours"],
                    item["finished_on"] if done else None, True)
    return sum(h for d, h in svc.spread_duty(duty, is_open).items() if first <= d <= last)


def outcome(item, today):
    if item["finished"]:
        return "Done"
    if item["start_date"] > today:
        return "Planned"
    return "Overdue" if item["target_date"] < today else "In progress"


def qualification_state(current, changes, first):
    """{user_id: set(domain ids)} qualified at the start of `first`: today's state with every
    later change taken back. `changes` are QualificationChange rows (dicts) in date order."""
    state = {uid: set(domains) for uid, domains in current.items()}
    for c in sorted(changes, key=lambda c: (c["on"], c["id"]), reverse=True):
        if c["on"] < first or c["kind"] == "baseline":
            continue
        mine = state.setdefault(c["user_id"], set())
        if c["kind"] == "gained":
            mine.discard(c["domain_id"])
        elif c["kind"] == "removed":
            mine.add(c["domain_id"])
    return state


class Year:
    """Everything the development screens need for one year, read once (a fixed number of
    queries: people, profiles, items, history, domains, holidays)."""

    def __init__(self, site, year, user_ids=None, today=None):
        from courses.models import Domain

        from .models import QualificationChange

        self.site, self.year = site, year
        self.today = today or datetime.date.today()
        self.first, self.last = year_bounds(year)
        self.profiles = svc.gather_profiles(site)
        if user_ids is not None:
            self.profiles = {uid: p for uid, p in self.profiles.items() if uid in user_ids}
        ids = set(self.profiles)
        self.items = [i for i in items(ids) if i["assignee_id"] in ids]
        changes = QualificationChange.objects.filter(user__in=ids)
        self.changes = list(changes.values("id", "user_id", "domain_id", "kind", "on", "task_id", "task__code",
                                           "task__title"))
        # The history starts at the baseline (the state when it began); a change dated earlier
        # (recorded afterwards for an item finished before) does not move that.
        self.history_from = min((c["on"] for c in self.changes if c["kind"] == "baseline"),
                                default=min((c["on"] for c in self.changes), default=None))
        domain_rows = list(Domain.objects.values_list("pk", "name", "parent_id"))
        self.domains = {pk: name for pk, name, _ in domain_rows}
        self.top_of = {pk: parent or pk for pk, _, parent in domain_rows}
        spans = [(i["start_date"], max(i["target_date"], i["start_date"])) for i in self.items]
        lo = min([self.first] + [a for a, _ in spans])
        hi = max([self.last] + [b for _, b in spans])
        self.is_open = svc.teaching_day_test(site, lo, hi)
        now = {uid: set(p.qualified) for uid, p in self.profiles.items()}
        self.now = now
        self.start = qualification_state(now, self.changes, self.first)
        for i in self.items:
            i["planned_year"] = round(item_hours(i, self.is_open, self.first, self.last), 1)
            i["done_year"] = round(item_hours(i, self.is_open, self.first, self.last, done=True), 1)
            i["outcome"] = outcome(i, self.today)
            i["domain"] = self.domains.get(i["target_domain_id"], "")
        self.in_year = [i for i in self.items
                        if svc.overlaps(i["start_date"], max(i["target_date"], i["start_date"]), self.first, self.last)]

    def gained(self, uid):
        """[(domain name, date, item code, item title)] gained in the year."""
        return [(self.domains.get(c["domain_id"], ""), c["on"], c["task__code"] or "", c["task__title"] or "")
                for c in self.changes
                if c["user_id"] == uid and c["kind"] == "gained" and self.first <= c["on"] <= self.last]

    def developing(self, uid):
        """[(domain id, item)] of open items with a target domain."""
        return [(i["target_domain_id"], i) for i in self.items
                if i["assignee_id"] == uid and i["target_domain_id"] and not i["finished"]]

    def row(self, uid):
        mine = [i for i in self.in_year if i["assignee_id"] == uid]
        prof = self.profiles[uid]
        return {
            "user_id": uid, "name": prof.name,
            "planned": round(sum(i["planned_year"] for i in mine), 1),
            "done": round(sum(i["done_year"] for i in mine), 1),
            "completed": sum(1 for i in mine if i["finished"] and i["finished_on"] and
                             self.first <= i["finished_on"] <= self.last),
            "items": len(mine),
            "gained": self.gained(uid),
            "developing": sorted({self.domains.get(d, "") for d, _ in self.developing(uid)}),
            "none": not mine,
        }

    def team(self, sort="name"):
        rows = [self.row(uid) for uid in self.profiles]
        keys = {
            "planned": lambda r: (-r["planned"], r["name"].lower()),
            "done": lambda r: (-r["done"], r["name"].lower()),
            "gained": lambda r: (-len(r["gained"]), r["name"].lower()),
            "items": lambda r: (-r["completed"], r["name"].lower()),
        }
        rows.sort(key=keys.get(sort, lambda r: r["name"].lower()))
        summary = {
            "hours": round(sum(r["done"] for r in rows), 1), "planned": round(sum(r["planned"] for r in rows), 1),
            "gained": sum(len(r["gained"]) for r in rows), "none": [r["name"] for r in rows if r["none"]],
            "people": len(rows),
        }
        return rows, summary

    def by_month(self, uid=None):
        """[{"month", "planned", "done"}] hours per month (one person, or everyone)."""
        out = []
        for m in range(1, 13):
            first = datetime.date(self.year, m, 1)
            last = first.replace(day=calendar.monthrange(self.year, m)[1])
            mine = [i for i in self.in_year if uid is None or i["assignee_id"] == uid]
            out.append({"month": MONTHS[m - 1],
                        "planned": round(sum(item_hours(i, self.is_open, first, last) for i in mine), 1),
                        "done": round(sum(item_hours(i, self.is_open, first, last, True) for i in mine), 1)})
        top = max([max(o["planned"], o["done"]) for o in out] + [0]) or 1
        for o in out:
            o["planned_pct"], o["done_pct"] = round(o["planned"] * 100 / top), round(o["done"] * 100 / top)
        return out

    def by_domain(self, uid=None):
        """Hours per top-level domain (planned and done) for the year; items without one under ""."""
        planned, done = defaultdict(float), defaultdict(float)
        for i in self.in_year:
            if uid is not None and i["assignee_id"] != uid:
                continue
            top = self.top_of.get(i["target_domain_id"], i["target_domain_id"])
            planned[top] += i["planned_year"]
            done[top] += i["done_year"]
        top_value = max(list(planned.values()) + [0]) or 1
        return [{"domain": self.domains.get(d, "No domain given"), "planned": round(planned[d], 1),
                 "done": round(done[d], 1), "pct": round(planned[d] * 100 / top_value),
                 "done_pct": round(done[d] * 100 / top_value)}
                for d in sorted(planned, key=lambda d: -planned[d])]

    def matrix(self):
        """Team x domain: planned hours in the year; `gained` where a qualification came in it."""
        cells = defaultdict(float)
        for i in self.in_year:
            cells[(i["assignee_id"], self.top_of.get(i["target_domain_id"]))] += i["planned_year"]
        gained = {(c["user_id"], self.top_of.get(c["domain_id"], c["domain_id"])) for c in self.changes
                  if c["kind"] == "gained" and self.first <= c["on"] <= self.last}
        columns = sorted({d for (_, d) in cells if d} | {d for (_, d) in gained}, key=lambda d: self.domains.get(d, ""))
        top = max(list(cells.values()) + [0]) or 1
        rows = []
        for uid, prof in sorted(self.profiles.items(), key=lambda kv: kv[1].name.lower()):
            values = []
            for d in columns:
                hours = round(cells.get((uid, d), 0), 1)
                step = 0 if not hours else max(1, min(4, -(-int(hours * 4) // int(top))))
                values.append({"hours": hours, "step": step, "gained": (uid, d) in gained})
            rows.append({"user_id": uid, "name": prof.name, "cells": values})
        return {"columns": [{"id": d, "name": self.domains.get(d, "")} for d in columns], "rows": rows}

    def timeline(self, uid):
        """Items of one person in the year as month spans (start column, span) with status."""
        out = []
        for i in self.in_year:
            if i["assignee_id"] != uid:
                continue
            start = max(i["start_date"], self.first)
            end = min(max(i["target_date"], i["start_date"]), self.last)
            out.append(dict(i, col=start.month, span=end.month - start.month + 1,
                            css="is-done" if i["finished"] else ("is-open" if i["outcome"] == "Planned" else "")))
        return out

    def day_cells(self, uid, today):
        """Heatmap cells of development days: periods of development items per day against the
        day's teaching periods (the dashboard's squares and scale)."""
        from .dashboard import heat_cells

        mine = [svc.Duty(i["assignee_id"], "task", i["title"], i["start_date"], i["target_date"], i["hours"],
                         i["finished_on"], True) for i in self.items if i["assignee_id"] == uid]
        per_day = svc.duty_periods(mine, self.is_open, self.site.period_minutes, by="day", development=True)
        holidays = {}

        def budget_of(day):
            return svc.day_budget(day, self.site.week_pattern, self.site.closed_day_rules, ()) if self.is_open(day) else 0

        return heat_cells(self.first, self.last, per_day, {uid}, budget_of, {}, holidays, {}, today)

    def export_rows(self):
        """Header plus one row per development item in the year (CSV, formula-safe)."""
        header = ["instructor", "item", "domain", "planned_hours", "done_hours", "start_date", "target_date",
                  "outcome", "finished_on", "qualified_on"]
        qualified_on = {}
        for c in self.changes:
            if c["kind"] == "gained":
                qualified_on.setdefault((c["user_id"], c["domain_id"]), c["on"])
                if c["task_id"]:
                    qualified_on[("task", c["task_id"])] = c["on"]
        rows = [header]
        for i in sorted(self.in_year, key=lambda i: (self.profiles[i["assignee_id"]].name.lower(), i["start_date"])):
            on = qualified_on.get(("task", i["id"]))
            if on is None and i["target_domain_id"]:
                found = qualified_on.get((i["assignee_id"], i["target_domain_id"]))
                on = found if found and found >= i["start_date"] else None
            rows.append([svc.safe_cell(v) for v in (
                self.profiles[i["assignee_id"]].name, f"{i['code']} {i['title']}", i["domain"],
                "" if i["hours"] is None else f"{i['hours']:g}", f"{i['done_year']:g}",
                i["start_date"].isoformat(), i["target_date"].isoformat(), i["outcome"],
                i["finished_on"].isoformat() if i["finished_on"] else "", on.isoformat() if on else "")])
        return rows


# --- The brief beside a person picker -------------------------------------------------------------------


def fit_words(person_id, domain_id, profile, year):
    """How the person fits the work's domain: (words, css) or None without a domain."""
    if not domain_id:
        return None
    tops = {domain_id, year.top_of.get(domain_id, domain_id)}
    if profile and profile.qualified & tops:
        return ("Qualified in this domain", "is-ok")
    for d, item in year.developing(person_id):
        if d in tops or year.top_of.get(d) in tops:
            return (f"Developing in this domain ({item['code']} {item['title']}, due {item['target_date']:%d %b %Y})",
                    "is-info")
    return ("Not qualified in this domain: cross-domain cover, allowed", "is-warn")


def person_brief(person_id, day, site, domain_id=None, snap=None, year=None):
    """The short brief for one person: load that week, qualified domains, domains in
    development, development done this year, domains gained this year with dates, and how they
    fit the work's domain. None when the person has no instructor record."""
    snap = snap or svc.Snapshot(site)
    profile = snap.profiles.get(person_id)
    if profile is None:
        return None
    year = year or Year(site, day.year, user_ids={person_id}, today=day)
    week = svc.week_start(day)
    wl = snap.week_load(profile, week)
    row = year.row(person_id) if person_id in year.profiles else None
    return {
        "user_id": person_id, "name": profile.name, "week": week, "load": wl,
        "load_text": f"{profile.name}: {wl.load:g} of {wl.capacity} periods that week ({wl.pct}%)",
        "qualified": sorted(year.domains.get(d, "") for d in profile.qualified),
        "developing": [{"domain": year.domains.get(d, ""), "code": i["code"], "title": i["title"],
                        "due": i["target_date"]} for d, i in year.developing(person_id)],
        "done": row["done"] if row else 0, "completed": row["completed"] if row else 0,
        "gained": row["gained"] if row else [],
        "fit": fit_words(person_id, domain_id, profile, year),
        "year": day.year,
    }


def ordered_people(snap, year, domain_id, week):
    """Picker order for a domain: qualified first, then developing, then the others; each label
    with the load percentage that week. [(group label, [(user_id, label)])]."""
    loads = snap.loads(week)
    groups = {"Qualified in this domain": [], "Developing in this domain": [], "Others": []}
    for uid, prof in sorted(snap.profiles.items(), key=lambda kv: kv[1].name.lower()):
        wl = loads[uid]
        label = f"{prof.name} · {wl.pct}% ({wl.load:g}/{wl.capacity})"
        fit = fit_words(uid, domain_id, prof, year)
        key = ("Qualified in this domain" if fit and fit[1] == "is-ok" else
               "Developing in this domain" if fit and fit[1] == "is-info" else "Others")
        groups[key].append((uid, label))
    return [(k, v) for k, v in groups.items() if v]
