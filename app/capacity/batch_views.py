"""Batches: list, page, lifecycle, students and onboarding (served under /batches/)."""
import csv
import io

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from accounts.audit import audit, snapshot
from accounts.models import User
from accounts.notify import notify, supervisors
from accounts.permissions import can_view_batch, screen_for, tier_required
from config.features import enabled
from org.models import SiteSettings
from org.terms import resolve_terms, term, term_form

from . import services as svc
from . import lab as labs
from . import leads
from .forms import BatchForm, OnboardingNamesForm, StudentForm, clean_lab_address
from .models import Batch, CourseLead, Enrollment
from .permissions import (
    can_create_batch,
    can_edit_batch,
    can_manage_lab,
    can_manage_students,
    can_move_batch,
    can_name_course_leads,
    move_is_override,
    can_see_onboarding,
)
from .timetable import batch_timetable

staff_required = tier_required("instructor")


def _batch_or_404(request, code):
    batch = get_object_or_404(Batch.objects.select_related("course_version__course", "senior_instructor",
                                                           "assistant_instructor"), code=code)
    if not request.user.is_staff_tier or not can_view_batch(request.user, batch):
        raise PermissionDenied
    return batch


def _status_class(status):
    return {"draft": "is-muted", "pending_approval": "is-warn", "live": "is-ok", "closed": "is-muted"}[status]


@staff_required
def batches_index(request):
    qs = Batch.objects.select_related("course_version__course", "senior_instructor")
    show_closed = bool(request.GET.get("closed"))
    if not show_closed:
        qs = qs.exclude(status=Batch.Status.CLOSED)
    batches = [b for b in qs if can_view_batch(request.user, b)]
    for b in batches:
        b.status_class = _status_class(b.status)
    return render(request, "batches/index.html", {
        "batches": batches,
        "show_closed": show_closed,
        "can_create": can_create_batch(request.user),
    })


def _save_batch(request, form, batch=None):
    before = snapshot(batch) if batch else None
    with transaction.atomic():
        saved = form.save(commit=False)
        defaults = svc.default_names(saved.code, term("batch"))
        for key, value in defaults.items():
            if not getattr(saved, key):
                setattr(saved, key, value)
        saved.save()
        audit(request.user, "batch.update" if batch else "batch.create", saved, before, snapshot(saved), request)
    return saved


@staff_required
@screen_for("supervisor")
def batch_new(request):
    if not can_create_batch(request.user):
        raise PermissionDenied
    form = BatchForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        batch = _save_batch(request, form)
        messages.success(request, f"{term('batch')} {batch.code} created as a draft.")
        return redirect("batches:detail", code=batch.code)
    return render(request, "batches/form.html", {"form": form, "batch": None})


@staff_required
@screen_for("supervisor")
def batch_edit(request, code):
    batch = _batch_or_404(request, code)
    if not can_edit_batch(request.user, batch):
        raise PermissionDenied
    form = BatchForm(request.POST or None, instance=batch)
    if request.method == "POST" and form.is_valid():
        batch = _save_batch(request, form, Batch.objects.get(pk=batch.pk))
        messages.success(request, f"{term('batch')} saved.")
        return redirect("batches:detail", code=batch.code)
    return render(request, "batches/form.html", {"form": form, "batch": batch})


def _import_url():
    """The students import page (not the import home)."""
    try:
        return reverse("ingest:kind", args=["students"])
    except NoReverseMatch:
        return ""


def _linked_work(user, batch, today):
    """Upcoming activities linked to this batch and the open tasks raised from them."""
    from planner.models import Activity
    from planner.services import OPEN_TASK, visible_tasks
    from planner.task_views import decorate

    activities = list(Activity.objects.filter(batch=batch, end_date__gte=today).select_related("category")[:6])
    tasks = visible_tasks(user).filter(OPEN_TASK, activity__batch=batch).select_related("assignee")
    return activities, decorate(list(tasks.order_by("target_date")[:6]), today)


GO_LIVE = "approve"  # the move that makes a batch live


def _batch_checks(batch, snap=None):
    """(counts, critical issues with their links) for one batch, as every batch page shows them."""
    from .views import _attach_urls

    snap = snap or svc.Snapshot(SiteSettings.get())
    issues = snap.batch_issues(batch)
    return svc.count_levels(issues), _attach_urls([i for i in issues if i.is_red])


@staff_required
def batch_detail(request, code):
    batch = _batch_or_404(request, code)
    site = SiteSettings.get()
    snap = svc.Snapshot(site)
    counts, critical = _batch_checks(batch, snap)
    confirm = next((m for m in svc.allowed_moves(batch.status)
                    if m[1] == request.GET.get("confirm") == GO_LIVE and can_move_batch(request.user, batch, m[1])), None)
    rows = sum(1 for s in snap.slots if s.batch_id == batch.pk)
    enrollments = list(batch.enrollments.select_related("student"))
    manage = can_manage_students(request.user, batch)
    today = timezone.localdate()
    activities, tasks = _linked_work(request.user, batch, today)
    moves = []
    for to, key in svc.allowed_moves(batch.status):
        if not can_move_batch(request.user, batch, key):
            continue
        override = move_is_override(request.user, batch, key)
        label = resolve_terms(svc.MOVE_LABELS[key])
        moves.append({"to": to, "key": key, "label": f"Override: {label.lower()}" if override else label,
                      "override": override, "needs_text": key == "return" or override})
    return render(request, "batches/detail.html", {
        "batch": batch,
        "status_class": _status_class(batch.status),
        "counts": counts,
        "critical": critical[:5],
        "more_critical": max(len(critical) - 5, 0),
        "confirm_move": {"to": confirm[0], "label": resolve_terms(svc.MOVE_LABELS[confirm[1]]),
                         "override": move_is_override(request.user, batch, confirm[1])} if confirm and critical else None,
        "rows": rows,
        "enrollments": enrollments,
        "active_students": sum(1 for e in enrollments if e.status != Enrollment.Status.LEFT),
        "manage_students": manage,
        "student_form": StudentForm(batch=batch) if manage else None,
        "statuses": Enrollment.Status.choices,
        "moves": [m for m in moves if not m["needs_text"]],
        "gate_moves": [m for m in moves if m["needs_text"]],
        # Moves this batch could make that this person may not: shown shut, with the reason.
        "locked_moves": [resolve_terms(svc.MOVE_LABELS[key]) for to, key in svc.allowed_moves(batch.status)
                         if not can_move_batch(request.user, batch, key)],
        "can_edit": can_edit_batch(request.user, batch),
        "import_url": _import_url() if request.user.is_super_admin else "",
        "timetable": batch_timetable(batch, start=max(batch.start_date, today)),
        **_leads_context(request.user, batch),
        **_plan_context(request.user, batch),
        "activities": activities,
        "tasks": tasks,
        "today": today,
    })


def _unique(people):
    """People in order, each once."""
    seen, out = set(), []
    for p in people:
        if p.pk not in seen:
            seen.add(p.pk)
            out.append(p)
    return out


@require_POST
@staff_required
def batch_move(request, code):
    batch = _batch_or_404(request, code)
    target = request.POST.get("to", "")
    if not svc.can_move(batch.status, target):
        messages.error(request, "That change of status is not allowed from here.")
        return redirect("batches:detail", code=batch.code)
    key = svc.MOVES[(batch.status, target)]
    if not can_move_batch(request.user, batch, key):
        raise PermissionDenied
    note = (request.POST.get("comment") or "").strip()[:1000]
    override = move_is_override(request.user, batch, key)
    if (key == "return" or override) and not note:
        messages.error(request, "Write the reason first: it goes to the people concerned."
                       if override else "Write a comment saying what to change: it is sent with the return.")
        return redirect(f"{reverse('batches:detail', args=[batch.code])}#go-live")
    seen = 0
    if key == GO_LIVE:
        # Nobody makes a batch live past critical problems unseen: the first press shows them
        # and asks again; only the answer from that warning goes through.
        seen = len(_batch_checks(batch)[1])
        if seen and request.POST.get("seen_critical") != "1":
            return redirect(f"{reverse('batches:detail', args=[batch.code])}?confirm={key}#go-live-warning")
    before = snapshot(batch)
    batch.status = target
    if key in ("return", "approve", "submit"):
        batch.status_note = note if (key == "return" or override) else ""
    batch.save(update_fields=["status", "status_note", "updated_at"])
    audit(request.user, f"batch.{key}", batch, before, snapshot(batch), request,
          summary=(f"{batch.code}: {key}" + (f": {note}" if note else ""))[:255])
    course_leads = [c.user for c in batch.course_leads.select_related("user") if c.user.is_active]
    if override:
        lead_word = term_form("course_lead", "lower")
        over = (f"over {lead_word} {', '.join(p.name for p in course_leads)}" if course_leads
                else f"with no {lead_word} named")
        audit(request.user, "batch.override", batch, None,
              {"step": key, "reason": note, "course_leads": [p.username for p in course_leads]}, request,
              summary=f"{batch.code}: go-live forced by {request.user.name} {over}: {note}"[:255])
    if seen:
        audit(request.user, "batch.live_with_critical", batch, None, {"critical_problems": seen}, request)
    label = dict(Batch.Status.choices)[target]
    link = reverse("batches:detail", args=[batch.code])
    staff = [u for u in (batch.senior_instructor, batch.assistant_instructor) if u]
    told = staff + (course_leads if key != "submit" else [])
    if override:
        from courses.plan_changes import override_watchers

        # Same rule as a forced plan change (owner decision): the batch's people, plus the
        # plan approvers (every supervisor while none is marked) and the Super Admins.
        teaching = User.objects.filter(pk__in=leads.staff_ids(batch), is_active=True)
        told += list(teaching) + override_watchers()
    told = [u for u in _unique(told) if u.pk != request.user.pk]
    if told:
        text = f"{term('batch')} {batch.code} is now {label.lower()}."
        if key == "return":
            text = f"{term('batch')} {batch.code} was sent back: {note}"
        elif override:
            text = f"{term('batch')} {batch.code} was made live by {request.user.name} (override): {note}"
        notify(told, f"batch.{key}", text, link=link)
    if key == "submit":
        approvers = course_leads or list(supervisors())
        notify([u for u in approvers if u.pk != request.user.pk], "batch.submit",
               f"{term('batch')} {batch.code} is waiting for your approval.", link=link)
    if key == GO_LIVE and _sync_on():
        from .integrations.sync import sync_batch

        sync_batch(batch)  # the chat channel and vault collection are made at once
    messages.success(request, f"{batch.code} is now {label.lower()}.")
    return redirect("batches:detail", code=batch.code)


@require_POST
@staff_required
def student_add(request, code):
    batch = _batch_or_404(request, code)
    if not can_manage_students(request.user, batch):
        raise PermissionDenied
    form = StudentForm(request.POST, batch=batch)
    if form.is_valid():
        enrollment = form.save(commit=False)
        enrollment.batch = batch
        enrollment.student = User.objects.filter(username__iexact=enrollment.username, tier="student").first()
        enrollment.save()
        audit(request.user, "enrollment.create", enrollment, None, snapshot(enrollment), request)
        messages.success(request, f"Added {enrollment.display_name or enrollment.username}.")
    else:
        problems = "; ".join(f"{form.fields[f].label}: {' '.join(e)}" if f in form.fields else " ".join(e)
                             for f, e in form.errors.items())
        messages.error(request, f"Not added. {problems}")
    return redirect(f"{reverse('batches:detail', args=[batch.code])}#students")


@require_POST
@staff_required
def student_status(request, code, pk):
    batch = _batch_or_404(request, code)
    if not can_manage_students(request.user, batch):
        raise PermissionDenied
    enrollment = get_object_or_404(Enrollment, pk=pk, batch=batch)
    status = request.POST.get("status", "")
    if status not in Enrollment.Status.values:
        raise Http404
    before = snapshot(enrollment)
    enrollment.status = status
    enrollment.save(update_fields=["status", "updated_at"])
    audit(request.user, "enrollment.update", enrollment, before, snapshot(enrollment), request)
    messages.success(request, f"{enrollment.display_name or enrollment.username}: {enrollment.get_status_display()}.")
    return redirect(f"{reverse('batches:detail', args=[batch.code])}#students")


# --- Course leads ------------------------------------------------------------------------------


def _plan_context(user, batch):
    from courses import plan_changes as gates

    changes = list(batch.plan_changes.select_related("version", "base_version", "created_by")[:10])
    for c in changes:
        c.may = {"edit": gates.can_edit(user, c), "submit": gates.can_submit(user, c),
                 "recommend": gates.can_recommend(user, c), "approve": gates.can_approve(user, c),
                 "override": gates.can_override(user, c) and not gates.can_approve(user, c),
                 "discard": gates.can_discard(user, c)}
        c.steps = list(reversed(c.history or []))[:6]
    return {"plan_changes": changes,
            "can_start_change": gates.can_start(user, batch)
            and not any(c.open for c in changes)}


def _leads_context(user, batch):
    can_name = can_name_course_leads(user, batch) and batch.status != Batch.Status.CLOSED
    proposed = leads.proposed(batch) if can_name else None
    return {
        "course_leads": list(batch.course_leads.select_related("user", "nominated_by")),
        "can_name_leads": can_name,
        "lead_candidates": leads.candidates(batch) if can_name else [],
        "proposed_lead": proposed,
    }


@require_POST
@staff_required
def course_lead_add(request, code):
    batch = _batch_or_404(request, code)
    if not can_name_course_leads(request.user, batch) or batch.status == Batch.Status.CLOSED:
        raise PermissionDenied
    try:
        pk = int(request.POST.get("user") or 0)
    except ValueError:
        pk = 0
    person = next((p for p in leads.candidates(batch) if p.pk == pk), None)
    if person is None:
        messages.error(request, f"Choose someone from this {term_form('batch', 'lower')}'s list.")
    else:
        leads.name_lead(batch, person, request.user, request)
        messages.success(request, f"{person.name} is now {term_form('course_lead', 'lower')} of {batch.code}."
                         + (" Chat and vault follow within a few minutes." if _sync_on() else ""))
    return redirect(f"{reverse('batches:detail', args=[batch.code])}#course-leads")


@require_POST
@staff_required
def course_lead_remove(request, code, pk):
    batch = _batch_or_404(request, code)
    if not can_name_course_leads(request.user, batch):
        raise PermissionDenied
    lead = get_object_or_404(CourseLead.objects.select_related("user", "nominated_by"), pk=pk, batch=batch)
    name = lead.user.name
    leads.remove_lead(lead, request.user, request)
    messages.success(request, f"{name} is no longer {term_form('course_lead', 'lower')} of {batch.code}."
                     + (" Their chat and vault rights for it go at the next sync." if _sync_on() else ""))
    return redirect(f"{reverse('batches:detail', args=[batch.code])}#course-leads")


# --- Onboarding --------------------------------------------------------------------------------


def _members(batch):
    return [
        {"username": e.username, "display_name": e.display_name, "external_id": e.external_id}
        for e in batch.enrollments.exclude(status=Enrollment.Status.LEFT).order_by("username")
    ]


def _names(batch):
    defaults = svc.default_names(batch.code, term("batch"))
    return {k: getattr(batch, k) or v for k, v in defaults.items()}


@staff_required
def onboarding(request, code):
    batch = _batch_or_404(request, code)
    if not can_see_onboarding(request.user, batch):
        raise PermissionDenied
    editable = can_manage_students(request.user, batch)
    initial = _names(batch)
    form = OnboardingNamesForm(request.POST or None, instance=batch, initial=initial) if editable else None
    if form is not None and not form.fields:
        form = None  # no other system to name in this installation
        if request.method == "POST":
            raise Http404
    if form is not None and request.method == "POST":
        if form.is_valid():
            before = snapshot(Batch.objects.get(pk=batch.pk))
            saved = form.save()
            audit(request.user, "batch.onboarding_names", saved, before, snapshot(saved), request)
            messages.success(request, "Names saved.")
            return redirect("batches:onboarding", code=batch.code)
    elif request.method == "POST":
        raise PermissionDenied
    site = SiteSettings.get()
    from config.links import effective_links
    from config.views import launch_items

    links = effective_links(site)

    buttons = launch_items(site, only_set=False)
    systems = [word for feature, word in (("sso", "the directory"), ("vault", "the password vault"), ("chat", "chat"))
               if enabled(feature)]
    members = _members(batch)
    not_signed_in = 0
    if not enabled("sso"):
        names = [m["username"] for m in members]
        signed_in = User.objects.filter(username__in=names, last_login__isnull=False).count()
        not_signed_in = len(names) - signed_in
    return render(request, "batches/onboarding.html", {
        "batch": batch,
        "form": form,
        "names": _names(batch),
        "members": len(members),
        "links": links,
        "exports": [{"kind": k, "label": v[1]} for k, v in svc.EXPORTS.items() if enabled(svc.EXPORT_FEATURES[k])],
        "is_live": batch.status == Batch.Status.LIVE,
        "systems": systems,
        "buttons": [b["label"].lower() for b in buttons],
        "buttons_unset": [b["label"].lower() for b in buttons if not b["url"]],
        "not_signed_in": not_signed_in,
        "address": request.build_absolute_uri(reverse("login")),
        "syncs": _syncs(batch),
        "can_sync": editable and _sync_on(),
        "vault_org": site.product_name,
        "chat_team_url": links.get("chat_url", ""),
        "lab": _lab_context(batch, can_edit=can_manage_lab(request.user, batch)),
    })


def _lab_context(batch, can_edit):
    """The lab checklist and the table of lab user names for the Onboarding page."""
    syncs = {s.system: s for s in batch.service_syncs.all()}
    info = labs.checklist(batch, syncs)
    pending = {p["username"] for s in syncs.values() if s.system == "vault" for p in s.pending}
    for e in info["students"]:
        e.vault_pending = e.username.lower() in pending
    info["can_edit"] = can_edit
    info["vault"] = enabled("vault")
    info["site_default"] = "" if batch.lab_url else labs.lab_address(None)
    return info


@require_POST
@staff_required
def student_lab_name(request, code, pk):
    batch = _batch_or_404(request, code)
    if not can_manage_lab(request.user, batch):
        raise PermissionDenied
    enrollment = get_object_or_404(Enrollment, pk=pk, batch=batch)
    name = (request.POST.get("lab_username") or "").strip()[:150]
    problem = _lab_name_problem(batch, enrollment, name)
    if problem:
        messages.error(request, problem)
    elif name != enrollment.lab_username:
        before = snapshot(enrollment)
        enrollment.lab_username = name
        enrollment.lab_vault_at = None
        enrollment.save(update_fields=["lab_username", "lab_vault_at", "updated_at"])
        audit(request.user, "enrollment.update", enrollment, before, snapshot(enrollment), request)
        messages.success(request, f"{term('lab')} user name saved for {enrollment.display_name or enrollment.username}.")
    return redirect(f"{reverse('batches:detail', args=[batch.code])}#students")


def _lab_name_problem(batch, enrollment, name):
    if name and Enrollment.objects.filter(batch=batch, lab_username__iexact=name).exclude(pk=enrollment.pk).exists():
        return f"The {term_form('lab', 'lower')} user name {name} is already used by someone else in this {term_form('batch', 'lower')}."
    return ""


@sensitive_post_parameters()  # every field: the lab passwords are named pw-<row>
@require_POST
@staff_required
def onboarding_lab(request, code):
    """Lab access for one batch: its address, each student's lab user name and, in the full
    edition, their lab password. Passwords are read from this request only: they go to the
    vault or into a one-time import file, never into this app's database or its audit trail."""
    batch = _batch_or_404(request, code)
    if not can_manage_lab(request.user, batch):
        raise PermissionDenied
    action = request.POST.get("action", "")
    back = f"{reverse('batches:onboarding', args=[batch.code])}#lab"
    lab = term_form("lab", "lower")
    if action == "address":
        try:
            value = clean_lab_address(request.POST.get("lab_url"))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(back)
        if value != batch.lab_url:
            before = snapshot(batch)
            batch.lab_url = value
            batch.save(update_fields=["lab_url", "updated_at"])
            audit(request.user, "batch.lab_address", batch, before, snapshot(batch), request)
        messages.success(request, f"{term('lab')} address saved." if value else
                         f"{term('lab')} address cleared; the address in Settings is used.")
        return redirect(back)
    if action not in ("names", "vault", "file"):
        raise Http404
    if action != "names" and not enabled("vault"):
        raise Http404
    enrollments = list(batch.enrollments.exclude(status=Enrollment.Status.LEFT).order_by("username"))
    # 1. Save the typed user names (all or nothing: a clash stops the whole save).
    wanted, seen = {}, {}
    for e in enrollments:
        name = (request.POST.get(f"lab-{e.pk}") if f"lab-{e.pk}" in request.POST else e.lab_username) or ""
        name = name.strip()[:150]
        wanted[e.pk] = name
        if name:
            if name.lower() in seen:
                messages.error(request, f"The {lab} user name {name} is used twice. Nothing was saved.")
                return redirect(back)
            seen[name.lower()] = e.pk
    changed = 0
    for e in enrollments:
        if wanted[e.pk] != e.lab_username:
            e.lab_username = wanted[e.pk]
            e.lab_vault_at = None
            e.save(update_fields=["lab_username", "lab_vault_at", "updated_at"])
            changed += 1
    if changed:
        audit(request.user, "batch.lab_names", batch, summary=f"{batch.code}: {changed} {lab} user names saved",
              request=request)
    if action == "names":
        messages.success(request, f"{changed} {lab} user name{'s' if changed != 1 else ''} saved." if changed
                         else "No change to save.")
        return redirect(back)
    # 2. Passwords: used here and then dropped.
    passwords = labs.clean_passwords(request.POST, enrollments)
    if not passwords:
        messages.warning(request, "Type at least one password for a person who has a "
                                  f"{lab} user name. Nothing was sent.")
        return redirect(back)
    if action == "file":
        text = labs.import_file(batch, passwords, _names(batch)["vault_collection"])
        audit(request.user, "batch.lab_file", batch,
              summary=f"{batch.code}: import file for {len(passwords)} people (passwords not kept)", request=request)
        response = HttpResponse("﻿" + text, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{svc.slug_code(batch.code)}-lab-vault-import.csv"'
        response["Cache-Control"] = "no-store"
        return response
    made, skipped, problem = labs.put_in_vault(batch, passwords)
    audit(request.user, "batch.lab_vault", batch,
          summary=f"{batch.code}: {made} {lab} sign-ins put in the vault, {skipped} already there"
                  + (f"; problem: {problem}" if problem else ""), request=request)
    if problem:
        messages.error(request, f"Not put in the vault. {problem} You can make an import file instead.")
    else:
        messages.success(request, f"{made} sign-in{'s' if made != 1 else ''} put in the vault"
                         + (f"; {skipped} already there were left as they are." if skipped else "."))
    return redirect(back)


def _sync_on():
    return enabled("chat") or enabled("vault")


def _syncs(batch):
    """{"chat": ServiceSync, "vault": ServiceSync} for the systems switched on here."""
    if not _sync_on():
        return {}
    found = {s.system: s for s in batch.service_syncs.all()}
    return {name: found.get(name) for name in ("chat", "vault") if enabled(name)}


@require_POST
@staff_required
def onboarding_sync(request, code):
    """Set up now: the batch's chat channel and vault collection, with everyone who can be added.
    The same runs every few minutes for live batches; people not yet there are listed as pending."""
    if not _sync_on():
        raise Http404
    batch = _batch_or_404(request, code)
    if not can_manage_students(request.user, batch):
        raise PermissionDenied
    from .integrations.sync import sync_batch

    done = sync_batch(batch)
    audit(request.user, "batch.onboarding_sync", batch, summary=f"{batch.code}: chat and vault set-up run")
    problems = [r for r in done.values() if not r.ok]
    waiting = sum(len(r.pending) for r in done.values())
    if problems:
        messages.warning(request, "Set-up ran, but something needs a look: see the notes below.")
    else:
        messages.success(request, "Set-up done." + (f" {waiting} still pending: they are added once they have "
                                                     "signed in there." if waiting else ""))
    return redirect(f"{reverse('batches:onboarding', args=[batch.code])}#setup")


@staff_required
def onboarding_export(request, code, kind):
    batch = _batch_or_404(request, code)
    if kind not in svc.EXPORTS or not enabled(svc.EXPORT_FEATURES[kind]):
        raise Http404
    if not can_see_onboarding(request.user, batch):
        raise PermissionDenied
    rows = svc.export_rows(kind, _names(batch), _members(batch))
    buffer = io.StringIO()
    csv.writer(buffer).writerows(rows)
    audit(request.user, "batch.onboarding_export", batch, summary=f"{batch.code}: {svc.EXPORTS[kind][1]}",
          request=request)
    response = HttpResponse("﻿" + buffer.getvalue(), content_type="text/csv; charset=utf-8")
    filename = f"{svc.slug_code(batch.code)}-{kind}.csv"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
