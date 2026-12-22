"""Planner and task rules as plain functions: clashes, checklist progress, transfers,
leave cover, stale tasks and the daily job. Views and other apps call these.
"""
import datetime
from collections import OrderedDict

from django.db import transaction
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from accounts.audit import audit, snapshot
from accounts.models import User
from accounts.notify import coordinators, notify, supervisors
from org.models import LeaveEntry, SiteSettings

from .models import Activity, ChecklistItem, Phase, StaleAlert, Task, TaskUpdate, TransferRequest

OPEN_TASK = ~Q(status__in=Task.FINISHED)


# ---------------------------------------------------------------------------
# Clashes
# ---------------------------------------------------------------------------
def norm(text):
    """Compare names ignoring case and spacing."""
    return " ".join((text or "").lower().split())


def _times_overlap(a_start, a_end, b_start, b_end):
    """Daily time windows overlap. A missing time means the whole day."""
    a_start = a_start or datetime.time.min
    b_start = b_start or datetime.time.min
    a_end = a_end or datetime.time.max
    b_end = b_end or datetime.time.max
    return a_start < b_end and b_start < a_end


def find_clashes(start_date, end_date, start_time=None, end_time=None, venue="", resource_person="", exclude_pk=None):
    """Activities that overlap in date and time and share a venue or a resource person.

    Returns [{"activity": a, "reasons": ["same venue", ...]}]. A warning only: never blocks.
    """
    venue_key, person_key = norm(venue), norm(resource_person)
    if not (venue_key or person_key) or not start_date:
        return []
    end_date = end_date or start_date
    found = []
    candidates = Activity.objects.filter(start_date__lte=end_date, end_date__gte=start_date).select_related("category")
    if exclude_pk:
        candidates = candidates.exclude(pk=exclude_pk)
    for other in candidates:
        if not _times_overlap(start_time, end_time, other.start_time, other.end_time):
            continue
        reasons = []
        if venue_key and venue_key == norm(other.venue):
            reasons.append(f"same venue ({other.venue})")
        if person_key and person_key == norm(other.resource_person):
            reasons.append(f"same resource person ({other.resource_person})")
        if reasons:
            found.append({"activity": other, "reasons": reasons})
    return found


def clashes_for(activity):
    return find_clashes(
        activity.start_date, activity.end_date, activity.start_time, activity.end_time,
        activity.venue, activity.resource_person, exclude_pk=activity.pk,
    )


# ---------------------------------------------------------------------------
# Checklists
# ---------------------------------------------------------------------------
def pct(done, total):
    return round(100 * done / total) if total else 0


def checklist_progress(activity):
    """{"done", "total", "pct", "phases": [{"phase", "items", "done", "total", "pct"}]}."""
    groups = OrderedDict()
    items = activity.checklist_items.select_related("phase", "assignee").order_by("phase__order", "phase__label", "id")
    for item in items:
        groups.setdefault(item.phase, []).append(item)
    phases = []
    for phase, rows in groups.items():
        done = sum(1 for r in rows if r.done)
        phases.append({"phase": phase, "items": rows, "done": done, "total": len(rows), "pct": pct(done, len(rows))})
    done = sum(p["done"] for p in phases)
    total = sum(p["total"] for p in phases)
    return {"done": done, "total": total, "pct": pct(done, total), "phases": phases}


@transaction.atomic
def apply_template(activity, template, reset=False):
    """Copy a checklist template's items onto an activity. `reset` removes the current items first."""
    if reset:
        activity.checklist_items.all().delete()
    rows = [ChecklistItem(activity=activity, phase=i.phase, text=i.text) for i in template.items.all()]
    ChecklistItem.objects.bulk_create(rows)
    return len(rows)


def default_phase():
    return Phase.objects.order_by("order", "label").first()


# ---------------------------------------------------------------------------
# People and visibility
# ---------------------------------------------------------------------------
def away_on(user, day):
    """The leave entry that has this user away on `day`, or None."""
    return (
        LeaveEntry.objects.filter(user=user, start__lte=day, end__gte=day)
        .exclude(status=LeaveEntry.Status.AVAILABLE)
        .first()
    )


def is_away(user, day):
    return away_on(user, day) is not None


def is_away_during(user, start, end):
    return (
        LeaveEntry.objects.filter(user=user, start__lte=end, end__gte=start)
        .exclude(status=LeaveEntry.Status.AVAILABLE)
        .exists()
    )


def staff_users():
    return User.objects.filter(is_active=True, tier__in=["instructor", "super_admin"]).order_by("display_name", "username")


def visible_tasks(user):
    """Tasks this user may see: supervisors and coordinators see all; others their own and assigned."""
    tasks = Task.objects.select_related("department", "assignee", "originator")
    if user.can_supervise or user.can_coordinate:
        return tasks
    return tasks.filter(Q(assignee=user) | Q(originator=user))


def task_link(task):
    return reverse("tasks:detail", args=[task.code])


# ---------------------------------------------------------------------------
# Task changes (each audited and notified)
# ---------------------------------------------------------------------------
def move_task(task, status, actor, request=None):
    """Change status (raises ValidationError on a move that is not allowed)."""
    before = snapshot(task)
    old_label = task.get_status_display()
    task.move_to(status)
    audit(actor, "task.status", task, before, snapshot(task), request, summary=f"{task.code}: {old_label} → {task.get_status_display()}")
    if task.originator_id != getattr(actor, "pk", None):
        notify(task.originator, "task.status", f"{task.code} is now {task.get_status_display()}: {task.title}", task_link(task))
    if status in Task.FINISHED or status == Task.Status.ON_HOLD:
        _close_open_alerts(task, actor)
    return task


def set_assignee(task, to_user, actor, request=None, reason="", kind=TransferRequest.Kind.PERMANENT, revert_on=None):
    """Give the task to someone else and keep a transfer record for its history."""
    if to_user.pk == task.assignee_id:
        return None
    before = snapshot(task)
    transfer = TransferRequest.objects.create(
        task=task, from_user=task.assignee, to_user=to_user, kind=kind, reason=reason[:255],
        revert_on=revert_on, status=TransferRequest.Status.APPROVED, decided_by=actor,
    )
    task.assignee = to_user
    task.save(update_fields=["assignee", "updated_at"])
    audit(actor, "task.reassign", task, before, snapshot(task), request, summary=f"{task.code} given to {to_user}")
    notify(to_user, "task.assigned", f"You have been given {task.code}: {task.title}", task_link(task))
    return transfer


@transaction.atomic
def record_update(task, author, text, issues="", next_action="", request=None):
    """Post a progress update. The assignee's update resolves an open stale alert."""
    update = TaskUpdate.objects.create(task=task, author=author, text=text, issues=issues, next_action=next_action)
    audit(author, "task.update_posted", update, None, snapshot(update), request, summary=f"Update on {task.code}")
    if author.pk == task.assignee_id:
        for alert in task.stale_alerts.filter(resolved_at__isnull=True):
            alert.resolved_at = timezone.now()
            alert.resolved_by = author
            alert.save(update_fields=["resolved_at", "resolved_by", "updated_at"])
            audit(author, "stale.resolve", alert, None, snapshot(alert), request, summary=f"Stale alert on {task.code} resolved")
            notify(list(coordinators()) + list(supervisors()), "stale.resolved",
                   f"{task.code} has a new update and is no longer stale", task_link(task))
    if author.pk != task.originator_id:
        notify(task.originator, "task.update", f"New update on {task.code}: {task.title}", task_link(task))
    return update


def _close_open_alerts(task, actor):
    for alert in task.stale_alerts.filter(resolved_at__isnull=True):
        alert.resolved_at = timezone.now()
        alert.resolved_by = actor if getattr(actor, "pk", None) else None
        alert.save(update_fields=["resolved_at", "resolved_by", "updated_at"])
        audit(actor, "stale.resolve", alert, None, snapshot(alert), summary=f"Stale alert on {task.code} closed: task {task.get_status_display()}")


# ---------------------------------------------------------------------------
# Transfers and leave cover
# ---------------------------------------------------------------------------
def deciders_for(transfer):
    """Who is asked: the originator, or supervisors if the originator is the one away (or away too)."""
    task = transfer.task
    start = timezone.localdate()
    end = transfer.revert_on or start
    originator = task.originator
    if originator.pk == transfer.from_user_id or not originator.is_active or is_away_during(originator, start, end):
        return list(supervisors())
    return [originator]


def propose_cover(user, start, end, cover_user, actor=None, request=None):
    """Called when `user` records leave from `start` to `end` and names `cover_user`.

    Raises one temporary transfer request per open task of `user`, to revert the day after
    `end`. Returns the requests created (none if there is no cover or it is the same person).
    Running it again for the same leave creates nothing new.
    """
    if cover_user is None or cover_user.pk == user.pk:
        return []
    revert_on = end + datetime.timedelta(days=1)
    created = []
    for task in Task.objects.filter(OPEN_TASK, assignee=user):
        exists = TransferRequest.objects.filter(
            task=task, from_user=user, to_user=cover_user, kind=TransferRequest.Kind.TEMPORARY, revert_on=revert_on,
        ).exclude(status=TransferRequest.Status.REJECTED).exists()
        if exists:
            continue
        transfer = TransferRequest.objects.create(
            task=task, from_user=user, to_user=cover_user, kind=TransferRequest.Kind.TEMPORARY,
            reason=f"Away {start:%d %b} to {end:%d %b}", revert_on=revert_on,
        )
        audit(actor or user, "transfer.raise", transfer, None, snapshot(transfer), request,
              summary=f"{task.code}: cover by {cover_user} while {user} is away")
        notify(deciders_for(transfer), "transfer.raised",
               f"{user} asks {cover_user} to cover {task.code} while away", reverse("tasks:approvals"))
        created.append(transfer)
    return created


@transaction.atomic
def decide_transfer(transfer, approve, actor, request=None):
    before = snapshot(transfer)
    task = transfer.task
    transfer.decided_by = actor
    if approve:
        transfer.status = TransferRequest.Status.APPROVED
        transfer.save(update_fields=["status", "decided_by", "updated_at"])
        if not task.is_finished and task.assignee_id == transfer.from_user_id:
            task_before = snapshot(task)
            task.assignee = transfer.to_user
            task.save(update_fields=["assignee", "updated_at"])
            audit(actor, "task.reassign", task, task_before, snapshot(task), request, summary=f"{task.code} given to {transfer.to_user}")
            notify(transfer.to_user, "task.assigned", f"You are covering {task.code}: {task.title}", task_link(task))
    else:
        transfer.status = TransferRequest.Status.REJECTED
        transfer.save(update_fields=["status", "decided_by", "updated_at"])
    audit(actor, "transfer.decide", transfer, before, snapshot(transfer), request,
          summary=f"{task.code}: transfer {transfer.get_status_display().lower()}")
    notify(transfer.from_user, "transfer.decided",
           f"Transfer of {task.code} to {transfer.to_user} was {transfer.get_status_display().lower()}", task_link(task))
    return transfer


def approvals_for(user):
    """Transfers this user may decide and tasks waiting for their sign-off."""
    transfers = TransferRequest.objects.filter(status=TransferRequest.Status.PENDING).select_related(
        "task", "from_user", "to_user"
    )
    waiting = Task.objects.filter(status=Task.Status.PENDING_APPROVAL).select_related("assignee")
    if not user.can_supervise:
        transfers = transfers.filter(task__originator=user).exclude(from_user=user)
        waiting = waiting.filter(originator=user)
    return list(transfers), list(waiting)


# ---------------------------------------------------------------------------
# Daily job: stale detection, escalation, reverts. Safe to run more than once.
# ---------------------------------------------------------------------------
def _last_touch(task):
    last = task.updates.order_by("-created_at").values_list("created_at", flat=True).first()
    return max(filter(None, [last, task.created_at]))


def _reassigned_since(alert):
    return alert.task.transfers.filter(status=TransferRequest.Status.APPROVED, created_at__gte=alert.raised_at).exists()


def _escalate(alert, now, why):
    """Mark one alert escalated and audit it. The caller sends the notice (one for the whole run)."""
    alert.escalated_at = now
    alert.save(update_fields=["escalated_at", "updated_at"])
    task = alert.task
    audit(None, "stale.escalate", alert, None, snapshot(alert), summary=f"{task.code} escalated: {why}")
    return f"{task.code} needs a decision: {why}"


def _codes(tasks, limit=5):
    """"OPS-001, OPS-002 and 3 more" for a notice that covers several tasks."""
    codes = [t.code for t in tasks]
    shown = ", ".join(codes[:limit])
    return f"{shown} and {len(codes) - limit} more" if len(codes) > limit else shown


def _notify_run(users, kind, singles, summary, link):
    """One notice per person for one run of the daily job: the single sentence when there is
    one task, a summary naming the tasks when there are several (never one notice per task)."""
    if len(singles) == 1:
        notify(users, kind, singles[0][1], singles[0][2] or link)
    elif singles:
        notify(users, kind, summary, link)


def run_daily(today=None, now=None):
    """Returns counts of what it did. `today`/`now` may be given to freeze time (tests)."""
    if now is None:
        now = timezone.now() if today is None else timezone.make_aware(
            datetime.datetime.combine(today, datetime.time(23, 59))
        )
    today = today or timezone.localdate(now)
    site = SiteSettings.get()
    stale_days = site.stale_days
    escalate_after = datetime.timedelta(hours=site.stale_escalate_hours)
    done = {"reverted": 0, "raised": 0, "escalated": 0, "closed": 0}

    # 1. Approved temporary transfers that are due back.
    for transfer in TransferRequest.objects.filter(
        status=TransferRequest.Status.APPROVED, kind=TransferRequest.Kind.TEMPORARY, revert_on__lte=today
    ).select_related("task"):
        with transaction.atomic():
            task = transfer.task
            before = snapshot(transfer)
            if not task.is_finished and task.assignee_id == transfer.to_user_id:
                task_before = snapshot(task)
                task.assignee = transfer.from_user
                task.save(update_fields=["assignee", "updated_at"])
                audit(None, "task.revert", task, task_before, snapshot(task), summary=f"{task.code} back to {transfer.from_user}")
                notify([transfer.from_user, transfer.to_user], "transfer.reverted",
                       f"{task.code} is back with {transfer.from_user}", task_link(task))
            transfer.status = TransferRequest.Status.REVERTED
            transfer.save(update_fields=["status", "updated_at"])
            audit(None, "transfer.revert", transfer, before, snapshot(transfer), summary=f"{task.code}: cover ended")
            done["reverted"] += 1

    # 2. Alerts whose task is finished or on hold are closed.
    for alert in StaleAlert.objects.filter(resolved_at__isnull=True).select_related("task"):
        if alert.task.is_finished or alert.task.status == Task.Status.ON_HOLD:
            _close_open_alerts(alert.task, None)
            done["closed"] += 1

    # 3. New stale tasks.
    open_alert_tasks = set(StaleAlert.objects.filter(resolved_at__isnull=True).values_list("task_id", flat=True))
    candidates = Task.objects.filter(OPEN_TASK).exclude(status=Task.Status.ON_HOLD).exclude(pk__in=open_alert_tasks)
    raised = []
    for task in candidates.select_related("assignee"):
        quiet_days = (today - timezone.localdate(_last_touch(task))).days
        if quiet_days < stale_days:
            continue
        alert = StaleAlert.objects.create(task=task, raised_at=now)
        audit(None, "stale.raise", alert, None, snapshot(alert), summary=f"{task.code}: no update for {quiet_days} days")
        raised.append((task, f"{task.code} has had no update for {quiet_days} days", task_link(task)))
        done["raised"] += 1
    if raised:
        queue = reverse("tasks:stale")
        tasks = [r[0] for r in raised]
        several = f"{len(raised)} tasks have had no update for {stale_days} days or more: {_codes(tasks)}"
        _notify_run(coordinators(), "stale.raised", [(t, text, "") for t, text, _ in raised], several, queue)
        _notify_run(supervisors(), "stale.info", [(t, f"For information: {text}", link) for t, text, link in raised],
                    f"For information: {several}", queue)

    # 4. Escalation: assignee away (at once) or not reassigned in time.
    escalated = []
    for alert in StaleAlert.objects.filter(resolved_at__isnull=True, escalated_at__isnull=True).select_related("task__assignee"):
        why = ""
        if is_away(alert.task.assignee, today):
            why = f"{alert.task.assignee} is away"
        elif now - alert.raised_at >= escalate_after and not _reassigned_since(alert):
            why = "not reassigned in time"
        if why:
            escalated.append((alert.task, _escalate(alert, now, why), ""))
            done["escalated"] += 1
    if escalated:
        _notify_run(supervisors(), "stale.escalated", escalated,
                    f"{len(escalated)} stale tasks need a decision: {_codes([e[0] for e in escalated])}",
                    reverse("tasks:stale"))
    return done


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
def overview(user, today=None):
    today = today or timezone.localdate()
    horizon = today + datetime.timedelta(days=30)
    upcoming = Activity.objects.filter(end_date__gte=today, start_date__lte=horizon)
    tasks = visible_tasks(user).filter(OPEN_TASK)
    incomplete = (
        Activity.objects.filter(end_date__gte=today)
        .annotate(total=Count("checklist_items"), done=Count("checklist_items", filter=Q(checklist_items__done=True)))
        .filter(total__gt=0)
    )
    breakdown = list(
        upcoming.values("category__label", "category__colour_token").annotate(n=Count("id")).order_by("-n", "category__label")
    )
    top = max((b["n"] for b in breakdown), default=0)
    for b in breakdown:
        b["pct"] = pct(b["n"], top)
    week = Activity.objects.filter(
        end_date__gte=today, start_date__lte=today + datetime.timedelta(days=6)
    ).select_related("category")
    return {
        "upcoming": upcoming.count(),
        "open_tasks": tasks.count(),
        "overdue_tasks": tasks.filter(target_date__lt=today).count(),
        "checklists_incomplete": sum(1 for a in incomplete if a.done < a.total),
        "breakdown": breakdown,
        "week": week,
        "horizon_days": 30,
    }
