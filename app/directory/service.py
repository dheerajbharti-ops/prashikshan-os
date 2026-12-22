"""The directory wizard's rules, without HTTP: connection, group choice, try a person,
preview, turn on and off, and membership sync. Views and the nightly job call these.

Words: the screens say "directory" and "sign-on server"; no product names.
"""
import logging
from dataclasses import dataclass, field

from django.contrib.auth import BACKEND_SESSION_KEY
from django.contrib.sessions.models import Session
from django.db import transaction
from django.utils import timezone

from accounts.audit import audit, snapshot
from accounts.models import TIER_ORDER, GroupMapping, Tier, User
from accounts.services import keep_nomination
from config.features import enabled
from org.terms import term

from . import secret_store
from .models import LEVELS, DirectorySignOn, empty_mapping
from .signon_server import SECRET_VALUE, SignOnServer, SignOnServerError, app_client_id

log = logging.getLogger(__name__)

OIDC_BACKEND_PATH = "accounts.backends.GroupMappingOIDCBackend"
COUNT_GROUPS_LIMIT = 80  # member counts are fetched for at most this many listed groups
ACTION = "directory_sign_on"


def norm(name):
    """Group names match as at sign-on: case, spaces and a leading "/" ignored."""
    return str(name or "").strip().lstrip("/").lower()


# --------------------------------------------------------------------------- words


def level_words(level):
    return {
        "student": term("tier.student"),
        "instructor": term("tier.instructor"),
        "supervisor": term("flag.supervisor"),
        "coordinator": term("flag.coordinator"),
        "super_admin": term("tier.super_admin"),
    }[level]


def level_help(level):
    instructor = term("tier.instructor")
    return {
        "student": "Can see their own timetable and launch page.",
        "instructor": "Works in the planner, tasks and their own batches.",
        "supervisor": f"{instructor}, plus the {term('flag.supervisor')} rights (sees everything operational, approves).",
        "coordinator": f"{instructor}, plus the {term('flag.coordinator')} rights (stale-task queue, leave, people).",
        "super_admin": "Full control of the system, including this page.",
    }[level]


def role_words(access):
    if not access:
        return "No role (sees the “no role yet” page)"
    tier, supervisor, coordinator = access
    parts = [term(f"tier.{tier}")]
    if supervisor:
        parts.append(term("flag.supervisor"))
    if coordinator:
        parts.append(term("flag.coordinator"))
    return " · ".join(parts)


def sign_on_offered():
    """Whether the landing page offers directory sign-on (the full edition, unless turned off)."""
    if not enabled("sso"):
        return False
    try:
        return DirectorySignOn.get().state != DirectorySignOn.State.OFF
    except Exception:  # database not ready (first start): behave as installed
        return True


def state_words(obj):
    if obj.state == DirectorySignOn.State.OFF:
        return "Off", "is-muted"
    if obj.state == DirectorySignOn.State.ON:
        return "On", "is-ok"
    return "On (as installed)", "is-ok"


# --------------------------------------------------------------------------- mapping rules


def mapping_from_rows(rows):
    """{level: [group, ...]} from mapping rows (GroupMapping objects or dicts)."""
    out = empty_mapping()
    for row in rows:
        get = row.get if isinstance(row, dict) else (lambda k, r=row: getattr(r, k))
        group, tier = get("external_group"), get("tier")
        if tier == Tier.SUPER_ADMIN:
            out["super_admin"].append(group)
        elif tier == Tier.STUDENT:
            out["student"].append(group)
        elif tier == Tier.INSTRUCTOR:
            sup, coord = get("is_supervisor"), get("is_coordinator")
            if sup:
                out["supervisor"].append(group)
            if coord:
                out["coordinator"].append(group)
            if not sup and not coord:
                out["instructor"].append(group)
    return out


def rows_from_mapping(mapping):
    """Mapping rows {external_group, tier, is_supervisor, is_coordinator}, one per group.
    A group picked for several levels gets the highest role; the two flags come with the
    instructor role and apply to instructors only (as at sign-on)."""
    groups = {}
    for level in LEVELS:
        for name in mapping.get(level) or []:
            key = norm(name)
            if key:
                groups.setdefault(key, {"name": str(name).strip().lstrip("/"), "levels": set()})["levels"].add(level)
    rows = []
    for key in sorted(groups):
        levels = groups[key]["levels"]
        if "super_admin" in levels:
            tier = Tier.SUPER_ADMIN
        elif levels & {"instructor", "supervisor", "coordinator"}:
            tier = Tier.INSTRUCTOR
        else:
            tier = Tier.STUDENT
        rows.append({"external_group": groups[key]["name"], "tier": str(tier),
                     "is_supervisor": tier == Tier.INSTRUCTOR and "supervisor" in levels,
                     "is_coordinator": tier == Tier.INSTRUCTOR and "coordinator" in levels})
    return rows


def live_rows():
    return [{"external_group": m.external_group, "tier": m.tier, "is_supervisor": m.is_supervisor,
             "is_coordinator": m.is_coordinator} for m in GroupMapping.objects.all()]


def resolve(rows, groups):
    """(access, matched rows) for a person in `groups` under `rows`; access is None when no
    group is mapped. Same rule as at sign-on (accounts.services.resolve_access)."""
    wanted = {norm(g) for g in groups or []}
    matched = [r for r in rows if norm(r["external_group"]) in wanted]
    if not matched:
        return None, []
    tier = max((r["tier"] for r in matched), key=lambda t: TIER_ORDER.get(t, 0))
    instructor = tier == Tier.INSTRUCTOR
    return (tier, instructor and any(r["is_supervisor"] for r in matched),
            instructor and any(r["is_coordinator"] for r in matched)), matched


def admin_groups_added(obj):
    """Groups the draft would newly give Super Admin."""
    live = {norm(r["external_group"]) for r in live_rows() if r["tier"] == Tier.SUPER_ADMIN}
    return [g for g in obj.mapping()["super_admin"] if norm(g) not in live]


# --------------------------------------------------------------------------- connection


@dataclass
class Outcome:
    ok: bool
    message: str = ""
    details: dict = field(default_factory=dict)


PLAIN = {
    "UnknownHost": "Cannot reach the directory: the server name in the address is not known on this network. "
                   "Check the spelling, or use the server's address.",
    "SSLHandshakeFailed": "The directory answered, but its certificate is not trusted. Upload the directory's CA "
                          "certificate below (ask the directory administrator for it, as a .cer or .pem file).",
    "AuthenticationFailure": "The directory was reached, but it refused the service account: the account name or "
                             "password is wrong, or the account is disabled or locked.",
    "InvalidCredentials": "The directory was reached, but it refused the service account: the account name or "
                          "password is wrong, or the account is disabled or locked.",
}
UNREACHABLE = ("Cannot reach the directory at that address and port. Check the address (ldaps:// uses port 636) "
               "and that the directory server is running and reachable from this server.")


def plain_problem(code):
    code = str(code or "")
    if code in PLAIN:
        return PLAIN[code]
    lowered = code.lower()
    if "ssl" in lowered or "certificate" in lowered or "pkix" in lowered or "handshake" in lowered:
        return PLAIN["SSLHandshakeFailed"]
    if "auth" in lowered or "credential" in lowered:
        return PLAIN["AuthenticationFailure"]
    return UNREACHABLE


def suggested_base(domain):
    parts = [p for p in str(domain or "").strip().strip(".").split(".") if p]
    return ",".join(f"DC={p}" for p in parts)


def bind_name(account, domain):
    account = str(account or "").strip()
    if account and "@" not in account and "=" not in account and "\\" not in account and domain:
        return f"{account}@{domain.strip()}"
    return account


def _config_for_test(obj, password, component_id=""):
    config = {"connectionUrl": obj.connection_url.strip(), "bindDn": obj.bind_dn, "authType": "simple",
              "useTruststoreSpi": "always", "startTls": "false", "connectionTimeout": "10000"}
    if password:
        config["bindCredential"] = password
    elif component_id:
        config["bindCredential"] = SECRET_VALUE
        config["componentId"] = component_id
    return config


def _first(config, key):
    value = (config or {}).get(key) or [""]
    return str(value[0]) if isinstance(value, list) else str(value)


def live_connection(server):
    """The directory connection the sign-on server uses now, or None."""
    providers = server.providers()
    if not providers:
        return None
    rep = providers[0]
    mapper = server.group_mapper(rep["id"])
    config = rep.get("config") or {}
    return {"id": rep["id"], "rep": rep, "mapper": mapper,
            "connection_url": _first(config, "connectionUrl"), "bind_dn": _first(config, "bindDn"),
            "users_dn": _first(config, "usersDn"), "enabled": _first(config, "enabled") != "false",
            "groups_dn": _first((mapper or {}).get("config"), "groups.dn"),
            "password_set": bool(_first(config, "bindCredential"))}


def adopt_live(obj, server):
    """First visit: fill the wizard with what the installer set up (connection and mappings)."""
    changed = False
    if not obj.connection_url:
        live = live_connection(server)
        if live:
            obj.connection_url, obj.bind_dn = live["connection_url"], live["bind_dn"]
            obj.users_dn, obj.groups_dn, obj.component_id = live["users_dn"], live["groups_dn"], live["id"]
            obj.allow_plain = obj.is_plain
            if "@" in obj.bind_dn:
                obj.domain = obj.bind_dn.split("@", 1)[1]
            changed = True
    if not obj.draft_saved_at and not any(obj.mapping().values()):
        obj.draft_mapping = mapping_from_rows(GroupMapping.objects.all())
        changed = True
    if changed:
        obj.save()
    return changed


def password_known(obj, server=None):
    """True when a service-account password is held (here, waiting, or by the sign-on server)."""
    return secret_store.has("bind_password") or bool(obj.component_id)


def credential_target(connection_url, bind_dn):
    """Which directory and account a stored password belongs to."""
    url = " ".join(str(connection_url or "").split()).lower()
    return f"{url}|{str(bind_dn or '').strip().lower()}"


def remember_password(obj, password):
    """Keep a typed password until it is saved, together with the address and account it was typed for."""
    secret_store.put("bind_password", password)
    secret_store.put("bind_password_for", credential_target(obj.connection_url, obj.bind_dn))


def forget_password():
    secret_store.forget("bind_password")
    secret_store.forget("bind_password_for")


NEEDS_PASSWORD = ("Type the service account's password, then try again. It is needed whenever the directory "
                  "address or the service account changes: a stored password is only ever sent to the directory "
                  "it was given for.")


def credential_for(obj, live, password=""):
    """(password, component id) to test or save with. A password typed now is used as is. A stored
    one (waiting here, or held by the sign-on server) is used only for the same address and
    account it was given for, so changing the address can never send it somewhere else."""
    if password:
        return password, ""
    target = credential_target(obj.connection_url, obj.bind_dn)
    waiting = secret_store.get("bind_password")
    if waiting and secret_store.get("bind_password_for") == target:
        return waiting, ""
    if live and live.get("password_set") and credential_target(live["connection_url"], live["bind_dn"]) == target:
        return "", live["id"]
    return "", ""


def test_connection(server, obj, password=""):
    """Reach, sign in, and (when this is the connection in use) count people and groups."""
    result = {"at": timezone.now().isoformat(), "reached": False, "signed_in": False, "people": None,
              "groups": None, "problem": "", "note": ""}
    live = live_connection(server)
    password, stored_id = credential_for(obj, live, password)
    if not password and not stored_id:
        result["problem"] = NEEDS_PASSWORD
        return result
    code = server.test_ldap("testConnection", _config_for_test(obj, "", ""))
    if code:
        result["problem"] = plain_problem(code)
        # A certificate problem means the directory did answer.
        result["reached"] = result["problem"] == PLAIN["SSLHandshakeFailed"]
        return result
    result["reached"] = True
    code = server.test_ldap("testAuthentication", _config_for_test(obj, password, stored_id))
    if code:
        result["problem"] = plain_problem(code if code != "HTTP400" else "AuthenticationFailure")
        return result
    result["signed_in"] = True
    same = live and all(norm(live[k]) == norm(getattr(obj, k)) for k in ("connection_url", "users_dn", "groups_dn"))
    if same:
        result["people"] = server.count_people(live["id"])
        result["groups"] = len(server.groups())
    else:
        result["note"] = "People and groups are counted when you save this step."
    return result


def _default_provider(realm_id, obj, password):
    """A new directory connection for Windows Active Directory (or any LDAP directory),
    read-only, as the installer's realm file sets it up."""
    def c(value):
        return [str(value)]

    return {
        "name": "directory", "providerId": "ldap", "providerType": "org.keycloak.storage.UserStorageProvider",
        "parentId": realm_id,
        "config": {
            "enabled": c("true"), "priority": c("0"), "vendor": c("ad"), "connectionUrl": c(obj.connection_url),
            "startTls": c("false"), "useTruststoreSpi": c("always"), "connectionPooling": c("true"),
            "connectionTimeout": c("10000"), "readTimeout": c("30000"), "authType": c("simple"),
            "bindDn": c(obj.bind_dn), "bindCredential": c(password), "usersDn": c(obj.users_dn),
            "usernameLDAPAttribute": c("sAMAccountName"), "rdnLDAPAttribute": c("cn"),
            "uuidLDAPAttribute": c("objectGUID"), "userObjectClasses": c("person, organizationalPerson, user"),
            "customUserSearchFilter": c("(!(userAccountControl:1.2.840.113556.1.4.803:=2))"),
            "searchScope": c("2"), "pagination": c("true"), "referral": c("ignore"), "editMode": c("READ_ONLY"),
            "importEnabled": c("true"), "syncRegistrations": c("false"), "batchSizeForSync": c("1000"),
            "fullSyncPeriod": c("86400"), "changedSyncPeriod": c("900"), "trustEmail": c("true"),
            "validatePasswordPolicy": c("false"), "allowKerberosAuthentication": c("false"),
            "useKerberosForPasswordAuthentication": c("false"), "cachePolicy": c("DEFAULT"),
            "usePasswordModifyExtendedOp": c("false"),
        },
    }


def _attribute_mapper(parent, name, ldap_attr, model_attr, mandatory=False, always=True):
    return {"name": name, "providerId": "user-attribute-ldap-mapper", "providerType": MAPPER_TYPE_NAME,
            "parentId": parent,
            "config": {"ldap.attribute": [ldap_attr], "user.model.attribute": [model_attr], "read.only": ["true"],
                       "always.read.value.from.ldap": [str(always).lower()],
                       "is.mandatory.in.ldap": [str(mandatory).lower()], "is.binary.attribute": ["false"]}}


MAPPER_TYPE_NAME = "org.keycloak.storage.ldap.mappers.LDAPStorageMapper"


def _group_mapper(parent, groups_dn):
    return {"name": "groups", "providerId": "group-ldap-mapper", "providerType": MAPPER_TYPE_NAME, "parentId": parent,
            "config": {"groups.dn": [groups_dn], "group.name.ldap.attribute": ["cn"],
                       "group.object.classes": ["group"], "preserve.group.inheritance": ["false"],
                       "ignore.missing.groups": ["true"], "membership.ldap.attribute": ["member"],
                       "membership.attribute.type": ["DN"], "membership.user.ldap.attribute": ["sAMAccountName"],
                       "groups.ldap.filter": [""], "mode": ["READ_ONLY"],
                       "user.roles.retrieve.strategy": ["LOAD_GROUPS_BY_MEMBER_ATTRIBUTE"],
                       "memberof.ldap.attribute": ["memberOf"], "mapped.group.attributes": [""],
                       "drop.non.existing.groups.during.sync": ["false"], "groups.path": ["/"]}}


def connection_snapshot(obj):
    return {"connection_url": obj.connection_url, "domain": obj.domain, "bind_dn": obj.bind_dn,
            "users_dn": obj.users_dn, "groups_dn": obj.groups_dn, "allow_plain": obj.allow_plain}


def connection_differs(obj, live):
    if not live:
        return True
    return any(norm(live[k]) != norm(getattr(obj, k)) for k in ("connection_url", "bind_dn", "users_dn", "groups_dn"))


def save_connection(server, obj, password, actor, request=None):
    """Hand the connection to the sign-on server, read people and groups, and say how many.
    If the new settings find nobody, the settings in use before are put back."""
    live = live_connection(server)
    password, stored_id = credential_for(obj, live, password)
    if not password and not stored_id:
        return Outcome(False, NEEDS_PASSWORD)
    checked = test_connection(server, obj, password)
    if not checked["signed_in"]:
        return Outcome(False, checked["problem"], {"test": checked})
    previous = None
    if live:
        rep = live["rep"]
        previous = {"rep": {**rep, "config": {**(rep.get("config") or {})}},
                    "mapper": dict(live["mapper"]) if live["mapper"] else None}
        new = {**rep, "config": {**(rep.get("config") or {})}}
        new["config"].update({"connectionUrl": [obj.connection_url], "bindDn": [obj.bind_dn],
                              "usersDn": [obj.users_dn], "useTruststoreSpi": ["always"], "startTls": ["false"],
                              "bindCredential": [password or SECRET_VALUE]})
        server.update_component(new)
        component_id = rep["id"]
        mapper = live["mapper"]
        if mapper:
            mapper = {**mapper, "config": {**(mapper.get("config") or {}), "groups.dn": [obj.groups_dn]}}
            server.update_component(mapper)
        else:
            server.create_component(_group_mapper(component_id, obj.groups_dn))
    else:
        if not password:
            return Outcome(False, "Type the service account's password, then save again.")
        component_id = server.create_component(_default_provider(server.realm_id(), obj, password))
        for args in (("username", "sAMAccountName", "username", True, False),
                     ("first name", "givenName", "firstName"), ("last name", "sn", "lastName"),
                     ("email", "mail", "email", False, False)):
            server.create_component(_attribute_mapper(component_id, *args))
        server.create_component(_group_mapper(component_id, obj.groups_dn))
    forget_password()  # the sign-on server holds it now
    before = {"component_id": obj.component_id}
    obj.component_id = component_id
    obj.connection_saved_at = timezone.now()
    obj.save()
    counted = refresh_counts(server, obj)
    if counted.ok and not counted.details.get("people") and previous:
        # The new bases find nobody: put the working settings back.
        server.update_component({**previous["rep"], "config": {**previous["rep"]["config"],
                                                               "bindCredential": [SECRET_VALUE]}})
        if previous["mapper"]:
            server.update_component(previous["mapper"])
        server.sync_people(component_id)
        tried = connection_snapshot(obj)
        obj.connection_url, obj.bind_dn = live["connection_url"], live["bind_dn"]
        obj.users_dn, obj.groups_dn = live["users_dn"], live["groups_dn"]
        obj.save()
        audit(actor, f"{ACTION}.connection_refused", obj, None, tried, request,
              summary="Directory connection not changed: the new settings found nobody")
        return Outcome(False, "Nobody was found under “Where people are”: the folder (base) may not exist or may be "
                              "empty. The settings in use before were put back. Check the base and try again.",
                       counted.details)
    audit(actor, f"{ACTION}.connection_saved", obj, before, {**connection_snapshot(obj), "service_password":
                                                               "changed" if password else "unchanged"}, request,
          summary=f"Directory connection saved: {obj.connection_url}")
    if counted.ok and not counted.details.get("people"):
        return Outcome(False, "Saved, but nobody was found under “Where people are”: the folder (base) may not "
                              "exist or may be empty. Check it and save again.", counted.details)
    if counted.ok and not counted.details.get("groups"):
        return Outcome(True, "Saved. People were found, but no groups under “Where groups are”: check that folder "
                             "before you choose groups.", counted.details)
    return counted


def refresh_counts(server, obj):
    """Ask the sign-on server to read people and groups now; record and return the counts."""
    component_id = obj.component_id
    try:
        result = server.sync_people(component_id, full=True)
        mapper = server.group_mapper(component_id)
        if mapper:
            server.sync_groups(component_id, mapper["id"])
        people = server.count_people(component_id)
        groups = len(server.groups())
    except SignOnServerError as exc:
        return Outcome(False, str(exc))
    failed = int(result.get("failed") or 0) if isinstance(result, dict) else 0
    return Outcome(True, f"{people} people and {groups} groups found.", {"people": people, "groups": groups,
                                                                          "failed": failed})


# --------------------------------------------------------------------------- CA certificate


def ca_folder():
    from pathlib import Path

    from django.conf import settings

    return Path(settings.DATA_DIR) / "directory" / "ca"


CA_FILE = "directory-ca.pem"


def read_certificate(data):
    """(certificate, problem) from PEM or DER bytes."""
    from cryptography import x509

    try:
        if b"-----BEGIN CERTIFICATE-----" in data:
            certs = x509.load_pem_x509_certificates(data)
        else:
            certs = [x509.load_der_x509_certificate(data)]
    except ValueError:
        return None, "This is not a certificate file. Ask for the CA certificate as a .cer, .crt or .pem file."
    if not certs:
        return None, "No certificate was found in the file."
    return certs[0], ""


def describe_certificate(cert):
    from cryptography.hazmat.primitives import hashes

    try:
        until = cert.not_valid_after_utc
    except AttributeError:  # older library
        until = cert.not_valid_after
    digest = cert.fingerprint(hashes.SHA256()).hex().upper()
    return {"subject": cert.subject.rfc4514_string()[:300], "until": until.date().isoformat(),
            "fingerprint": ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))}


def save_ca(data, actor, request=None):
    import os

    from cryptography.hazmat.primitives.serialization import Encoding

    cert, problem = read_certificate(data)
    if problem:
        return Outcome(False, problem)
    folder = ca_folder()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o755)  # a public certificate: the sign-on server reads it
    except OSError:
        pass
    target = folder / CA_FILE
    target.write_bytes(cert.public_bytes(Encoding.PEM))
    try:
        os.chmod(target, 0o644)
    except OSError:
        pass
    info = describe_certificate(cert)
    audit(actor, f"{ACTION}.certificate_added", DirectorySignOn.get(), None, info, request,
          summary=f"Directory CA certificate added: {info['subject']}"[:255])
    return Outcome(True, "Certificate saved.", info)


def saved_ca():
    try:
        data = (ca_folder() / CA_FILE).read_bytes()
    except OSError:
        return None
    cert, problem = read_certificate(data)
    return None if problem else describe_certificate(cert)


# --------------------------------------------------------------------------- groups


def directory_groups(server, obj, query="", with_counts=True):
    """Groups from the directory (as the sign-on server holds them), filtered by `query`,
    plus mapped groups the directory does not have. Each: name, count (or None), levels."""
    mapping = obj.mapping()
    chosen = {}
    for level, names in mapping.items():
        for name in names:
            chosen.setdefault(norm(name), set()).add(level)
    rows = [{"id": g["id"], "name": g["name"], "missing": False} for g in server.groups()]
    known = {norm(r["name"]) for r in rows}
    for level, names in mapping.items():
        for name in names:
            if norm(name) not in known:
                known.add(norm(name))
                rows.append({"id": "", "name": name, "missing": True})
    q = norm(query)
    shown = [r for r in rows if not q or q in norm(r["name"])]
    for r in shown:
        r["levels"] = sorted(chosen.get(norm(r["name"]), set()))
        r["count"] = None
    if with_counts:
        for r in shown[:COUNT_GROUPS_LIMIT]:
            if r["id"]:
                r["count"] = len(server.group_members(r["id"]))
    return rows, shown


def level_people(server, obj, rows=None):
    """{level: number of distinct people} the draft gives."""
    rows = rows if rows is not None else [{"id": g["id"], "name": g["name"]} for g in server.groups()]
    ids = {norm(r["name"]): r["id"] for r in rows if r.get("id")}
    members = {}
    out = {}
    for level, names in obj.mapping().items():
        people = set()
        for name in names:
            gid = ids.get(norm(name))
            if not gid:
                continue
            if gid not in members:
                members[gid] = {u.lower() for u in server.group_members(gid)}
            people |= members[gid]
        out[level] = len(people)
    return out


def save_draft(obj, mapping, confirmed, actor, request=None):
    """Keep the chosen groups (not in use until Turn on or Apply changes)."""
    clean = empty_mapping()
    for level in LEVELS:
        seen = set()
        for name in mapping.get(level) or []:
            name = str(name).strip().lstrip("/")
            if name and norm(name) not in seen:
                seen.add(norm(name))
                clean[level].append(name[:200])
    before = obj.mapping()
    obj.draft_mapping = clean
    added = admin_groups_added(obj)
    if added and not confirmed:
        obj.draft_mapping = before
        return Outcome(False, f"Giving {term('tier.super_admin')} to {', '.join(added)} needs its own tick: "
                              f"everyone in that group gets full control of the system.")
    obj.draft_admin_confirmed = bool(added) and bool(confirmed)
    obj.draft_saved_at = timezone.now()
    obj.save()
    if before != clean:
        audit(actor, f"{ACTION}.groups_chosen", obj, {"groups": before}, {"groups": clean}, request,
              summary="Directory groups chosen for each role (not in use yet)")
    return Outcome(True, "Groups saved.")


# --------------------------------------------------------------------------- try it


def try_person(server, obj, username):
    username = str(username or "").strip()
    found = server.find_person(username) if username else None
    if not found:
        return {"found": False, "username": username}
    groups = server.person_groups(found["id"])
    new_rows = rows_from_mapping(obj.mapping())
    access, matched = resolve(new_rows, groups)
    now_access, _ = resolve(live_rows(), groups)
    why = []
    for row in matched:
        why.append({"group": row["external_group"], "role": role_words(
            (row["tier"], row["is_supervisor"], row["is_coordinator"]))})
    name = " ".join(p for p in (found.get("firstName"), found.get("lastName")) if p) or found.get("username")
    return {"found": True, "username": found.get("username"), "name": name, "enabled": found.get("enabled", True),
            "groups": groups, "role": role_words(access), "has_role": bool(access), "why": why,
            "now_role": role_words(now_access), "same": access == now_access}


# --------------------------------------------------------------------------- preview and apply


def membership(server, names):
    """{username (lower): set(group names)} for the given directory groups.
    Returns (map, complete): complete is False when a group was too large to read whole."""
    ids = {norm(g["name"]): (g["id"], g["name"]) for g in server.groups()}
    out, complete = {}, True
    for name in {norm(n) for n in names}:
        if name not in ids:
            continue
        gid, real = ids[name]
        members = server.group_members(gid)
        if len(members) >= 5000:
            complete = False
        for user in members:
            out.setdefault(user.lower(), set()).add(real)
    return out, complete


def preview(server, obj):
    """Who would change role if the draft replaced the mappings in use now."""
    old, new = live_rows(), rows_from_mapping(obj.mapping())
    names = {r["external_group"] for r in old + new}
    members, complete = membership(server, names)
    people = {u.username.lower(): u for u in User.objects.filter(source=User.Source.SSO)}
    changes = []
    for username in sorted(set(members) | set(people)):
        groups = members.get(username, set())
        before, _ = resolve(old, groups)
        after, _ = resolve(new, groups)
        if before != after:
            person = people.get(username)
            changes.append({"username": username, "name": person.name if person else username,
                            "before": role_words(before), "after": role_words(after)})
    added = [r for r in new if norm(r["external_group"]) not in {norm(o["external_group"]) for o in old}]
    removed = [r for r in old if norm(r["external_group"]) not in {norm(n["external_group"]) for n in new}]
    changed = [r for r in new if any(norm(o["external_group"]) == norm(r["external_group"]) and o != r
                                     for o in old)]
    return {"changes": changes, "count": len(changes), "complete": complete,
            "rows_added": len(added), "rows_removed": len(removed), "rows_changed": len(changed),
            "same": not (added or removed or changed)}


@transaction.atomic
def apply_mapping(obj, actor, request=None):
    """Make GroupMapping match the draft. Every row written is audited with before and after."""
    desired = {norm(r["external_group"]): r for r in rows_from_mapping(obj.mapping())}
    done = 0
    for mapping in list(GroupMapping.objects.all()):
        key = norm(mapping.external_group)
        if key not in desired:
            audit(actor, "groupmapping.delete", mapping, snapshot(mapping), None, request,
                  summary=f"Group mapping removed by the directory wizard: {mapping.external_group}"[:255])
            mapping.delete()
            done += 1
            continue
        want = desired.pop(key)
        if (mapping.tier, mapping.is_supervisor, mapping.is_coordinator) != (
                want["tier"], want["is_supervisor"], want["is_coordinator"]):
            before = snapshot(mapping)
            mapping.tier, mapping.is_supervisor, mapping.is_coordinator = (
                want["tier"], want["is_supervisor"], want["is_coordinator"])
            mapping.save()
            audit(actor, "groupmapping.update", mapping, before, snapshot(mapping), request,
                  summary=f"Group mapping changed by the directory wizard: {mapping.external_group}"[:255])
            done += 1
    for want in desired.values():
        mapping = GroupMapping.objects.create(**want)
        audit(actor, "groupmapping.create", mapping, None, snapshot(mapping), request,
              summary=f"Group mapping added by the directory wizard: {mapping.external_group}"[:255])
        done += 1
    obj.draft_admin_confirmed = False
    obj.save(update_fields=["draft_admin_confirmed", "updated_at"])
    return done


def _people(n):
    return f"{n} person" if n == 1 else f"{n} people"


def apply_changes(server, obj, actor, request=None):
    """Change later: put the previewed mappings in use. A group that would newly get Super Admin
    needs its own tick for this draft, also here (not only at Turn on)."""
    if admin_groups_added(obj) and not obj.draft_admin_confirmed:
        return Outcome(False, f"Confirm the {term('tier.super_admin')} groups with their tick (step 2) first.")
    shown = preview(server, obj)
    written = apply_mapping(obj, actor, request)
    audit(actor, f"{ACTION}.mappings_applied", obj, None, {"rows_written": written, "people_changing": shown["count"]},
          request, summary=f"Directory group mappings applied: {_people(shown['count'])} change role")
    return Outcome(True, f"Applied. {_people(shown['count'])} change role; the change reaches open sessions at once.")


# --------------------------------------------------------------------------- on and off


def local_admins():
    return [u for u in User.objects.filter(tier=Tier.SUPER_ADMIN, source=User.Source.LOCAL, is_active=True)
            if u.has_usable_password()]


def ready_to_turn_on(obj):
    problems = []
    if not obj.component_id:
        problems.append("Save the directory connection (step 1).")
    rows = rows_from_mapping(obj.mapping())
    if not rows:
        problems.append("Choose at least one group (step 2).")
    if admin_groups_added(obj) and not obj.draft_admin_confirmed:
        problems.append(f"Confirm the {term('tier.super_admin')} groups with their tick (step 2).")
    return problems


def turn_on(server, obj, actor, request=None):
    problems = ready_to_turn_on(obj)
    if problems:
        return Outcome(False, " ".join(problems))
    component = server.component(obj.component_id)
    if not component:
        return Outcome(False, "The sign-on server no longer has this directory connection. Save step 1 again.")
    config = component.get("config") or {}
    if _first(config, "enabled") == "false":
        component = {**component, "config": {**config, "enabled": ["true"]}}
        server.update_component(component)
    server.ensure_groups_claim(app_client_id())
    server.set_client_enabled(app_client_id(), True)
    shown = preview(server, obj)
    written = apply_mapping(obj, actor, request)
    before = obj.state
    obj.state = DirectorySignOn.State.ON
    obj.turned_on_at = timezone.now()
    obj.save()
    audit(actor, f"{ACTION}.turned_on", obj, {"state": before or "as installed"},
          {"state": "on", "rows_written": written, "people_changing": shown["count"]}, request,
          summary="Directory sign-on turned on: the sign-in page offers the organisation account")
    sync_now(server, obj, actor, request, how="Turn on")
    return Outcome(True, "Directory sign-on is on. The sign-in page now offers “Sign in with your organisation "
                         "account”, with the local sign-in link beneath it.")


def end_sign_on_sessions():
    """Sign out everyone who came in through directory sign-on. Returns how many sessions."""
    ended = 0
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if data.get(BACKEND_SESSION_KEY) == OIDC_BACKEND_PATH:
            session.delete()
            ended += 1
    return ended


def turn_off(server, obj, actor, request=None):
    if not local_admins():
        return Outcome(False, f"There is no local {term('tier.super_admin')} with a password. Create one under "
                              "Users first, or nobody could sign in to turn sign-on back on.")
    server.set_client_enabled(app_client_id(), False)
    before = obj.state
    obj.state = DirectorySignOn.State.OFF
    obj.turned_off_at = timezone.now()
    obj.save()
    ended = end_sign_on_sessions()
    audit(actor, f"{ACTION}.turned_off", obj, {"state": before or "as installed"},
          {"state": "off", "sessions_ended": ended}, request,
          summary="Directory sign-on turned off: local sign-in only")
    return Outcome(True, f"Directory sign-on is off. Only local accounts can sign in. {ended} directory session"
                         f"{'s' if ended != 1 else ''} ended. Mappings and the connection are kept for later.")


# --------------------------------------------------------------------------- sync


def sync_now(server, obj, actor=None, request=None, how="Sync now"):
    """Refresh people and groups from the directory, bring stored roles of directory accounts in
    line with their groups, and record the result for the Health card."""
    obj.last_sync_at = timezone.now()
    obj.last_sync_how = how[:20]
    changed = 0
    try:
        if not obj.component_id:
            live = live_connection(server)
            if not live:
                raise SignOnServerError("No directory is connected yet.")
            obj.component_id = live["id"]
        counted = refresh_counts(server, obj)
        if not counted.ok:
            raise SignOnServerError(counted.message)
        rows = live_rows()
        members, complete = membership(server, [r["external_group"] for r in rows])
        if complete:
            for person in User.objects.filter(source=User.Source.SSO, is_active=True):
                access, _ = resolve(rows, members.get(person.username.lower(), set()))
                access = keep_nomination(person, access or ("", False, False))
                before = {"tier": person.tier, "is_supervisor": person.is_supervisor,
                          "is_coordinator": person.is_coordinator}
                if (person.tier, person.is_supervisor, person.is_coordinator) != access:
                    person.tier, person.is_supervisor, person.is_coordinator = access
                    person.save(update_fields=["tier", "is_supervisor", "is_coordinator"])
                    audit(actor, "user.role_change", person, before,
                          {"tier": person.tier, "is_supervisor": person.is_supervisor,
                           "is_coordinator": person.is_coordinator}, request,
                          summary=f"Role brought in line with the directory: {person.username}"[:255])
                    changed += 1
        obj.last_sync_ok = True
        obj.last_sync_people = counted.details.get("people")
        obj.last_sync_groups = counted.details.get("groups")
        obj.last_sync_roles_changed = changed
        obj.last_sync_error = "" if complete else "A group was too large to read whole; roles were not changed."
    except SignOnServerError as exc:
        obj.last_sync_ok = False
        obj.last_sync_error = str(exc)[:300]
        log.warning("directory sync: %s", exc)
    obj.save()
    audit(actor, f"{ACTION}.synced", obj, None,
          {"ok": obj.last_sync_ok, "people": obj.last_sync_people, "groups": obj.last_sync_groups,
           "roles_changed": changed, "how": how}, request,
          summary=(f"Directory membership refreshed ({how}): {obj.last_sync_people} people, "
                   f"{changed} role{'s' if changed != 1 else ''} updated" if obj.last_sync_ok
                   else f"Directory membership refresh failed ({how})")[:255])
    if obj.last_sync_ok:
        return Outcome(True, f"Synced: {obj.last_sync_people} people and {obj.last_sync_groups} groups; "
                             f"{changed} stored role{'s' if changed != 1 else ''} updated.")
    return Outcome(False, f"Sync did not complete: {obj.last_sync_error}")


def server():
    return SignOnServer()
