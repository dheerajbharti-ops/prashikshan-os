"""Home sections for the Super Admin: the setup progress strip until setup is done, then
the next step to take until the installation is in use, and the password requests."""
from django.template.loader import render_to_string

from config.home import show_detail
from org.models import SiteSettings

from . import setup as setup_flow


def password_requests(request):
    """People who asked for a new password: the Super Admin's queue, with one button."""
    from accounts.models import PasswordRequest

    waiting = PasswordRequest.waiting().count()
    if not waiting:
        return ""
    return render_to_string("ops/_home_requests.html", {"waiting": waiting}, request)


def setup_strip(request):
    site = SiteSettings.get()
    state = setup_flow.progress(site)
    if state["done"]:  # every step is done or skipped, or the Super Admin chose "Hide this"
        return ""
    return render_to_string("ops/_setup_strip.html", {"setup": state, "on_home": True,
                                                    "detail": show_detail(request)}, request)


def next_steps_for(site):
    """What is still to do once setup is over, most useful first. Each is one plain action."""
    from accounts.models import User
    from accounts.passwords import waiting_for_first_password
    from capacity.models import Batch
    from config.features import enabled
    from courses.models import Course
    from django.urls import reverse
    from org.terms import term_form
    from planner.models import Category

    from .backup import server_backups
    from .models import BackupRecord

    found = []
    if not Category.objects.exists() and not Course.objects.exists():
        found.append({"title": "Load starting data", "why": "Activity categories, courses and the help pages.",
                      "button": "Load data", "url": reverse("ops:setup_step", args=[setup_flow.number_of("data")])})
    if not User.objects.filter(tier="instructor", is_active=True).exists():
        found.append({"title": f"Add your {term_form('tier.instructor', 'plural_lower')}",
                      "why": "Import them from a spreadsheet, or add them one by one under Users.",
                      "button": "Import people", "url": reverse("ingest:kind", args=["roster"])})
    waiting = 0 if enabled("sso") else waiting_for_first_password().count()
    if waiting:
        found.append({"title": f"Make first sign-in slips for {waiting} {'person' if waiting == 1 else 'people'}",
                      "why": "Nobody can sign in until they have their slip with a temporary password.",
                      "button": "Make slips", "url": reverse("ops:slips")})
    if not Batch.objects.exists():
        found.append({"title": f"Add your first {term_form('batch', 'lower')}",
                      "why": "Import the training plan: which course runs when, and who leads it.",
                      "button": "Import the plan", "url": reverse("ingest:kind", args=["training_plan"])})
    if not BackupRecord.objects.exists() and not server_backups():
        found.append({"title": "Make a first backup", "why": "So there is a copy to go back to.",
                      "button": "Open Backup", "url": reverse("ops:backup")})
    return found


def next_steps(request):
    """After setup: the one thing to do next, with its button, and what follows it."""
    site = SiteSettings.get()
    if not setup_flow.is_over(site):
        return ""
    found = next_steps_for(site)
    if not found:
        return ""
    return render_to_string("ops/_home_next.html", {"first": found[0], "later": found[1:],
                                                 "detail": show_detail(request)}, request)
