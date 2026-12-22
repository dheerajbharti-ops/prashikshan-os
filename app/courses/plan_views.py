"""Training-plan changes of a batch: start, submit, recommend, approve, return, force,
discard. All rules live in courses.plan_changes; these views only call it and report in words.
Each step answers on the batch's page (section "plan-changes")."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.permissions import can_view_batch, tier_required
from capacity.models import Batch

from . import plan_changes as gates
from .models import PlanChange

staff_required = tier_required("instructor")


def _back(batch):
    return redirect(f"{reverse('batches:detail', args=[batch.code])}#plan-changes")


def _change(request, pk):
    change = get_object_or_404(PlanChange.objects.select_related("batch", "version__course"), pk=pk)
    if not can_view_batch(request.user, change.batch):
        raise PermissionDenied
    return change


@require_POST
@staff_required
def start(request, code):
    batch = get_object_or_404(Batch.objects.select_related("course_version__course"), code=code)
    if not can_view_batch(request.user, batch):
        raise PermissionDenied
    try:
        change = gates.start(batch, request.user, request.POST.get("title", ""), request)
    except gates.GateError as exc:
        messages.error(request, str(exc))
        return _back(batch)
    messages.success(request, f"Draft {change.version.label} made from version {change.base_version.label}. "
                              "Change its weeks and topics here, then submit it from the "
                              f"{batch.code} page.")
    return redirect(f"{reverse('courses:detail', args=[change.version.course.code])}?v={change.version.label}")


@require_POST
@staff_required
def step(request, pk, action):
    change = _change(request, pk)
    comment = request.POST.get("comment", "")
    try:
        if action == "submit":
            gates.submit(change, request.user, request)
            done = "Submitted. It now waits for a recommendation."
        elif action == "recommend":
            gates.recommend(change, request.user, request)
            done = "Recommended. It now waits for approval."
        elif action == "return":
            gates.send_back(change, request.user, comment, request)
            done = "Returned with your comment."
        elif action == "approve":
            moved, dropped = gates.approve(change, request.user, request)
            done = f"Approved: version {change.version.label} is now in use ({moved} teaching assignments kept" + \
                   (f", {dropped} dropped because their topic is gone)." if dropped else ").")
        elif action == "override":
            moved, dropped = gates.approve(change, request.user, request, reason=comment, force=True)
            done = f"Forced through: version {change.version.label} is now in use. The people concerned were told."
        elif action == "discard":
            batch = change.batch
            gates.discard(change, request.user, request)
            messages.success(request, "Draft discarded.")
            return _back(batch)
        else:
            raise PermissionDenied
    except gates.GateError as exc:
        messages.error(request, str(exc))
        return _back(change.batch)
    messages.success(request, done)
    return _back(change.batch)
