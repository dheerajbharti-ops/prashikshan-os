"""Courses: list, course page, version compare, domains, pathway, frameworks and timetable.

Staff read everything; a Super Admin also edits. Students see only their own batch timetable.
"""
import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import audit, snapshot
from accounts.permissions import can_view_batch, super_admin_required, tier_required
from capacity.models import Batch
from org.models import SiteSettings
from org.terms import all_terms, term_form

from . import plan_changes, services
from .forms import CourseForm, TopicRowForm, VersionForm, WeekForm
from .models import Course, CourseVersion, TopicRow, Week

staff_required = tier_required("instructor")


def can_edit_courses(user):
    """Add courses and versions and edit them directly: a Super Admin. Everyone else changes a
    batch's training plan through a draft and its gates (courses.plan_changes)."""
    return user.is_authenticated and user.is_super_admin


def can_edit_version(user, version):
    """Weeks and topics of `version`: a Super Admin edits approved versions directly; a draft is
    edited only while its change is a draft or returned, by the people the change allows."""
    if not user.is_authenticated:
        return False
    if version.is_draft:
        return plan_changes.editable_draft(user, version) is not None
    return user.is_super_admin


def _version_or_403(request, version):
    if not can_edit_version(request.user, version):
        raise PermissionDenied


# A student sees a timetable only once the batch is confirmed: a draft or a
# batch still waiting for approval may change, so its dates are not shown to students.
STUDENT_VISIBLE = (Batch.Status.LIVE, Batch.Status.CLOSED)
_ENROLLED = ("invited", "active")


def _student_batches(user):
    """Confirmed batches this student is enrolled in (and has not left)."""
    return (Batch.objects.filter(enrollments__student=user, enrollments__status__in=_ENROLLED,
                                 status__in=STUDENT_VISIBLE)
            .select_related("course_version__course").distinct().order_by("-start_date"))


def student_awaiting(user):
    """Batches the student is enrolled in that are not confirmed yet."""
    return (Batch.objects.filter(enrollments__student=user, enrollments__status__in=_ENROLLED)
            .exclude(status__in=STUDENT_VISIBLE).distinct().order_by("start_date"))


def default_batch(batches, today):
    """The batch running today, else the next one to start, else the most recent."""
    running = [b for b in batches if b.start_date <= today <= b.end_date]
    if running:
        return running[0]
    upcoming = sorted((b for b in batches if b.start_date > today), key=lambda b: b.start_date)
    if upcoming:
        return upcoming[0]
    return max(batches, key=lambda b: b.end_date, default=None)


def _pick_version(course, label):
    if label:
        version = course.versions.filter(label=label).first()
        if version is None:
            raise Http404
        return version
    return course.current_version or course.versions.first()


def _course_or_404(code):
    return get_object_or_404(Course, code__iexact=code)


# --------------------------------------------------------------------------- reading


@tier_required("student", "instructor")
def index(request):
    if request.user.is_student:
        return timetable(request)  # a student's courses page is their batch timetable
    return render(request, "courses/index.html", {
        "cards": services.course_cards(), "can_edit": can_edit_courses(request.user), "section": "courses",
    })


# The two switches of the syllabus page. `?changes=1` / `?map=1` turn one on, `=0` off; the
# choice is kept in the person's session, so it stays as they move from course to course.
SYLLABUS_SWITCHES = ("changes", "map")


def syllabus_switch(request, name):
    key = f"syllabus_{name}"
    value = request.GET.get(name)
    if value in ("0", "1"):
        request.session[key] = value == "1"
    return bool(request.session.get(key, False))


def _syllabus_weeks(summary, overlay):
    """The weeks of the page, each with `lines`: [{"row", "tag", "removed"}] in day order. With the
    changes overlay, a removed topic is shown in the week it had in the baseline (a week the shown
    version does not have is added at the end, marked `only_base`)."""
    weeks = summary["weeks"]
    tags = overlay["tags"] if overlay else {}
    for w in weeks:
        w["lines"] = [{"row": r, "tag": tags.get(r.pk), "removed": False} for r in w["rows"]]
        w["only_base"] = False
    if overlay:
        by_number = {w["week"].number: w for w in weeks}
        extra = {}
        for gone in overlay["removed"]:
            old = gone["row"]
            target = by_number.get(old.week.number) or extra.setdefault(old.week.number, {
                "week": old.week, "rows": [], "lines": [], "totals": services.empty_totals(), "only_base": True})
            target["lines"].append({"row": old, "tag": gone["tag"], "removed": True})
        weeks = weeks + [extra[n] for n in sorted(extra)]
        for w in weeks:
            w["lines"].sort(key=lambda line: (line["row"].day, line["removed"], line["row"].order))
    for w in weeks:
        w["changed"] = sum(1 for line in w["lines"] if line["tag"])
    return weeks


@staff_required
def course_detail(request, code):
    """The syllabus: Day | Topic | Periods per week. Two switches add detail in place:
    "Show changes" (how this version differs from a baseline) and "Show mapping" (domains)."""
    course = _course_or_404(code)
    version = _pick_version(course, request.GET.get("v"))
    versions = list(course.versions.all())
    site = SiteSettings.get()
    summary = services.version_summary(version) if version else {"weeks": [], "totals": services.empty_totals(),
                                                                 "weeks_count": 0}
    certs, roles = services.course_extras(version) if version else ([], [])
    hours = round(summary["totals"]["total"] * site.period_minutes / 60, 1)
    show_changes = syllabus_switch(request, "changes")
    show_map = syllabus_switch(request, "map")
    can_compare = bool(version) and len(versions) > 1
    base = overlay = None
    if can_compare:
        label = request.GET.get("base")
        base = next((v for v in versions if v.label == label and v.pk != version.pk), None) if label else None
        base = base or services.default_baseline(version, versions)
    if can_compare and show_changes and base is not None:
        overlay = services.change_overlay(base, version)
    strip = services.domain_strip(services.domain_breakdown(version, site.period_minutes)) if version and show_map else []
    return render(request, "courses/detail.html", {
        "course": course, "version": version, "versions": versions, "summary": summary,
        "weeks": _syllabus_weeks(summary, overlay), "hours": hours, "certs": certs, "roles": roles,
        "goals": course.end_goals.all(), "can_edit": can_edit_courses(request.user), "section": "courses",
        "can_edit_weeks": bool(version) and can_edit_version(request.user, version),
        "draft_change": _draft_change(version),
        "can_compare": can_compare, "show_changes": bool(overlay), "show_map": bool(version) and show_map,
        "base": base, "bases": [v for v in versions if version and v.pk != version.pk], "overlay": overlay,
        "strip": strip,
    })


def _draft_change(version):
    if version is None or not version.is_draft:
        return None
    from .models import PlanChange

    return PlanChange.objects.select_related("batch").filter(version=version).first()


@staff_required
def course_compare(request, code):
    course = _course_or_404(code)
    versions = list(course.versions.order_by("label"))
    if len(versions) < 2:
        messages.info(request, "This course has only one version, so there is nothing to compare.")
        return redirect("courses:detail", code=course.code)
    labels = [v.label for v in versions]
    old_label = request.GET.get("a") or labels[-2]
    new_label = request.GET.get("b") or labels[-1]
    old, new = _pick_version(course, old_label), _pick_version(course, new_label)
    items = services.compare_versions(old, new) if old.pk != new.pk else []
    return render(request, "courses/compare.html", {
        "course": course, "versions": versions, "old": old, "new": new, "items": items,
        "counts": services.compare_counts(items), "same_version": old.pk == new.pk, "section": "courses",
    })


@staff_required
def course_domains(request, code):
    course = _course_or_404(code)
    version = _pick_version(course, request.GET.get("v"))
    unit = "hours" if request.GET.get("unit") == "hours" else "periods"
    site = SiteSettings.get()
    items = services.domain_breakdown(version, site.period_minutes) if version else []
    return render(request, "courses/domains.html", {
        "course": course, "version": version, "items": items, "unit": unit,
        "period_minutes": site.period_minutes, "section": "courses",
    })


@staff_required
def pathway(request):
    return render(request, "courses/pathway.html", {
        "layout": services.pathway_layout(), "section": "pathway", "can_edit": can_edit_courses(request.user),
    })


@staff_required
def frameworks(request):
    course = None
    mapping = []
    code = request.GET.get("course")
    if code:
        course = _course_or_404(code)
        version = course.current_version
        mapping = services.course_framework_map(version) if version else []
    return render(request, "courses/frameworks.html", {
        "crosswalk": services.crosswalk(), "courses": Course.objects.all(), "course": course, "mapping": mapping,
        "section": "frameworks", "can_edit": can_edit_courses(request.user),
    })


def _parse_month(value, fallback):
    try:
        year, month = (int(p) for p in (value or "").split("-")[:2])
        return datetime.date(year, month, 1)
    except (TypeError, ValueError):
        return fallback.replace(day=1)


def _timetable_batches(user):
    """Batches whose timetable a staff member may open: every batch
    for those who see everything; otherwise the batches they lead or assist, or teach in."""
    from django.db.models import Q

    qs = Batch.objects.select_related("course_version__course").order_by("-start_date", "code")
    if user.can_supervise or user.can_coordinate:
        return qs
    return qs.filter(Q(senior_instructor=user) | Q(assistant_instructor=user) | Q(assignments__main_instructor=user)
                     | Q(assignments__standby_instructor=user)).distinct()


@tier_required("student", "instructor")
def timetable(request):
    user = request.user
    today = timezone.localdate()
    if user.is_student:
        batches = _student_batches(user)
    else:
        batches = _timetable_batches(user)
    batch = None
    tt = None
    course = version = None
    start = None
    code = request.GET.get("batch")
    if code:
        batch = Batch.objects.filter(code=code).select_related("course_version__course").first()
        if batch is None:
            raise Http404
        if user.is_student:
            allowed = batches.filter(pk=batch.pk).exists()
        else:
            allowed = can_view_batch(user, batch) or batches.filter(pk=batch.pk).exists()
        if not allowed:
            raise PermissionDenied
        tt = services.timetable(batch)
    elif not user.is_student and request.GET.get("course"):
        course = _course_or_404(request.GET["course"])
        label = request.GET.get("v")
        version = (course.versions.filter(label=label).first() if label else None) or _pick_version(course, None)
        try:
            start = datetime.date.fromisoformat(request.GET.get("start", ""))
        except ValueError:
            start = None
        if version and start:
            tt = services.timetable_for(version, start)
    elif user.is_student:
        chosen = default_batch(list(batches), today)
        if chosen:
            return redirect(f"{reverse('courses:timetable')}?batch={chosen.code}")
    ctx = {
        "batches": batches, "batch": batch, "tt": tt, "course": course, "version": version, "start": start,
        "courses": Course.objects.all() if not user.is_student else [], "section": "timetable",
        "awaiting": student_awaiting(user).first() if user.is_student and not batches else None,
        "view": "month" if request.GET.get("view") == "month" else "week",
    }
    if tt is not None:
        base = request.GET.copy()
        for k in ("view", "week", "month"):
            base.pop(k, None)
        ctx["base_query"] = base.urlencode()
        weeks = list(range(1, max(tt.week_numbers() or [1]) + 1))
        if ctx["view"] == "week":
            current = next((d.week for d in tt.days if d.date >= today), weeks[0]) if tt.start <= today else weeks[0]
            try:
                current = int(request.GET.get("week", current))
            except ValueError:
                current = weeks[0]
            current = min(max(current, weeks[0]), weeks[-1])
            window = [tt.start + datetime.timedelta(days=7 * (current - 1) + i) for i in range(7)]
            placed = tt.by_date()
            ctx.update({
                "weeks": weeks, "week": current,
                "days": [{"date": d, "entry": placed.get(d), "closed": tt.closed.get(d, "")} for d in window],
                "unplaced": [(r, why) for r, why in tt.unplaced if r.week.number == current],
            })
        else:
            first = _parse_month(request.GET.get("month"), today if tt.start <= today <= tt.last_day else tt.start)
            prev_month = (first - datetime.timedelta(days=1)).replace(day=1)
            next_month = (first + datetime.timedelta(days=32)).replace(day=1)
            ctx.update({
                "month": first, "cells": services.month_grid(first.year, first.month, tt, today=today),
                "prev_month": prev_month.strftime("%Y-%m"), "next_month": next_month.strftime("%Y-%m"),
            })
    return render(request, "courses/timetable.html", ctx)


# --------------------------------------------------------------------------- editing (Super Admin)


def _form_page(request, form, title, submit, back, extra=None):
    return render(request, "courses/form.html", {"form": form, "title": title, "submit": submit, "back": back,
                                                 "section": "courses", **(extra or {})})


@super_admin_required
def course_new(request):
    form = CourseForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            course = form.save()
            form.save_goals()
            CourseVersion.objects.create(course=course, label=str(timezone.localdate().year), is_current=True)
        audit(request.user, "course.create", course, after=snapshot(course), request=request)
        messages.success(request, f"Course {course.code} added. Now add its weeks and topics.")
        return redirect("courses:detail", code=course.code)
    return _form_page(request, form, "Add a course", "Save course", reverse("courses:index"))


@super_admin_required
def course_edit(request, code):
    course = _course_or_404(code)
    before = snapshot(course)
    form = CourseForm(request.POST if request.method == "POST" else None, instance=course)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            form.save()
            form.save_goals()
        audit(request.user, "course.update", course, before, snapshot(course), request)
        messages.success(request, "Course saved.")
        return redirect("courses:detail", code=course.code)
    return _form_page(request, form, f"Edit {course.code}", "Save course", reverse("courses:detail", args=[course.code]))


@super_admin_required
def version_new(request, code):
    course = _course_or_404(code)
    form = VersionForm(request.POST if request.method == "POST" else None, course=course)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            version = CourseVersion.objects.create(course=course, label=form.cleaned_data["label"])
            source = form.cleaned_data.get("copy_from")
            if source:
                _copy_version(source, version)
            if form.cleaned_data["make_current"] or not course.versions.filter(is_current=True).exists():
                version.make_current()
        audit(request.user, "course_version.create", version, after=snapshot(version), request=request)
        messages.success(request, f"Version {version.label} added.")
        return redirect(f"{reverse('courses:detail', args=[course.code])}?v={version.label}")
    return _form_page(request, form, f"New version of {course.code}", "Add version",
                      reverse("courses:detail", args=[course.code]))


def _copy_version(source, target):
    plan_changes.copy_weeks(source, target)


@super_admin_required
@require_POST
def version_make_current(request, code, label):
    course = _course_or_404(code)
    version = get_object_or_404(CourseVersion, course=course, label=label)
    if version.is_draft:
        messages.error(request, "A draft becomes current only when its change is approved.")
        return redirect(f"{reverse('courses:detail', args=[course.code])}?v={version.label}")
    version.make_current()
    audit(request.user, "course_version.make_current", version, request=request,
          summary=f"{course.code} now uses version {version.label}")
    messages.success(request, f"Version {version.label} is now the current version.")
    return redirect(f"{reverse('courses:detail', args=[course.code])}?v={version.label}")


@staff_required
def week_new(request, code, label):
    course = _course_or_404(code)
    version = get_object_or_404(CourseVersion, course=course, label=label)
    _version_or_403(request, version)
    last = version.weeks.order_by("-number").first()
    form = WeekForm(request.POST if request.method == "POST" else None, version=version, initial={"number": (last.number + 1) if last else 1})
    back = f"{reverse('courses:detail', args=[course.code])}?v={version.label}"
    if request.method == "POST" and form.is_valid():
        week = form.save(commit=False)
        week.version = version
        week.save()
        audit(request.user, "week.create", week, after=snapshot(week), request=request)
        messages.success(request, f"Week {week.number} added.")
        return redirect(back)
    return _form_page(request, form, f"Add a week to {course.code} {version.label}", "Add week", back)


@staff_required
def week_edit(request, week_id):
    week = get_object_or_404(Week.objects.select_related("version__course"), pk=week_id)
    _version_or_403(request, week.version)
    before = snapshot(week)
    form = WeekForm(request.POST if request.method == "POST" else None, instance=week, version=week.version)
    back = f"{reverse('courses:detail', args=[week.version.course.code])}?v={week.version.label}"
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request.user, "week.update", week, before, snapshot(week), request)
        messages.success(request, "Week saved.")
        return redirect(back)
    return _form_page(request, form, f"Edit week {week.number}", "Save week", back)


@staff_required
def row_new(request, week_id):
    week = get_object_or_404(Week.objects.select_related("version__course"), pk=week_id)
    _version_or_403(request, week.version)
    day = request.GET.get("day", "1")
    day = int(day) if day.isdigit() and 1 <= int(day) <= 7 else 1
    last = week.rows.filter(day=day).order_by("-order").first()
    form = TopicRowForm(request.POST if request.method == "POST" else None, week=week, terms=all_terms(),
                        initial={"day": day, "order": (last.order + 1) if last else 1})
    back = f"{reverse('courses:detail', args=[week.version.course.code])}?v={week.version.label}"
    if request.method == "POST" and form.is_valid():
        row = form.save(commit=False)
        row.week = week
        row.save()
        form.save_m2m()
        audit(request.user, "topic_row.create", row, after=snapshot(row), request=request)
        messages.success(request, "Topic added.")
        return redirect(back)
    return _form_page(request, form, f"Add a topic to week {week.number}", "Add topic", back)


@staff_required
def row_edit(request, row_id):
    row = get_object_or_404(TopicRow.objects.select_related("week__version__course"), pk=row_id)
    _version_or_403(request, row.week.version)
    before = snapshot(row)
    form = TopicRowForm(request.POST if request.method == "POST" else None, instance=row, week=row.week, terms=all_terms())
    back = f"{reverse('courses:detail', args=[row.week.version.course.code])}?v={row.week.version.label}"
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request.user, "topic_row.update", row, before, snapshot(row), request)
        messages.success(request, "Topic saved.")
        return redirect(back)
    return _form_page(request, form, "Edit topic", "Save topic", back, {
        "delete_url": reverse("courses:row_delete", args=[row.pk]),
        "delete_note": f"Teaching assignments for this topic in any {term_form('batch', 'lower')} are removed with it."
        if row.assignments.exists() else "",
    })


@staff_required
@require_POST
def row_delete(request, row_id):
    row = get_object_or_404(TopicRow.objects.select_related("week__version__course"), pk=row_id)
    _version_or_403(request, row.week.version)
    back = f"{reverse('courses:detail', args=[row.week.version.course.code])}?v={row.week.version.label}"
    before = snapshot(row)
    audit(request.user, "topic_row.delete", row, before, None, request)
    row.delete()
    messages.success(request, "Topic removed.")
    return redirect(back)
