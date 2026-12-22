"""Admin â†’ Directory sign-on: a four-step wizard (Super Admin, full edition only).

1 Connect Â· 2 Choose groups Â· 3 Try it Â· 4 Turn on (and, later: preview and apply changes,
Sync now, Turn off). The sign-on server is changed through its admin interface by
`directory.service`; nothing here needs the shell.
"""
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from accounts.permissions import super_admin_required
from config.features import feature_required

from . import service as svc
from .forms import CertificateForm, ConnectForm, TryForm
from .models import LEVELS, DirectorySignOn
from .signon_server import SignOnServerError, public_realm_url

STEPS = [(1, "Connect"), (2, "Choose groups"), (3, "Try it"), (4, "Turn on")]


def _step_url(n):
    return reverse("ops:directory_step", args=[n])


def _context(request, obj, n, **extra):
    word, pill = svc.state_words(obj)
    ctx = {"obj": obj, "step": n, "steps": STEPS, "state_word": word, "state_pill": pill,
           "levels": [{"key": k, "label": svc.level_words(k), "help": svc.level_help(k)} for k in LEVELS],
           "account_url": (public_realm_url() + "/account/") if public_realm_url() else ""}
    ctx.update(extra)
    return ctx


def _server_problem(request, exc):
    messages.error(request, str(exc))


def index(request):
    """Admin â†’ Directory sign-on opens on the first step."""
    return step(request, 1)


@sensitive_post_parameters("password")
@never_cache
@feature_required("sso")
@super_admin_required
@require_http_methods(["GET", "POST"])
def step(request, n):
    if n not in (1, 2, 3, 4):
        raise Http404
    obj = DirectorySignOn.get()
    server = svc.server()
    problem = ""
    try:
        svc.adopt_live(obj, server)
    except SignOnServerError as exc:
        problem = str(exc)
    handler = {1: _connect, 2: _groups, 3: _try, 4: _turn_on}[n]
    return handler(request, obj, server, problem)


# --------------------------------------------------------------------------- 1 connect


def _connect(request, obj, server, problem):
    live = None
    if not problem:
        try:
            live = svc.live_connection(server)
        except SignOnServerError as exc:
            problem = str(exc)
    in_use = obj.state != DirectorySignOn.State.OFF and live is not None
    initial = {"connection_url": obj.connection_url, "domain": obj.domain, "bind_account": obj.bind_dn,
               "users_dn": obj.users_dn, "groups_dn": obj.groups_dn, "allow_plain": obj.allow_plain}
    action = request.POST.get("action", "") if request.method == "POST" else ""
    form = ConnectForm(request.POST if action in ("test", "save") else None, initial=initial,
                       password_known=svc.password_known(obj), needs_apply_tick=in_use)
    ca_form = CertificateForm(request.POST if action == "upload_ca" else None,
                              request.FILES if action == "upload_ca" else None)
    if action == "upload_ca" and ca_form.is_valid():
        outcome = svc.save_ca(ca_form.cleaned_data["certificate"], request.user, request)
        if outcome.ok:
            messages.success(request, f"Certificate saved: {outcome.details['subject']}, valid until "
                                      f"{outcome.details['until']}. The sign-on server trusts it after its next "
                                      f"restart; then select Test connection again.")
            return redirect(_step_url(1))
        ca_form.add_error("certificate", outcome.message)
    if action in ("test", "save") and form.is_valid() and not problem:
        data = form.cleaned_data
        obj.connection_url, obj.domain, obj.bind_dn = data["connection_url"], data["domain"], data["bind_dn"]
        obj.users_dn, obj.groups_dn, obj.allow_plain = data["users_dn"], data["groups_dn"], data["allow_plain"]
        obj.save()
        if data.get("password"):
            svc.remember_password(obj, data["password"])
        try:
            if action == "test":
                obj.last_test = svc.test_connection(server, obj)
                obj.save(update_fields=["last_test", "updated_at"])
                return redirect(_step_url(1) + "#test")
            if in_use and svc.connection_differs(obj, live) and not data.get("apply_now"):
                form.add_error("apply_now", "Tick this to change the directory that sign-on uses now.")
            else:
                outcome = svc.save_connection(server, obj, "", request.user, request)
                obj.refresh_from_db()
                if outcome.ok:
                    messages.success(request, outcome.message)
                    return redirect(_step_url(2))
                messages.error(request, outcome.message)
                if outcome.details.get("test"):
                    obj.last_test = outcome.details["test"]
                    obj.save(update_fields=["last_test", "updated_at"])
                return redirect(_step_url(1) + "#test")
        except SignOnServerError as exc:
            problem = str(exc)
    return render(request, "ops/directory.html", _context(
        request, obj, 1, form=form, ca_form=ca_form, problem=problem, live=live, test=obj.last_test or {},
        ca=svc.saved_ca(), unsaved=bool(obj.connection_url) and svc.connection_differs(obj, live)))


# --------------------------------------------------------------------------- 2 groups


def _groups(request, obj, server, problem):
    query = request.GET.get("q", "").strip()[:100]
    rows, shown, counts = [], [], {}
    if not problem:
        try:
            if request.method == "POST":
                picks = {level: [] for level in LEVELS}
                for value in request.POST.getlist("pick"):
                    level, _, name = value.partition("|")
                    if level in picks and name:
                        picks[level].append(name)
                outcome = svc.save_draft(obj, picks, bool(request.POST.get("confirm_admin")), request.user, request)
                (messages.success if outcome.ok else messages.error)(request, outcome.message)
                if outcome.ok and request.POST.get("next"):
                    return redirect(_step_url(3))
                return redirect(_step_url(2) + (f"?q={query}" if query else ""))
            rows, shown = svc.directory_groups(server, obj, query)
            counts = svc.level_people(server, obj, rows)
        except SignOnServerError as exc:
            problem = str(exc)
    mapping = obj.mapping()
    shown_keys = {svc.norm(r["name"]) for r in shown}
    kept = [f"{level}|{name}" for level, names in mapping.items() for name in names
            if svc.norm(name) not in shown_keys]
    levels = [{"key": k, "label": svc.level_words(k), "help": svc.level_help(k), "people": counts.get(k),
               "groups": mapping[k]} for k in LEVELS]
    return render(request, "ops/directory.html", _context(
        request, obj, 2, problem=problem, query=query, shown=shown, total=len(rows), kept=kept, level_rows=levels,
        admin_added=svc.admin_groups_added(obj)))


# --------------------------------------------------------------------------- 3 try it


def _try(request, obj, server, problem):
    form = TryForm(request.POST or None)
    result = None
    if request.method == "POST" and form.is_valid() and not problem:
        try:
            result = svc.try_person(server, obj, form.cleaned_data["username"])
        except SignOnServerError as exc:
            problem = str(exc)
    return render(request, "ops/directory.html", _context(request, obj, 3, form=form, result=result, problem=problem))


# --------------------------------------------------------------------------- 4 turn on / change


def _turn_on(request, obj, server, problem):
    action = request.POST.get("action", "") if request.method == "POST" else ""
    if action and not problem:
        try:
            if action == "turn_on":
                outcome = svc.turn_on(server, obj, request.user, request)
            elif action == "apply":
                outcome = svc.apply_changes(server, obj, request.user, request)
            elif action == "sync":
                outcome = svc.sync_now(server, obj, request.user, request)
            elif action == "turn_off":
                outcome = svc.turn_off(server, obj, request.user, request)
            else:
                raise Http404
            (messages.success if outcome.ok else messages.error)(request, outcome.message)
            return redirect(_step_url(4))
        except SignOnServerError as exc:
            problem = str(exc)
    shown, counts = None, {}
    if not problem:
        try:
            shown = svc.preview(server, obj)
            counts = svc.level_people(server, obj)
        except SignOnServerError as exc:
            problem = str(exc)
    mapping = obj.mapping()
    levels = [{"key": k, "label": svc.level_words(k), "groups": mapping[k], "people": counts.get(k)} for k in LEVELS]
    return render(request, "ops/directory.html", _context(
        request, obj, 4, problem=problem, preview=shown, level_rows=levels, blockers=svc.ready_to_turn_on(obj),
        is_on=obj.state != DirectorySignOn.State.OFF, never_wizard=obj.state == DirectorySignOn.State.INSTALLER,
        local_admins=len(svc.local_admins())))


@feature_required("sso")
@super_admin_required
@require_POST
def sync(request):
    """Sync now, from the Health card."""
    obj = DirectorySignOn.get()
    try:
        outcome = svc.sync_now(svc.server(), obj, request.user, request)
        (messages.success if outcome.ok else messages.error)(request, outcome.message)
    except SignOnServerError as exc:
        _server_problem(request, exc)
    target = request.POST.get("back") or ""
    return redirect(reverse("ops:health") if target == "health" else _step_url(4))
