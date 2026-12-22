import time

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.static import serve

from org.models import SiteSettings
from org.terms import term

from .features import shown
from .home import sections_for
from .switches import detail_switch


# The student launch buttons: (link key, label, tour key, note, feature). A button shows when
# its feature is switched on here and its address is set; the practice lab needs only its address.
# A label written {term:KEY} comes from the terminology, so an organisation can rename it.
LAUNCH = (("vault_url", "Password vault", "student-vault", "Your sign-in details", "vault"),
          ("chat_url", "Chat", "student-chat", "Ask questions, get news", "chat"),
          ("lab_url", "{term:lab}", "student-lab", "Opens your exercises", ""))


START_PAGE_WINDOW = 120  # seconds after signing in during which Home forwards to the chosen start page


def launch_items(site, only_set=True):
    from .links import effective_links

    links = effective_links(site)  # a blank chat or vault address falls back to the installer's
    found = [{"key": key, "label": term("lab", site) if label == "{term:lab}" else label,
              "url": links.get(key) or "", "tour": tour, "note": note}
             for key, label, tour, note, feature in LAUNCH if shown(feature)]
    return [item for item in found if item["url"]] if only_set else found


def _student_launch(user, site):
    """The launch buttons; the lab button opens the student's own batch's lab address."""
    from capacity.lab import launch_with_lab

    return launch_with_lab(user, site)


def home(request):
    """Tier-aware home. Students get the launch buttons; everything else is registered sections."""
    site = SiteSettings.get()
    due = request.session.pop("start_page_due", None)
    # Only straight after signing in (a sign-in that went to another page first does not count later).
    if isinstance(due, (int, float)) and time.time() - due < START_PAGE_WINDOW:
        from django.shortcuts import redirect

        from org.appearance import start_url

        target = start_url(request.user, site)
        if target:
            return redirect(target)
    launch = _student_launch(request.user, site) if request.user.is_student else []
    from capacity.lab import live_enrollment

    waiting = request.user.is_student and not launch and live_enrollment(request.user) is None
    # Staff Home is plain by default (each section: its count and one link); the "Show detail"
    # switch, kept in the session, opens the lists in place. A student's Home is unchanged.
    switchable = not request.user.is_student
    request.home_detail = detail_switch(request, "home") if switchable else True
    sections = sections_for(request)
    return render(request, "home.html", {"sections": sections, "launch": launch, "not_enrolled": waiting,
                                         "switchable": switchable and bool(sections),
                                         "detail": request.home_detail})


def forbidden(request, exception=None):
    """The "not allowed" page. When the refusal names the role the screen needs
    (`accounts.permissions.RoleRequired`), the page says so in the site's own words."""
    from org.roles import needs_words

    needs = needs_words(getattr(exception, "needs", ()) or ())
    return render(request, "403.html", {"needs": needs}, status=403)


@login_not_required
def healthz(request):
    """Says only whether the app and its database answer: nothing about versions or parts."""
    from ops.health import alive

    if alive():
        return JsonResponse({"status": "ok"})
    return JsonResponse({"status": "unavailable"}, status=503)


@login_not_required
def brand_media(request, path):
    """Serves the uploaded logo only (needed on the sign-in page). If the file is ever opened
    on its own, the policy below stops it running anything or loading anything."""
    response = serve(request, path, document_root=settings.MEDIA_ROOT / "brand")
    response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; sandbox"
    response["X-Content-Type-Options"] = "nosniff"
    return response
