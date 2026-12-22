"""Home sections: instructors' teaching this week, supervisors' capacity warnings and the
student first-time guide."""
from django.template.loader import render_to_string
from django.utils import timezone

from config.home import show_detail
from org.models import SiteSettings

from . import services as svc
from .models import Batch, Enrollment


def my_week(request):
    """'My teaching this week' for an instructor: rows they are main or standby for."""
    user = request.user
    site = SiteSettings.get()
    week = svc.week_start(timezone.localdate())
    slots = [s for s in svc.gather_slots(svc.active_batches()) if week in s.weeks and user.pk in (s.main_id, s.standby_id)]
    if not slots:
        return ""
    profile = svc.gather_profiles(site, [user])[user.pk]
    contact = sum(s.periods_in_week(week) for s in slots if s.main_id == user.pk)
    mine = [d for d in svc.gather_duties() if d.user_id == user.pk]
    duties, development = svc.duty_periods_for(site, mine), svc.duty_periods_for(site, mine, development=True)
    load = svc.week_load(profile, week, contact, site.overload_amber_pct, site.overload_red_pct,
                         duties.get((user.pk, week), 0), development.get((user.pk, week), 0))
    return render_to_string("capacity/_home_week.html", {"slots": slots, "load": load, "week": week,
                                                         "me": user.pk, "detail": show_detail(request)}, request)


def attention(request):
    """'Capacity needs attention' for supervisors: how many checks (critical first), one link;
    with "Show detail" on, the worst few checks, each with one action."""
    if not request.user.can_supervise:
        return ""
    from .views import _attach_urls

    issues = svc.Snapshot(SiteSettings.get()).issues()
    if not issues:
        return ""
    return render_to_string("capacity/_home_attention.html", {
        "issues": _attach_urls(issues[:5]), "more": max(len(issues) - 5, 0),
        "total": len(issues), "counts": svc.count_levels(issues), "detail": show_detail(request),
    }, request)


def student(request):
    """First-time guide for a student's live batches (each with its chat channel, vault collection
    and lab button) and the lab sign-in steps. The timetable is its own section."""
    site = SiteSettings.get()
    if not site.student_portal_enabled:
        return ""
    from config.views import launch_items
    from org.terms import term

    from .lab import lab_address, live_enrollments, student_services
    from .services import default_names

    places = live_enrollments(request.user)
    # Only the buttons this person really has above the guide: switched on here, address set.
    links = {item["key"]: item["url"] for item in launch_items(site)} if places else {}
    my_batches = []
    for enrollment in places:
        batch = enrollment.batch
        names = {k: getattr(batch, k) or v for k, v in default_names(batch.code, term("batch")).items()}
        url = lab_address(batch, site)
        my_batches.append({"batch": batch, "names": names,
                        "lab": {"url": url, "username": enrollment.lab_username, "batch": batch,
                                "names": names} if url else None})
    labs = [s["lab"] for s in my_batches if s["lab"]]
    if labs:
        links["lab_url"] = labs[0]["url"]
    one = my_batches[0] if len(my_batches) == 1 else None
    # The vault and chat open only through directory sign-on (no sign-up, no local accounts there),
    # so their steps are for a student who signs in through the directory; a student with an
    # account kept here is told plainly that those two are not for them.
    uses_vault, uses_chat, local_misses = student_services(request.user, links)
    # The timetable itself is the next home section (courses.student_week): one of each.
    return render_to_string("batches/_home_student.html", {
        "links": links, "my_batches": my_batches, "many": len(my_batches) > 1,
        "batch": one["batch"] if one else None, "names": one["names"] if one else {},
        "lab": labs[0] if labs else None, "labs": labs,
        "uses_vault": uses_vault, "uses_chat": uses_chat, "local_misses": local_misses,
        "has_password": request.user.source == "local"}, request)


def decisions(request):
    """Go-live approvals and training-plan changes waiting for this person."""
    from accounts.permissions import is_course_lead
    from courses.plan_changes import waiting_for

    user = request.user
    pending = Batch.objects.filter(status=Batch.Status.PENDING_APPROVAL).prefetch_related("course_leads")
    go_live = [b for b in pending if is_course_lead(user, b)
               or (user.can_supervise and not b.course_leads.exists())]
    changes = waiting_for(user)
    if not (go_live or changes):
        return ""
    return render_to_string("batches/_home_decisions.html", {
        "go_live": go_live, "changes": changes, "count": len(go_live) + len(changes),
        "detail": show_detail(request)}, request)


def today(request):
    """'Today (planned)' on Home for staff: plain, the count line and who is over capacity, with
    one link to the dashboard; with "Show detail" on, the classes grouped by course. Built by the
    dashboard's own rules, so an instructor sees only their own classes and load."""
    from .dashboard import build
    from .permissions import sees_everyone

    user = request.user
    everyone = sees_everyone(user)
    data = build(user, SiteSettings.get(), timezone.localdate(), everyone=everyone)
    card = data["today_card"]
    flagged = [row for row in data["flagged"] if row["wl"].level == svc.OVER] if everyone else data["flagged"]
    if not (card["counts"]["classes"] or flagged):
        return ""
    return render_to_string("capacity/_home_today.html", {
        "card": card, "flagged": flagged, "everyone": everyone, "detail": show_detail(request),
        "single": not everyone,
    }, request)
