"""Home sections from the planner: what needs this user now. Each returns "" when empty.
On Home each shows its count and one link; the list follows when "Show detail" is on."""
import datetime

from django.template.loader import render_to_string
from django.utils import timezone

from config.home import show_detail

from .models import Activity, StaleAlert
from .services import OPEN_TASK, approvals_for
from .task_views import decorate

DUE_SOON_DAYS = 7


def _render(request, template, ctx):
    ctx["detail"] = show_detail(request)
    return render_to_string(template, ctx, request=request)


def today_and_tomorrow(request):
    today = timezone.localdate()
    tomorrow = today + datetime.timedelta(days=1)
    items = Activity.objects.filter(start_date__lte=tomorrow, end_date__gte=today).select_related("category")
    if not items:
        return ""
    return _render(request, "planner/home/today.html", {"items": items, "today": today, "count": len(items)})


def tasks_due_soon(request):
    today = timezone.localdate()
    due = request.user.tasks_assigned.filter(OPEN_TASK, target_date__lte=today + datetime.timedelta(days=DUE_SOON_DAYS))
    tasks = decorate(list(due.order_by("target_date")[:8]), today)
    if not tasks:
        return ""
    return _render(request, "planner/home/due_soon.html", {"tasks": tasks, "count": due.count(),
                                                           "days": DUE_SOON_DAYS})


def needs_approval(request):
    transfers, waiting = approvals_for(request.user)
    if not (transfers or waiting):
        return ""
    return _render(request, "planner/home/approvals.html", {"count": len(transfers) + len(waiting),
                                                            "transfers": transfers[:5], "waiting": waiting[:5]})


def stale_queue(request):
    """Coordinators see tasks waiting to be reassigned; supervisors see escalations."""
    user = request.user
    open_alerts = StaleAlert.objects.filter(resolved_at__isnull=True).select_related("task__assignee")
    if user.can_coordinate:
        alerts, title = open_alerts.filter(escalated_at__isnull=True), "Stale tasks to reassign"
    elif user.can_supervise:
        alerts, title = open_alerts.filter(escalated_at__isnull=False), "Stale tasks escalated to you"
    else:
        return ""
    count = alerts.count()
    if not count:
        return ""
    return _render(request, "planner/home/stale.html", {"alerts": alerts[:5], "count": count, "title": title})
