"""Task screens under /tasks/: list, task page, create/edit, projects, approvals, stale queue."""
import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import audit, snapshot
from accounts.models import User
from accounts.notify import notify
from accounts.permissions import screen_for, tier_required
from org.models import Department
from org.terms import term_form

from . import services
from .forms import MilestoneForm, ProjectForm, ReassignForm, SubtaskForm, TaskForm, TaskUpdateForm
from .models import Activity, Milestone, Project, StaleAlert, Subtask, Tag, Task, TaskUpdate, TransferRequest
from .permissions import (
    allowed_moves, can_decide_transfer, can_edit_project, can_edit_task, can_manage_task, can_move_task,
    can_mark_qualified, can_post_update, can_reassign_stale, can_set_planned_hours, can_view_task,
)

staff_only = tier_required("instructor")

STATUS_PILL = {
    "assigned": "is-info", "acknowledged": "is-info", "in_progress": "is-info", "on_hold": "is-muted",
    "pending_approval": "is-warn", "completed": "is-ok", "closed": "is-muted",
}
MOVE_LABELS = {
    "acknowledged": "Acknowledge", "in_progress": "Start work", "on_hold": "Put on hold",
    "pending_approval": "Send for approval", "completed": "Approve as completed", "closed": "Close",
}
GANTT_ROWS = 40


def decorate(tasks, today=None):
    """Add display helpers used by the templates."""
    today = today or timezone.localdate()
    for t in tasks:
        t.pill = "is-danger" if t.is_overdue else STATUS_PILL.get(t.status, "is-muted")
        t.status_text = f"Overdue · {t.get_status_display()}" if t.is_overdue else t.get_status_display()
    return tasks


def _get_task(request, code):
    task = get_object_or_404(Task.objects.select_related("department", "assignee", "originator", "activity", "project"), code=code)
    if not can_view_task(request.user, task):
        raise PermissionDenied
    return task


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------
def _gantt(tasks, today):
    rows = [t for t in tasks if t.start_date and t.target_date][:GANTT_ROWS]
    if not rows:
        return None
    start = min(min(t.start_date for t in rows), today)
    end = max(max(t.target_date for t in rows), today) + datetime.timedelta(days=1)
    span = max((end - start).days, 1)

    def at(day):
        return round(100 * (day - start).days / span, 2)

    ticks, tick = [], start.replace(day=1)
    while tick <= end:
        if tick >= start:
            ticks.append({"label": tick.strftime("%b"), "left": at(tick)})
        tick = (tick + datetime.timedelta(days=32)).replace(day=1)
    if len(ticks) < 2:  # short ranges: weekly ticks
        ticks = [{"label": d.strftime("%d %b"), "left": at(d)}
                 for d in (start + datetime.timedelta(days=i) for i in range(0, span, 7))]
    bars = []
    for t in rows:
        left = at(t.start_date)
        width = max(round(100 * ((t.target_date - t.start_date).days + 1) / span, 2), 1)
        bars.append({"task": t, "left": left, "width": min(width, 100 - left)})
    return {"ticks": ticks, "bars": bars, "now": at(today)}


@staff_only
def index(request):
    user = request.user
    today = timezone.localdate()
    sees_all = user.can_supervise or user.can_coordinate
    scope = request.GET.get("scope", "mine")
    tasks = services.visible_tasks(user).prefetch_related(
        Prefetch("updates", queryset=TaskUpdate.objects.order_by("-created_at", "-id"), to_attr="recent_updates")
    )
    if scope != "all" or not sees_all:
        scope = "mine"
        tasks = tasks.filter(Q(assignee=user) | Q(originator=user))
    status = request.GET.get("status", "open")
    if status == "open":
        tasks = tasks.filter(services.OPEN_TASK)
    elif status == "overdue":
        tasks = tasks.filter(services.OPEN_TASK, target_date__lt=today)
    elif status in Task.Status.values:
        tasks = tasks.filter(status=status)
    else:
        status = "any"
    dept = request.GET.get("department", "")
    if dept:
        tasks = tasks.filter(department__code=dept)
    tag = request.GET.get("tag", "")
    if tag:
        tasks = tasks.filter(tags__name=tag)
    assignee = request.GET.get("assignee", "") if sees_all else ""
    if assignee:
        tasks = tasks.filter(assignee__username=assignee)
    tasks = decorate(list(tasks.distinct()[:500]), today)
    for t in tasks:
        t.latest = t.recent_updates[0] if t.recent_updates else None
    filtered = any([status != "open", dept, tag, assignee])
    return render(request, "planner/tasks/list.html", {
        "tasks": tasks, "gantt": _gantt(tasks, today), "scope": scope, "sees_all": sees_all,
        "status": status, "department": dept, "tag": tag, "assignee": assignee, "filtered": filtered,
        "statuses": Task.Status.choices, "departments": Department.objects.all(),
        "tags": Tag.objects.filter(tasks__isnull=False).distinct(),
        "people": services.staff_users() if sees_all else [],
    })


# ---------------------------------------------------------------------------
# Create and edit
# ---------------------------------------------------------------------------
def _load_hints(user, day):
    """Each person's planned load in the week of `day`, for whoever allots work (see
    `capacity.dashboard.load_hints`); None for everybody else."""
    if not can_set_planned_hours(user):
        return None
    from capacity.dashboard import load_hints

    return load_hints(day or timezone.localdate())


def _hints_for_form(user, form, task):
    """Beside the assignee picker, for whoever allots work: every person's load that week, the
    brief of the person chosen (load, capability, fit with the target domain), and the picker
    ordered qualified / developing / others for a development item's domain."""
    if "assignee" not in form.fields or not can_set_planned_hours(user):
        return None
    from capacity import development as dev
    from capacity import services as capacity_svc
    from org.models import SiteSettings

    site = SiteSettings.get()
    day = task.start_date if task else timezone.localdate()
    snap = capacity_svc.Snapshot(site)
    hints = _load_hints(user, day)
    chosen = form["assignee"].value()
    domain = form["target_domain"].value() if "target_domain" in form.fields else None
    try:
        chosen, domain = int(chosen or 0) or None, int(domain or 0) or None
    except (TypeError, ValueError):
        chosen, domain = None, None
    year = dev.Year(site, day.year, today=day)
    hints["brief"] = dev.person_brief(chosen, day, site, domain, snap=snap, year=year) if chosen else None
    field = form.fields["assignee"]
    allowed = set(field.queryset.values_list("pk", flat=True))
    groups = [(label, [(uid, text) for uid, text in people if uid in allowed])
              for label, people in dev.ordered_people(snap, year, domain, capacity_svc.week_start(day))]
    listed = {uid for _, people in groups for uid, _ in people}
    rest = [(u.pk, u.name) for u in field.queryset if u.pk not in listed]
    if domain:
        # Qualified first, then developing, then the others (still allowed), each with their load.
        choices = [g for g in groups if g[1]] + ([("Others", rest)] if rest else [])
    else:
        choices = [person for _, people in groups for person in people] + rest
    field.choices = [("", field.empty_label)] + choices
    field.widget.attrs.update({"data-brief-url": reverse("capacity:person_brief") + f"?day={day:%Y-%m-%d}",
                               "data-brief-target": "assignee-brief"})
    if "target_domain" in form.fields:
        field.widget.attrs["data-brief-domain"] = form["target_domain"].auto_id
    return hints


@staff_only
def task_new(request):
    initial = {}
    activity_id = request.GET.get("activity")
    if activity_id and activity_id.isdigit() and Activity.objects.filter(pk=activity_id).exists():
        initial["activity"] = int(activity_id)
    project_id = request.GET.get("project")
    if project_id and project_id.isdigit():
        initial["project"] = int(project_id)
    # "Refresh the brief" (no script): show the form again with what was typed, saving nothing.
    refresh = request.method == "POST" and "refresh" in request.POST
    form = TaskForm(None if refresh else (request.POST or None),
                    initial=request.POST.dict() if refresh else initial, user=request.user)
    # A task started from an activity page goes back there when saved or cancelled.
    from_activity = Activity.objects.filter(pk=initial["activity"]).first() if "activity" in initial else None
    if not Department.objects.exists():
        messages.warning(request, f"Ask {term_form('tier.super_admin', 'a')} to add {term_form('department', 'plural_lower')} before creating tasks.")
    if request.method == "POST" and not refresh and form.is_valid():
        task = form.save(commit=False)
        task.originator = request.user
        if "assignee" not in form.fields:
            task.assignee = request.user
        task.save()
        form.save_tags(task)
        audit(request.user, "task.create", task, None, snapshot(task), request)
        if task.assignee_id != request.user.pk:
            notify(task.assignee, "task.assigned", f"You have a new task: {task.code} {task.title}", services.task_link(task))
        messages.success(request, f"Task {task.code} created.")
        if from_activity and task.activity_id == from_activity.pk:
            return redirect(reverse("planner:activity", args=[from_activity.pk]) + "#tasks")
        return redirect("tasks:detail", code=task.code)
    return render(request, "planner/tasks/form.html", {"form": form, "creating": True, "from_activity": from_activity,
                                                       "load_hints": _hints_for_form(request.user, form, None)})


@staff_only
def task_edit(request, code):
    task = _get_task(request, code)
    if not can_manage_task(request.user, task):
        raise PermissionDenied
    before = snapshot(task)
    old_assignee, old_target = task.assignee, task.target_date
    refresh = request.method == "POST" and "refresh" in request.POST
    form = TaskForm(None if refresh else (request.POST or None), instance=task, user=request.user,
                    initial=request.POST.dict() if refresh else None)
    if request.method == "POST" and not refresh and form.is_valid():
        new_assignee = form.cleaned_data.get("assignee")
        task = form.save(commit=False)
        task.assignee = old_assignee  # handled below so the transfer history is kept
        task.save()
        form.save_tags(task)
        audit(request.user, "task.edit", task, before, snapshot(task), request)
        if task.target_date != old_target:
            notify(task.assignee, "task.target_changed",
                   f"{task.code}: the {term_form('task.target_date', 'lower')} is now {task.target_date:%d %b %Y}", services.task_link(task))
        if new_assignee and new_assignee.pk != old_assignee.pk:
            services.set_assignee(task, new_assignee, request.user, request, reason=f"Reassigned by {term_form('flag.supervisor', 'a')}")
        messages.success(request, "Changes saved.")
        return redirect("tasks:detail", code=task.code)
    return render(request, "planner/tasks/form.html", {"form": form, "task": task,
                                                       "load_hints": _hints_for_form(request.user, form, task)})


@staff_only
@require_POST
def task_delete(request, code):
    task = _get_task(request, code)
    if not can_manage_task(request.user, task):
        raise PermissionDenied
    audit(request.user, "task.delete", task, snapshot(task), None, request)
    task.delete()
    messages.success(request, f"Task {code} deleted.")
    return redirect("tasks:index")


# ---------------------------------------------------------------------------
# Task page and its actions
# ---------------------------------------------------------------------------
@staff_only
def task_detail(request, code):
    task = _get_task(request, code)
    decorate([task])
    user = request.user
    moves = [{"status": s, "label": MOVE_LABELS.get(s, s), "primary": i == 0} for i, s in enumerate(allowed_moves(user, task))]
    return render(request, "planner/tasks/detail.html", {
        "task": task, "moves": moves,
        "back_activity": task.activity if request.GET.get("from") == "activity" else None,
        "updates": task.updates.select_related("author"),
        "subtasks": task.subtasks.select_related("assignee"),
        "milestones": task.milestones.all(),
        "transfers": task.transfers.select_related("from_user", "to_user", "decided_by"),
        "open_alert": task.stale_alerts.filter(resolved_at__isnull=True).first(),
        "can_update": can_post_update(user, task), "can_edit": can_edit_task(user, task),
        "can_manage": can_manage_task(user, task),
        "can_qualify": can_mark_qualified(user, task) and not _is_qualified(task),
        "is_qualified": task.development and task.target_domain_id and _is_qualified(task),
        "update_form": TaskUpdateForm(), "subtask_form": SubtaskForm(user=user), "milestone_form": MilestoneForm(),
        "load_hints": _load_hints(user, task.start_date),
        "tags": task.tags.all(),
    })


@staff_only
@require_POST
def task_status(request, code):
    task = _get_task(request, code)
    status = request.POST.get("status", "")
    if not can_move_task(request.user, task, status):
        raise PermissionDenied
    try:
        services.move_task(task, status, request.user, request)
        messages.success(request, f"{task.code} is now {task.get_status_display()}.")
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("tasks:detail", code=task.code)


@staff_only
@require_POST
def task_update(request, code):
    task = _get_task(request, code)
    if not can_post_update(request.user, task):
        raise PermissionDenied
    form = TaskUpdateForm(request.POST)
    if form.is_valid():
        services.record_update(task, request.user, request=request, **form.cleaned_data)
        messages.success(request, "Update posted.")
        return redirect("tasks:detail", code=task.code)
    messages.error(request, "Say what was done, then press Post update.")
    return redirect(reverse("tasks:detail", args=[task.code]) + "#update")


def _sync_progress(task):
    if task.is_finished:
        return
    total = task.subtasks.count()
    if total:
        task.progress = round(100 * task.subtasks.filter(status=Subtask.Status.DONE).count() / total)
        task.save(update_fields=["progress", "updated_at"])


@staff_only
@require_POST
def subtask_add(request, code):
    task = _get_task(request, code)
    if not can_edit_task(request.user, task):
        raise PermissionDenied
    form = SubtaskForm(request.POST, user=request.user)
    if form.is_valid():
        form.instance.task = task
        form.instance.assignee = form.cleaned_data.get("assignee") or task.assignee
        sub = form.save()
        audit(request.user, "subtask.create", sub, None, snapshot(sub), request)
        _sync_progress(task)
    else:
        messages.error(request, "Give the subtask a title.")
    return redirect(reverse("tasks:detail", args=[task.code]) + "#subtasks")


def _is_qualified(task):
    from capacity.models import InstructorProfile

    if not task.target_domain_id:
        return False
    return InstructorProfile.objects.filter(user=task.assignee_id, qualified_domains=task.target_domain_id).exists()


@staff_only
@require_POST
def mark_qualified(request, code):
    """After a development item is done: its target domain becomes one of the assignee's
    qualified domains (audited; the dated history row names this item and who marked it)."""
    task = _get_task(request, code)
    if not can_mark_qualified(request.user, task):
        raise PermissionDenied
    from capacity.models import InstructorProfile, QualificationChange

    profile, _ = InstructorProfile.objects.get_or_create(user=task.assignee)
    if not profile.qualified_domains.filter(pk=task.target_domain_id).exists():
        before = {"qualified_domains": sorted(profile.qualified_domains.values_list("code", flat=True))}
        profile.qualified_domains.add(task.target_domain)
        change = (QualificationChange.objects.filter(user=task.assignee, domain=task.target_domain, kind="gained")
                  .order_by("-id").first())
        if change:
            change.task, change.by = task, request.user
            change.save(update_fields=["task", "by", "updated_at"])
        audit(request.user, "instructor.qualify", profile, before,
              {"qualified_domains": sorted(profile.qualified_domains.values_list("code", flat=True))}, request,
              summary=f"{task.assignee.name} qualified in {task.target_domain.name} after {task.code}"[:255])
        messages.success(request, f"{task.assignee.name} is now qualified in {task.target_domain.name}.")
    return redirect("tasks:detail", code=task.code)


@staff_only
@require_POST
def subtask_toggle(request, pk):
    sub = get_object_or_404(Subtask.objects.select_related("task"), pk=pk)
    if not can_edit_task(request.user, sub.task):
        raise PermissionDenied
    before = snapshot(sub)
    sub.status = Subtask.Status.OPEN if sub.status == Subtask.Status.DONE else Subtask.Status.DONE
    sub.finished_on = timezone.localdate() if sub.status == Subtask.Status.DONE else None
    sub.save(update_fields=["status", "finished_on", "updated_at"])
    audit(request.user, "subtask.update", sub, before, snapshot(sub), request)
    _sync_progress(sub.task)
    return redirect(reverse("tasks:detail", args=[sub.task.code]) + "#subtasks")


@staff_only
@require_POST
def milestone_add(request, code):
    task = _get_task(request, code)
    if not can_edit_task(request.user, task):
        raise PermissionDenied
    form = MilestoneForm(request.POST)
    if form.is_valid():
        form.instance.task = task
        ms = form.save()
        audit(request.user, "milestone.create", ms, None, snapshot(ms), request)
    else:
        messages.error(request, "A milestone needs a title and a due date.")
    return redirect(reverse("tasks:detail", args=[task.code]) + "#milestones")


@staff_only
@require_POST
def milestone_toggle(request, pk):
    ms = get_object_or_404(Milestone.objects.select_related("task"), pk=pk)
    if not can_edit_task(request.user, ms.task):
        raise PermissionDenied
    before = snapshot(ms)
    ms.done = not ms.done
    ms.save(update_fields=["done", "updated_at"])
    audit(request.user, "milestone.update", ms, before, snapshot(ms), request)
    return redirect(reverse("tasks:detail", args=[ms.task.code]) + "#milestones")


# ---------------------------------------------------------------------------
# Approvals and transfers
# ---------------------------------------------------------------------------
@staff_only
def approvals(request):
    transfers, waiting = services.approvals_for(request.user)
    return render(request, "planner/tasks/approvals.html", {"transfers": transfers, "waiting": decorate(waiting)})


@staff_only
@require_POST
def transfer_decide(request, pk):
    transfer = get_object_or_404(TransferRequest.objects.select_related("task", "from_user", "to_user"), pk=pk)
    if not can_decide_transfer(request.user, transfer):
        raise PermissionDenied
    approve = request.POST.get("decision") == "approve"
    services.decide_transfer(transfer, approve, request.user, request)
    messages.success(request, f"Transfer of {transfer.task.code} {'approved' if approve else 'rejected'}.")
    return redirect("tasks:approvals")


# ---------------------------------------------------------------------------
# Stale queue
# ---------------------------------------------------------------------------
@staff_only
@screen_for("supervisor", "coordinator")
def stale(request):
    if not can_reassign_stale(request.user):
        raise PermissionDenied
    alerts = list(StaleAlert.objects.filter(resolved_at__isnull=True).select_related("task__assignee", "task__department"))
    for a in alerts:
        a.form = ReassignForm(task=a.task, prefix=f"a{a.pk}")
        a.away = services.is_away(a.task.assignee, timezone.localdate())
    return render(request, "planner/tasks/stale.html", {
        "waiting": [a for a in alerts if not a.escalated_at],
        "escalated": [a for a in alerts if a.escalated_at],
    })


@staff_only
@require_POST
@screen_for("supervisor", "coordinator")
def stale_reassign(request, pk):
    if not can_reassign_stale(request.user):
        raise PermissionDenied
    alert = get_object_or_404(StaleAlert.objects.select_related("task__assignee"), pk=pk, resolved_at__isnull=True)
    form = ReassignForm(request.POST, task=alert.task, prefix=f"a{alert.pk}")
    if form.is_valid():
        to_user = form.cleaned_data["to_user"]
        services.set_assignee(alert.task, to_user, request.user, request, reason="Reassigned from the stale queue")
        messages.success(request, f"{alert.task.code} given to {to_user}. The alert clears when they post an update.")
    else:
        messages.error(request, "Choose who should take the task.")
    return redirect("tasks:stale")


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------
@staff_only
def projects(request):
    rows = Project.objects.select_related("department").annotate(
        open_tasks=Count("tasks", filter=~Q(tasks__status__in=Task.FINISHED))
    )
    return render(request, "planner/tasks/projects.html", {"projects": rows, "can_edit": can_edit_project(request.user)})


@staff_only
def project_detail(request, pk):
    project = get_object_or_404(Project.objects.select_related("department"), pk=pk)
    tasks = decorate(list(services.visible_tasks(request.user).filter(project=project)))
    return render(request, "planner/tasks/project_detail.html", {
        "project": project, "tasks": tasks, "can_edit": can_edit_project(request.user),
    })


@staff_only
@screen_for("supervisor")
def project_form(request, pk=None):
    if not can_edit_project(request.user):
        raise PermissionDenied
    project = get_object_or_404(Project, pk=pk) if pk else None
    before = snapshot(project) if project else None
    form = ProjectForm(request.POST or None, instance=project)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        audit(request.user, "project.update" if project else "project.create", saved, before, snapshot(saved), request)
        messages.success(request, "Project saved.")
        return redirect("tasks:project", pk=saved.pk)
    return render(request, "planner/tasks/project_form.html", {"form": form, "project": project})
