"""Helpers for tests in every app."""
from .models import User

PASSWORD = "correct-horse-battery"


def sso_login(client, user, groups):
    """Sign `user` in as single sign-on would, with these directory groups in the session."""
    import time

    from .services import OIDC_BACKEND_PATH, SSO_GROUPS_SESSION_KEY

    client.force_login(user, backend=OIDC_BACKEND_PATH)
    session = client.session
    session[SSO_GROUPS_SESSION_KEY] = list(groups)
    session["oidc_id_token_expiration"] = time.time() + 300
    session.save()


def make_user(username, tier="instructor", password=PASSWORD, **extra):
    """Create a local user. Example: make_user("pat", is_supervisor=True)."""
    return User.objects.create_user(username=username, password=password, tier=tier, **extra)


def enrol_live(student, code="LIVE-01"):
    """Put a student in a live batch (made on first use), so Home shows their course links."""
    import datetime

    from django.utils import timezone

    from capacity.models import Batch, Enrollment
    from courses.models import Course, CourseVersion

    batch = Batch.objects.filter(code=code).first()
    if batch is None:
        course = Course.objects.get_or_create(code="ENR101", defaults={"title": "Enrolment test"})[0]
        version = CourseVersion.objects.get_or_create(course=course, label="2026", defaults={"is_current": True})[0]
        today = timezone.localdate()
        batch = Batch.objects.create(code=code, course_version=version, status="live", start_date=today,
                                     end_date=today + datetime.timedelta(days=20))
    Enrollment.objects.get_or_create(batch=batch, username=student.username,
                                     defaults={"student": student, "display_name": student.username, "status": "active"})
    return batch


# --- editions -----------------------------------------------------------------------------
# The suite runs twice: EDITION=standalone and EDITION=full (README-DEV.md). A test about a
# feature states what it needs, so it means the same thing in both runs:
#
#     @all_features            class or method: single sign-on screens, chat and vault all on
#     @no_features             the standalone edition's screens
#     @with_features(chat=True)
#     @needs_sign_on_loaded    skipped unless this run really loaded the sign-on library,
#                              its routes and its middleware (EDITION=full)

def with_features(**flags):
    from django.conf import settings
    from django.test import override_settings

    return override_settings(FEATURES={**settings.FEATURES, **flags})


def _all(value):
    from config.features import FEATURES

    return with_features(**{name: value for name in FEATURES})


def all_features(test):
    return _all(True)(test)


def no_features(test):
    return _all(False)(test)


def needs_sign_on_loaded(test):
    from unittest import skipUnless

    from django.conf import settings

    return skipUnless(settings.SSO_LOADED, "needs the sign-on library loaded: run with EDITION=full")(test)


def sign_on_settings(sso=True, **more):
    """Settings for a test that exercises the sign-on backend and middleware themselves. They
    are put in place for the test, so it runs the same in both editions:

        @override_settings(**sign_on_settings(), ROOT_URLCONF=__name__)"""
    from django.conf import settings

    from .services import OIDC_BACKEND_PATH

    recheck, access = "accounts.middleware.SignOnRecheckMiddleware", "accounts.middleware.AccessMiddleware"
    middleware = [m for m in settings.MIDDLEWARE if m != recheck]
    middleware.insert(middleware.index(access), recheck)
    return {"MIDDLEWARE": middleware, "FEATURES": {**settings.FEATURES, "sso": sso},
            "AUTHENTICATION_BACKENDS": ["django.contrib.auth.backends.ModelBackend", OIDC_BACKEND_PATH], **more}


def urls_with_sign_on_stubs():
    """The app's routes with stand-in sign-on routes, for use as a test module's `urlpatterns`."""
    from django.contrib.auth.decorators import login_not_required
    from django.http import HttpResponse
    from django.urls import path

    from config.urls import urlpatterns

    names = ("oidc_authentication_init", "oidc_authentication_callback")
    stub = login_not_required(lambda request: HttpResponse("stub"))
    return [p for p in urlpatterns if getattr(p, "name", "") not in names] + [
        path("oidc/authenticate/", stub, name=names[0]), path("oidc/callback/", stub, name=names[1])]
