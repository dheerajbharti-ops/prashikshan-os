"""Practice-lab access: which address a student opens, and the lab sign-in details the
coordinator hands to the vault (full edition).

Lab passwords are never kept in this app's database. The coordinator types them on the
Onboarding page; they go straight to the vault in the same request (`put_in_vault`), or
into a one-time import file that is sent to the browser and not stored (`import_file`).
Only the user name (`Enrollment.lab_username`) and the time an entry was made are saved.
"""
import csv
import io
import logging

from django.utils import timezone

from config.links import effective_links
from org.models import SiteSettings
from .models import Batch, Enrollment

log = logging.getLogger("prashikshan.integrations")

IMPORT_HEADER = ["collections", "type", "name", "notes", "fields", "reprompt", "login_uri", "login_username",
                 "login_password", "login_totp"]
MAX_PASSWORD = 200


def lab_address(batch, site=None):
    """The address this batch's students open: its own, else the one in Settings, Links."""
    if batch is not None and batch.lab_url:
        return batch.lab_url
    return (effective_links(site or SiteSettings.get()).get("lab_url") or "").strip()


def live_enrollments(user):
    """Every current place of the student: enrolments, not left, in live batches (newest first)."""
    return list(Enrollment.objects.filter(student=user).exclude(status=Enrollment.Status.LEFT)
                .filter(batch__status=Batch.Status.LIVE).select_related("batch")
                .order_by("-batch__start_date", "batch__code"))


def live_enrollment(user):
    """The student's current place: an enrolment, not left, in a live batch; None when there is none."""
    found = live_enrollments(user)
    return found[0] if found else None


def student_labs(user, site=None):
    """One entry per live batch of the student that has a lab address (its own, else the one in
    Settings): [{"url", "username", "batch"}]. A student in two batches sees both."""
    site = site or SiteSettings.get()
    found = []
    for enrollment in live_enrollments(user):
        url = lab_address(enrollment.batch, site)
        if url:
            found.append({"url": url, "username": enrollment.lab_username, "batch": enrollment.batch})
    return found


def student_lab(user, site=None):
    """What Home needs for a student's lab button: {"url", "username", "batch"} of the first live
    batch that has a lab address, or None when none has one (nor Settings)."""
    found = student_labs(user, site)
    return found[0] if found else None


DIRECTORY_ONLY = {"vault_url": "Password vault", "chat_url": "Chat"}


def directory_student(user):
    """True when this person signs in through the directory. The vault and chat open only with a
    directory account (vault: sign-on only, sign-up closed; chat: sign-on), so everything that
    sends a student there (Home buttons and guide, tour, help) is for these students alone."""
    return getattr(user, "source", "") == "sso"


def student_services(user, links):
    """(uses_vault, uses_chat, local_misses) for a student, given the Home launch links that are
    on here with an address. Vault and chat are used only by a directory student; a local-account
    student gets the names of the services that are on, to be told plainly they are not for them."""
    directory = directory_student(user)
    misses = [] if directory else [label for key, label in DIRECTORY_ONLY.items() if links.get(key)]
    return directory and bool(links.get("vault_url")), directory and bool(links.get("chat_url")), misses


def launch_with_lab(user, site):
    """Home's launch buttons for a student, the lab one pointing at their own batch's address.
    A student in more than one live batch gets one lab button per address, named with the batch
    codes it serves (batches sharing an address share a button). The vault and chat buttons are for directory students only. Someone with no live batch has no
    buttons yet: the vault, chat and lab are set up per batch."""
    from config.views import launch_items

    if live_enrollment(user) is None:
        return []
    labs = student_labs(user, site)
    by_url = {}
    for found in labs:
        by_url.setdefault(found["url"], []).append(found["batch"].code)
    shown = []
    directory = directory_student(user)
    for item in launch_items(site, only_set=False):
        if item["key"] != "lab_url":
            if item["url"] and (directory or item["key"] not in DIRECTORY_ONLY):
                shown.append(item)
            continue
        if len(by_url) == 1:
            shown.append({**item, "url": next(iter(by_url))})
            continue
        for n, (url, codes) in enumerate(by_url.items()):
            shown.append({**item, "url": url, "label": f"{item['label']}: {', '.join(codes)}",
                          "tour": item["tour"] if n == 0 else ""})
    return shown


def entry_name(enrollment, batch):
    """The vault item's name: easy to pick from the add-on's list for this address."""
    return f"{enrollment.lab_username} ({batch.code})"[:100]


def entry_notes(enrollment):
    return f"Practice lab sign-in for {enrollment.display_name or enrollment.username}."


def checklist(batch, syncs=None):
    """The coordinator's checklist for one batch: [{"label", "done", "detail"}] plus the people."""
    from config.features import enabled

    students = list(batch.enrollments.exclude(status=Enrollment.Status.LEFT).order_by("username"))
    named = [e for e in students if e.lab_username]
    placed = [e for e in named if e.lab_vault_at]
    address = lab_address(batch)
    steps = [
        {"key": "address", "done": bool(address), "detail": address or ""},
        {"key": "accounts", "done": bool(students) and len(named) == len(students),
         "detail": f"{len(named)} of {len(students)}"},
    ]
    if enabled("vault"):
        vault = (syncs or {}).get("vault")
        steps.append({"key": "collection", "done": bool(vault and vault.ok and vault.target_id),
                      "detail": vault.message if vault and vault.ran_at else ""})
        steps.append({"key": "credentials", "done": bool(named) and len(placed) == len(named),
                      "detail": f"{len(placed)} of {len(named)}"})
    return {"steps": steps, "students": students, "named": named, "placed": placed, "address": address}


def clean_passwords(post, enrollments):
    """{pk: password} for the rows that have a user name and a typed password (blank rows skipped)."""
    typed = {}
    for e in enrollments:
        if not e.lab_username:
            continue
        value = post.get(f"pw-{e.pk}", "")
        if value and len(value) <= MAX_PASSWORD and "\n" not in value and "\r" not in value:
            typed[e.pk] = value
    return typed


def put_in_vault(batch, passwords, session=None):
    """Make one vault item per student in the batch's collection. `passwords` is {enrollment pk:
    password}. Returns (made, skipped_existing, problem): `problem` is "" or a sentence to show.
    Existing items with the same name are left as they are (change them in the vault)."""
    from .integrations.sync import VaultSession
    from .integrations.vault import VaultError
    from .models import ServiceSync

    record = ServiceSync.objects.filter(batch=batch, system=ServiceSync.System.VAULT).first()
    if record is None or not record.target_id:
        return 0, 0, ("The batch's vault collection does not exist yet. Press Set up now above first, "
                      "then try again.")
    rows = {e.pk: e for e in batch.enrollments.filter(pk__in=list(passwords))}
    try:
        session = session or VaultSession()
        client = session.client
        known = client.cipher_names(session.org_id, session.org_key)
        address = lab_address(batch)
        made = skipped = 0
        for pk, password in passwords.items():
            e = rows.get(pk)
            if e is None or not e.lab_username:
                continue
            name = entry_name(e, batch)
            if name in known:
                skipped += 1
                continue
            client.add_login(session.org_id, session.org_key, record.target_id, name, address,
                             e.lab_username, password, entry_notes(e))
            e.lab_vault_at = timezone.now()
            e.save(update_fields=["lab_vault_at", "updated_at"])
            known.add(name)
            made += 1
        return made, skipped, ""
    except VaultError as exc:
        log.warning("lab credentials for %s: %s", batch.code, exc)
        return 0, 0, str(exc)


def import_file(batch, passwords, collection_name):
    """The one-time vault import file (Bitwarden CSV) as text. Built in memory for the response;
    nothing is stored. The coordinator imports it into the organisation and then deletes it."""
    rows = {e.pk: e for e in batch.enrollments.filter(pk__in=list(passwords))}
    address = lab_address(batch)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(IMPORT_HEADER)
    for pk, password in passwords.items():
        e = rows.get(pk)
        if e is None or not e.lab_username:
            continue
        writer.writerow([collection_name, "login", entry_name(e, batch), entry_notes(e), "", 0, address,
                         e.lab_username, password, ""])
    return out.getvalue()
