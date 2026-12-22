"""Directory sign-on wizard. The sign-on server is replaced by an in-memory stand-in
(FakeServer) or, for the HTTP client itself, by a stand-in requests session."""
import datetime
import os
import shutil
import stat
import tempfile
from unittest import mock

from django.contrib.sessions.models import Session
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, GroupMapping, User
from accounts.testing import (
    PASSWORD, all_features, make_user, needs_sign_on_loaded, no_features, sign_on_settings, sso_login, urls_with_sign_on_stubs,
)
from directory import jobs, secret_store
from directory import service as svc
from directory.forms import ConnectForm
from directory.models import DirectorySignOn
from directory.signon_server import SECRET_VALUE, SignOnServer, SignOnServerError

urlpatterns = urls_with_sign_on_stubs()

SECRET = "s3rvice-Pa55word!"
PEOPLE = {
    "student.one": ["trn-batch-a"],
    "student.two": ["trn-batch-a"],
    "instructor.one": ["trn-instructors"],
    "instructor.two": ["trn-instructors", "trn-supervisors"],
    "coordinator.one": ["trn-instructors", "trn-coordinators"],
    "super.admin": ["trn-super-admins"],
    "admin.one": ["trn-admins"],
}
LIVE_MAPPINGS = [("trn-instructors", "instructor", False, False), ("trn-batch-a", "student", False, False),
                 ("trn-super-admins", "super_admin", False, False), ("trn-supervisors", "instructor", True, False),
                 ("trn-coordinators", "instructor", False, True)]


class FakeServer:
    """Stands in for directory.signon_server.SignOnServer."""

    realm = "training"
    configured = True

    def __init__(self, with_provider=True, people=None):
        self.people = dict(PEOPLE if people is None else people)
        self.calls = []
        self.client_enabled = True
        self.codes = {}  # action -> error code for test_ldap
        self.components = {}
        self.base_people = {"OU=Training,DC=mockad,DC=test"}
        if with_provider:
            self.components["prov-1"] = {
                "id": "prov-1", "name": "directory", "providerId": "ldap",
                "providerType": "org.keycloak.storage.UserStorageProvider", "parentId": "realm-1",
                "config": {"connectionUrl": ["ldap://dc1.mockad.test:389"], "bindDn": ["svc-keycloak@mockad.test"],
                           "usersDn": ["OU=Training,DC=mockad,DC=test"], "enabled": ["true"],
                           "bindCredential": [SECRET_VALUE]}}
            self.components["map-1"] = {"id": "map-1", "name": "groups", "providerId": "group-ldap-mapper",
                                        "parentId": "prov-1",
                                        "config": {"groups.dn": ["OU=Training,DC=mockad,DC=test"]}}

    # connection
    def test_ldap(self, action, config):
        self.calls.append(("test", action, dict(config)))
        return self.codes.get(action, "")

    def realm_id(self):
        return "realm-1"

    def providers(self):
        return [c for c in self.components.values() if c.get("providerId") == "ldap"]

    def component(self, cid):
        return self.components.get(cid)

    def update_component(self, rep):
        self.calls.append(("update", rep["id"], rep["config"].get("bindCredential")))
        self.components[rep["id"]] = rep

    def create_component(self, rep):
        cid = f"new-{len(self.components)}"
        self.components[cid] = {**rep, "id": cid}
        self.calls.append(("create", cid, rep.get("providerId")))
        return cid

    def group_mapper(self, parent):
        for c in self.components.values():
            if c.get("parentId") == parent and c.get("providerId") == "group-ldap-mapper":
                return c
        return None

    def _provider_base(self):
        provider = self.providers()[0] if self.providers() else None
        return provider["config"]["usersDn"][0] if provider else ""

    def sync_people(self, cid, full=True):
        self.calls.append(("sync", cid))
        return {"added": 0, "updated": len(self.people), "failed": 0}

    def sync_groups(self, cid, mid):
        self.calls.append(("sync-groups", cid, mid))
        return {}

    def count_people(self, cid):
        return len(self.people) if self._provider_base() in self.base_people else 0

    def groups(self):
        names = sorted({g for gs in self.people.values() for g in gs})
        return [{"id": f"g-{n}", "name": n, "path": f"/{n}"} for n in names]

    def group_members(self, gid):
        name = gid[2:]
        return [u for u, gs in self.people.items() if name in gs]

    def find_person(self, username):
        if username.lower() in self.people:
            first, last = username.split(".")
            return {"id": f"u-{username.lower()}", "username": username.lower(), "firstName": first.title(),
                    "lastName": last.title(), "enabled": True}
        return None

    def person_groups(self, uid):
        return list(self.people[uid[2:]])

    def set_client_enabled(self, client_id, on):
        self.client_enabled = bool(on)

    def ensure_groups_claim(self, client_id):
        return False


def load_live_mappings():
    for name, tier, sup, coord in LIVE_MAPPINGS:
        GroupMapping.objects.create(external_group=name, tier=tier, is_supervisor=sup, is_coordinator=coord)


class DataDirMixin:
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        patcher = override_settings(DATA_DIR=self.tmp)
        patcher.enable()
        self.addCleanup(patcher.disable)
        self.addCleanup(shutil.rmtree, self.tmp, True)


# --------------------------------------------------------------------------- rules


class MappingRuleTests(TestCase):
    def test_round_trip_keeps_the_mappings_in_use(self):
        load_live_mappings()
        draft = svc.mapping_from_rows(GroupMapping.objects.all())
        self.assertEqual(draft["supervisor"], ["trn-supervisors"])
        self.assertEqual(draft["super_admin"], ["trn-super-admins"])
        rows = {r["external_group"]: r for r in svc.rows_from_mapping(draft)}
        self.assertEqual(rows["trn-supervisors"], {"external_group": "trn-supervisors", "tier": "instructor",
                                                   "is_supervisor": True, "is_coordinator": False})
        self.assertEqual(len(rows), 5)
        self.assertEqual({(r["external_group"], r["tier"], r["is_supervisor"], r["is_coordinator"])
                          for r in rows.values()}, set(LIVE_MAPPINGS))

    def test_highest_role_wins_and_flags_only_for_instructors(self):
        rows = svc.rows_from_mapping({"student": ["g1"], "instructor": [], "supervisor": ["g1", "g2"],
                                      "coordinator": [], "super_admin": ["g2"]})
        by = {r["external_group"]: r for r in rows}
        self.assertEqual(by["g1"]["tier"], "instructor")
        self.assertTrue(by["g1"]["is_supervisor"])
        self.assertEqual(by["g2"]["tier"], "super_admin")
        self.assertFalse(by["g2"]["is_supervisor"])

    def test_resolve_matches_like_sign_on(self):
        rows = svc.rows_from_mapping({"student": [], "instructor": ["Trn-Instructors"], "supervisor": [],
                                      "coordinator": ["trn-coordinators"], "super_admin": []})
        access, matched = svc.resolve(rows, ["/trn-instructors", "TRN-COORDINATORS"])
        self.assertEqual(access, ("instructor", False, True))
        self.assertEqual(len(matched), 2)
        self.assertEqual(svc.resolve(rows, ["other"]), (None, []))

    def test_plain_words_for_server_codes(self):
        self.assertIn("not known", svc.plain_problem("UnknownHost"))
        self.assertIn("CA certificate", svc.plain_problem("SSLHandshakeFailed"))
        self.assertIn("password is wrong", svc.plain_problem("AuthenticationFailure"))
        self.assertIn("Cannot reach", svc.plain_problem("SocketReset"))
        self.assertIn("Cannot reach", svc.plain_problem(""))


class ConnectFormTests(TestCase):
    def data(self, **more):
        return {"connection_url": "ldaps://dc1.example.org:636", "domain": "example.org",
                "bind_account": "svc-training", "users_dn": "", "groups_dn": "OU=Groups,DC=example,DC=org", **more}

    def test_ldaps_completes_account_and_base(self):
        form = ConnectForm(self.data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["bind_dn"], "svc-training@example.org")
        self.assertEqual(form.cleaned_data["users_dn"], "DC=example,DC=org")

    def test_plain_ldap_needs_the_warning_tick(self):
        form = ConnectForm(self.data(connection_url="ldap://dc1.example.org"))
        self.assertFalse(form.is_valid())
        self.assertIn("allow_plain", form.errors)
        self.assertTrue(ConnectForm(self.data(connection_url="ldap://dc1.example.org", allow_plain="on")).is_valid())

    def test_other_schemes_refused(self):
        for bad in ("https://dc1.example.org", "dc1.example.org", "ldaps://", "ldaps://dc1:port"):
            self.assertFalse(ConnectForm(self.data(connection_url=bad)).is_valid(), bad)

    def test_password_is_never_rendered_back(self):
        form = ConnectForm(self.data(password=SECRET), password_known=True)
        form.is_valid()
        self.assertNotIn(SECRET, str(form["password"]))
        self.assertIn("Set.", form.fields["password"].help_text)


# --------------------------------------------------------------------------- service with a stand-in server


@all_features
class ConnectionTests(DataDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user("root", tier="super_admin")
        self.server = FakeServer()
        self.obj = DirectorySignOn.get()
        svc.adopt_live(self.obj, self.server)

    def test_adopts_the_installed_connection(self):
        self.assertEqual(self.obj.connection_url, "ldap://dc1.mockad.test:389")
        self.assertEqual(self.obj.domain, "mockad.test")
        self.assertEqual(self.obj.component_id, "prov-1")
        self.assertEqual(self.obj.state, "")

    def test_reports_each_problem_in_plain_words(self):
        self.server.codes = {"testConnection": "SSLHandshakeFailed"}
        result = svc.test_connection(self.server, self.obj)
        self.assertTrue(result["reached"])
        self.assertIn("certificate is not trusted", result["problem"])
        self.server.codes = {"testConnection": "UnknownHost"}
        self.assertFalse(svc.test_connection(self.server, self.obj)["reached"])
        self.server.codes = {"testAuthentication": "AuthenticationFailure"}
        result = svc.test_connection(self.server, self.obj, "wrong")
        self.assertTrue(result["reached"])
        self.assertFalse(result["signed_in"])
        self.assertIn("refused the service account", result["problem"])

    def test_success_counts_people_and_groups(self):
        result = svc.test_connection(self.server, self.obj)
        self.assertTrue(result["signed_in"])
        self.assertEqual((result["people"], result["groups"]), (7, 6))
        # The stored password is used through the server's own record; none travels.
        auth = [c for c in self.server.calls if c[:2] == ("test", "testAuthentication")][0][2]
        self.assertEqual(auth["bindCredential"], SECRET_VALUE)
        self.assertEqual(auth["componentId"], "prov-1")

    def test_new_bases_are_counted_on_save(self):
        self.obj.users_dn = "OU=Other,DC=mockad,DC=test"
        result = svc.test_connection(self.server, self.obj)
        self.assertIsNone(result["people"])
        self.assertIn("counted when you save", result["note"])

    def test_save_hands_the_password_over_and_forgets_it(self):
        svc.remember_password(self.obj, SECRET)
        outcome = svc.save_connection(self.server, self.obj, "", self.admin)
        self.assertTrue(outcome.ok, outcome.message)
        self.assertEqual(outcome.details["people"], 7)
        self.assertIn(("update", "prov-1", [SECRET]), self.server.calls)
        self.assertFalse(secret_store.has("bind_password"))
        event = AuditEvent.objects.get(action="directory_sign_on.connection_saved")
        self.assertEqual(event.after["service_password"], "changed")
        self.assertNotIn(SECRET, str(event.after) + event.summary)

    def test_stored_password_is_never_sent_to_a_new_address(self):
        """R2-03: the password the sign-on server holds, or one typed for another address, is used only
        for the address and account it was given for."""
        self.obj.connection_url = "ldap://somewhere-else.test:389"
        self.server.calls.clear()
        result = svc.test_connection(self.server, self.obj)
        self.assertEqual(result["problem"], svc.NEEDS_PASSWORD)
        self.assertFalse([c for c in self.server.calls if c[:2] == ("test", "testAuthentication")])
        outcome = svc.save_connection(self.server, self.obj, "", self.admin)
        self.assertFalse(outcome.ok)
        self.assertFalse([c for c in self.server.calls if c[0] == "update"])
        # A password typed for the old address stays with the old address.
        self.obj.connection_url = "ldap://dc1.mockad.test:389"
        svc.remember_password(self.obj, SECRET)
        self.obj.connection_url = "ldap://somewhere-else.test:389"
        self.server.calls.clear()
        self.assertEqual(svc.test_connection(self.server, self.obj)["problem"], svc.NEEDS_PASSWORD)
        self.assertNotIn(SECRET, str(self.server.calls))
        # The same goes for another service account at the same address.
        self.obj.connection_url, self.obj.bind_dn = "ldap://dc1.mockad.test:389", "someone-else@mockad.test"
        self.server.calls.clear()
        self.assertEqual(svc.test_connection(self.server, self.obj)["problem"], svc.NEEDS_PASSWORD)
        self.assertNotIn(SECRET, str(self.server.calls))
        # Typed now, for the new address: used.
        self.obj.connection_url, self.obj.bind_dn = "ldap://somewhere-else.test:389", "svc-keycloak@mockad.test"
        svc.test_connection(self.server, self.obj, "typed-now")
        self.assertTrue([c for c in self.server.calls if c[:2] == ("test", "testAuthentication")
                         and c[2].get("bindCredential") == "typed-now" and "componentId" not in c[2]])

    def test_a_base_that_finds_nobody_is_put_back(self):
        self.obj.users_dn = "OU=Nowhere,DC=mockad,DC=test"
        outcome = svc.save_connection(self.server, self.obj, "", self.admin)
        self.assertFalse(outcome.ok)
        self.assertIn("put back", outcome.message)
        self.assertEqual(self.server.components["prov-1"]["config"]["usersDn"], ["OU=Training,DC=mockad,DC=test"])
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.users_dn, "OU=Training,DC=mockad,DC=test")

    def test_creates_the_connection_when_none_exists(self):
        server = FakeServer(with_provider=False)
        obj = DirectorySignOn.get()
        obj.component_id = ""
        obj.users_dn = "OU=Training,DC=mockad,DC=test"
        server.base_people = {"OU=Training,DC=mockad,DC=test"}
        outcome = svc.save_connection(server, obj, SECRET, self.admin)
        self.assertTrue(outcome.ok, outcome.message)
        created = [c for c in server.calls if c[0] == "create"]
        self.assertEqual(created[0][2], "ldap")
        self.assertIn("group-ldap-mapper", [c[2] for c in created])
        provider = server.providers()[0]
        self.assertEqual(provider["config"]["editMode"], ["READ_ONLY"])
        self.assertEqual(obj.component_id, provider["id"])

    def test_ca_certificate_saved_publicly_readable_and_checked(self):
        bad = svc.save_ca(b"not a certificate", self.admin)
        self.assertFalse(bad.ok)
        outcome = svc.save_ca(make_ca_pem(), self.admin)
        self.assertTrue(outcome.ok, outcome.message)
        self.assertIn("CN=Example Directory CA", outcome.details["subject"])
        self.assertEqual(svc.saved_ca()["fingerprint"], outcome.details["fingerprint"])
        self.assertTrue(AuditEvent.objects.filter(action="directory_sign_on.certificate_added").exists())


def make_ca_pem():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Example Directory CA")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


@all_features
class SecretStoreTests(DataDirMixin, TestCase):
    def test_owner_only_file_outside_the_database(self):
        secret_store.put("bind_password", SECRET)
        path = os.path.join(self.tmp, "directory", "private", "secrets.json")
        self.assertTrue(os.path.exists(path))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(secret_store.get("bind_password"), SECRET)
        secret_store.forget("bind_password")
        self.assertFalse(secret_store.has("bind_password"))


@all_features
class GroupsAndTryTests(DataDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        load_live_mappings()
        self.admin = make_user("root", tier="super_admin")
        self.server = FakeServer()
        self.obj = DirectorySignOn.get()
        svc.adopt_live(self.obj, self.server)

    def test_lists_groups_with_member_counts_and_search(self):
        rows, shown = svc.directory_groups(self.server, self.obj, "batch")
        self.assertEqual(len(rows), 6)
        self.assertEqual([(g["name"], g["count"], g["levels"]) for g in shown], [("trn-batch-a", 2, ["student"])])
        counts = svc.level_people(self.server, self.obj)
        self.assertEqual(counts["student"], 2)
        self.assertEqual(counts["instructor"], 3)  # everyone in trn-instructors
        self.assertEqual(counts["supervisor"], 1)

    def test_super_admin_needs_its_own_tick(self):
        draft = self.obj.mapping()
        draft["super_admin"] = ["trn-super-admins", "trn-admins"]
        outcome = svc.save_draft(self.obj, draft, False, self.admin)
        self.assertFalse(outcome.ok)
        self.assertIn("trn-admins", outcome.message)
        self.assertNotIn("trn-admins", DirectorySignOn.get().mapping()["super_admin"])
        self.assertTrue(svc.save_draft(self.obj, draft, True, self.admin).ok)
        self.assertTrue(DirectorySignOn.get().draft_admin_confirmed)

    def test_try_explains_the_role(self):
        result = svc.try_person(self.server, self.obj, "Instructor.Two")
        self.assertTrue(result["found"])
        self.assertIn("Supervisor", result["role"])
        self.assertEqual({w["group"] for w in result["why"]}, {"trn-instructors", "trn-supervisors"})
        self.assertTrue(result["same"])
        self.assertFalse(svc.try_person(self.server, self.obj, "nobody.here")["found"])
        self.assertFalse(svc.try_person(self.server, self.obj, "admin.one")["has_role"])

    def test_preview_counts_people_who_change(self):
        draft = self.obj.mapping()
        draft["instructor"] = []
        draft["student"] = ["trn-batch-a", "trn-instructors"]
        svc.save_draft(self.obj, draft, False, self.admin)
        shown = svc.preview(self.server, self.obj)
        # instructor.one drops to student; instructor.two and coordinator.one keep instructor through their flags.
        self.assertEqual(shown["count"], 1)
        self.assertEqual(shown["changes"][0]["username"], "instructor.one")
        self.assertEqual(shown["rows_changed"], 1)


@all_features
class OnOffSyncTests(DataDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user("root", tier="super_admin")
        self.server = FakeServer()
        self.obj = DirectorySignOn.get()
        svc.adopt_live(self.obj, self.server)

    def draft_like_live(self):
        mapping = {"student": ["trn-batch-a"], "instructor": ["trn-instructors"], "supervisor": ["trn-supervisors"],
                   "coordinator": ["trn-coordinators"], "super_admin": ["trn-super-admins"]}
        self.assertTrue(svc.save_draft(self.obj, mapping, True, self.admin).ok)

    def test_turn_on_writes_mappings_with_audit(self):
        self.draft_like_live()
        outcome = svc.turn_on(self.server, self.obj, self.admin)
        self.assertTrue(outcome.ok, outcome.message)
        self.assertEqual(GroupMapping.objects.count(), 5)
        self.assertEqual(AuditEvent.objects.filter(action="groupmapping.create").count(), 5)
        self.assertTrue(AuditEvent.objects.filter(action="directory_sign_on.turned_on").exists())
        self.assertEqual(DirectorySignOn.get().state, "on")
        self.assertTrue(self.server.client_enabled)
        self.assertTrue(DirectorySignOn.get().last_sync_ok)

    def test_turn_on_refuses_without_groups(self):
        svc.save_draft(self.obj, {}, False, self.admin)
        outcome = svc.turn_on(self.server, self.obj, self.admin)
        self.assertFalse(outcome.ok)
        self.assertIn("at least one group", outcome.message)

    def test_apply_changes_needs_the_super_admin_tick_too(self):
        """R2-07: a draft that newly gives Super Admin is applied only with its own tick, also when
        sign-on is already on (the tick of an earlier draft does not carry over)."""
        self.draft_like_live()
        svc.turn_on(self.server, self.obj, self.admin)
        draft = self.obj.mapping()
        draft["super_admin"] = draft["super_admin"] + ["trn-admins"]
        self.obj.draft_mapping = draft          # as if the draft was changed without the tick
        self.obj.draft_admin_confirmed = False
        self.obj.save()
        outcome = svc.apply_changes(self.server, self.obj, self.admin)
        self.assertFalse(outcome.ok)
        self.assertFalse(GroupMapping.objects.filter(external_group__iexact="trn-admins").exists())

    def test_apply_changes_rewrites_only_what_differs(self):
        self.draft_like_live()
        svc.turn_on(self.server, self.obj, self.admin)
        draft = self.obj.mapping()
        draft["coordinator"] = []
        svc.save_draft(self.obj, draft, False, self.admin)
        svc.apply_changes(self.server, self.obj, self.admin)
        self.assertFalse(GroupMapping.objects.filter(external_group="trn-coordinators").exists())
        self.assertEqual(AuditEvent.objects.filter(action="groupmapping.delete").count(), 1)
        event = AuditEvent.objects.get(action="directory_sign_on.mappings_applied")
        self.assertEqual(event.after["people_changing"], 1)

    def test_turn_off_needs_a_local_super_admin_and_ends_directory_sessions(self):
        self.draft_like_live()
        svc.turn_on(self.server, self.obj, self.admin)
        self.admin.set_unusable_password()
        self.admin.save()
        self.assertFalse(svc.turn_off(self.server, self.obj, self.admin).ok)
        self.admin.set_password(PASSWORD)
        self.admin.save()
        person = User.objects.create(username="student.one", tier="student", source=User.Source.SSO)
        browser = Client()
        sso_login(browser, person, ["trn-batch-a"])
        local = Client()
        local.force_login(self.admin)
        self.assertEqual(Session.objects.count(), 2)
        outcome = svc.turn_off(self.server, self.obj, self.admin)
        self.assertTrue(outcome.ok, outcome.message)
        self.assertEqual(Session.objects.count(), 1)
        self.assertFalse(self.server.client_enabled)
        self.assertEqual(DirectorySignOn.get().state, "off")
        self.assertFalse(svc.sign_on_offered())
        self.assertEqual(GroupMapping.objects.count(), 5)  # kept for later

    def test_sync_brings_stored_roles_in_line(self):
        load_live_mappings()
        coordinator = User.objects.create(username="coordinator.one", tier="student", source=User.Source.SSO)
        left = User.objects.create(username="gone.person", tier="instructor", source=User.Source.SSO)
        local = make_user("local.instructor")
        outcome = svc.sync_now(self.server, self.obj, self.admin)
        self.assertTrue(outcome.ok, outcome.message)
        coordinator.refresh_from_db()
        left.refresh_from_db()
        local.refresh_from_db()
        self.assertEqual((coordinator.tier, coordinator.is_coordinator), ("instructor", True))
        self.assertEqual(left.tier, "")
        self.assertEqual(local.tier, "instructor")
        obj = DirectorySignOn.get()
        self.assertEqual((obj.last_sync_people, obj.last_sync_groups, obj.last_sync_roles_changed), (7, 6, 2))
        self.assertEqual(AuditEvent.objects.filter(action="user.role_change").count(), 2)

    def test_sync_failure_is_recorded_in_plain_words(self):
        failing = FakeServer()
        failing.sync_people = mock.Mock(side_effect=SignOnServerError("The sign-on server does not answer."))
        outcome = svc.sync_now(failing, self.obj, None, how="Nightly")
        self.assertFalse(outcome.ok)
        obj = DirectorySignOn.get()
        self.assertFalse(obj.last_sync_ok)
        self.assertIn("does not answer", obj.last_sync_error)

    def test_nightly_runs_once_a_night(self):
        night = timezone.make_aware(datetime.datetime(2026, 12, 12, 2, 0))
        day = timezone.make_aware(datetime.datetime(2026, 12, 12, 14, 0))
        self.assertTrue(jobs.is_due(self.obj, night))
        self.assertFalse(jobs.is_due(self.obj, day))
        self.obj.last_sync_at = night - datetime.timedelta(hours=1)
        self.assertFalse(jobs.is_due(self.obj, night))
        self.obj.last_sync_at = night - datetime.timedelta(days=3)
        self.assertTrue(jobs.is_due(self.obj, day))
        with mock.patch("directory.service.server", return_value=self.server):
            self.obj.last_sync_at = None
            self.obj.save()
            self.assertIn("Synced", jobs.nightly_sync(now=night))
            self.assertEqual(jobs.nightly_sync(now=night), "")


# --------------------------------------------------------------------------- pages


@all_features
@override_settings(ROOT_URLCONF=__name__)
class PageTests(DataDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        load_live_mappings()
        self.admin = make_user("root", tier="super_admin")
        self.client.force_login(self.admin)
        self.server = FakeServer()
        patcher = mock.patch("directory.service.server", return_value=self.server)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_super_admin(self):
        for user in (make_user("teach"), make_user("learn", tier="student")):
            browser = Client()
            browser.force_login(user)
            self.assertEqual(browser.get(reverse("ops:directory_step", args=[1])).status_code, 403)

    def test_admin_index_and_health_show_it(self):
        self.assertContains(self.client.get(reverse("ops:index")), "Directory sign-on")
        page = self.client.get(reverse("ops:health"))
        self.assertContains(page, "Directory sign-on")
        self.assertContains(page, reverse("ops:directory_sync"))

    def test_step_one_test_and_save(self):
        page = self.client.get(reverse("ops:directory"))
        self.assertContains(page, "ldap://dc1.mockad.test:389")
        self.assertContains(page, "Set. Leave blank to keep it")
        data = {"connection_url": "ldap://dc1.mockad.test:389", "domain": "mockad.test", "bind_account": "svc-keycloak",
                "password": SECRET, "users_dn": "OU=Training,DC=mockad,DC=test",
                "groups_dn": "OU=Training,DC=mockad,DC=test", "allow_plain": "on", "action": "test"}
        response = self.client.post(reverse("ops:directory_step", args=[1]), data)
        self.assertEqual(response.status_code, 302)
        page = self.client.get(reverse("ops:directory_step", args=[1]))
        self.assertContains(page, "7 people and 6 groups")
        self.assertNotContains(page, SECRET)
        response = self.client.post(reverse("ops:directory_step", args=[1]), {**data, "action": "save"})
        self.assertRedirects(response, reverse("ops:directory_step", args=[2]), fetch_redirect_response=False)
        for event in AuditEvent.objects.all():
            self.assertNotIn(SECRET, str(event.before) + str(event.after) + event.summary)
        self.assertNotIn(SECRET, str(DirectorySignOn.objects.values().get()))

    def test_changing_the_connection_in_use_needs_a_tick(self):
        data = {"connection_url": "ldap://dc2.mockad.test:389", "domain": "mockad.test", "bind_account": "svc-keycloak",
                "users_dn": "OU=Training,DC=mockad,DC=test", "groups_dn": "OU=Training,DC=mockad,DC=test",
                "allow_plain": "on", "action": "save"}
        page = self.client.post(reverse("ops:directory_step", args=[1]), data)
        self.assertContains(page, "Tick this to change the directory")
        self.assertEqual(self.server.components["prov-1"]["config"]["connectionUrl"], ["ldap://dc1.mockad.test:389"])

    def test_step_two_save_choices(self):
        page = self.client.get(reverse("ops:directory_step", args=[2]) + "?q=trn-")
        self.assertContains(page, 'value="student|trn-batch-a" checked')
        picks = ["student|trn-batch-a", "instructor|trn-instructors", "supervisor|trn-supervisors",
                 "super_admin|trn-super-admins"]
        response = self.client.post(reverse("ops:directory_step", args=[2]), {"pick": picks, "next": "1"})
        self.assertRedirects(response, reverse("ops:directory_step", args=[3]), fetch_redirect_response=False)
        self.assertEqual(DirectorySignOn.get().mapping()["coordinator"], [])

    def test_step_three_and_four(self):
        page = self.client.post(reverse("ops:directory_step", args=[3]), {"username": "student.one"})
        self.assertContains(page, "would sign in as")
        self.assertContains(page, "trn-batch-a gives")
        page = self.client.get(reverse("ops:directory_step", args=[4]))
        self.assertContains(page, "Turn off sign-on")
        self.assertContains(page, "Sync now")
        response = self.client.post(reverse("ops:directory_step", args=[4]), {"action": "sync"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(DirectorySignOn.get().last_sync_ok)

    @needs_sign_on_loaded
    def test_landing_follows_on_and_off(self):
        with override_settings(**sign_on_settings(), ROOT_URLCONF=__name__):
            landing = Client().get(reverse("login"))
            self.assertContains(landing, "Sign in with your organisation account")
            obj = DirectorySignOn.get()
            obj.state = DirectorySignOn.State.OFF
            obj.save()
            landing = Client().get(reverse("login"))
            self.assertNotContains(landing, "Sign in with your organisation account")
            self.assertNotContains(landing, "Back to single sign-on")
            self.assertContains(landing, 'name="password"')

    def test_server_trouble_is_shown_not_raised(self):
        self.server.providers = mock.Mock(side_effect=SignOnServerError("The sign-on server does not answer on the "
                                                                        "internal network."))
        page = self.client.get(reverse("ops:directory_step", args=[1]))
        self.assertContains(page, "does not answer")


@no_features
class StandaloneTests(TestCase):
    def test_nothing_there(self):
        admin = make_user("root", tier="super_admin")
        self.client.force_login(admin)
        for n in (1, 2, 3, 4):
            self.assertEqual(self.client.get(reverse("ops:directory_step", args=[n])).status_code, 404)
        self.assertEqual(self.client.get(reverse("ops:directory")).status_code, 404)
        self.assertEqual(self.client.post(reverse("ops:directory_sync")).status_code, 404)
        self.assertNotContains(self.client.get(reverse("ops:index")), "Directory sign-on")
        self.assertNotContains(self.client.get(reverse("ops:health")), "Directory")
        self.assertEqual(jobs.nightly_sync(), "")
        self.assertFalse(svc.sign_on_offered())


# --------------------------------------------------------------------------- the HTTP client


class Response:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.content = b"x" if body is not None else b""

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class FakeSession:
    def __init__(self, answers):
        self.answers = answers
        self.sent = []

    def post(self, url, data=None, timeout=None):
        self.sent.append(("POST", url, data))
        return Response(200, {"access_token": "tok"})

    def request(self, method, url, json=None, params=None, timeout=None, headers=None):
        self.sent.append((method, url, json, params, headers))
        for key, answer in self.answers.items():
            if key in url:
                return answer
        return Response(404)


class HttpClientTests(TestCase):
    def client_with(self, answers):
        session = FakeSession(answers)
        return SignOnServer(base="http://sso:8080", realm="training", client_id="c", secret="x", session=session), session

    def test_test_ldap_returns_the_server_code(self):
        server, session = self.client_with({"testLDAPConnection": Response(400, {"errorMessage": "UnknownHost"})})
        self.assertEqual(server.test_ldap("testConnection", {"connectionUrl": "ldaps://x"}), "UnknownHost")
        self.assertEqual(session.sent[0][1], "http://sso:8080/realms/training/protocol/openid-connect/token")
        self.assertEqual(session.sent[1][4]["Authorization"], "Bearer tok")
        server, _ = self.client_with({"testLDAPConnection": Response(204)})
        self.assertEqual(server.test_ldap("testConnection", {}), "")

    def test_refusals_are_plain_and_secret_free(self):
        server, _ = self.client_with({"/groups": Response(403, {"error": "forbidden"})})
        with self.assertRaises(SignOnServerError) as caught:
            server.groups()
        self.assertIn("no permission", str(caught.exception))
        self.assertNotIn("tok", str(caught.exception))

    def test_unconfigured_says_what_to_do(self):
        server = SignOnServer(base="http://sso:8080", realm="training", client_id="c", secret="")
        self.assertFalse(server.configured)
        with self.assertRaises(SignOnServerError) as caught:
            server.groups()
        self.assertIn("directory_setup", str(caught.exception))

    def test_members_and_people_are_paged(self):
        page = [{"username": f"u{i}", "federationLink": "p"} for i in range(500)]
        server, session = self.client_with({"/members": Response(200, page), "/users": Response(200, page[:3])})
        self.assertEqual(len(server.group_members("g", cap=1000)), 1000)
        self.assertEqual(server.count_people("p"), 3)

    def test_client_switch(self):
        server, session = self.client_with({"/clients": Response(200, [{"id": "abc", "clientId": "training-app",
                                                                         "enabled": True}])})
        server.set_client_enabled("training-app", False)
        put = [s for s in session.sent if s[0] == "PUT"][0]
        self.assertFalse(put[2]["enabled"])


class SetupCommandTests(DataDirMixin, TestCase):
    """directory_setup: makes the app's own client, asks for admin-API tokens, keeps the secret private."""

    class Session:
        def __init__(self):
            self.sent = []

        def post(self, url, data=None, timeout=None):
            self.sent.append(("POST", url))
            return Response(200, {"access_token": "admin-token"})

        def request(self, method, url, headers=None, timeout=None, json=None, params=None):
            self.sent.append((method, url))
            path = url.split("/admin/realms/training", 1)[1]
            if path == "/client-scopes":
                return Response(200, [{"id": "s1", "name": "kc-admin-api"}, {"id": "s2", "name": "profile"}])
            if path == "/clients" and method == "GET":
                if params and params.get("clientId") == "realm-management":
                    return Response(200, [{"id": "rm"}])
                return Response(200, [{"id": "c1", "clientId": params.get("clientId")}])
            if path.endswith("/service-account-user"):
                return Response(200, {"id": "u1"})
            if "/roles/" in path:
                return Response(200, {"id": "r-" + path.rsplit("/", 1)[1], "name": path.rsplit("/", 1)[1]})
            if path.endswith("/client-secret"):
                return Response(200, {"value": "s3cret-value"})
            return Response(204)

    @all_features
    @override_settings(OIDC_OP_TOKEN_ENDPOINT="http://sso:8080/realms/training/protocol/openid-connect/token")
    def test_setup_adds_admin_scope_and_stores_secret_quietly(self):
        from io import StringIO

        from django.core.management import call_command
        session = self.Session()
        out = StringIO()
        with mock.patch.dict(os.environ, {"KC_ADMIN_USER": "a", "KC_ADMIN_PASSWORD": "b"}), \
                mock.patch("requests.Session", return_value=session):
            call_command("directory_setup", stdout=out)
        self.assertIn(("PUT", "http://sso:8080/admin/realms/training/clients/c1/default-client-scopes/s1"),
                      session.sent)
        self.assertEqual(secret_store.get("admin_client_secret"), "s3cret-value")
        self.assertNotIn("s3cret-value", out.getvalue())
