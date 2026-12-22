"""Backups: the database plus uploaded files, in one archive with a SHA-256 beside it.

    record = create_backup(actor)            # writes <data dir>/backups/backup-….zip and ….zip.sha256
    restore_backup(record.path, actor)       # checks the SHA-256, keeps a safety copy, restores

Backups are only ever addressed by their file name inside the backups folder: no caller
can pass a path.

How the database part is written (`mode` in the archive's manifest.json):

    sqlite    a file copy of the SQLite database (development and small installs)
    pg_dump   a PostgreSQL dump, only where the `pg_dump` tool is installed beside the app
    json      the portable copy, used on PostgreSQL when `pg_dump` is not installed, which is
              the case in the standard app image

The portable copy (format "django-json/1") is every record of every app table, written by
Django's own serialiser with natural keys, in one file `db.json`. Left out on purpose:
sign-in sessions and the two tables Django rebuilds itself (content types, permissions).
The manifest records the Django version and the newest applied migration of each app; a
portable copy is restored only onto exactly that set of tables, so a copy from an older
release must be restored on that release and upgraded afterwards. Restore empties the
tables, loads the file in one transaction and resets the row counters. It holds the app's
own database and uploads only: the directory, chat and vault keep their data elsewhere and
are covered by the server's own backup script.

Backups made on the server: the server's backup script (run by an administrator on the
machine itself, outside this app) adds one line per run to `<data dir>/backups/server-backups.log`:
the time in UTC, the size in bytes, the edition and where the copy was put, separated by tabs.
`server_backups()` reads it, so the Backup and Health pages know about those copies too. They
are only listed: the files are outside the app's reach, so they are restored with the server's
restore script, never from the screen.
"""
import datetime
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction
from django.utils import timezone

from accounts.audit import audit

from .models import BackupRecord

BACKUP_FORMAT = "prashikshan-backup/1"
LOGICAL_FORMAT = "django-json/1"
MODE_NOTES = {
    "sqlite": "a file copy of the database",
    "pg_dump": "a PostgreSQL dump of the database",
    "json": "a portable copy of every record, written by the app itself",
}
NAME_RE = re.compile(r"^backup-\d{8}-\d{6}-[0-9a-f]{6}\.zip$")
CONFIRM_WORD = "RESTORE"
JSON_EXCLUDE = ["contenttypes", "auth.permission", "sessions"]


SERVER_LOG = "server-backups.log"
SERVER_LOG_TAIL = 256 * 1024  # bytes read from the end: far more than the list ever shows


class ServerBackup:
    """One run of the server's backup script, as its log line tells it. Listed, never opened."""

    on_server = True
    kind = "server"
    created_by = None

    def __init__(self, created_at, size, where, edition=""):
        self.created_at, self.size, self.path, self.edition = created_at, size, where, edition

    def get_kind_display(self):
        return "Made on the server"


def server_backups():
    """Backups the server's own script has recorded, newest first. A missing or unreadable
    log is simply an empty list; a line that cannot be read is left out."""
    path = Path(settings.DATA_DIR) / "backups" / SERVER_LOG
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            start = max(0, fh.tell() - SERVER_LOG_TAIL)
            fh.seek(start)
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    if start:
        lines = lines[1:]  # the first line of a tail may be cut in half
    found = []
    for line in lines:
        parts = line.split("\t")
        try:
            when = datetime.datetime.fromisoformat(parts[0].strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        try:
            size = max(0, int(parts[1])) if len(parts) > 1 else 0
        except ValueError:
            size = 0
        edition = parts[2].strip()[:20] if len(parts) > 2 else ""
        where = parts[3].strip()[:300] if len(parts) > 3 else ""
        found.append(ServerBackup(when, size, where, edition))
    found.sort(key=lambda b: b.created_at, reverse=True)
    return found


def latest_backup():
    """The most recent backup of either kind (made here, or on the server), or None.
    Safety copies made before a restore do not count."""
    own = BackupRecord.objects.exclude(kind=BackupRecord.Kind.PRE_RESTORE).order_by("-created_at", "-id").first()
    server = next(iter(server_backups()), None)
    return max([b for b in (own, server) if b is not None], key=lambda b: b.created_at, default=None)


def all_backups():
    """Everything for the Backup page, newest first: the app's own records and the server's."""
    rows = list(BackupRecord.objects.select_related("created_by")) + server_backups()
    rows.sort(key=lambda b: b.created_at, reverse=True)
    return rows


class BackupError(Exception):
    """A problem the administrator can read and act on."""


def backup_dir():
    folder = Path(settings.DATA_DIR) / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def safe_path(name):
    """The file for a backup name, or BackupError. Only plain names made by this module pass."""
    name = str(name or "")
    if not NAME_RE.match(name):
        raise BackupError("That is not the name of a backup made by this system.")
    folder = backup_dir().resolve()
    path = (folder / name).resolve()
    if path.parent != folder:
        raise BackupError("That is not the name of a backup made by this system.")
    return path


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha_path(path):
    return path.with_name(path.name + ".sha256")


def verify(name):
    """True when the archive matches the SHA-256 written beside it."""
    path = safe_path(name)
    side = sha_path(path)
    if not path.is_file() or not side.is_file():
        return False
    return side.read_text(encoding="utf-8").split()[:1] == [sha256_of(path)]


# --------------------------------------------------------------------------- database


def _engine():
    return connection.vendor  # "sqlite" or "postgresql"


def _pg_env_args():
    db = connection.settings_dict
    env = {"PGPASSWORD": str(db.get("PASSWORD") or "")}
    args = ["-h", str(db.get("HOST") or ""), "-p", str(db.get("PORT") or "5432"), "-U", str(db.get("USER") or ""),
            str(db.get("NAME") or "")]
    return env, args


def _run(command, env):
    try:
        done = subprocess.run(command, env={**os.environ, **env}, capture_output=True, timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackupError("The database tool could not be run. Nothing was changed.") from exc
    if done.returncode != 0:
        raise BackupError("The database tool reported a problem. Nothing was changed.")


def current_mode():
    """How this server writes the database part of a backup."""
    if _engine() == "sqlite":
        return "sqlite"
    return "pg_dump" if shutil.which("pg_dump") else "json"


def migration_state():
    """{app: newest applied migration}: which set of tables a portable copy belongs to."""
    from django.db.migrations.recorder import MigrationRecorder

    newest = {}
    for app, name in MigrationRecorder(connection).applied_migrations():
        if name > newest.get(app, ""):
            newest[app] = name
    return dict(sorted(newest.items()))


def logical_info():
    import django

    return {"format": LOGICAL_FORMAT, "django": django.get_version(), "migrations": migration_state(),
            "excluded": list(JSON_EXCLUDE)}


def check_logical(info):
    """Refuse a portable copy that this release cannot load safely. Older archives made
    before the format was recorded carry no details and are let through."""
    details = info.get("logical")
    if details is None:
        return
    if not isinstance(details, dict) or details.get("format") != LOGICAL_FORMAT:
        raise BackupError("This backup uses a format this version does not know. Nothing was restored.")
    if details.get("migrations") != migration_state():
        raise BackupError("This backup was made by a different version of the system. Restore it on the "
                          "version that made it, then upgrade. Nothing was restored.")


def dump_database(folder, mode=None):
    """Write the database into `folder`. Returns (file name, mode)."""
    mode = mode or current_mode()
    if mode == "sqlite":
        target = folder / "db.sqlite3"
        connection.ensure_connection()
        copy = sqlite3.connect(str(target))
        try:
            connection.connection.backup(copy)
        finally:
            copy.close()
    elif mode == "pg_dump":
        target = folder / "db.sql"
        env, args = _pg_env_args()
        _run(["pg_dump", "--clean", "--if-exists", "--no-owner", "-f", str(target), *args], env)
    else:
        target = folder / "db.json"
        with open(target, "w", encoding="utf-8") as out:
            call_command("dumpdata", exclude=JSON_EXCLUDE, natural_foreign=True, stdout=out, verbosity=0)
    return target.name, mode


def load_database(source, mode):
    if mode == "sqlite":
        if _engine() != "sqlite":
            raise BackupError("This backup was made on a different kind of database and cannot be restored here.")
        connection.ensure_connection()
        copy = sqlite3.connect(str(source))
        try:
            copy.backup(connection.connection)
        finally:
            copy.close()
    elif mode == "pg_dump":
        if _engine() != "postgresql" or not shutil.which("psql"):
            raise BackupError("This backup needs the PostgreSQL tools, which are not installed here. "
                              "Restore it with the server's restore script instead.")
        env, args = _pg_env_args()
        connection.close()
        _run(["psql", "--quiet", "-v", "ON_ERROR_STOP=1", "-f", str(source), *args], env)
    else:
        with transaction.atomic():
            call_command("flush", interactive=False, verbosity=0, inhibit_post_migrate=False)
            call_command("loaddata", str(source), verbosity=0)


# --------------------------------------------------------------------------- media


def _media_files():
    root = Path(settings.MEDIA_ROOT)
    if not root.is_dir():
        return []
    return [p for p in sorted(root.rglob("*")) if p.is_file()]


def _media_target(name):
    """Where an archive member under media/ may be written, or None if it would leave the folder."""
    parts = Path(name).parts
    if not name.startswith("media/") or ".." in parts or Path(name).is_absolute() or ":" in name or "\\" in name:
        return None
    root = Path(settings.MEDIA_ROOT).resolve()
    target = (root / Path(*parts[1:])).resolve()
    return target if root in target.parents else None


# --------------------------------------------------------------------------- create


def create_backup(actor=None, kind=BackupRecord.Kind.MANUAL, request=None, db_mode=None):
    """Make one backup and return its BackupRecord."""
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
    name = f"backup-{stamp}-{secrets.token_hex(3)}.zip"
    path = safe_path(name)
    with tempfile.TemporaryDirectory(dir=backup_dir()) as tmp:
        tmp = Path(tmp)
        # The time is taken before the copy starts: an audit event written while the copy runs
        # is then treated as "after the backup" on restore (and not put back twice, see below).
        made = timezone.now().isoformat()
        db_name, mode = dump_database(tmp, db_mode)
        info = {"format": BACKUP_FORMAT, "made": made, "database": db_name, "mode": mode,
                "version": settings.APP_VERSION, "kind": str(kind),
                "made_by": getattr(actor, "username", "") or ""}
        if mode == "json":
            info["logical"] = logical_info()
        staged = tmp / name
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(info))
            archive.write(tmp / db_name, db_name)
            root = Path(settings.MEDIA_ROOT)
            for item in _media_files():
                archive.write(item, "media/" + item.relative_to(root).as_posix())
        shutil.move(str(staged), str(path))
    sha_path(path).write_text(f"{sha256_of(path)}  {name}\n", encoding="utf-8")
    record = BackupRecord.objects.create(path=name, size=path.stat().st_size, created_by=actor, kind=kind)
    audit(actor, "backup.create", record, after={"file": name, "size": record.size, "kind": kind}, request=request,
          summary=f"Backup made: {name}")
    return record


def sync_records():
    """Make sure every archive in the backups folder is listed (for example after a restore)."""
    known = set(BackupRecord.objects.values_list("path", flat=True))
    added = 0
    for item in sorted(backup_dir().glob("backup-*.zip")):
        if NAME_RE.match(item.name) and item.name not in known:
            info = _manifest_of(item)
            BackupRecord.objects.create(path=item.name, size=item.stat().st_size, kind=_kind_of(info),
                                        created_by=_maker_of(item.name, info))
            added += 1
    return added


def _manifest_of(path):
    """What an archive says about itself, or {} when it cannot be read."""
    try:
        with zipfile.ZipFile(path) as archive:
            info = json.loads(archive.read("manifest.json"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return {}
    return info if isinstance(info, dict) else {}


def _kind_of(info):
    """The kind written in an archive's manifest (so a safety copy is still listed as one
    after a restore has replaced the list). Anything unreadable counts as manual."""
    kind = info.get("kind")
    return kind if kind in BackupRecord.Kind.values else BackupRecord.Kind.MANUAL


def _maker_of(name, info):
    """Who made an archive, so the list still says so after a restore has replaced it: the
    user name in the manifest, else the actor of the audit entry for that file. None when
    it was a scheduled copy or the person is not in the restored data."""
    from accounts.models import AuditEvent, User

    username = str(info.get("made_by") or "")
    if username:
        return User.objects.filter(username=username).first()
    event = AuditEvent.objects.filter(action="backup.create", after__file=name).select_related("actor").first()
    return event.actor if event else None


def prune(keep, kind=BackupRecord.Kind.SCHEDULED):
    """Delete the oldest backups of one kind beyond the newest `keep`. Returns how many went."""
    gone = 0
    for record in list(BackupRecord.objects.filter(kind=kind).order_by("-created_at", "-id")[max(keep, 1):]):
        try:
            path = safe_path(record.path)
        except BackupError:
            continue
        for item in (path, sha_path(path)):
            item.unlink(missing_ok=True)
        record.delete()
        gone += 1
    return gone


# --------------------------------------------------------------------------- restore


def restore_backup(name, actor=None, request=None):
    """Put the database and uploaded files back as they were in backup `name`.

    A safety backup of the present state is made first. Raises BackupError with a plain
    reason when the archive is missing, damaged or unsafe; nothing is changed in that case."""
    path = safe_path(name)
    if not path.is_file():
        raise BackupError("That backup file is no longer in the backups folder.")
    if not verify(name):
        raise BackupError("This backup does not match its SHA-256 check, so it may be damaged or changed. "
                          "Nothing was restored.")
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise BackupError("This backup file cannot be opened. Nothing was restored.") from exc
    with archive:
        try:
            info = json.loads(archive.read("manifest.json"))
            db_name, mode = info["database"], info["mode"]
        except (KeyError, ValueError, TypeError) as exc:
            raise BackupError("This file is not a backup made by this system. Nothing was restored.") from exc
        if db_name not in ("db.sqlite3", "db.sql", "db.json") or db_name not in archive.namelist():
            raise BackupError("This file is not a backup made by this system. Nothing was restored.")
        names = [n for n in archive.namelist() if not n.endswith("/")]
        media = [n for n in names if n not in ("manifest.json", db_name)]
        if any(_media_target(n) is None for n in media):
            raise BackupError("This backup contains files outside the expected folders. Nothing was restored.")
        if info.get("format", BACKUP_FORMAT) != BACKUP_FORMAT:
            raise BackupError("This backup uses a format this version does not know. Nothing was restored.")
        if mode == "json":
            check_logical(info)

        actor_id = getattr(actor, "pk", None)
        safety = create_backup(actor, BackupRecord.Kind.PRE_RESTORE, request)
        later_events = _audit_events_after(info.get("made"))
        with tempfile.TemporaryDirectory(dir=backup_dir()) as tmp:
            source = Path(tmp) / db_name
            source.write_bytes(archive.read(db_name))
            load_database(source, mode)
        root = Path(settings.MEDIA_ROOT)
        if root.is_dir():
            shutil.rmtree(root)
        root.mkdir(parents=True, exist_ok=True)
        for member in media:
            target = _media_target(member)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)

    sync_records()
    carried = _put_back_audit_events(later_events)
    from accounts.models import User

    who = User.objects.filter(pk=actor_id).first() if actor_id else None
    audit(who, "backup.restore", after={"file": name, "safety_copy": safety.path, "audit_events_kept": carried},
          request=request, summary=f"Restored from {name}")
    return safety


# The audit trail is append-only, so a restore must not take it back in time:
# events written after the backup was made are read before the restore and put
# back after it, with their own times and with the actor matched by user name. This uses the
# ORM only, so it is the same for every way the database part is stored (file copy, dump or
# portable copy). An event the restored data already holds is not added a second time; an
# event by a person the restored data does not know keeps that person's user name in words.
_AUDIT_FIELDS = ("action", "entity_type", "entity_id", "summary", "before", "after", "ip", "created_at")


def _audit_events_after(made):
    from accounts.models import AuditEvent

    try:
        cutoff = datetime.datetime.fromisoformat(made) if made else None
    except (TypeError, ValueError):
        cutoff = None
    if cutoff is None:
        return []
    rows = AuditEvent.objects.filter(created_at__gt=cutoff).order_by("created_at", "id")
    return [dict(row, actor_username=row.pop("actor__username"))
            for row in rows.values(*_AUDIT_FIELDS, "actor__username")]


def _put_back_audit_events(rows):
    from accounts.models import AuditEvent, User

    if not rows:
        return 0
    users = {u.username: u for u in User.objects.filter(username__in={r["actor_username"] for r in rows if r["actor_username"]})}
    first = min(r["created_at"] for r in rows)
    held = set(AuditEvent.objects.filter(created_at__gte=first).values_list("created_at", "action", "entity_type", "entity_id"))
    events = []
    for r in rows:
        if (r["created_at"], r["action"], r["entity_type"], r["entity_id"]) in held:
            continue
        values = {k: r[k] for k in _AUDIT_FIELDS}
        actor = users.get(r["actor_username"])
        if actor is None and r["actor_username"]:
            values["summary"] = (f"{values['summary']} (by {r['actor_username']}, an account that is not in the "
                                 "restored data)")[:255]
        events.append(AuditEvent(actor=actor, **values))
    if not events:
        return 0
    field = AuditEvent._meta.get_field("created_at")
    field.auto_now_add = False  # keep each event's own time
    try:
        AuditEvent.objects.bulk_create(events, batch_size=500)
    finally:
        field.auto_now_add = True
    return len(events)

