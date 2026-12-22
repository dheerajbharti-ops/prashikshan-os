"""Puts each batch's people into its chat channel and its vault collection.

    from capacity.integrations.sync import sync_batch, sync_live_batches
    sync_batch(batch)          # the Onboarding page's "Set up now"
    sync_live_batches()        # every few minutes from the job runner (manage.py sync_services)

Only people who already have an account there can be added: a chat account exists after the
first chat sign-in, a vault account after the first vault sign-in. Everyone else is listed as
pending with the reason, and the next run tries again. Nothing here raises to the caller:
problems are recorded on the batch (ServiceSync) and logged without any secret.
"""
import json
import logging
import os
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from config.features import enabled
from org.terms import term

from ..models import Batch, Enrollment, ServiceSync
from ..services import default_names, slug_code
from .chat import ChatClient, ChatError
from .vault import ADMIN, ACCEPTED, CONFIRMED, INVITED, OWNER, USER, VaultClient, VaultError, _get

log = logging.getLogger("prashikshan.integrations")

REASONS = {
    "no_app": "has not signed in to the training app yet",
    "no_email": "has no e-mail address in the directory",
    "no_chat": "has not signed in to chat yet",
    "no_vault": "has not signed in to the vault yet",
    "vault_setup": "has not finished setting up the vault (choosing a master password)",
    "revoked": "has been switched off in the vault",
}


def names_for(batch):
    defaults = default_names(batch.code, term("batch"))
    return {k: getattr(batch, k) or v for k, v in defaults.items()}


def channel_name(batch):
    """Chat accepts lower-case letters, digits, - and _ only, 2 to 64 characters."""
    name = slug_code(names_for(batch)["chat_channel"])[:64].strip("-")
    return name if len(name) >= 2 else f"batch-{batch.pk}"


def collection_ref(batch):
    """The collection's external reference in the vault (stays the same if its name changes)."""
    return f"batch-{slug_code(batch.code) or batch.pk}"


def _people(batch):
    """(students, staff): students as {lower username: display name} for those still in the
    batch, staff as the batch's active lead and assistant instructors and its course leads."""
    students = {}
    for e in batch.enrollments.exclude(status=Enrollment.Status.LEFT).order_by("username"):
        students[e.username.strip().lower()] = e.display_name or e.username
    staff = [u for u in (batch.senior_instructor, batch.assistant_instructor) if u is not None and u.is_active]
    for lead in batch.course_leads.select_related("user"):
        if lead.user.is_active and lead.user.is_instructor and lead.user not in staff:
            staff.append(lead.user)
    return students, staff


def _channel_admins(batch):
    """User names (lower case) who run the batch's chat channel: its course leads and its lead
    instructor. Nobody else is made a channel administrator by the app."""
    found = {c.user.username.strip().lower() for c in batch.course_leads.select_related("user")
             if c.user.is_active and c.user.is_instructor}
    lead = batch.senior_instructor
    if lead is not None and lead.is_active and lead.is_instructor:
        found.add(lead.username.strip().lower())
    return found


# Rights in a batch's vault collection, lowest first.
VIEW, EDIT, MANAGE = "view", "edit", "manage"
_RANK = {VIEW: 0, EDIT: 1, MANAGE: 2}


def vault_rights(batch):
    """{lower username: (display name, right, is_student)} for the batch's collection:
    students and the assistant instructor can view; the lead instructor can view and add (edit);
    course leads and every supervisor can manage. Coordinators gain nothing for being one."""
    from accounts.models import Tier, User

    students, _ = _people(batch)
    wanted = {u: (d, VIEW, True) for u, d in students.items()}

    def give(person, right):
        if person is None or not person.is_active or not person.is_instructor:
            return
        key = person.username.strip().lower()
        name, have, student = wanted.get(key, (person.name, None, False))
        if have is None or _RANK[right] > _RANK[have]:
            wanted[key] = (name, right, student)

    give(batch.assistant_instructor, VIEW)
    give(batch.senior_instructor, EDIT)
    for lead in batch.course_leads.select_related("user"):
        give(lead.user, MANAGE)
    for person in User.objects.filter(is_active=True, tier=Tier.INSTRUCTOR, is_supervisor=True):
        give(person, MANAGE)
    return wanted


def _record(batch, system):
    record, _ = ServiceSync.objects.get_or_create(batch=batch, system=system)
    return record


def _finish(record, ok, message, pending=None, managed=None, target=None):
    record.ran_at = timezone.now()
    record.ok = ok
    record.message = message[:255]
    if pending is not None:
        record.pending = pending
    if managed is not None:
        record.managed = sorted(set(managed))
    if target:
        record.target_id = target
    record.save()
    return record


def _pending(username, display, reason):
    return {"username": username, "name": display or username, "reason": REASONS[reason]}


# --- chat ---------------------------------------------------------------------------------------


def _bot_id(client):
    """The app's own chat account (cached on the client)."""
    found = getattr(client, "_bot_id_cache", None)
    if not found:
        found = str((client.me() or {}).get("id") or "")
        if not found:
            raise ChatError("Chat did not say who the app's own account is.")
        client._bot_id_cache = found
    return found


def _ours(channel, team_id, bot_id):
    """A channel the app may use for a batch: private, in the organisation's team, made by the app.
    A channel someone else made under the same name (anyone in the team can make one) is never
    taken over: its owner would stay in it and read everything said there."""
    return bool(channel) and channel.get("team_id", team_id) == team_id and channel.get("type") == "P" \
        and channel.get("creator_id") == bot_id


def _candidate_names(batch, name):
    yield name
    yield f"{name[:52].rstrip('-')}-b{batch.pk}"
    yield f"{name[:52].rstrip('-')}-b{batch.pk}-{os.urandom(3).hex()}"


def sync_chat(batch, client=None, team=None):
    record = _record(batch, ServiceSync.System.CHAT)
    try:
        client = client or ChatClient()
        if not client.configured:
            raise ChatError("The app has no chat token yet. Run the installer again (scripts/install.sh).")
        team = team or client.team()
        bot_id = _bot_id(client)
        name = channel_name(batch)
        channel = client.channel_by_id(record.target_id) if record.target_id else None
        if not _ours(channel, team["id"], bot_id):
            channel = None
        created = False
        if channel is None:
            for candidate in _candidate_names(batch, name):
                found = client.channel_by_name(team["id"], candidate)
                if found and _ours(found, team["id"], bot_id):
                    channel = found
                    break
                if found:
                    log.warning("chat sync for %s: channel name %s is taken by a channel the app did not make",
                                batch.code, candidate)
                    continue
                channel = client.create_private_channel(
                    team["id"], candidate, f"{batch.code}", f"{term('batch')} {batch.code}: questions and news")
                created = True
                break
            else:
                raise ChatError(f"Chat already has channels named {name} that the app did not make: "
                                "a chat administrator should rename or remove them.")
            name = channel.get("name", name)
        if channel.get("delete_at"):
            client.restore_channel(channel["id"])
        students, staff = _people(batch)
        wanted = dict(students)
        for person in staff:
            wanted.setdefault(person.username.strip().lower(), person.name)
        admins_wanted = _channel_admins(batch)
        accounts = client.users_by_username(list(wanted) + list(record.managed) + list(record.admins or []))
        members = client.channel_members(channel["id"])
        managed, pending = set(), []
        for username, display in wanted.items():
            account = accounts.get(username)
            if account is None:
                if username in students:
                    pending.append(_pending(username, display, "no_chat"))
                continue
            if account["id"] not in members:
                client.ensure_team_member(team["id"], account["id"])
                client.add_to_channel(channel["id"], account["id"])
            managed.add(username)
        # People the app added earlier who are no longer in the batch.
        for username in set(record.managed) - set(wanted):
            account = accounts.get(username)
            if account is not None and account["id"] in members:
                client.remove_from_channel(channel["id"], account["id"])
        # Channel administrators: the course leads and the lead instructor. Someone the app made one
        # who no longer holds either role becomes an ordinary member again (or has left above).
        admins = set()
        for username in sorted(admins_wanted & managed):
            account = accounts[username]
            if not (members.get(account["id"]) or {}).get("scheme_admin"):
                client.set_channel_admin(channel["id"], account["id"], True)
            admins.add(username)
        for username in set(record.admins or []) - admins:
            account = accounts.get(username)
            if account is not None and username in wanted and account["id"] in members \
                    and (members.get(account["id"]) or {}).get("scheme_admin"):
                client.set_channel_admin(channel["id"], account["id"], False)
        record.admins = sorted(admins)
        if created:
            client.post(channel["id"], f"Welcome to {batch.code}. Ask your questions here. Your timetable is on "
                                       "Home in the training app.")
        in_place = len([u for u in managed if u in students])
        return _finish(record, True, f"Channel {name}: {in_place} of {len(students)} in place.",
                       pending=pending, managed=managed, target=channel["id"])
    except ChatError as exc:
        log.warning("chat sync for %s: %s", batch.code, exc)
        return _finish(record, False, str(exc))


# --- vault --------------------------------------------------------------------------------------


class VaultSession:
    """One signed-in run: the organisation, its key, its members and collections."""

    def __init__(self, client=None):
        self.client = client or VaultClient()
        self.client.login()
        self.org_id, self.org_key = self.client.organisation()
        if not self.org_id:
            raise VaultError("The organisation's organisation does not exist in the vault yet. "
                             "Run the installer again (scripts/install.sh).")
        self.refresh()

    def refresh(self):
        self.members = {(_get(m, "email") or "").lower(): m for m in self.client.members(self.org_id)}
        self.collections = self.client.collections(self.org_id, self.org_key)

    def member(self, email):
        return self.members.get((email or "").lower())

    def place(self, email, role, access):
        """Make sure this address is in the organisation; confirm it when it can be.
        Returns (member or None, reason key or "")."""
        member = self.member(email)
        if member is None:
            self.client.invite(self.org_id, email, role, access)
            self.refresh()
            member = self.member(email)
            if member is None:
                return None, "no_vault"
        status = _get(member, "status")
        if status == INVITED:
            return member, "no_vault"
        if status == ACCEPTED:
            if not self.client.confirm(self.org_id, self.org_key, member):
                return member, "vault_setup"
            member["status"] = CONFIRMED
        elif status != CONFIRMED:
            return member, "revoked"
        return member, ""


def _person(username):
    from accounts.models import User

    return User.objects.filter(username__iexact=username, is_active=True).first()


def sync_vault(batch, session):
    record = _record(batch, ServiceSync.System.VAULT)
    try:
        ref, name = collection_ref(batch), names_for(batch)["vault_collection"]
        found = next((c for c in session.collections if c["id"] == record.target_id), None) or \
            next((c for c in session.collections if c["external_id"] == ref), None)
        collection_id = found["id"] if found else session.client.save_collection(
            session.org_id, session.org_key, name, ref, [])
        if not found:
            session.refresh()
            found = next((c for c in session.collections if c["id"] == collection_id),
                         {"id": collection_id, "name": name, "external_id": ref, "users": []})
        students, _ = _people(batch)
        access = {}  # member id -> access to this collection
        pending = []
        for username, (display, level, is_student) in sorted(vault_rights(batch).items()):
            person = _person(username)
            if person is None or not person.email:
                if is_student:
                    pending.append(_pending(username, display, "no_app" if person is None else "no_email"))
                continue
            right = {"id": collection_id, "readOnly": level == VIEW, "hidePasswords": False, "manage": level == MANAGE}
            member, reason = session.place(person.email, USER, [right])
            if member is not None and _get(member, "type") in (OWNER, ADMIN):
                continue  # owners and administrators see every collection already
            if member is not None:
                access[_get(member, "id")] = {**right, "id": _get(member, "id")}
            if reason and is_student:
                pending.append(_pending(username, display, reason))
        # Keep anyone a vault administrator added by hand; drop only those the app added before.
        previous = set(record.managed)
        users = [u for u in found["users"] if u["id"] not in previous and u["id"] not in access]
        users += list(access.values())
        current = sorted((u["id"], u["readOnly"], u["manage"]) for u in found["users"])
        wanted_set = sorted((u["id"], u["readOnly"], u["manage"]) for u in users)
        if current != wanted_set or found["name"] != name:
            session.client.save_collection(session.org_id, session.org_key, name, ref, users, collection_id)
        ready = len(students) - len(pending)
        return _finish(record, True, f"Collection {name}: {ready} of {len(students)} can see it.",
                       pending=pending, managed=access.keys(), target=collection_id)
    except VaultError as exc:
        log.warning("vault sync for %s: %s", batch.code, exc)
        return _finish(record, False, str(exc))


def _promoted_path():
    return Path(settings.DATA_DIR) / "integrations" / "vault-admins.json"


def _load_promoted():
    """E-mail addresses the app made vault administrators, or None before the first record."""
    try:
        data = json.loads(_promoted_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return set()
    return {str(e).lower() for e in data} if isinstance(data, list) else set()


def _save_promoted(emails):
    path = _promoted_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(sorted(emails)), encoding="utf-8")
    os.replace(temp, path)


def _status_path():
    return Path(settings.DATA_DIR) / "integrations" / "vault-owner.json"


def vault_owner_status():
    """What the last run found about who owns the vault organisation (for the Health page):
    {"at", "app_role": "owner"|"administrator", "owners": [names], "waiting": [names], "note"}."""
    try:
        data = json.loads(_status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_status(data):
    path = _status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temp, path)


def sync_vault_staff(session):
    """Organisation-level rights:

    - Nobody is made an organisation administrator by the app any more (an administrator sees every
      batch's lab sign-ins). People it made administrators before (recorded in vault-admins.json:
      Super Admins and coordinators, R2-05) become ordinary members; their rights now come from each
      batch's collection (course leads and supervisors can manage, lead instructors can add).
    - The organisation is owned by the Super Admins. While the app's own account is still owner,
      it invites the Super Admins (directory accounts) as owners, confirms them, and once one of them
      is a confirmed owner it lowers itself to administrator. From then on only an owner can make
      owners; the Health page lists Super Admins who are not owners yet.
    Administrators and owners made by hand in the vault are left alone. Returns (owners, super admins)."""
    from accounts.models import Tier, User

    owners_wanted = {p.email.lower(): p for p in User.objects.filter(
        is_active=True, source=User.Source.SSO, tier=Tier.SUPER_ADMIN).exclude(email="")}
    promoted = _load_promoted()
    if promoted is None:
        # First run with the record: the app made Super Admins and coordinators administrators.
        before = User.objects.filter(is_active=True, source=User.Source.SSO).exclude(email="")
        before = {p.email.lower() for p in before
                  if p.tier == Tier.SUPER_ADMIN or (p.tier == Tier.INSTRUCTOR and p.is_coordinator)}
        promoted = {e for e in before if _get(session.member(e) or {}, "type") == ADMIN}
    app_owner = getattr(session.client, "org_role", OWNER) == OWNER
    notes = []
    # 1. Take back what the app gave: administrators it made, other than Super Admins (who become owners).
    demoted = 0
    for email in sorted(promoted - set(owners_wanted)):
        member = session.member(email)
        if member is not None and _get(member, "type") == ADMIN:
            try:
                session.client.set_role(session.org_id, _get(member, "id"), USER, [])
                demoted += 1
            except VaultError as exc:
                log.warning("vault: an administrator the app made could not be made an ordinary member: %s", exc)
                notes.append("an administrator the app made earlier needs an owner to lower them")
                continue
        promoted.discard(email)
    # 2. Owners: the Super Admins.
    if app_owner:
        for email, person in owners_wanted.items():
            member = session.member(email)
            if member is None:
                session.client.invite(session.org_id, person.email, OWNER, [])
                session.refresh()
                member = session.member(email)
            if member is None:
                continue
            if _get(member, "type") != OWNER:
                session.client.set_role(session.org_id, _get(member, "id"), OWNER, [])
                session.refresh()
                member = session.member(email)
            session.place(person.email, OWNER, [])
        session.refresh()
    owners = {e for e, m in session.members.items() if _get(m, "type") == OWNER and _get(m, "status") == CONFIRMED}
    me = session.client.email
    people_owners = (owners & set(owners_wanted)) - {me}
    mine = session.member(me)
    if app_owner and people_owners and mine is not None:
        try:
            session.client.set_role(session.org_id, _get(mine, "id"), ADMIN, [])
            app_owner = False
            log.info("vault: organisation handed to the Super Admins; the app's account is now an administrator")
        except VaultError as exc:
            log.warning("vault: the app could not lower its own account to administrator: %s", exc)
            notes.append("lower the app's own vault account to Admin in the vault (Members)")
        session.refresh()
    for email in list(promoted):
        if email in people_owners:
            promoted.discard(email)
    if demoted:
        session.refresh()
        log.info("vault: %s administrator%s made by the app earlier are ordinary members now",
                 demoted, "s" if demoted != 1 else "")
    _save_promoted(promoted)
    waiting = [p.name for e, p in sorted(owners_wanted.items()) if e not in owners]
    _save_status({"at": timezone.now().isoformat(timespec="seconds"),
                  "app_role": "owner" if app_owner else "administrator",
                  "owners": sorted(p.name for e, p in owners_wanted.items() if e in owners),
                  "waiting": waiting, "note": "; ".join(notes)})
    return len(people_owners), len(owners_wanted)


# --- runs ---------------------------------------------------------------------------------------


def _open_vault():
    try:
        return VaultSession(), ""
    except VaultError as exc:
        log.warning("vault sign-in for the app: %s", exc)
        return None, str(exc)


def _vault_unavailable(batch, message):
    return _finish(_record(batch, ServiceSync.System.VAULT), False, message)


def sync_batch(batch):
    """Run chat and vault for one batch (whichever is switched on). {system: ServiceSync}."""
    done = {}
    if enabled("chat"):
        done["chat"] = sync_chat(batch)
    if enabled("vault"):
        session, problem = _open_vault()
        if session is not None:
            _staff(session)
            done["vault"] = sync_vault(batch, session)
        else:
            done["vault"] = _vault_unavailable(batch, problem)
    return done


def _staff(session):
    try:
        return sync_vault_staff(session)
    except VaultError as exc:
        log.warning("vault staff: %s", exc)
        return 0, 0


def sync_live_batches():
    """Every live batch. Returns counts for the job's one-line report."""
    batches = list(Batch.objects.filter(status=Batch.Status.LIVE).select_related(
        "senior_instructor", "assistant_instructor"))
    counts = {"batches": len(batches), "ok": 0, "problems": 0, "pending": 0}
    if not batches or not (enabled("chat") or enabled("vault")):
        return counts
    team, chat = None, None
    if enabled("chat"):
        chat = ChatClient()
        try:
            team = chat.team() if chat.configured else None
        except ChatError as exc:
            log.warning("chat team: %s", exc)
    session, problem = _open_vault() if enabled("vault") else (None, "")
    if session is not None:
        _staff(session)
    for batch in batches:
        results = []
        if enabled("chat"):
            results.append(sync_chat(batch, chat, team) if team else
                           _finish(_record(batch, ServiceSync.System.CHAT), False,
                                   "Chat is not ready (its team or the app's token is missing)."))
        if enabled("vault"):
            results.append(sync_vault(batch, session) if session else _vault_unavailable(batch, problem))
        for r in results:
            counts["ok" if r.ok else "problems"] += 1
            counts["pending"] += len(r.pending)
    return counts
