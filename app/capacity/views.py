"""Capacity screens: needs-attention home, assignment matrix, load board, coverage, leave,
instructor profiles. Batches and onboarding are in `batch_views.py`."""
import datetime
from collections import OrderedDict

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import audit, snapshot
from accounts.models import User
from accounts.permissions import can_view_batch, screen_for, tier_required
from config.switches import detail_switch
from courses.models import Domain, TopicRow
from org.models import LeaveEntry, SiteSettings
from org.terms import term_form

from . import services as svc
from .forms import LeaveForm, ProfileForm
from .models import Assignment, Batch, InstructorProfile
from .permissions import can_edit_assignments, can_edit_profiles, can_manage_leave_for, sees_everyone

staff_required = tier_required("instructor")


def _today():
    return timezone.localdate()


def _parse_week(value):
    try:
        return svc.week_start(datetime.date.fromisoformat(value))
    except (TypeError, ValueError):
        return svc.week_start(_today())


def issue_url(issue, week=None):
    """Where the one action of an issue leads."""
    if issue.kind == "overload":
        return f"{reverse('capacity:load_person', args=[issue.user_id])}?week={issue.week:%Y-%m-%d}"
    return f"{reverse('capacity:matrix', args=[issue.batch_code])}#row-{issue.row_id}"


def _attach_urls(issues):
    for issue in issues:
        issue.url = issue_url(issue)
    return issues


def visible_issues(user, snap):
    """Everything for supervisors and coordinators; otherwise only issues about this instructor."""
    issues = snap.issues()
    if sees_everyone(user):
        return issues
    mine_rows = {(s.batch_code, s.row_id) for s in snap.slots if user.pk in (s.main_id, s.standby_id)}
    return [i for i in issues if i.user_id == user.pk or (i.batch_code, i.row_id) in mine_rows]


# --- Capacity home ---------------------------------------------------------------------------


SIMPLE_ISSUES = 5  # checks listed on Capacity while "Show detail" is off; with it on, all of them


@staff_required
def index(request):
    """Plain by default: two headline numbers (or my load), the worst few checks, and the other
    capacity pages in More. "Show detail" (kept in the session) adds the other numbers, the load
    bar and every check."""
    site = SiteSettings.get()
    snap = svc.Snapshot(site)
    week = svc.week_start(_today())
    detail = detail_switch(request, "capacity")
    issues = _attach_urls(visible_issues(request.user, snap))
    counts = svc.count_levels(issues)
    loads = snap.loads(week)
    everyone = sees_everyone(request.user)
    if everyone:
        stats = [
            {"label": "Critical", "value": counts[svc.RED], "note": "need action"},
            {"label": "To check", "value": counts[svc.AMBER], "note": "warnings"},
            {"label": "Over capacity", "value": sum(1 for w in loads.values() if w.level == svc.OVER),
             "note": f"{term_form('tier.instructor', 'plural_lower')} this week"},
            {"label": "Unassigned topics", "value": sum(1 for i in issues if i.kind == "unassigned"),
             "note": f"across current {term_form('batch', 'plural_lower')}"},
        ]
        if not detail:
            stats = stats[:2]
        my_load = None
    else:
        stats = []
        my_load = loads.get(request.user.pk)
    shown_issues = issues if detail else issues[:SIMPLE_ISSUES]
    return render(request, "capacity/index.html", {
        "detail": detail,
        "issues": shown_issues,
        "more_issues": len(issues) - len(shown_issues),
        "stats": stats,
        "everyone": everyone,
        "my_load": my_load,
        "week": week,
        "can_edit_profiles": can_edit_profiles(request.user),
        "batches": [b for b in snap.batches if can_view_batch(request.user, b)],
    })


# --- Assignment matrix ---------------------------------------------------------------------------


@staff_required
def assignments(request):
    """Pick a batch for the matrix (keeps an optional domain filter from the coverage chart)."""
    batches = [b for b in svc.active_batches() if can_view_batch(request.user, b)]
    domain = request.GET.get("domain", "")
    if len(batches) == 1:
        url = reverse("capacity:matrix", args=[batches[0].code])
        return redirect(f"{url}?domain={domain}" if domain else url)
    return render(request, "capacity/assignments.html", {"batches": batches, "domain": domain})


def _option_label(profile, wl, away):
    parts = [profile.name, f"{wl.load:g}/{wl.capacity} {wl.word}"]
    if away:
        parts.append("away")
    return " · ".join(parts)


def _matrix_groups(batch, slots, snap, domain_filter):
    rows = {r.pk: r for r in TopicRow.objects.filter(pk__in=[s.row_id for s in slots])
            .select_related("domain__parent", "sub_domain", "week")}
    contact = svc.contact_by_week(snap.slots)
    cache = {}

    def wl(uid, week):
        key = (uid, week)
        if key not in cache:
            cache[key] = svc.week_load(snap.profiles[uid], week, contact.get(key, 0), snap.amber, snap.red,
                                       snap.duty_weeks.get(key, 0), snap.dev_weeks.get(key, 0))
        return cache[key]

    issues_by_row, overloads = {}, {}
    for issue in snap.issues():
        if issue.batch_code == batch.code and issue.row_id:
            issues_by_row.setdefault(issue.row_id, []).append(issue)
        elif issue.kind == "overload":
            overloads[(issue.user_id, issue.week)] = issue

    # Open development items towards a domain put that person in a "developing" group of its rows.
    developing = {}
    for d in snap.duties:
        if d.development and d.domain_id and not d.finished_on:
            developing.setdefault(d.user_id, set()).add(d.domain_id)
    groups = OrderedDict()
    for s in slots:
        r = rows[s.row_id]
        top = r.domain.parent or r.domain
        sub = r.sub_domain or (r.domain if r.domain.parent_id else None)
        if domain_filter and domain_filter not in {top.pk, r.domain_id, r.sub_domain_id}:
            continue
        qualified, learning, others = [], [], []
        for uid, prof in snap.profiles.items():
            load = wl(uid, s.week)
            option = {"id": uid, "label": _option_label(prof, load, svc.is_away(snap.absences, uid, s.week))}
            if prof.qualified & s.domain_ids:
                qualified.append(option)
            elif developing.get(uid, set()) & s.domain_ids:
                learning.append(option)
            else:
                others.append(option)
        # The row's own checks, and an overload of its main that week (a person-week check).
        row_issues = issues_by_row.get(s.row_id, []) + [i for i in [overloads.get((s.main_id, s.week))] if i]
        row_issues = sorted(row_issues, key=lambda i: svc.LEVEL_ORDER[i.level])
        group = groups.setdefault(top.pk, {"domain": top, "subs": OrderedDict()})
        sub_group = group["subs"].setdefault(sub.pk if sub else 0, {"domain": sub, "rows": []})
        sub_group["rows"].append({
            "slot": s, "row": r, "qualified": qualified, "developing": learning, "others": others,
            "main": snap.profiles.get(s.main_id), "standby": snap.profiles.get(s.standby_id),
            "issue": row_issues[0] if row_issues else None,
        })
    return list(groups.values())


@staff_required
def matrix(request, code):
    batch = get_object_or_404(Batch.objects.select_related("course_version__course"), code=code)
    if not can_view_batch(request.user, batch):
        raise PermissionDenied
    site = SiteSettings.get()
    snap = svc.Snapshot(site)
    if batch.pk not in {b.pk for b in snap.batches}:
        # Closed batch: read it on its own so its rows still show.
        snap = svc.Snapshot(site, batches=[batch])
    slots = [s for s in snap.slots if s.batch_id == batch.pk]
    try:
        domain_filter = int(request.GET.get("domain") or 0)
    except ValueError:
        domain_filter = 0
    filter_domain = Domain.objects.filter(pk=domain_filter).first() if domain_filter else None
    editable = can_edit_assignments(request.user, batch) and batch.status != Batch.Status.CLOSED
    detail = detail_switch(request, "matrix")
    groups = _matrix_groups(batch, slots, snap, domain_filter)
    rows = [item for group in groups for sub in group["subs"].values() for item in sub["rows"]]
    # Plain by default: only the topics with a gap or a warning, in one table. "Show detail" (kept
    # in the session) shows every topic, grouped by domain. A domain filter (from Coverage) always
    # shows every topic of that domain, since that is what was asked for.
    show_all = detail or bool(filter_domain)
    return render(request, "capacity/matrix.html", {
        "batch": batch,
        "groups": groups if show_all else [],
        "attention": [] if show_all else [item for item in rows if item["issue"]],
        "show_all": show_all,
        "detail": detail,
        "topic_count": len(rows),
        "attention_count": sum(1 for item in rows if item["issue"]),
        "has_rows": bool(slots),
        "editable": editable,
        "filter_domain": filter_domain,
        "counts": svc.count_levels(snap.batch_issues(batch)),
    })


def _instructor(value):
    if not value:
        return None
    try:
        return User.objects.get(pk=int(value), tier="instructor", is_active=True)
    except (ValueError, User.DoesNotExist):
        raise Http404


@require_POST
@staff_required
def assign_row(request, code, row_id):
    batch = get_object_or_404(Batch, code=code)
    if not can_edit_assignments(request.user, batch) or batch.status == Batch.Status.CLOSED:
        raise PermissionDenied
    row = get_object_or_404(TopicRow, pk=row_id, week__version=batch.course_version_id)
    main, standby = _instructor(request.POST.get("main")), _instructor(request.POST.get("standby"))
    back = reverse("capacity:matrix", args=[batch.code])
    if request.POST.get("domain"):
        back += f"?domain={request.POST['domain']}"
    back += f"#row-{row.pk}"
    problem = svc.validate_pair(main and main.pk, standby and standby.pk)
    if problem:
        messages.error(request, f"{row.topic}: {problem} Nothing was saved.")
        return redirect(back)
    with transaction.atomic():
        assignment, created = Assignment.objects.get_or_create(batch=batch, topic_row=row)
        before = None if created else snapshot(assignment)
        assignment.main_instructor, assignment.standby_instructor = main, standby
        assignment.save()
        audit(request.user, "assignment.create" if created else "assignment.update", assignment, before,
              snapshot(assignment), request, summary=f"{batch.code}: {row.topic}")
    messages.success(request, f"Saved: {row.topic}.")
    return redirect(back)


@require_POST
@staff_required
def assign_all(request, code):
    """One Save for the whole page: every row whose main or standby was changed is saved.
    A row with a problem is left as it was and named; the other rows are still saved."""
    batch = get_object_or_404(Batch, code=code)
    if not can_edit_assignments(request.user, batch) or batch.status == Batch.Status.CLOSED:
        raise PermissionDenied
    back = reverse("capacity:matrix", args=[batch.code])
    if request.POST.get("domain"):
        back += f"?domain={request.POST['domain']}"
    wanted = {}
    for key in request.POST:
        kind, _, row_id = key.partition("_")
        if kind in ("main", "standby") and row_id.isdigit():
            wanted.setdefault(int(row_id), {})[kind] = request.POST[key]
    rows = {r.pk: r for r in TopicRow.objects.filter(pk__in=wanted, week__version=batch.course_version_id)}
    current = {a.topic_row_id: a for a in Assignment.objects.filter(batch=batch, topic_row__in=rows)}
    saved, problems = 0, []
    for row_id, row in rows.items():
        picks, assignment = wanted[row_id], current.get(row_id)
        old = (assignment.main_instructor_id, assignment.standby_instructor_id) if assignment else (None, None)
        # A row that shows only one of the two lists keeps the other as it is.
        main = _instructor(picks["main"]) if "main" in picks else None
        standby = _instructor(picks["standby"]) if "standby" in picks else None
        new = (main.pk if main else (old[0] if "main" not in picks else None),
               standby.pk if standby else (old[1] if "standby" not in picks else None))
        if new == old:
            continue
        problem = svc.validate_pair(*new)
        if problem:
            problems.append(f"{row.topic}: {problem}")
            continue
        with transaction.atomic():
            created = assignment is None
            if created:
                assignment = Assignment(batch=batch, topic_row=row)
            before = None if created else snapshot(assignment)
            assignment.main_instructor_id, assignment.standby_instructor_id = new
            assignment.save()
            audit(request.user, "assignment.create" if created else "assignment.update", assignment, before,
                  snapshot(assignment), request, summary=f"{batch.code}: {row.topic}")
        saved += 1
    if saved:
        messages.success(request, f"Saved {saved} topic{'s' if saved != 1 else ''}.")
    for text in problems[:5]:
        messages.error(request, f"Not saved. {text}")
    if len(problems) > 5:
        messages.error(request, f"{len(problems) - 5} more topics were not saved for the same kind of reason.")
    if not saved and not problems:
        messages.info(request, "Nothing was changed, so there was nothing to save.")
    return redirect(back)


# --- Load board ------------------------------------------------------------------------------------


def _people_for(user, snap):
    if sees_everyone(user):
        return list(snap.profiles.values())
    return [p for p in snap.profiles.values() if p.user_id == user.pk]


@staff_required
def load_board(request):
    site = SiteSettings.get()
    snap = svc.Snapshot(site)
    week = _parse_week(request.GET.get("week"))
    loads = snap.loads(week)
    rows = []
    for prof in _people_for(request.user, snap):
        away = svc.absences_in_week(snap.absences, prof.user_id, week)
        rows.append({"profile": prof, "load": loads[prof.user_id], "away": away})
    rows.sort(key=lambda r: (-r["load"].pct, r["profile"].name.lower()))
    return render(request, "capacity/load.html", {
        "rows": rows,
        "week": week,
        "week_end": week + datetime.timedelta(days=6),
        "prev": week - datetime.timedelta(weeks=1),
        "next": week + datetime.timedelta(weeks=1),
        "this_week": svc.week_start(_today()),
        "budget": svc.site_week_budget(site, week),
        "everyone": sees_everyone(request.user),
    })


@staff_required
def load_person(request, user_id):
    person = get_object_or_404(User, pk=user_id, tier="instructor")
    if not (sees_everyone(request.user) or person.pk == request.user.pk):
        raise PermissionDenied
    site = SiteSettings.get()
    snap = svc.Snapshot(site)
    week = _parse_week(request.GET.get("week"))
    prof = snap.profiles.get(person.pk) or svc.profile_for(person, site)
    contact = svc.contact_by_week(snap.slots).get((person.pk, week), 0)
    load = svc.week_load(prof, week, contact, snap.amber, snap.red, snap.duty_weeks.get((person.pk, week), 0),
                         snap.dev_weeks.get((person.pk, week), 0))
    teaching = [s for s in snap.slots if week in s.weeks and person.pk in (s.main_id, s.standby_id)]
    sunday = week + datetime.timedelta(days=6)
    duties = [d for d in snap.duties if d.user_id == person.pk and d.hours and d.is_open_on(week, sunday)]
    return render(request, "capacity/load_person.html", {
        "person": person,
        "profile": prof,
        "load": load,
        "week": week,
        "prev": week - datetime.timedelta(weeks=1),
        "next": week + datetime.timedelta(weeks=1),
        "teaching": teaching,
        "duties": duties,
        "without_hours": svc.without_hours(snap.duties, person.pk, week, sunday),
        "period_minutes": site.period_minutes,
        "away": svc.absences_in_week(snap.absences, person.pk, week),
    })


# --- Coverage --------------------------------------------------------------------------------------


@staff_required
def coverage(request):
    site = SiteSettings.get()
    batches = [b for b in svc.active_batches() if can_view_batch(request.user, b)]
    chosen = request.GET.get("batch", "")
    if chosen:
        batches = [b for b in batches if b.code == chosen]
    unit = "hours" if request.GET.get("unit") == "hours" else "periods"
    slots = svc.gather_slots(batches)
    domains = {d.pk: d for d in Domain.objects.all()}

    def domain_of(slot):
        d = domains[slot.domain_id]
        top = d.parent_id or d.pk
        sub = slot.sub_domain_id or (d.pk if d.parent_id else None)
        return top, sub

    totals = svc.coverage(slots, domain_of)
    try:
        expanded = int(request.GET.get("domain") or 0)
    except ValueError:
        expanded = 0
    biggest = max((t["periods"] for t in totals.values()), default=0)

    def amount(periods):
        return svc.periods_to_hours(periods, site.period_minutes) if unit == "hours" else periods

    def bar_link(domain_id):
        if chosen:
            return f"{reverse('capacity:matrix', args=[chosen])}?domain={domain_id}"
        return f"{reverse('capacity:assignments')}?domain={domain_id}"

    bars = []
    for top_id, t in sorted(totals.items(), key=lambda kv: -kv[1]["periods"]):
        subs = [
            {"domain": domains[sid], "value": amount(n), "pct": round(n * 100 / biggest) if biggest else 0,
             "url": bar_link(sid)}
            for sid, n in sorted(t["subs"].items(), key=lambda kv: -kv[1])
        ] if top_id == expanded else []
        bars.append({
            "domain": domains[top_id], "value": amount(t["periods"]),
            "pct": round(t["periods"] * 100 / biggest) if biggest else 0,
            "url": bar_link(top_id), "expanded": top_id == expanded, "has_subs": bool(t["subs"]), "subs": subs,
        })
    return render(request, "capacity/coverage.html", {
        "bars": bars, "unit": unit, "chosen": chosen, "expanded": expanded,
        "batch_choices": [b for b in svc.active_batches() if can_view_batch(request.user, b)],
    })


# --- Leave and availability ------------------------------------------------------------------------


@staff_required
def leave_list(request):
    everyone = sees_everyone(request.user)
    qs = LeaveEntry.objects.select_related("user", "recommended_cover").filter(end__gte=_today())
    if not everyone or request.GET.get("mine"):
        qs = qs.filter(user=request.user)
    return render(request, "capacity/leave_list.html", {
        "entries": qs.order_by("start", "user__display_name"),
        "everyone": everyone,
        "mine": bool(request.GET.get("mine")),
    })


def _propose_cover(user, start, end, cover):
    """Hand open tasks to the cover person through the planner, when the planner offers it."""
    try:
        from planner.services import propose_cover
    except Exception:
        return None
    try:
        return propose_cover(user, start, end, cover)
    except Exception:
        return None


def _leave_form(request, entry=None):
    everyone = sees_everyone(request.user)
    form = LeaveForm(request.POST or None, instance=entry, actor=request.user, can_choose_person=everyone)
    if request.method == "POST" and form.is_valid():
        person = form.get_person()
        if not can_manage_leave_for(request.user, person):
            raise PermissionDenied
        before = snapshot(entry) if entry else None
        saved = form.save()
        audit(request.user, "leave.update" if entry else "leave.create", saved, before, snapshot(saved), request)
        text = "Leave saved."
        if saved.is_away and saved.recommended_cover:
            result = _propose_cover(saved.user, saved.start, saved.end, saved.recommended_cover)
            if result is not None:
                text = f"Leave saved. Your open tasks were offered to {saved.recommended_cover.name}."
        messages.success(request, text)
        return redirect("capacity:leave")
    return render(request, "capacity/leave_form.html", {"form": form, "entry": entry})


@staff_required
def leave_new(request):
    return _leave_form(request)


@staff_required
def leave_edit(request, pk):
    entry = get_object_or_404(LeaveEntry, pk=pk)
    if not can_manage_leave_for(request.user, entry.user):
        raise PermissionDenied
    return _leave_form(request, entry)


@require_POST
@staff_required
def leave_delete(request, pk):
    entry = get_object_or_404(LeaveEntry, pk=pk)
    if not can_manage_leave_for(request.user, entry.user):
        raise PermissionDenied
    before = snapshot(entry)
    audit(request.user, "leave.delete", entry, before, None, request)
    entry.delete()
    messages.success(request, "Leave entry removed.")
    return redirect("capacity:leave")


# --- Instructor profiles ---------------------------------------------------------------------------


@staff_required
@screen_for("supervisor", "coordinator")
def instructor_list(request):
    if not sees_everyone(request.user):
        raise PermissionDenied
    site = SiteSettings.get()
    profiles = svc.gather_profiles(site)
    domains = {d.pk: d for d in Domain.objects.all()}
    people = []
    for user in svc.instructors():
        prof = profiles[user.pk]
        people.append({"user": user, "profile": prof,
                       "domains": ", ".join(sorted(domains[d].code for d in prof.qualified if d in domains))})
    return render(request, "capacity/instructors.html", {
        "people": people, "can_edit": can_edit_profiles(request.user),
    })


@staff_required
@screen_for("supervisor")
def instructor_edit(request, user_id):
    if not can_edit_profiles(request.user):
        raise PermissionDenied
    person = get_object_or_404(User, pk=user_id, tier="instructor")
    profile, _ = InstructorProfile.objects.get_or_create(user=person)
    site = SiteSettings.get()
    before = snapshot(profile)
    before["qualified_domains"] = sorted(profile.qualified_domains.values_list("pk", flat=True))
    form = ProfileForm(request.POST or None, instance=profile, site=site)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        after = snapshot(saved)
        after["qualified_domains"] = sorted(saved.qualified_domains.values_list("pk", flat=True))
        audit(request.user, "instructor_profile.update", saved, before, after, request, summary=person.name)
        messages.success(request, f"Saved {person.name}'s profile.")
        return redirect("capacity:instructors")
    return render(request, "capacity/instructor_form.html", {"form": form, "person": person})


# --- Dashboard -------------------------------------------------------------------------------------


def _int_param(request, name):
    try:
        return int(request.GET.get(name) or 0) or None
    except (TypeError, ValueError):
        return None


def _date_param(request, name):
    try:
        return datetime.date.fromisoformat(request.GET.get(name) or "")
    except ValueError:
        return None


def _month_param(request, today):
    try:
        year, month = (int(p) for p in (request.GET.get("month") or "").split("-"))
        return datetime.date(year, month, 1)
    except (TypeError, ValueError):
        return today.replace(day=1)


@staff_required
def dashboard(request):
    """Classes planned today, the year's planned commitment and this week's load (plain view);
    "Show detail" adds instructor x course bars and the instructor x domain matrix.
    Supervisors, coordinators and Super Admin see everyone; an instructor sees only their own:
    the page is built from their data alone, and asking for anybody else is refused."""
    from urllib.parse import urlencode

    from . import dashboard as dash

    site = SiteSettings.get()
    user = request.user
    everyone = sees_everyone(user)
    today = _today()
    who = _int_param(request, "who")
    if who and not everyone and who != user.pk:
        raise PermissionDenied
    if not everyone:
        who = None
    course_id = _int_param(request, "course")
    domain_id = None if course_id else _int_param(request, "domain")
    scope = "teaching" if request.GET.get("scope") == "teaching" else "all"
    month = _month_param(request, today)
    week = _date_param(request, "week")
    detail = detail_switch(request, "dashboard")
    data = dash.build(user, site, today, month=month, who=who, course_id=course_id, domain_id=domain_id,
                      day=_date_param(request, "day"), week=svc.week_start(week) if week else None,
                      detail=detail, everyone=everyone, scope=scope)
    if who and who not in data["names"]:
        data = dash.build(user, site, today, month=month, course_id=course_id, domain_id=domain_id,
                          day=_date_param(request, "day"), week=svc.week_start(week) if week else None,
                          detail=detail, everyone=everyone, scope=scope)
        who = None
    base = {"month": f"{month:%Y-%m}", "who": who, "course": course_id, "domain": domain_id,
            "scope": "teaching" if scope == "teaching" else None,
            "week": f"{week:%Y-%m-%d}" if week else None}

    def link(**changes):
        params = {k: v for k, v in dict(base, **changes).items() if v not in (None, "")}
        return "?" + urlencode(params) if params else "?"

    data.update({
        "detail": detail,
        "links": {
            "prev_month": link(month=f"{data['prev_month']:%Y-%m}", day=None),
            "next_month": link(month=f"{data['next_month']:%Y-%m}", day=None),
            "this_month": link(month=None, day=None),
            "teaching": link(scope="teaching"), "all": link(scope=None),
            "day": link(day=None) + ("&" if link(day=None) != "?" else "") + "day=",
            "prev_week": link(week=f"{data['prev_week']:%Y-%m-%d}") if detail else "",
            "next_week": link(week=f"{data['next_week']:%Y-%m-%d}") if detail else "",
            "this_week": link(week=None) if detail else "",
        },
        "site": site,
        "amber": site.overload_amber_pct, "red": site.overload_red_pct,
        "period_minutes": site.period_minutes,
    })
    if data["selected_day"]:
        data["links"]["prev_day"] = link(day=f"{data['selected_day'] - datetime.timedelta(days=1):%Y-%m-%d}")
        data["links"]["next_day"] = link(day=f"{data['selected_day'] + datetime.timedelta(days=1):%Y-%m-%d}")
    return render(request, "capacity/dashboard.html", data)


# --- Capability development --------------------------------------------------------------------------


def _year_param(request, today):
    try:
        year = int(request.GET.get("year") or 0)
    except ValueError:
        year = 0
    return year if 2000 <= year <= 2100 else today.year


@staff_required
def development(request):
    """Development of every instructor in a year (supervisors, coordinators, Super Admin). An
    instructor is taken to their own page."""
    from . import development as dev

    user = request.user
    if not sees_everyone(user):
        return redirect(f"{reverse('capacity:development_person', args=[user.pk])}?{request.GET.urlencode()}")
    site = SiteSettings.get()
    today = _today()
    year = _year_param(request, today)
    sort = request.GET.get("sort") or "name"
    data = dev.Year(site, year, today=today)
    rows, summary = data.team(sort)
    detail = detail_switch(request, "development")
    return render(request, "capacity/development.html", {
        "year": year, "rows": rows, "summary": summary, "sort": sort, "detail": detail,
        "matrix": data.matrix() if detail else None, "trend": data.by_month() if detail else None,
        "history_from": data.history_from, "years": [year - 1, year + 1], "today": today,
    })


@staff_required
def development_person(request, user_id):
    """One instructor's development in a year: timeline, capability profile (start of year and
    now), development days and hours by domain. Everyone-roles, or the person themselves."""
    from . import development as dev
    from .dashboard import CELL, LEFT, PITCH, TOP, month_labels

    person = get_object_or_404(User, pk=user_id, tier="instructor")
    if not (sees_everyone(request.user) or person.pk == request.user.pk):
        raise PermissionDenied
    site = SiteSettings.get()
    today = _today()
    year = _year_param(request, today)
    data = dev.Year(site, year, user_ids={person.pk}, today=today)
    if person.pk not in data.profiles:
        data.profiles[person.pk] = svc.profile_for(person, site)
        data.now[person.pk] = set()
        data.start[person.pk] = set()
    row = data.row(person.pk)
    cells = data.day_cells(person.pk, today)
    now, start = data.now.get(person.pk, set()), data.start.get(person.pk, set())
    gained_on = {name: (on, code, title) for name, on, code, title in row["gained"]}
    profile = [{"name": data.domains.get(d, ""), "at_start": d in start, "now": d in now,
                "gained": gained_on.get(data.domains.get(d, ""))}
               for d in sorted(now | start, key=lambda d: data.domains.get(d, ""))]
    return render(request, "capacity/development_person.html", {
        "person": person, "year": year, "row": row, "timeline": data.timeline(person.pk),
        "months": dev.MONTHS, "profile": profile, "by_domain": data.by_domain(person.pk),
        "trend": data.by_month(person.pk), "cells": cells, "month_labels": month_labels(cells),
        "grid_width": LEFT + ((datetime.date(year, 12, 31) - svc.week_start(datetime.date(year, 1, 1))).days // 7 + 1) * PITCH,
        "grid_height": TOP + 7 * PITCH, "cell": CELL,
        "weekdays": [(TOP + i * PITCH + CELL - 2, name) for i, name in ((0, "Mon"), (2, "Wed"), (4, "Fri"))],
        "everyone": sees_everyone(request.user), "history_from": data.history_from, "today": today,
        "years": [year - 1, year + 1],
    })


@staff_required
def development_export(request):
    """CSV of the year's development items: everyone for everyone-roles, otherwise one's own."""
    import csv

    from django.http import HttpResponse

    from . import development as dev

    today = _today()
    year = _year_param(request, today)
    user_ids = None if sees_everyone(request.user) else {request.user.pk}
    data = dev.Year(SiteSettings.get(), year, user_ids=user_ids, today=today)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="development-{year}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    for row in data.export_rows():
        writer.writerow(row)
    return response


@staff_required
def person_brief(request):
    """The brief beside a person picker (load that week, capability, fit with the work's domain),
    as an HTML fragment. Only for those who allot work; anyone else gets 403."""
    from planner.permissions import can_set_planned_hours

    from . import development as dev

    if not can_set_planned_hours(request.user):
        raise PermissionDenied
    person = _int_param(request, "person")
    day = _date_param(request, "day") or _today()
    brief = dev.person_brief(person, day, SiteSettings.get(), _int_param(request, "domain")) if person else None
    return render(request, "capacity/_person_brief.html", {"brief": brief})
