"""All routes. Each module app owns its own urls.py; nothing else needs editing here.
Django's built-in admin site is deliberately not included."""
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.urls import include, path

from accounts import views as accounts_views
from org import views as org_views

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("healthz", views.healthz, name="healthz"),
    path("media/brand/<path:path>", views.brand_media, name="brand_media"),
    path("login/", accounts_views.login_page, name="login"),
    path("login/local/", accounts_views.login_local, name="login_local"),
    path("logout/", accounts_views.logout_view, name="logout"),
    path("password/", accounts_views.password_change, name="password_change"),
    path("password/forgotten/", accounts_views.password_forgotten, name="password_forgotten"),
    path("account/", accounts_views.account, name="account"),
    path("account/mode/", accounts_views.account_mode, name="account_mode"),
    path("appearance.css", org_views.appearance_css, name="appearance_css"),
    path("no-access/", accounts_views.no_access, name="no_access"),
    path("notifications/", accounts_views.notifications, name="notifications"),
    path("planner/", include("planner.urls")),
    path("tasks/", include("planner.tasks_urls")),
    path("courses/", include("courses.urls")),
    path("capacity/", include("capacity.urls")),
    path("batches/", include("capacity.batches_urls")),
    path("import/", include("ingest.urls")),
    path("help/", include("guide.urls")),
    path("downloads/", include("guide.downloads_urls")),
    path("admin-console/", include("ops.urls")),
]

# The "not allowed" page says which role the screen needs.
handler403 = "config.views.forbidden"

if settings.SSO_LOADED:
    from mozilla_django_oidc import views as oidc_views

    urlpatterns += [
        path(
            "oidc/authenticate/",
            login_not_required(oidc_views.OIDCAuthenticationRequestView.as_view()),
            name="oidc_authentication_init",
        ),
        path(
            "oidc/callback/",
            login_not_required(oidc_views.OIDCAuthenticationCallbackView.as_view()),
            name="oidc_authentication_callback",
        ),
    ]
