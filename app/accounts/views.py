from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_not_required
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST


from .audit import audit, client_ip
from .forms import ForgottenForm, LocalLoginForm, OwnPasswordForm
from .models import AuditEvent, PasswordRequest, User
from .notify import mark_all_read, notify
from .services import local_authenticate, provider_logout_url
from .validators import rules_line


def _sign_on_offered():
    from directory.service import sign_on_offered  # off when a Super Admin turned directory sign-on off

    return sign_on_offered()


def _next_url(request):
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(target, {request.get_host()}, request.is_secure()):
        return target
    return reverse("home")


def _landing(request, form, show_form):
    ctx = {"form": form, "show_form": show_form, "sign_on": _sign_on_offered(), "failed": "failed" in request.GET, "restored": "restored" in request.GET, "next": request.GET.get("next", "")}
    return render(request, "accounts/login.html", ctx)


@login_not_required
@never_cache
def login_page(request):
    """The landing page. One sign-in button with single sign-on; the local form without it."""
    if request.user.is_authenticated:
        return redirect("home")
    return _landing(request, LocalLoginForm(), show_form=not _sign_on_offered())


@login_not_required
@never_cache
@require_http_methods(["GET", "POST"])
def login_local(request):
    """Sign-in with a password kept here: the only door without single sign-on, and the
    break-glass door (and the one for people outside the directory) with it."""
    if request.user.is_authenticated:
        return redirect("home")
    form = LocalLoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user, error = local_authenticate(request, form.cleaned_data["username"], form.cleaned_data["password"])
        if user:
            login(request, user)
            return redirect(_next_url(request))
        form.add_error(None, error)
    return _landing(request, form, show_form=True)


@login_not_required
@require_POST
def logout_view(request):
    target = reverse("login")
    if request.user.is_authenticated:
        audit(request.user, "logout", request.user, request=request, summary="Signed out")
        target = provider_logout_url(request) or target
        logout(request)
    return redirect(target)


@never_cache
@require_http_methods(["GET", "POST"])
def password_change(request):
    if request.user.source != "local":
        return redirect("home")
    forced = request.user.must_change_password
    form = OwnPasswordForm(request.user, request.POST or None)
    # Plain words in place of the framework's default labels, and one line in place of its
    # list of rules; the checks themselves are in settings.AUTH_PASSWORD_VALIDATORS.
    form.fields["old_password"].label = "Current password"
    form.fields["new_password2"].label = "New password again"
    form.fields["new_password2"].help_text = "Type the new password once more."
    form.fields["new_password1"].help_text = rules_line()
    if forced:
        form.fields["old_password"].label = "Temporary password"
        form.fields["old_password"].help_text = "The one you were given and have just signed in with."
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.must_change_password = False
        user.save(update_fields=["must_change_password"])
        update_session_auth_hash(request, user)
        audit(user, "user.password_change", user, request=request, summary="Password changed")
        messages.success(request, "Password changed.")
        return redirect("home" if forced else "account")
    return render(request, "accounts/password_change.html", {"form": form, "forced": forced})


SAME_ANSWER = ("If that user name is in use here, your request is now with the administrators. Ask one of them "
               "for your new temporary password: for your safety it is handed over in person, never shown here.")
OPEN_REQUESTS_LIMIT = 200


def _file_request(request, username):
    """File a reset request for a real, active account with a password kept here. Says nothing
    to the caller about whether the name exists: the page gives the same answer either way."""
    person = User.objects.filter(username__iexact=username, source=User.Source.LOCAL, is_active=True).first()
    if person is None or PasswordRequest.objects.filter(user=person, status="open").exists():
        return
    if PasswordRequest.objects.filter(status="open").count() >= OPEN_REQUESTS_LIMIT:
        return
    PasswordRequest.objects.create(user=person, ip=client_ip(request))
    audit(None, "password.request", person, request=request,
          summary=f"Asked an administrator for a new password: {person.username}"[:255])
    admins = User.objects.filter(tier="super_admin", is_active=True).exclude(pk=person.pk)
    notify(admins, "password.request", f"{person.name} asked for a new password.", link=reverse("ops:users"))


@login_not_required
@never_cache
@require_http_methods(["GET", "POST"])
def password_forgotten(request):
    """"Ask an administrator": nobody can reset a password alone, so a forgotten one is a
    request in the administrators' queue."""
    if request.user.is_authenticated:
        return redirect("account")
    form = ForgottenForm(request.POST or None)
    sent = False
    if request.method == "POST" and form.is_valid():
        _file_request(request, form.cleaned_data["username"])
        sent = True
    return render(request, "accounts/password_forgotten.html", {"form": form, "sent": sent, "answer": SAME_ANSWER})


SIGN_IN_WORDS = {"login": "Signed in", "login.failed": "Wrong password", "login.blocked": "Tried while locked"}


PREF_FIELDS = ("pref_mode", "pref_density", "start_page")


def _save_preferences(request, values, summary):
    user = request.user
    before = {name: getattr(user, name) for name in PREF_FIELDS}
    for name, value in values.items():
        setattr(user, name, value)
    after = {name: getattr(user, name) for name in PREF_FIELDS}
    if after != before:
        user.save(update_fields=list(PREF_FIELDS))
        audit(user, "user.preferences", user, before, after, request, summary=summary)


@require_http_methods(["GET", "POST"])
def account(request):
    """My account: who I am here, my display preferences, my recent sign-ins, and the way to
    change my password."""
    from org.models import SiteSettings

    from .forms import PreferencesForm

    user = request.user
    site = SiteSettings.get()
    prefs = PreferencesForm(request.POST if request.method == "POST" else None, user=user, site=site)
    if request.method == "POST":
        if request.POST.get("action") == "reset_preferences":
            _save_preferences(request, {name: "" for name in PREF_FIELDS}, "Display preferences back to the site's")
            messages.success(request, "Your display preferences now follow the site's.")
            return redirect("account")
        if prefs.is_valid():
            _save_preferences(request, {name: prefs.cleaned_data.get(name) or "" for name in PREF_FIELDS},
                              "Display preferences changed")
            messages.success(request, "Preferences saved.")
            return redirect("account")
    events = list(AuditEvent.objects.filter(action__in=list(SIGN_IN_WORDS), entity_type="accounts.user",
                                            entity_id=str(user.pk))[:10])
    for event in events:
        event.words = SIGN_IN_WORDS[event.action]
        event.ok = event.action == "login"
    return render(request, "accounts/account.html", {"sign_ins": events, "has_password": user.source == "local",
                                                     "prefs": prefs,
                                                     "has_prefs": any(getattr(user, n) for n in PREF_FIELDS)})


@require_POST
def account_mode(request):
    """The light-or-dark switch at the foot of the rail: kept with the person, so it follows
    them to any computer. Answers 204; the page has already changed."""
    from .forms import MODE_WORDS

    mode = request.POST.get("mode", "")
    if mode not in MODE_WORDS:
        return HttpResponse(status=400)
    _save_preferences(request, {"pref_mode": mode}, "Light or dark changed")
    return HttpResponse(status=204)


def no_access(request):
    if request.user.tier:
        return redirect("home")
    return render(request, "accounts/no_access.html", status=403)


@require_http_methods(["GET", "POST"])
def notifications(request):
    if request.method == "POST":
        mark_all_read(request.user)
        return redirect("notifications")
    page = Paginator(request.user.notifications.all(), 25).get_page(request.GET.get("page"))
    return render(request, "accounts/notifications.html", {"page_obj": page})
