"""Planner screens: agenda, month, overview, activity pages and checklists."""
import calendar
import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import audit, snapshot
from accounts.permissions import can_view_batch, tier_required
from org.models import Holiday

from . import services
from .forms import ActivityForm, ChecklistAddForm, ChecklistItemForm, TemplateApplyForm
from .models import Activity, Category, ChecklistItem, ChecklistTemplate
from .permissions import can_edit_activity, can_tick_checklist_item

staff_only = tier_required("instructor")

PAST_DAYS = 90
AGENDA_LIMIT = 300


def _parse_date(value, default=None):
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        return default


def _filtered(request):
    """Activities matching the search box and category chip."""
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("cat", "").strip()
    qs = Activity.objects.select_related("category", "owner")
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(venue__icontains=q) | Q(resource_person__icontains=q))
    if cat:
        qs = qs.filter(category__key=cat)
    return qs, q, cat


def _chips(request, cat):
    """Category chips as links that keep the other filters."""
    params = request.GET.copy()
    chips = []
    for category in Category.objects.all():
        p = params.copy()
        p.pop("cat", None)
        pressed = category.key == cat
        if not pressed:
            p["cat"] = category.key
        chips.append({"label": category.label, "token": category.colour_token, "pressed": pressed, "query": p.urlencode()})
    return chips


def _day_label(day, today):
    if day == today:
        return "Today"
    if day == today + datetime.timedelta(days=1):
        return "Tomorrow"
    return ""


@staff_only
def index(request):
    """Agenda: upcoming days as a ledger list; past days behind a toggle."""
    today = timezone.localdate()
    qs, q, cat = _filtered(request)
    show_past = request.GET.get("past") == "1"
    if show_past:
        qs = qs.filter(end_date__gte=today - datetime.timedelta(days=PAST_DAYS))
    else:
        qs = qs.filter(end_date__gte=today)
    days = {}
    for activity in qs.order_by("start_date", "start_time", "title")[:AGENDA_LIMIT]:
        # Something already running shows under Today so nothing in progress is hidden.
        day = activity.start_date
        if day < today <= activity.end_date:
            day = today
        days.setdefault(day, []).append(activity)
    agenda = [
        {"date": d, "label": _day_label(d, today), "is_past": d < today, "items": items}
        for d, items in sorted(days.items())
    ]
    toggle = request.GET.copy()
    if show_past:
        toggle.pop("past", None)
    else:
        toggle["past"] = "1"
    return render(request, "planner/agenda.html", {
        "tab": "agenda", "agenda": agenda, "today": today, "q": q, "cat": cat, "chips": _chips(request, cat),
        "show_past": show_past, "toggle_query": toggle.urlencode(), "filtered": bool(q or cat),
        "any_activity": Activity.objects.exists(),
    })


@staff_only
def month(request):
    today = timezone.localdate()
    try:
        year = int(request.GET.get("y", today.year))
        mon = int(request.GET.get("m", today.month))
        first = datetime.date(year, mon, 1)
    except (TypeError, ValueError):
        first = today.replace(day=1)
    picked = _parse_date(request.GET.get("day"))
    cal = calendar.Calendar(firstweekday=0)
    weeks = cal.monthdatescalendar(first.year, first.month)
    grid_start, grid_end = weeks[0][0], weeks[-1][-1]
    qs, q, cat = _filtered(request)
    activities = list(qs.filter(start_date__lte=grid_end, end_date__gte=grid_start))
    holidays = {h.date: h.name for h in Holiday.objects.filter(date__range=(grid_start, grid_end))}
    cells = []
    for week in weeks:
        for day in week:
            events = [a for a in activities if a.start_date <= day <= a.end_date]
            cells.append({
                "date": day, "out": day.month != first.month, "today": day == today, "picked": day == picked,
                "holiday": holidays.get(day, ""), "events": events[:3], "more": max(0, len(events) - 3),
            })
    prev_month = (first - datetime.timedelta(days=1)).replace(day=1)
    next_month = (first + datetime.timedelta(days=32)).replace(day=1)
    day_items = [a for a in activities if picked and a.start_date <= picked <= a.end_date] if picked else []
    if picked and not (grid_start <= picked <= grid_end):
        day_items = list(qs.filter(start_date__lte=picked, end_date__gte=picked))
    return render(request, "planner/month.html", {
        "tab": "month", "first": first, "cells": cells, "today": today,
        "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        "prev": prev_month, "next": next_month, "picked": picked, "day_items": day_items,
        "q": q, "cat": cat, "chips": _chips(request, cat),
    })


@staff_only
def overview(request):
    data = services.overview(request.user)
    return render(request, "planner/overview.html", {"tab": "overview", "data": data, "today": timezone.localdate()})


@staff_only
def agenda_print(request):
    today = timezone.localdate()
    start = _parse_date(request.GET.get("from"), today)
    end = _parse_date(request.GET.get("to"), start + datetime.timedelta(days=30))
    qs, q, cat = _filtered(request)
    activities = qs.filter(start_date__lte=end, end_date__gte=start).order_by("start_date", "start_time")
    return render(request, "planner/agenda_print.html", {"activities": activities, "start": start, "end": end})


# ---------------------------------------------------------------------------
# Activity pages
# ---------------------------------------------------------------------------
def _clash_or_save(request, form, creating):
    """Clashes are shown before saving; the second press saves anyway. Never a block."""
    data = form.cleaned_data
    clashes = services.find_clashes(
        data.get("start_date"), data.get("end_date"), data.get("start_time"), data.get("end_time"),
        data.get("venue"), data.get("resource_person"), exclude_pk=form.instance.pk,
    )
    if clashes and not data.get("confirm_clash"):
        form.data = form.data.copy()
        form.data["confirm_clash"] = "True"
        return None, clashes
    return True, clashes


@staff_only
def activity_new(request):
    initial = {}
    day = _parse_date(request.GET.get("date"))
    if day:
        initial = {"start_date": day, "end_date": day}
    batch_code = request.GET.get("batch", "")
    if batch_code:
        from capacity.models import Batch

        batch = Batch.objects.filter(code=batch_code).exclude(status=Batch.Status.CLOSED).first()
        if batch:
            initial["batch"] = batch.pk
            course = Category.objects.filter(key="course").first()
            if course:
                initial["category"] = course.pk
    form = ActivityForm(request.POST or None, initial=initial, creating=True)
    clashes = []
    if request.method == "POST" and form.is_valid():
        ok, clashes = _clash_or_save(request, form, True)
        if ok:
            form.instance.owner = request.user
            activity = form.save()
            audit(request.user, "activity.create", activity, None, snapshot(activity), request)
            template = form.cleaned_data.get("template")
            if template:
                services.apply_template(activity, template)
            messages.success(request, "Activity saved.")
            return redirect("planner:activity", pk=activity.pk)
    return render(request, "planner/activity_form.html", {"form": form, "clashes": clashes, "creating": True})


@staff_only
def activity_edit(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    if not can_edit_activity(request.user, activity):
        raise PermissionDenied
    before = snapshot(activity)
    form = ActivityForm(request.POST or None, instance=activity)
    clashes = []
    if request.method == "POST" and form.is_valid():
        ok, clashes = _clash_or_save(request, form, False)
        if ok:
            form.save()
            audit(request.user, "activity.update", activity, before, snapshot(activity), request)
            messages.success(request, "Changes saved.")
            return redirect("planner:activity", pk=activity.pk)
    return render(request, "planner/activity_form.html", {"form": form, "clashes": clashes, "activity": activity})


@staff_only
@require_POST
def activity_delete(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    if not can_edit_activity(request.user, activity):
        raise PermissionDenied
    before = snapshot(activity)
    audit(request.user, "activity.delete", activity, before, None, request)
    activity.delete()
    messages.success(request, "Activity deleted.")
    return redirect("planner:index")


def _activity_context(request, activity):
    progress = services.checklist_progress(activity)
    tasks = services.visible_tasks(request.user).filter(activity=activity)
    return {
        "activity": activity, "progress": progress, "clashes": services.clashes_for(activity),
        "tasks": tasks, "can_edit": can_edit_activity(request.user, activity),
    }


@staff_only
def activity_detail(request, pk):
    activity = get_object_or_404(Activity.objects.select_related("category", "owner", "batch"), pk=pk)
    ctx = _activity_context(request, activity)
    batch = activity.batch
    ctx.update({
        "batch_url": reverse("batches:detail", args=[batch.code]) if batch and can_view_batch(request.user, batch) else "",
        "add_form": ChecklistAddForm(),
        "template_form": TemplateApplyForm() if ChecklistTemplate.objects.exists() else None,
    })
    return render(request, "planner/activity_detail.html", ctx)


@staff_only
def activity_print(request, pk):
    activity = get_object_or_404(Activity.objects.select_related("category", "owner"), pk=pk)
    return render(request, "planner/activity_print.html", _activity_context(request, activity))


# ---------------------------------------------------------------------------
# Checklist
# ---------------------------------------------------------------------------
def _back_to(activity):
    return redirect(reverse("planner:activity", args=[activity.pk]) + "#checklist")


@staff_only
@require_POST
def checklist_add(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    if not can_edit_activity(request.user, activity):
        raise PermissionDenied
    form = ChecklistAddForm(request.POST)
    if form.is_valid():
        form.instance.activity = activity
        item = form.save()
        audit(request.user, "checklist.create", item, None, snapshot(item), request)
    else:
        messages.error(request, "Write what needs doing, then press Add item.")
    return _back_to(activity)


@staff_only
@require_POST
def checklist_toggle(request, pk):
    item = get_object_or_404(ChecklistItem.objects.select_related("activity"), pk=pk)
    if not can_tick_checklist_item(request.user, item):
        raise PermissionDenied
    before = snapshot(item)
    item.done = not item.done
    item.save(update_fields=["done", "updated_at"])
    audit(request.user, "checklist.update", item, before, snapshot(item), request)
    return _back_to(item.activity)


@staff_only
def checklist_edit(request, pk):
    item = get_object_or_404(ChecklistItem.objects.select_related("activity"), pk=pk)
    if not can_edit_activity(request.user, item.activity):
        raise PermissionDenied
    before = snapshot(item)
    form = ChecklistItemForm(request.POST or None, instance=item)
    if request.method == "POST" and form.is_valid():
        old_assignee = before["assignee_id"]
        form.save()
        audit(request.user, "checklist.update", item, before, snapshot(item), request)
        if item.assignee_id and str(item.assignee_id) != str(old_assignee) and item.assignee_id != request.user.pk:
            from accounts.notify import notify

            notify(item.assignee, "checklist.assigned", f"Checklist item for {item.activity}: {item.text}",
                   reverse("planner:activity", args=[item.activity_id]))
        messages.success(request, "Item saved.")
        return _back_to(item.activity)
    return render(request, "planner/checklist_item_form.html", {"form": form, "item": item})


@staff_only
@require_POST
def checklist_delete(request, pk):
    item = get_object_or_404(ChecklistItem.objects.select_related("activity"), pk=pk)
    if not can_edit_activity(request.user, item.activity):
        raise PermissionDenied
    audit(request.user, "checklist.delete", item, snapshot(item), None, request)
    activity = item.activity
    item.delete()
    return _back_to(activity)


@staff_only
@require_POST
def checklist_template(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    if not can_edit_activity(request.user, activity):
        raise PermissionDenied
    form = TemplateApplyForm(request.POST)
    if form.is_valid():
        reset = form.cleaned_data["reset"]
        count = services.apply_template(activity, form.cleaned_data["template"], reset=reset)
        audit(request.user, "checklist.reset" if reset else "checklist.template", activity, None,
              {"template": form.cleaned_data["template"].name, "items": count}, request,
              summary=f"{activity}: checklist from {form.cleaned_data['template'].name}")
        messages.success(request, f"{count} checklist items added.")
    return _back_to(activity)
