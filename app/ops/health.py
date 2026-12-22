"""Health checks in plain words. Each check answers OK, Warning or Problem and says why.

    checks = run_checks()      # for the Health page
    alive()                    # for /healthz: True or False, nothing else
"""
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from django.conf import settings
from django.utils import timezone

from accounts.models import AuditEvent
from config.features import enabled
from org.models import SiteSettings

from . import integrity

# NOTE: nothing is wrong, but there is a next step for someone; it does not change the headline.
OK, NOTE, WARN, PROBLEM, OFF = "ok", "note", "warn", "problem", "off"
WORDS = {OK: "OK", NOTE: "Note", WARN: "Warning", PROBLEM: "Problem", OFF: "Not set"}
PILLS = {OK: "is-ok", NOTE: "is-info", WARN: "is-warn", PROBLEM: "is-danger", OFF: "is-muted"}
BACKUP_WARN_DAYS = 7
JOB_WARN_HOURS = 36
# Audit actions only the daily job writes (it has no signed-in user).
JOB_ACTIONS = ["stale.raise", "stale.escalate", "task.revert"]
# (link key, name, feature): a service is checked only where its feature is switched on.
SERVICES = [("vault_url", "Password vault", "vault"), ("chat_url", "Chat", "chat"),
            ("sso_account_url", "Sign-in service", "sso")]


@dataclass
class Check:
    key: str
    name: str
    state: str
    detail: str

    @property
    def word(self):
        return WORDS[self.state]

    @property
    def pill(self):
        return PILLS[self.state]


def alive():
    """True when the app can answer and reach its database."""
    try:
        SiteSettings.objects.exists()
        return True
    except Exception:
        return False


def _gb(n):
    return f"{n / 1024 ** 3:.1f} GB"


def check_database():
    if alive():
        return Check("database", "Database", OK, "The database answers.")
    return Check("database", "Database", PROBLEM, "The database does not answer. Check that the database service is running.")


def check_disk():
    try:
        usage = psutil.disk_usage(str(Path(settings.DATA_DIR)))
    except OSError:
        return Check("disk", "Disk space", WARN, "The data folder could not be measured.")
    free_pct = 100 - usage.percent
    detail = f"{_gb(usage.free)} free of {_gb(usage.total)} ({free_pct:.0f}% free)."
    if free_pct < 5:
        return Check("disk", "Disk space", PROBLEM, detail + " Free some space now: backups and uploads will fail.")
    if free_pct < 15:
        return Check("disk", "Disk space", WARN, detail + " Plan to free space or remove old backups.")
    return Check("disk", "Disk space", OK, detail)


def check_memory():
    mem = psutil.virtual_memory()
    detail = f"{mem.percent:.0f}% in use ({_gb(mem.available)} available)."
    if mem.percent > 95:
        return Check("memory", "Memory", PROBLEM, detail + " The server is nearly out of memory.")
    if mem.percent > 85:
        return Check("memory", "Memory", WARN, detail + " Memory is running high.")
    return Check("memory", "Memory", OK, detail)


def check_cpu():
    pct = psutil.cpu_percent(interval=0.1)
    detail = f"{pct:.0f}% busy right now."
    if pct > 95:
        return Check("cpu", "Processor load", WARN, detail + " If pages feel slow, look for a stuck job.")
    return Check("cpu", "Processor load", OK, detail)


def last_job_run():
    """When the daily job last left a trace, or None."""
    from .jobs import last_run

    marked = last_run("run_daily")
    traced = (AuditEvent.objects.filter(actor__isnull=True, action__in=JOB_ACTIONS)
              .values_list("created_at", flat=True).first())
    return max([t for t in (marked, traced) if t], default=None)


def _ago(moment):
    hours = (timezone.now() - moment).total_seconds() / 3600
    if hours < 1:
        return "less than an hour ago"
    if hours < 48:
        return f"{hours:.0f} hours ago"
    return f"{hours / 24:.0f} days ago"


def check_daily_job():
    when = last_job_run()
    if when is None:
        return Check("daily_job", "Daily job", WARN, "No run has been recorded yet. It finds stale tasks and ends "
                     "temporary cover; the jobs service runs it on a timer.")
    detail = f"Last recorded {_ago(when)} ({timezone.localtime(when):%d %b %Y, %H:%M})."
    if timezone.now() - when > timezone.timedelta(hours=JOB_WARN_HOURS):
        return Check("daily_job", "Daily job", WARN, detail + " Check that the jobs service is running.")
    return Check("daily_job", "Daily job", OK, detail)


def check_backup():
    """The most recent backup of either kind: made from the Backup page (or the daily job),
    or made on the server by its own backup script."""
    from .backup import latest_backup

    last = latest_backup()
    if last is None:
        return Check("backup", "Last backup", WARN, "No backup has been made yet. Open Backup and select Back up now.")
    where = " on the server, by its backup script" if getattr(last, "on_server", False) else ""
    detail = f"Made {_ago(last.created_at)}{where} ({timezone.localtime(last.created_at):%d %b %Y, %H:%M})."
    if timezone.now() - last.created_at > timezone.timedelta(days=BACKUP_WARN_DAYS):
        return Check("backup", "Last backup", WARN, detail + f" That is more than {BACKUP_WARN_DAYS} days old.")
    return Check("backup", "Last backup", OK, detail)


def check_integrity(force=False):
    result = integrity.status(force=force)
    if result["status"] == "ok":
        return Check("integrity", "Program files", OK, f"All {result['files']} program files match the integrity list.")
    if result["status"] == "missing":
        return Check("integrity", "Program files", WARN, "There is no integrity list to compare with. "
                     "It is written when the system is built.")
    count = len(result["changed"]) + len(result["removed"]) + len(result["added"])
    return Check("integrity", "Program files", PROBLEM, f"{count} program file{'s' if count != 1 else ''} differ from the "
                 "integrity list. If nobody updated the system on purpose, treat this as tampering.")


def can_connect(host, port, timeout=3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_service(key, name, links):
    url = str((links or {}).get(key) or "").strip()
    if not url:
        return Check(key, name, OFF, "No address is set. Add it in Settings, then Links.")
    parts = urlsplit(url)
    if not parts.hostname:
        return Check(key, name, OK, "Served from this same address.")
    port = parts.port or (80 if parts.scheme == "http" else 443)
    if can_connect(parts.hostname, port):
        return Check(key, name, OK, f"{parts.hostname} answers.")
    return Check(key, name, PROBLEM, f"{parts.hostname} does not answer. Check that the service is running "
                 "and that the address in Settings, then Links, is right.")


def check_vault_owner():
    """Who owns the vault organisation, as the app's last sync found it (full edition).

    On a new server the app's own vault account owns the organisation until the first Super
    Admin (directory account) has signed in to the vault once: the app invites them as owner,
    their first sign-in (with the master password they choose then) accepts it, the app's next
    run confirms them and lowers its own account to administrator. Until then this is a Note
    with that next step, not a Warning: nothing is broken."""
    from capacity.integrations.sync import vault_owner_status
    from org.terms import term, term_form

    found = vault_owner_status()
    name = "Vault organisation owner"
    sa = term("tier.super_admin")
    a_sa = term_form("tier.super_admin", "a").split(" ", 1)[0] + " " + sa  # article by sound, label as written
    if not found:
        return Check("vault_owner", name, WARN, "Not checked yet: the app checks at its next chat and vault run.")
    owners, waiting, note = found.get("owners") or [], found.get("waiting") or [], found.get("note") or ""
    app_role = found.get("app_role", "unknown")
    if app_role == "owner" and not owners and not note:
        if waiting:
            return Check("vault_owner", name, NOTE,
                         f"The app's own account owns the vault organisation until {a_sa} takes it over "
                         f"(waiting: {', '.join(waiting)}). Next step: sign in to the vault once as {a_sa} "
                         "with single sign-on (choose a vault master password when it asks); ownership moves "
                         "automatically at the app's next chat and vault run.")
        return Check("vault_owner", name, WARN,
                     f"The app's own account owns the vault organisation and no {sa} signs in through the "
                     f"directory yet, so nobody can take it over. Give a directory group the {sa} role "
                     "(Admin, Directory sign-on), sign in here once as that person, then sign in to the vault "
                     "once with single sign-on.")
    detail = f"Owned by {', '.join(owners) or 'no ' + sa + ' yet'}; the app's own account is {app_role}."
    if waiting:
        detail += " Not owners yet: " + ", ".join(waiting) + (
            " (they sign in to the vault once)." if app_role == "owner"
            else " (an owner makes them owners in the vault, Members).")
    if note:
        detail += " To do: " + note + "."
    state = OK if app_role == "administrator" and owners and not note else WARN
    return Check("vault_owner", name, state, detail)


def run_checks(force=False):
    site = SiteSettings.get()
    from config.links import effective_links

    links = effective_links(site)
    checks = [check_database(), check_disk(), check_memory(), check_cpu(), check_daily_job(), check_backup(),
              check_integrity(force)]
    checks += [check_service(key, name, links) for key, name, feature in SERVICES if enabled(feature)]
    if enabled("vault"):
        checks.append(check_vault_owner())
    return checks


def overall(checks):
    states = {c.state for c in checks}
    return PROBLEM if PROBLEM in states else WARN if WARN in states else OK
