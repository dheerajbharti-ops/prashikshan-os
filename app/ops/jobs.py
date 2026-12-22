"""A small record of when a timed job last ran, kept as a file in the data folder.

    from ops.jobs import record_run
    record_run("run_daily")        # call at the end of the job

The Health page reads it with `last_run("run_daily")`.
"""
import datetime
import re
from pathlib import Path

from django.conf import settings
from django.utils import timezone

_NAME = re.compile(r"^[a-z0-9_]{1,40}$")


def _marker(name):
    if not _NAME.match(name):
        raise ValueError("Job names are lowercase letters, digits and underscores.")
    return Path(settings.DATA_DIR) / "jobs" / f"{name}.last"


def record_run(name):
    marker = _marker(name)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(timezone.now().isoformat(), encoding="utf-8")


def last_run(name):
    try:
        return datetime.datetime.fromisoformat(_marker(name).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
