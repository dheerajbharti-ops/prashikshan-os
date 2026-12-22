import time

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver

from .audit import audit
from .services import SSO_GROUPS_SESSION_KEY


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    if request is not None:
        request.session["login_at"] = request.session["seen_at"] = time.time()
        groups = getattr(user, "_sso_groups", None)
        if groups is not None:  # sign-on: login() may have emptied the session, keep the groups
            request.session[SSO_GROUPS_SESSION_KEY] = groups
        if getattr(user, "start_page", ""):
            # The first visit to Home after signing in goes on to the page this person chose.
            request.session["start_page_due"] = time.time()
    audit(user, "login", user, request=request, summary=f"Signed in ({user.source})")
