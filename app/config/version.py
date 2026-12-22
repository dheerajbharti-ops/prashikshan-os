"""Version, build date and credit: one place, read-only, never from settings pages or data packs.

Version: environment APP_VERSION, else a build stamp, else the VERSION file (core/VERSION in a
checkout, copied beside the code in the image). Build date and reference: BUILD_DATE and
BUILD_REF from the environment, else the stamp file `BUILD_STAMP` (KEY=value lines, later lines
win) written when the image is built. Only when nothing is set, the build is called
"development" and today's date is shown.

This module must not import Django settings at import time: settings.py uses `read_version`.
"""
import datetime
import os
import re
from pathlib import Path

PRODUCT = "Prashikshan OS"
CREATOR = "Dheeraj Bharti"
LICENCE = "Apache License, Version 2.0"
LICENCE_ID = "Apache-2.0"  # the short name the footer shows
LICENCE_URL = "https://www.apache.org/licenses/LICENSE-2.0"
CREDIT = f"{PRODUCT} — created by {CREATOR}"  # the line NOTICE carries; used only if NOTICE is unreadable

APP_DIR = Path(__file__).resolve().parent.parent
_ROOTS = (APP_DIR, APP_DIR.parent)  # image: /app ; checkout: core/app then core/

# Licences of the Python packages in requirements.txt and of the vendored front-end library.
THIRD_PARTY_LICENCES = {
    "django": "BSD 3-Clause", "mozilla-django-oidc": "Mozilla Public License 2.0", "whitenoise": "MIT",
    "psutil": "BSD 3-Clause", "asgiref": "BSD 3-Clause", "sqlparse": "BSD 3-Clause", "tzdata": "Apache License 2.0",
    "cryptography": "Apache License 2.0 or BSD 3-Clause", "cffi": "MIT", "pycparser": "BSD 3-Clause",
    "pyjwt": "MIT", "requests": "Apache License 2.0", "certifi": "Mozilla Public License 2.0",
    "charset-normalizer": "MIT", "idna": "BSD 3-Clause", "urllib3": "MIT",
    "psycopg": "GNU LGPL v3.0", "gunicorn": "MIT", "packaging": "Apache License 2.0 or BSD 2-Clause",
}
VENDORED = [("three.js", "r170", "MIT")]


def _first(name):
    for root in _ROOTS:
        path = root / name
        if path.is_file():
            return path
    return None


def _read(name):
    path = _first(name)
    try:
        return path.read_text(encoding="utf-8").strip() if path else ""
    except OSError:
        return ""


def _stamp():
    values = {}
    for line in _read("BUILD_STAMP").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().isidentifier():
            values[key.strip()] = value.strip()
    return values


def read_version():
    """The release number: APP_VERSION, else the stamp, else the VERSION file, else 'development'."""
    first_line = (_read("VERSION").splitlines() or [""])[0].strip()
    return os.environ.get("APP_VERSION", "").strip() or _stamp().get("VERSION") or first_line or "development"


def build_info(edition=None):
    stamp = _stamp()
    date = os.environ.get("BUILD_DATE", "").strip() or stamp.get("BUILD_DATE", "")
    ref = os.environ.get("BUILD_REF", "").strip() or stamp.get("BUILD_REF", "")
    version = read_version()
    development = not date
    if development:
        date = datetime.date.today().isoformat()
    if edition is None:
        from django.conf import settings

        edition = settings.EDITION
    return {
        "product": PRODUCT, "creator": CREATOR, "licence": LICENCE,
        "version": version, "build_date": date, "build_ref": ref,
        "edition": edition, "development": development,
        "licence_id": LICENCE_ID,
    }


def licence_text():
    """The full licence as bundled (LICENSE beside the code or in core/); "" when it is not present."""
    return _read("LICENSE")


def installed_on():
    """First install date (YYYY-MM-DD) when the data folder records it in INSTALLED_ON; otherwise ""."""
    from django.conf import settings

    try:
        first = (Path(settings.DATA_DIR) / "INSTALLED_ON").read_text(encoding="utf-8").strip()[:10]
    except OSError:
        return ""
    return first if re.match(r"^\d{4}-\d{2}-\d{2}$", first) else ""


def last_update():
    """The newest applied update in the update history: {"time", "to_version"} or None. Super Admin pages only."""
    from ops import updates

    for entry in updates.history():
        if entry.get("action") == "apply" and entry.get("result") == "applied":
            return {"time": entry["time"][:10], "to_version": entry.get("to_version", "")}
    return None


def credit():
    """The credit line as NOTICE carries it ("<product> - created by <creator>"): the one line every
    update manifest, the Updates page and the system report use. CREDIT when NOTICE is unreadable."""
    for line in _read("NOTICE").splitlines():
        if "created by" in line.lower():
            return line.strip()
    return CREDIT


def notice_text(edition=None):
    """The NOTICE file as shipped; a one-line credit when the file is not present.
    A standalone installation (no optional feature on) leaves out the block NOTICE heads "Full edition only:", because those
    components are not part of it."""
    text = _read("NOTICE")
    if not text:
        return CREDIT
    if edition is None:  # by what is switched on, so a run with the features off reads as standalone
        from config.features import flags

        edition = "full" if any(flags().values()) else "standalone"
    if edition != "full":
        kept, skipping = [], False
        for line in text.splitlines():
            if line.strip().lower().startswith("full edition only"):
                skipping = True
            elif skipping and line[:1].isspace():
                continue
            else:
                skipping = False
                kept.append(line)
        text = "\n".join(kept)
    return text


def third_party():
    """[(name, version, licence)] for each package in requirements.txt, then the vendored library."""
    rows = []
    text = _read("requirements.txt")
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        match = re.match(r"^([A-Za-z0-9_.\-]+)(\[[^\]]*\])?\s*==\s*([^\s;]+)", line)
        if match:
            name = match.group(1)
            licence = THIRD_PARTY_LICENCES.get(name.lower(), "see the package's own licence")
            rows.append((name, match.group(3), licence))
    return rows + list(VENDORED)


def attribution(request):
    """Context processor: `attribution` on every page, including sign-in. Not a setting."""
    return {"attribution": build_info()}


def project_url():
    """Set only through the PROJECT_URL environment variable; shown only when it is an http(s) address."""
    from django.conf import settings

    url = (getattr(settings, "PROJECT_URL", "") or "").strip()
    return url if re.match(r"^https?://[^\s<>\"']+$", url) else ""
