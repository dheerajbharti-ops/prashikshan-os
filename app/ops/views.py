"""The admin console: setup, settings, users, group mapping, audit, health and backup."""
import csv
import json
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.audit import audit, snapshot
from accounts.audit_words import action_words, codes_matching, field_shown, field_words, record_words, shown_value
from accounts.models import AuditEvent, GroupMapping, PasswordRequest, User
from accounts.passwords import directory_slip, issue_temporary_password, waiting_for_first_password
from accounts.permissions import can_view_audit, screen_for, super_admin_required
from accounts.services import resolve_access
from config.features import enabled, feature_required
from org.models import Holiday, SiteSettings
from org.terms import term, term_form

from . import backup as backups
from . import health as health_checks
from . import setup as setup_flow
from .forms import (
    CalendarForm, SetupNameForm, GroupMappingForm, GroupTestForm, HolidayForm, LinksForm, RestoreForm,
    TerminologyForm, ThresholdsForm, UserCreateForm, UserEditForm,
)
from .appearance_forms import AppearanceForm, IdentityForm, LayoutForm
from .models import BackupRecord

SETTINGS_SECTIONS = [("branding", "Identity"), ("appearance", "Appearance"), ("layout", "Home and menu"),
                     ("terminology", "Terminology"), ("calendar", "Calendar"), ("thresholds", "Limits"),
                     ("links", "Links")]
# The help topic the "?" opens on each settings tab (guide/pagemap.py).
SETTINGS_HELP = {"branding": "ops:settings_identity", "appearance": "ops:settings_appearance",
                 "layout": "ops:settings_appearance"}
AUDIT_EXPORT_LIMIT = 5000


def _site_snapshot(site):
    data = snapshot(site)
    data.pop("updated_at", None)
    return data


def _save_site(request, site, before, what):
    site.save()
    audit(request.user, "settings.update", site, before, _site_snapshot(site), request, summary=f"Settings changed: {what}")


# --------------------------------------------------------------------------- home


@super_admin_required
def index(request):
    site = SiteSettings.get()
    areas = [
        {"title": "Settings", "text": "Organisation and product names and logos, look, Home and menu, wording, calendar, limits and links.", "url": reverse("ops:settings"), "tour": "admin-settings"},
        {"title": "Users", "text": "Who can sign in, their role and their password.", "url": reverse("ops:users"), "tour": "admin-users"},
        {"title": term_form("flag.supervisor", "plural"), "text": f"Who holds the {term_form('flag.supervisor', 'lower')} level (at most {settings.SUPERVISOR_LIMIT}) and who is {term_form('flag.plan_approver', 'a')}.", "url": reverse("ops:supervisors"), "tour": "admin-supervisors"},
        {"title": "Group mapping", "text": "Which directory groups give which role at sign-in.", "url": reverse("ops:groups"), "tour": "admin-groups", "feature": "sso"},
        {"title": "Directory sign-on", "text": "Connect the directory, choose groups for each role, turn sign-on on or off.", "url": reverse("ops:directory"), "tour": "admin-directory", "feature": "sso"},
        {"title": "Import", "text": "Bring in people, plans and courses from spreadsheets.", "url": reverse("ingest:index"), "tour": "admin-import"},
        {"title": "Audit", "text": "Who changed what, and when.", "url": reverse("ops:audit"), "tour": "admin-audit"},
        {"title": "Health", "text": "Whether every part of the system is working.", "url": reverse("ops:health"), "tour": "admin-health"},
        {"title": "Backup", "text": "Make a backup, download one, or restore.", "url": reverse("ops:backup"), "tour": "admin-backup"},
        {"title": "Help content", "text": "Edit the help pages people read.", "url": reverse("guide:edit"), "tour": "admin-help"},
    ]
    areas = [a for a in areas if not a.get("feature") or enabled(a["feature"])]
    return render(request, "ops/index.html", {"areas": areas, "setup": setup_flow.progress(site)})


# --------------------------------------------------------------------------- setup


def _load_sample(request):
    from ingest.datapack import apply_data_pack, kept_notes

    path = Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json"
    try:
        pack = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        messages.error(request, "The sample data file is missing or damaged. Skip this step and load a data pack instead.")
        return False
    # keep_saved: what was saved in step 1 (and in Settings) is never undone by this step.
    summary = apply_data_pack(pack, actor=request.user, keep_saved=True)
    if summary.get("errors") and not summary.get("sections"):
        messages.error(request, "The sample data could not be loaded: " + "; ".join(map(str, summary["errors"][:3])))
        return False
    messages.success(request, f"Sample data loaded: {summary}")
    for note in kept_notes(summary):
        messages.info(request, note)
    held = [r["group"] for r in summary.get("group_mappings", []) if r.get("outcome") == "held"]
    if held:
        messages.info(request, f"Sample group mappings that give {term('tier.super_admin')} or an added role were not loaded ("
                      + ", ".join(held) + "). Add the ones you need in the Groups step or under Group mapping.")
    return True


def _ensure_help(request):
    """Help pages and tours are part of the product: make sure they exist whatever data was loaded."""
    from guide.content import ensure_standard_help

    try:
        ensure_standard_help(request.user)
    except (OSError, ValueError):
        messages.warning(request, "The standard help pages could not be loaded. Load them later from Help, then Edit help.")


@super_admin_required
@require_http_methods(["GET", "POST"])
def setup(request, n=None):
    site = SiteSettings.get()
    state = setup_flow.progress(site)
    if n is None:
        return redirect("ops:setup_step", n=state["current"] or 1)
    step = setup_flow.get_step(n)
    if step is None:
        raise Http404
    form = None
    total = len(setup_flow.steps())
    if step["key"] == "name":
        form = SetupNameForm(request.POST or None, request.FILES or None, instance=site)
    elif step["key"] == "groups":
        form = GroupMappingForm(request.POST or None)
    elif step["key"] == "links":
        form = LinksForm(request.POST or None, site=site)

    if request.method == "POST":
        action = request.POST.get("action", "save")
        ok = True
        if action == "skip":
            setup_flow.mark_step(n, "skipped", request.user, request)
        elif action == "add_mapping" and step["key"] == "groups":
            if form.is_valid():
                mapping = form.save()
                audit(request.user, "groupmapping.create", mapping, None, snapshot(mapping), request)
                messages.success(request, f"{mapping.external_group} now gives the role {term('tier.' + mapping.tier)}.")
                return redirect("ops:setup_step", n=n)
            ok = False
        else:
            if step["key"] == "name":
                before = _site_snapshot(site)
                ok = form.is_valid()
                if ok:
                    form.save(commit=False)
                    _save_site(request, site, before, "name, logo and time zone")
            elif step["key"] == "links":
                before = _site_snapshot(site)
                ok = form.is_valid()
                if ok:
                    site.links = form.links()
                    site.student_portal_enabled = form.cleaned_data["student_portal_enabled"]
                    _save_site(request, site, before, "links")
            elif step["key"] == "data" and action == "load_sample":
                ok = _load_sample(request)
            if ok:
                setup_flow.mark_step(n, "done", request.user, request)
        if ok and step["key"] == "data":
            _ensure_help(request)
        if ok:
            if n >= total:
                before = _site_snapshot(site)
                site.setup_done = True
                _save_site(request, site, before, "setup finished")
                from .home import next_steps_for

                todo = next_steps_for(site)
                messages.success(request, "Setup is finished. You can change anything later in Admin."
                                 + (f" Next: {todo[0]['title'].lower()}." if todo else ""))
                return redirect("home")
            return redirect("ops:setup_step", n=n + 1)

    ctx = {"step": step, "form": form, "setup": setup_flow.progress(site), "last": n == total}
    if step["key"] == "signin":
        from config.links import effective_links

        links = effective_links(site)
        ctx["signin_check"] = health_checks.check_service("sso_account_url", "Sign-in service", links)
        ctx["local_admins"] = User.objects.filter(tier="super_admin", source="local", is_active=True).count()
    elif step["key"] == "groups":
        ctx["mappings"] = GroupMapping.objects.all()
    elif step["key"] == "data":
        from courses.models import Course
        from planner.models import Category

        ctx["loaded"] = {"categories": Category.objects.count(), "courses": Course.objects.count()}
        ctx["have_data"] = bool(ctx["loaded"]["categories"] or ctx["loaded"]["courses"])
        from ingest.datapack import saved_by_a_person

        ctx["keeps_settings"] = bool(saved_by_a_person())
    elif step["key"] == "people":
        ctx["people"] = User.objects.filter(is_active=True).exclude(tier="").count()
        ctx["waiting"] = 0 if enabled("sso") else waiting_for_first_password().count()
    return render(request, "ops/setup.html", ctx)


@super_admin_required
@require_POST
def setup_dismiss(request):
    """Stop offering setup (every step can still be done from Admin)."""
    site = SiteSettings.get()
    before = _site_snapshot(site)
    site.setup_done = True
    _save_site(request, site, before, "setup closed")
    messages.info(request, "Setup is hidden. Everything in it is still available in Admin.")
    return redirect("home" if request.POST.get("from") == "home" else "ops:index")


# --------------------------------------------------------------------------- settings


@super_admin_required
@require_http_methods(["GET", "POST"])
def settings_page(request, section="branding"):
    labels = dict(SETTINGS_SECTIONS)
    if section not in labels:
        raise Http404
    site = SiteSettings.get()
    data, files = request.POST or None, request.FILES or None
    holiday_form = None
    action = request.POST.get("action", "") if request.method == "POST" else ""
    if section in ("appearance", "layout") and action == "restore":
        from org.appearance import APPEARANCE_DEFAULTS, LAYOUT_DEFAULTS, restore

        before = _site_snapshot(site)
        restore(site, APPEARANCE_DEFAULTS if section == "appearance" else LAYOUT_DEFAULTS)
        _save_site(request, site, before, f"{labels[section].lower()} back to the product's own")
        messages.success(request, f"{labels[section]} is back to the product's own settings.")
        return redirect("ops:settings_section", section=section)
    if section == "branding":
        form = IdentityForm(data, files, instance=site)
    elif section == "appearance":
        form = AppearanceForm(data, instance=site)
    elif section == "layout":
        form = LayoutForm(data, site=site)
    elif section == "terminology":
        form = TerminologyForm(data, site=site)
    elif section == "calendar":
        adding = request.method == "POST" and request.POST.get("action") == "add_holiday"
        form = CalendarForm(None if adding else data, site=site)
        holiday_form = HolidayForm(data if adding else None)
        if adding:
            if holiday_form.is_valid():
                holiday = holiday_form.save()
                audit(request.user, "holiday.create", holiday, None, snapshot(holiday), request)
                messages.success(request, f"{holiday.name} added.")
                return redirect("ops:settings_section", section=section)
    elif section == "thresholds":
        form = ThresholdsForm(data, instance=site)
    else:
        form = LinksForm(data, site=site)

    if request.method == "POST" and request.POST.get("action") != "add_holiday":
        before = _site_snapshot(site)
        if form.is_valid():
            if section == "terminology":
                site.terminology = form.overrides()
            elif section == "calendar":
                for name, value in form.values().items():
                    setattr(site, name, value)
            elif section == "links":
                site.links = form.links()
                site.student_portal_enabled = form.cleaned_data["student_portal_enabled"]
            elif section == "layout":
                for name, value in form.values().items():
                    setattr(site, name, value)
            elif section == "appearance" and action == "check":
                site.refresh_from_db()  # "Check colour" measures without saving anything
                return _settings_render(request, section, labels, form, holiday_form)
            else:
                form.save(commit=False)
            _save_site(request, site, before, labels[section].lower())
            messages.success(request, f"{labels[section]} saved.")
            return redirect("ops:settings_section", section=section)

    return _settings_render(request, section, labels, form, holiday_form)


def _settings_render(request, section, labels, form, holiday_form):
    ctx = {
        "section": section, "section_label": labels[section], "sections": SETTINGS_SECTIONS, "form": form,
        "holiday_form": holiday_form, "holidays": Holiday.objects.all() if section == "calendar" else None,
    }
    if section in SETTINGS_HELP:
        ctx["page_key"] = SETTINGS_HELP[section]
    if section == "appearance":
        ctx["contrast"] = _accent_contrast(form)
        ctx["preview_modes"] = [("light", "Light mode"), ("dark", "Dark mode")]
    return render(request, "ops/settings.html", ctx)


def _accent_contrast(form):
    """The measured contrast of the accent on screen: the one just checked, else the saved one."""
    from org import colour
    from org.appearance import site_accent, themes

    if form.measured:
        report = form.measured["report"]
        return {"report": report, "light": form.measured["light"], "dark": form.measured["dark"],
                "derived": form.measured["derived"], "checked": True}
    chosen = site_accent(form.instance)
    if not chosen:
        return None
    report = colour.check_pair(themes(), chosen["light"], chosen["light_ink"], chosen["dark"], chosen["dark_ink"])
    return {"report": report, "light": chosen["light"], "dark": chosen["dark"], "derived": False, "checked": False}


@super_admin_required
@require_POST
def holiday_delete(request, pk):
    holiday = get_object_or_404(Holiday, pk=pk)
    audit(request.user, "holiday.delete", holiday, snapshot(holiday), None, request)
    holiday.delete()
    messages.success(request, "Holiday removed.")
    return redirect("ops:settings_section", section="calendar")


# --------------------------------------------------------------------------- users

ROLE_FIELDS = ["display_name", "title", "department_id", "tier", "is_supervisor", "is_coordinator", "is_active"]
SLIPS_AT_ONCE = 300


@super_admin_required
def users(request):
    q = request.GET.get("q", "").strip()
    people = User.objects.all().order_by("-is_active", "display_name", "username")
    if q:
        people = people.filter(Q(username__icontains=q) | Q(display_name__icontains=q) | Q(title__icontains=q))
    page = Paginator(people, 25).get_page(request.GET.get("page"))
    for person in page:
        person.role_text = _role_text(person)
        person.needs_password = person.source == "local" and person.is_active and not person.has_usable_password()
    asked = list(PasswordRequest.waiting()[:20])
    for item in asked:
        item.fresh = (timezone.now() - item.created_at).total_seconds() < 60
    return render(request, "ops/users.html", {
        "page_obj": page, "q": q, "total": people.count(),
        "requests": asked,
        "waiting": waiting_for_first_password().count(),
    })


def _role_text(person):
    from org.terms import role_label

    return role_label(person) or "No role"


def _show_slips(request, slips, title, note="", back=None, first=True):
    """The one-time page with temporary passwords. They exist only in this response: nothing
    here is stored, logged or put in the session, and the browser is told not to keep the page."""
    response = render(request, "ops/slips.html", {
        "slips": slips, "title": title, "note": note,
        # A slip for someone who has signed in before is not a "first sign-in" slip.
        "slip_heading": "first sign-in" if first else "new temporary password",
        "slip_file": "first-sign-in-slips.txt" if first else "new-password-slip.txt",
        # Local accounts sign in at the local address (the landing page offers the directory first);
        # directory accounts use the main address.
        "address": request.build_absolute_uri(reverse("login_local")),
        "main_address": request.build_absolute_uri("/"),
        "back": back or reverse("ops:users"),
        "min_length": settings.PASSWORD_MIN_LENGTH,
    })
    response["Cache-Control"] = "no-store"
    return response


@super_admin_required
@never_cache
@require_http_methods(["GET", "POST"])
def user_new(request):
    form = UserCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        person = form.save(commit=False)
        person.source = User.Source.LOCAL
        person.set_unusable_password()
        person.save()
        audit(request.user, "user.create", person, None, snapshot(person, ROLE_FIELDS + ["username", "source"]), request,
              summary=f"Account created: {person.username}")
        slip = issue_temporary_password(person, request.user, request, reason="create")
        return _show_slips(request, [slip], f"{person.name} can now sign in")
    return render(request, "ops/user_form.html", {"form": form, "creating": True})


@super_admin_required
@require_http_methods(["GET", "POST"])
def user_edit(request, pk):
    person = get_object_or_404(User, pk=pk)
    before = snapshot(person, ROLE_FIELDS)
    form = UserEditForm(request.POST or None, instance=person, acting_user=request.user)
    if request.method == "POST" and form.is_valid():
        person = form.save()
        after = snapshot(person, ROLE_FIELDS)
        if after != before:
            role_changed = any(before[k] != after[k] for k in ("tier", "is_supervisor", "is_coordinator", "is_active"))
            audit(request.user, "user.role_change" if role_changed else "user.update", person, before, after, request,
                  summary=f"{person.username}: {_role_text(person)}{'' if person.is_active else ' (deactivated)'}")
        messages.success(request, f"{person.name} saved.")
        return redirect("ops:users")
    return render(request, "ops/user_form.html", {
        "form": form, "person": person, "creating": False, "role_text": _role_text(person),
        "has_password": person.source == "local" and person.has_usable_password(),
        "asked": PasswordRequest.objects.filter(user=person, status="open").exists(),
    })


def _local_or_back(request, person):
    if person.source != User.Source.LOCAL:
        messages.error(request, "This person signs in through the directory. Their password is changed there, not here.")
        return redirect("ops:user", pk=person.pk)
    return None


@super_admin_required
@never_cache
@require_POST
def user_reset_password(request, pk):
    person = get_object_or_404(User, pk=pk)
    refused = _local_or_back(request, person)
    if refused:
        return refused
    asked = PasswordRequest.objects.filter(user=person, status="open").exists()
    first = not person.has_usable_password()
    slip = issue_temporary_password(person, request.user, request,
                                    reason="request" if asked else "first" if first else "reset")
    title = f"{person.name} can now sign in" if first else f"New temporary password for {person.name}"
    return _show_slips(request, [slip], title, first=first)


@super_admin_required
@require_POST
def user_unlock(request, pk):
    person = get_object_or_404(User, pk=pk)
    if person.failed_logins or person.locked_until:
        person.failed_logins, person.locked_until = 0, None
        person.save(update_fields=["failed_logins", "locked_until", "updated_at"])
        audit(request.user, "user.unlock", person, request=request, summary=f"Account unlocked: {person.username}")
    messages.success(request, f"{person.name} is unlocked and can try to sign in again.")
    return redirect("ops:user", pk=pk)


@super_admin_required
@require_POST
def password_request_dismiss(request, pk):
    asked = get_object_or_404(PasswordRequest, pk=pk, status="open")
    PasswordRequest.close_for(asked.user, request.user, status=PasswordRequest.Status.DISMISSED)
    audit(request.user, "password.request_dismiss", asked.user, request=request,
          summary=f"Password request dismissed: {asked.user.username}")
    messages.info(request, f"Request from {asked.user.name} dismissed. Their password is unchanged.")
    return redirect("ops:users")


def _batch_for_slips(request):
    """The batch named in ?batch= / the form, or None. Slips for one batch come from its
    onboarding page."""
    code = (request.POST.get("batch") or request.GET.get("batch") or "").strip()
    if not code:
        return None
    from capacity.models import Batch

    return get_object_or_404(Batch, code=code)


def _batch_people(batch):
    """(students of the batch who have not signed in yet, enrolments with no account yet,
    enrolments whose user name belongs to someone who is not a student)."""
    from capacity.models import Enrollment

    ready, missing, clash = [], [], []
    for row in batch.enrollments.exclude(status=Enrollment.Status.LEFT).select_related("student").order_by("username"):
        person = row.student or User.objects.filter(username__iexact=row.username).first()
        if person is None:
            missing.append(row)
        elif person.tier != "student" or person.source != User.Source.LOCAL or not person.is_active:
            clash.append(row)
        elif person.last_login is None:
            ready.append(person)
    return ready, missing, clash


def _job_for_slips(request):
    """The finished import named in ?job= / the form, or None."""
    from ingest.models import ImportJob

    raw = (request.POST.get("job") or request.GET.get("job") or "").strip()
    if not raw.isdigit():
        return None
    return get_object_or_404(ImportJob, pk=int(raw), status=ImportJob.Status.APPLIED)


def _job_people(job):
    """(people made by this import who sign in with a password kept here and have none yet,
    people made by it who sign in through the directory)."""
    from ingest.views import people_made_by

    local, directory = [], []
    for person in people_made_by(job):
        if not person.is_active:
            continue
        if person.source == User.Source.LOCAL:
            if not person.has_usable_password():
                local.append(person)
        else:
            directory.append(person)
    return local, directory


@super_admin_required
@never_cache
@require_http_methods(["GET", "POST"])
def slips(request):
    """First sign-in slips. GET says who would get one; POST issues the temporary passwords
    and shows the slips once."""
    batch = _batch_for_slips(request)
    job = _job_for_slips(request) if batch is None else None
    directory_people = []
    if batch is not None:
        people, missing, clash = _batch_people(batch)
        back = reverse("batches:onboarding", args=[batch.code])
    elif job is not None:
        people, directory_people = _job_people(job)
        missing, clash = [], []
        back = reverse("ingest:job", args=[job.pk])
    else:
        people, missing, clash = list(waiting_for_first_password().order_by("display_name", "username")), [], []
        back = reverse("ops:users")
    too_many = len(people) + len(missing) + len(directory_people) > SLIPS_AT_ONCE
    if request.method == "POST" and not too_many:
        made = []
        with transaction.atomic():  # all the slips or none: a half-issued set could not be shown again
            for row in missing:  # enrolled by hand, no account yet: make it now
                person = User(username=row.username, display_name=row.display_name, tier="student", source=User.Source.LOCAL)
                person.set_unusable_password()
                person.save()
                row.student = person
                row.save(update_fields=["student", "updated_at"])
                audit(request.user, "user.create", person, None, {"tier": "student", "source": "local"}, request,
                      summary=f"Account created for first sign-in slips: {person.username}")
                people.append(person)
            people.sort(key=lambda u: (u.name.lower(), u.username))
            for person in people:
                made.append(issue_temporary_password(
                    person, request.user, request, reason="reset" if person.has_usable_password() else "first"))
            made.extend(directory_slip(person) for person in directory_people)  # no password to make
            made.sort(key=lambda s: (s.name.lower(), s.username))
        if not made:
            messages.info(request, "Nobody is waiting for a first password.")
            return redirect(back)
        what = f"{term('batch')} {batch.code}" if batch is not None else "an import" if job is not None else "new people"
        audit(request.user, "password.slips", batch, request=request,
              summary=f"First sign-in slips made for {what}: {len(made)}")
        title = f"First sign-in slips · {batch.code}" if batch is not None else "First sign-in slips"
        return _show_slips(request, made, title, back=back)
    return render(request, "ops/slips_confirm.html", {
        "batch": batch, "people": people, "missing": missing, "clash": clash, "back": back,
        "count": len(people) + len(missing) + len(directory_people), "directory_people": directory_people,
        "job": job, "too_many": too_many, "limit": SLIPS_AT_ONCE,
        "reissue": sum(1 for p in people if p.has_usable_password()),
    })


# --------------------------------------------------------------------------- group mapping


def explain_groups(names):
    """How sign-in would treat a person in these groups, in plain words."""
    wanted = {n.strip().lstrip("/").lower() for n in names}
    rows = [m for m in GroupMapping.objects.all() if m.external_group.strip().lstrip("/").lower() in wanted]
    matched = {m.external_group.strip().lstrip("/").lower() for m in rows}
    access = resolve_access(names)
    result = {"matched": rows, "unmatched": [n for n in names if n.strip().lstrip("/").lower() not in matched],
              "access": bool(access), "role": ""}
    if access:
        tier, supervisor, coordinator = access
        parts = [term(f"tier.{tier}")]
        if supervisor:
            parts.append(term("flag.supervisor"))
        if coordinator:
            parts.append(term("flag.coordinator"))
        result["role"] = " · ".join(parts)
    return result


@feature_required("sso")
@super_admin_required
@require_http_methods(["GET", "POST"])
def groups(request):
    action = request.POST.get("action") if request.method == "POST" else ""
    form = GroupMappingForm(request.POST if action == "add" else None)
    test_form = GroupTestForm(request.POST if action == "test" else None)
    result = None
    if action == "add" and form.is_valid():
        mapping = form.save()
        audit(request.user, "groupmapping.create", mapping, None, snapshot(mapping), request)
        messages.success(request, f"{mapping.external_group} now gives the role {term('tier.' + mapping.tier)}.")
        return redirect("ops:groups")
    if action == "test" and test_form.is_valid():
        result = explain_groups(test_form.names())
    return render(request, "ops/groups.html", {
        "mappings": GroupMapping.objects.all(), "form": form, "test_form": test_form, "result": result,
    })


@feature_required("sso")
@super_admin_required
@require_POST
def group_delete(request, pk):
    mapping = get_object_or_404(GroupMapping, pk=pk)
    audit(request.user, "groupmapping.delete", mapping, snapshot(mapping), None, request)
    mapping.delete()
    messages.success(request, "Mapping removed. It stops applying the next time those people sign in.")
    return redirect("ops:groups")


# --------------------------------------------------------------------------- audit


def _audit_guard(request):
    if not can_view_audit(request.user):
        raise PermissionDenied


def _audit_rows(request):
    q = request.GET.get("q", "").strip()
    rows = AuditEvent.objects.select_related("actor")
    if q:
        rows = rows.filter(
            Q(summary__icontains=q) | Q(action__icontains=q) | Q(entity_type__icontains=q) | Q(entity_id__iexact=q)
            | Q(actor__username__icontains=q) | Q(actor__display_name__icontains=q)
            | Q(action__in=codes_matching(q))
        )
    return rows, q


@screen_for("supervisor")
def audit_list(request):
    _audit_guard(request)
    rows, q = _audit_rows(request)
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    for event in page:
        # People read words; the codes stay in the stored row and in the CSV export.
        event.action_text = action_words(event.action)
        event.record_text = record_words(event.entity_type, event.entity_id)
    return render(request, "ops/audit.html", {"page_obj": page, "q": q})


@screen_for("supervisor")
def audit_detail(request, pk):
    _audit_guard(request)
    event = get_object_or_404(AuditEvent.objects.select_related("actor"), pk=pk)
    before = event.before if isinstance(event.before, dict) else {}
    after = event.after if isinstance(event.after, dict) else {}
    fields = []
    for name in sorted(set(before) | set(after)):
        if not field_shown(name):
            continue  # a field of a feature this installation does not have
        old, new = shown_value(before.get(name)), shown_value(after.get(name))
        fields.append({"name": field_words(name), "old": _show(old, name in before), "new": _show(new, name in after),
                       "changed": old != new})
    fields.sort(key=lambda f: not f["changed"])
    return render(request, "ops/audit_detail.html", {
        "event": event, "fields": fields, "action_text": action_words(event.action),
        "record_text": record_words(event.entity_type, event.entity_id)})


def _show(value, present):
    if not present:
        return ""
    if value is None or value == "":
        return "(empty)"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return value if isinstance(value, (str, int, float)) else json.dumps(value, ensure_ascii=False)


def _csv_safe(value):
    """Stop a spreadsheet from treating a cell as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@screen_for("supervisor")
def audit_export(request):
    _audit_guard(request)
    rows, _ = _audit_rows(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="audit.csv"'
    response.write("﻿")
    writer = csv.writer(response)
    writer.writerow(["when", "who", "action", "record_type", "record_id", "summary", "address"])
    for e in rows[:AUDIT_EXPORT_LIMIT]:
        writer.writerow([_csv_safe(v) for v in (
            timezone.localtime(e.created_at).isoformat(timespec="seconds"), e.actor.username if e.actor else "system", e.action,
            e.entity_type, e.entity_id, e.summary, e.ip or "")])
    audit(request.user, "audit.export", request=request, summary="Audit trail exported")
    return response


# --------------------------------------------------------------------------- health


@super_admin_required
def health(request):
    checks = health_checks.run_checks(force="recheck" in request.GET)
    state = health_checks.overall(checks)
    from . import integrity

    detail = integrity.status()
    return render(request, "ops/health.html", {
        "checks": checks, "state": state, "word": health_checks.WORDS[state],
        "integrity_files": (detail["changed"] + detail["removed"] + detail["added"])[:20]
        if detail["status"] == "mismatch" else [],
    })


# --------------------------------------------------------------------------- backup


@super_admin_required
@require_http_methods(["GET", "POST"])
def backup_page(request):
    if request.method == "POST":
        try:
            record = backups.create_backup(request.user, request=request)
        except backups.BackupError as exc:
            messages.error(request, str(exc))
        except OSError:
            messages.error(request, "The backup could not be written. Check free disk space on the Health page.")
        else:
            messages.success(request, f"Backup made: {record.path}")
        return redirect("ops:backup")
    backups.sync_records()
    # The app's own backups and the ones the server's script recorded, newest first.
    page = Paginator(backups.all_backups(), 20).get_page(request.GET.get("page"))
    mode = backups.current_mode()
    return render(request, "ops/backup.html", {"page_obj": page, "mode": mode, "mode_note": backups.MODE_NOTES[mode],
                                               "has_server": any(getattr(b, "on_server", False) for b in page)})


@super_admin_required
def backup_download(request, pk):
    record = get_object_or_404(BackupRecord, pk=pk)
    try:
        path = backups.safe_path(record.path)
    except backups.BackupError:
        raise Http404 from None
    if not path.is_file():
        messages.error(request, "That backup file is no longer in the backups folder.")
        return redirect("ops:backup")
    audit(request.user, "backup.download", record, request=request, summary=f"Backup downloaded: {record.path}")
    return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name, content_type="application/zip")


@super_admin_required
@require_http_methods(["GET", "POST"])
def backup_restore(request, pk):
    record = get_object_or_404(BackupRecord, pk=pk)
    form = RestoreForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            backups.restore_backup(record.path, request.user, request)
        except backups.BackupError as exc:
            messages.error(request, str(exc))
            return redirect("ops:backup")
        # The sign-in sessions were restored too, so this one no longer exists: start clean.
        request.session.flush()
        # Said on the sign-in page itself (not as a passing message, which the fresh session may lose).
        return redirect(reverse("login") + "?restored=1")
    try:
        intact = backups.verify(record.path)
    except backups.BackupError:
        intact = False
    return render(request, "ops/restore.html", {"record": record, "form": form, "intact": intact})
