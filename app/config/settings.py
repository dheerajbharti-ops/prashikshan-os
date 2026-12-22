"""Settings. Everything that differs between installs comes from environment variables.

Development (no DATABASE_HOST): SQLite in PRASHIKSHAN_DATA_DIR, DEBUG on by default.
Production (DATABASE_HOST set): PostgreSQL, DEBUG off, secure cookies, secret key required.
"""
import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name, default=""):
    return os.environ.get(name, default)


def env_bool(name, default=False):
    return env(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


PRODUCTION = bool(env("DATABASE_HOST"))
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"

# All writable state lives here, never inside the code folder.
DATA_DIR = Path(env("PRASHIKSHAN_DATA_DIR", "/srv/data"))

# Development defaults (DEBUG on, a fixed secret key, SQLite) need a clear sign that this is
# a developer's machine: DJANGO_ENV=dev, the test runner, or a data folder other than the
# appliance's /srv/data (the image sets DJANGO_ENV=production). Anything else without
# DATABASE_HOST refuses to start instead of running in development mode.
DJANGO_ENV = env("DJANGO_ENV").strip().lower()
DEV_MODE = not PRODUCTION and (
    DJANGO_ENV == "dev" or TESTING or (DJANGO_ENV != "production" and DATA_DIR.as_posix() != "/srv/data"))
if not PRODUCTION and not DEV_MODE:
    raise ImproperlyConfigured(
        "DATABASE_HOST is not set. Production needs the database settings; for development set DJANGO_ENV=dev "
        "and PRASHIKSHAN_DATA_DIR (see README-DEV.md).")
DEBUG = env_bool("DJANGO_DEBUG", default=not PRODUCTION)
if not PRODUCTION and env("PRASHIKSHAN_DATA_DIR"):
    DATA_DIR.mkdir(parents=True, exist_ok=True)

SECRET_KEY = env("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if PRODUCTION:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set in production.")
    SECRET_KEY = "dev-only-not-a-secret"

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "" if PRODUCTION else "localhost,127.0.0.1,[::1],testserver")
ALLOWED_HOSTS += [h for h in ("localhost", "127.0.0.1") if h not in ALLOWED_HOSTS]  # container health check
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# --- Editions and feature switches (config/features.py) ----------------------
# EDITION=standalone (default): just the app; people and passwords are managed in it.
# EDITION=full: single sign-on with group mapping, chat and the password vault as well.
# Each feature can be set on its own with FEATURE_SSO / FEATURE_CHAT / FEATURE_VAULT.
EDITION = env("EDITION", "standalone").strip().lower() or "standalone"
if EDITION not in ("standalone", "full"):
    raise ImproperlyConfigured('EDITION must be "standalone" or "full".')


def _feature(name):
    """FEATURE_<NAME> if it is set to something; an unset or empty value means the edition's default."""
    if not env(name).strip():
        return EDITION == "full"
    return env_bool(name)


FEATURES = {"sso": _feature("FEATURE_SSO"), "chat": _feature("FEATURE_CHAT"), "vault": _feature("FEATURE_VAULT")}

# --- Chat and the password vault (read only where the feature is on) ---------
# CHAT_URL / VAULT_URL: the addresses people open (the installer's values); the Home buttons
# use them while Settings, Links is blank. The rest is the app's own access on the internal
# network, used to set up each batch's channel and collection (capacity/integrations/).
CHAT_URL = env("CHAT_URL").strip().rstrip("/") if FEATURES["chat"] else ""
CHAT_TEAM = env("CHAT_TEAM", "training").strip().lower() if FEATURES["chat"] else ""
CHAT_API_URL = env("CHAT_API_URL", "http://chat:8065").strip() if FEATURES["chat"] else ""
CHAT_BOT_TOKEN = env("CHAT_BOT_TOKEN").strip() if FEATURES["chat"] else ""
VAULT_URL = env("VAULT_URL").strip().rstrip("/") if FEATURES["vault"] else ""
VAULT_API_URL = env("VAULT_API_URL", "http://vault:80").strip() if FEATURES["vault"] else ""
VAULT_SYNC_EMAIL = env("VAULT_SYNC_EMAIL", "vault-sync@appliance.invalid").strip() if FEATURES["vault"] else ""
VAULT_SYNC_PASSWORD = env("VAULT_SYNC_PASSWORD") if FEATURES["vault"] else ""
# How many supervisors there may be (Admin -> Supervisors: the Super Admin nominates them; directory
# groups count too). Default 4, at most 20.
try:
    SUPERVISOR_LIMIT = min(20, max(1, int(env("SUPERVISOR_LIMIT", "4") or "4")))
except ValueError:
    SUPERVISOR_LIMIT = 4
# Whether the sign-on library, its routes and its middleware are loaded in this process.
# Fixed at start; the screens ask config.features.enabled("sso").
SSO_LOADED = FEATURES["sso"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "org",
    "planner",
    "courses",
    "capacity",
    "ingest",
    "guide",
    "ops",
    "directory",  # directory sign-on wizard (full edition; its pages answer 404 without sign-on)
]
if SSO_LOADED:
    INSTALLED_APPS.append("mozilla_django_oidc")

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "accounts.middleware.SecurityHeadersMiddleware",
    "org.timezones.SiteTimeZoneMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "accounts.middleware.SignOnRecheckMiddleware",
    "accounts.middleware.AccessMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
if not SSO_LOADED:
    MIDDLEWARE.remove("accounts.middleware.SignOnRecheckMiddleware")

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "org.context.site",
                "config.version.attribution",
            ],
            # {% feature "chat" %}...{% endfeature %} works in every template without a load line.
            "builtins": ["config.templatetags.feature_tags"],
        },
    }
]

# --- Database ---------------------------------------------------------------
if PRODUCTION:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "HOST": env("DATABASE_HOST"),
            "PORT": env("DATABASE_PORT", "5432"),
            "NAME": env("DATABASE_NAME", "training"),
            "USER": env("DATABASE_USER", "training"),
            "PASSWORD": env("DATABASE_PASSWORD"),
            "CONN_MAX_AGE": 60,
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": DATA_DIR / "dev.sqlite3"}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Sign-in ----------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"
PASSWORD_MIN_LENGTH = max(8, int(env("PASSWORD_MIN_LENGTH", "12")))
# The framework's own checks (the common-password list is a file inside Django: nothing is
# looked up anywhere), reworded in plain language in accounts/validators.py.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "accounts.validators.NotYourNameValidator"},
    {"NAME": "accounts.validators.LongEnoughValidator", "OPTIONS": {"min_length": PASSWORD_MIN_LENGTH}},
    {"NAME": "accounts.validators.NotCommonValidator"},
    {"NAME": "accounts.validators.NotOnlyDigitsValidator"},
]
if TESTING:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # fast tests only

LOCKOUT_ATTEMPTS = 5
LOCKOUT_MINUTES = 15
SESSION_ABSOLUTE_SECONDS = int(env("SESSION_ABSOLUTE_HOURS", "8")) * 3600
SESSION_IDLE_SECONDS = int(env("SESSION_IDLE_MINUTES", "60")) * 60
SESSION_COOKIE_AGE = SESSION_ABSOLUTE_SECONDS
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# Plain-HTTP mode (standalone only) drops the Secure flag. The full edition never does, whatever
# INSECURE_COOKIES says: its sign-on and vault need HTTPS, and the scripts refuse plain HTTP there.
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = PRODUCTION and not (env_bool("INSECURE_COOKIES") and EDITION == "standalone")

if SSO_LOADED:
    AUTHENTICATION_BACKENDS.append("accounts.backends.GroupMappingOIDCBackend")
    # OIDC_OP_BASE_URL is the realm address the browser uses; OIDC_OP_INTERNAL_URL (optional)
    # is the address the app container uses for server-to-server calls.
    _op = env("OIDC_OP_BASE_URL").rstrip("/")
    _op_internal = env("OIDC_OP_INTERNAL_URL", _op).rstrip("/")
    OIDC_OP_BASE_URL = _op
    OIDC_RP_CLIENT_ID = env("OIDC_RP_CLIENT_ID")
    OIDC_RP_CLIENT_SECRET = env("OIDC_RP_CLIENT_SECRET")
    OIDC_RP_SIGN_ALGO = env("OIDC_RP_SIGN_ALGO", "RS256")
    OIDC_RP_SCOPES = env("OIDC_RP_SCOPES", "openid profile email")
    OIDC_OP_AUTHORIZATION_ENDPOINT = env("OIDC_OP_AUTHORIZATION_ENDPOINT", f"{_op}/protocol/openid-connect/auth")
    OIDC_OP_LOGOUT_ENDPOINT = env("OIDC_OP_LOGOUT_ENDPOINT", f"{_op}/protocol/openid-connect/logout")
    OIDC_OP_TOKEN_ENDPOINT = env("OIDC_OP_TOKEN_ENDPOINT", f"{_op_internal}/protocol/openid-connect/token")
    OIDC_OP_USER_ENDPOINT = env("OIDC_OP_USER_ENDPOINT", f"{_op_internal}/protocol/openid-connect/userinfo")
    OIDC_OP_JWKS_ENDPOINT = env("OIDC_OP_JWKS_ENDPOINT", f"{_op_internal}/protocol/openid-connect/certs")
    OIDC_VERIFY_SSL = env("OIDC_CA_BUNDLE") or env_bool("OIDC_VERIFY_SSL", default=True)
    OIDC_CREATE_USER = True
    OIDC_STORE_ID_TOKEN = True
    LOGIN_REDIRECT_URL_FAILURE = "/login/?failed=1"
    # How often an open sign-on session is renewed silently with the sign-on server, so that
    # removal from a directory group reaches open sessions (accounts.middleware.SignOnRecheckMiddleware).
    OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS = max(1, int(env("SSO_RECHECK_MINUTES", "5"))) * 60
OIDC_GROUPS_CLAIM = env("OIDC_GROUPS_CLAIM", "groups")

_sso_origin = ""
if SSO_LOADED and _op:
    from urllib.parse import urlsplit

    _sso_origin = "{0.scheme}://{0.netloc}".format(urlsplit(_op))

# --- Security headers -------------------------------------------------------
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if PRODUCTION else None
# HSTS (W004) and the HTTP-to-HTTPS redirect (W008) are done by the proxy for every name it serves
# (proxy/Caddyfile), so Django's own versions stay off.
SILENCED_SYSTEM_CHECKS = ["security.W004", "security.W008"]
# Strict policy: every script and stylesheet is a local file. With single sign-on, the
# sign-on server is the only other form target (sign-out redirects there).
CSP_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data: blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "frame-ancestors 'none'",
        ("form-action 'self' " + _sso_origin).strip(),
    ]
)

# --- Static and uploaded files ----------------------------------------------
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = Path(env("STATIC_ROOT", str(DATA_DIR / "static")))
WHITENOISE_USE_FINDERS = not PRODUCTION
MEDIA_URL = "/media/"
MEDIA_ROOT = DATA_DIR / "media"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"
        if PRODUCTION
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}
DATA_UPLOAD_MAX_MEMORY_SIZE = FILE_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
UPLOAD_MAX_BYTES = 2 * 1024 * 1024
LOGO_MAX_BYTES = 512 * 1024

# --- Locale -----------------------------------------------------------------
LANGUAGE_CODE = "en"
TIME_ZONE = env("TIME_ZONE", "UTC")
USE_I18N = False
USE_TZ = True

MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"
from config.version import read_version  # noqa: E402
APP_VERSION = read_version()  # APP_VERSION env, build stamp or VERSION
PROJECT_URL = env("PROJECT_URL").strip()  # read-only; shown on About only when set

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
}
