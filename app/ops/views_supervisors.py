"""Admin -> Supervisors (Super Admin): who holds the supervisor level, and who approves training plans.

The supervisor level (renamable term "flag.supervisor") is the organisation's privileged lot: full
visibility, tasks for anyone, transfers, dashboards, audit, stale escalations, naming each course
batch's course lead. The Super Admin nominates them here, up to SUPERVISOR_LIMIT (default 4);
people given the level by a directory group count towards the limit and are changed in the
directory. "Approves training plans": with nobody ticked any supervisor approves; ticking some
restricts approval to them.
"""
from django.conf import settings
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import audit, snapshot
from accounts.models import Tier, User
from accounts.notify import notify
from accounts.permissions import super_admin_required
from org.terms import term, term_form

FIELDS = ["is_supervisor", "supervisor_nominated_by", "supervisor_nominated_at", "approves_plans"]


def supervisors():
    return User.objects.filter(is_active=True, tier=Tier.INSTRUCTOR, is_supervisor=True).select_related(
        "supervisor_nominated_by").order_by("display_name", "username")


def from_directory(person):
    """Given the level by a directory group (changed there, not here)."""
    return person.source == User.Source.SSO and person.supervisor_nominated_at is None


def limit():
    return settings.SUPERVISOR_LIMIT


@super_admin_required
def page(request):
    current = list(supervisors())
    for person in current:
        person.by_directory = from_directory(person)
    restricted = any(p.approves_plans for p in current)
    candidates = (User.objects.filter(is_active=True, tier=Tier.INSTRUCTOR, is_supervisor=False)
                  .order_by("display_name", "username"))
    return render(request, "ops/supervisors.html", {
        "current": current, "limit": limit(), "full": len(current) >= limit(),
        "candidates": candidates, "restricted": restricted,
    })


def _person(pk):
    return get_object_or_404(User, pk=pk, is_active=True, tier=Tier.INSTRUCTOR)


@super_admin_required
@require_POST
def add(request):
    try:
        person = _person(int(request.POST.get("user") or 0))
    except ValueError:
        return redirect("ops:supervisors")
    word = term_form("flag.supervisor", "lower")
    if person.is_supervisor:
        messages.info(request, f"{person.name} is already {term_form('flag.supervisor', 'a')}.")
        return redirect("ops:supervisors")
    if supervisors().count() >= limit():
        messages.error(request, f"There are already {limit()} {term_form('flag.supervisor', 'plural_lower')}, "
                                "the most this server allows. Remove one first.")
        return redirect("ops:supervisors")
    before = snapshot(person, FIELDS)
    person.is_supervisor = True
    person.supervisor_nominated_by = request.user
    person.supervisor_nominated_at = timezone.now()
    person.save(update_fields=["is_supervisor", "supervisor_nominated_by", "supervisor_nominated_at", "updated_at"])
    audit(request.user, "user.supervisor_add", person, before, snapshot(person, FIELDS), request,
          summary=f"{person.name} named {word} by {request.user.name}"[:255])
    notify(person, "role", f"You are now {term_form('flag.supervisor', 'a')}.", "/")
    messages.success(request, f"{person.name} is now {term_form('flag.supervisor', 'a')}.")
    return redirect("ops:supervisors")


@super_admin_required
@require_POST
def remove(request, pk):
    person = _person(pk)
    word = term_form("flag.supervisor", "lower")
    if from_directory(person):
        messages.error(request, f"{person.name} is {term_form('flag.supervisor', 'a')} through a directory group: "
                                "change it in the directory (or in Directory sign-on, groups).")
        return redirect("ops:supervisors")
    before = snapshot(person, FIELDS)
    person.is_supervisor = False
    person.supervisor_nominated_by = None
    person.supervisor_nominated_at = None
    person.approves_plans = False
    person.save(update_fields=["is_supervisor", "supervisor_nominated_by", "supervisor_nominated_at",
                               "approves_plans", "updated_at"])
    audit(request.user, "user.supervisor_remove", person, before, snapshot(person, FIELDS), request,
          summary=f"{person.name} no longer {word}"[:255])
    notify(person, "role", f"You are no longer {term_form('flag.supervisor', 'a')}.", "/")
    messages.success(request, f"{person.name} is no longer {term_form('flag.supervisor', 'a')}.")
    return redirect("ops:supervisors")


@super_admin_required
@require_POST
def approves(request, pk):
    person = _person(pk)
    if not person.is_supervisor:
        return redirect("ops:supervisors")
    before = snapshot(person, ["approves_plans"])
    person.approves_plans = request.POST.get("approves") == "1"
    person.save(update_fields=["approves_plans", "updated_at"])
    audit(request.user, "user.approves_plans", person, before, snapshot(person, ["approves_plans"]), request,
          summary=f"{person.name}: {term_form('flag.plan_approver', 'lower')} {'yes' if person.approves_plans else 'no'}")
    messages.success(request, f"{person.name} {'approves' if person.approves_plans else 'no longer approves'} "
                              "training plans.")
    return redirect("ops:supervisors")
