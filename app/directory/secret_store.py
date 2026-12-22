"""Server-side secrets of the directory wizard, kept out of the database.

Two values live here, in one JSON file in the data folder that only the app's own user can
read (folder 0700, file 0600):

- `bind_password`: the directory service account's password as typed in the Connect step,
  kept only until it has been handed to the sign-on server (which then holds it); and
- `admin_client_secret`: the secret of the app's own client on the sign-on server, written once
  by `manage.py directory_setup` at install (unless the installer passes it in the
  environment as SSO_ADMIN_CLIENT_SECRET).

Nothing here is ever shown on a page, written to the audit trail or logged.
"""
import json
import os
from pathlib import Path

from django.conf import settings

FILE_NAME = "secrets.json"


def _folder():
    return Path(settings.DATA_DIR) / "directory" / "private"


def _path():
    return _folder() / FILE_NAME


def _read():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data):
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    target = _path()
    temp = target.with_suffix(".tmp")
    # Create the file with owner-only rights from the start, then swap it in.
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    try:
        os.chmod(temp, 0o600)
    except OSError:
        pass
    os.replace(temp, target)


def get(name):
    value = _read().get(name)
    return str(value) if value else ""


def put(name, value):
    data = _read()
    if value:
        data[name] = str(value)
    else:
        data.pop(name, None)
    _write(data)


def forget(name):
    data = _read()
    if name in data:
        data.pop(name)
        _write(data)


def has(name):
    return bool(get(name))
