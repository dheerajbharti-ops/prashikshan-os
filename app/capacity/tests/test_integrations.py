"""Chat and vault set-up for each batch (full edition): the vault's client-side encryption, the
two clients against stand-in servers, the sync rules, the commands and the Onboarding page.
Nothing here reaches a network: every outside system is a stand-in."""
import datetime
import io
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from accounts.testing import all_features, enrol_live, make_user, no_features, with_features
from capacity.integrations import bwcrypto as bw
from capacity.integrations import setup as setup_mod
from capacity.integrations import sync
from capacity.integrations.chat import ChatClient, ChatError
from capacity.integrations.vault import (ACCEPTED, ADMIN, CONFIRMED, INVITED, OWNER, USER, VaultClient,
                                         VaultError)
from capacity.models import Batch, Enrollment, ServiceSync
from courses.models import Course, CourseVersion
from org.models import SiteSettings

FAST = mock.patch.object(bw, "DEFAULT_ITERATIONS", 1000)


# --- encryption -------------------------------------------------------------------------------


class CryptoTests(TestCase):
    def test_symmetric_round_trip_and_tamper_check(self):
        key = bw.SymmetricKey.generate()
        text = bw.encrypt(key, "Batch A-01")
        self.assertTrue(text.startswith("2."))
        self.assertEqual(bw.decrypt_text(key, text), "Batch A-01")
        iv, body, mac = text[2:].split("|")
        with self.assertRaises(bw.CryptoError):
            bw.decrypt(key, f"2.{iv}|{body}|{bw.b64(b'x' * 32)}")
        with self.assertRaises(bw.CryptoError):
            bw.decrypt(bw.SymmetricKey.generate(), text)
        with self.assertRaises(bw.CryptoError):
            bw.decrypt(key, "not encrypted")

    def test_keys_from_the_password_are_stable_and_case_blind_on_email(self):
        one = bw.master_key("pass phrase", "Person@Example.test", 1000)
        self.assertEqual(one, bw.master_key("pass phrase", "person@example.test ", 1000))
        self.assertNotEqual(one, bw.master_key("pass phrase", "person@example.test", 1001))
        self.assertEqual(bw.password_hash(one, "pass phrase"), bw.password_hash(one, "pass phrase"))
        stretched = bw.stretch(one)
        self.assertEqual(len(stretched.raw), 64)
        self.assertNotEqual(stretched.enc, stretched.mac)

    def test_rsa_hand_over_of_an_organisation_key(self):
        private, public_b64, private_der = bw.new_key_pair()
        org_key = bw.SymmetricKey.generate()
        sealed = bw.rsa_encrypt(public_b64, org_key.raw)
        self.assertTrue(sealed.startswith("4."))
        self.assertEqual(bw.rsa_decrypt(bw.load_private_key(private_der), sealed), org_key.raw)
        with self.assertRaises(bw.CryptoError):
            bw.rsa_decrypt(private, "9.abc")


# --- a stand-in vault server ---------------------------------------------------------------------


class Response:
    def __init__(self, status, body=None, text=None, cookies=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else (json.dumps(body) if body is not None else "")
        self.content = self.text.encode()
        self.cookies = cookies or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeVaultServer:
    """Enough of the vault's interface for the app's own account: invite, register, sign in,
    organisations, members, collections."""

    ADMIN_TOKEN = "admin-token-for-tests"

    def __init__(self):
        self.invited, self.account, self.orgs, self.members, self.collections = set(), None, [], [], []
        self.calls = []

    def request(self, method, url, json=None, data=None, headers=None, timeout=None, allow_redirects=None):
        path = url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        self.calls.append((method, path, headers or {}))
        if path == "/admin" and method == "POST":
            ok = data.get("token") == self.ADMIN_TOKEN
            return Response(200 if ok else 401, cookies={"VW_ADMIN": "c"} if ok else {})
        if path == "/admin/invite":
            self.invited.add(json["email"])
            return Response(200, {})
        if path == "/identity/accounts/register/send-verification-email":
            if json["email"] not in self.invited or self.account:
                return Response(400, {"message": "Registration not allowed or user already exists"})
            return Response(200, text='"token-123"')
        if path == "/identity/accounts/register/finish":
            assert json["emailVerificationToken"] == "token-123"
            self.account = json
            return Response(200, {})
        if path == "/identity/accounts/prelogin":
            return Response(200, {"kdf": 0, "kdfIterations": self.account["kdfIterations"] if self.account else 1000})
        if path == "/identity/connect/token":
            if not self.account or data["password"] != self.account["masterPasswordHash"]:
                return Response(400, {"error_description": "Username or password is incorrect. Try again"})
            return Response(200, {"access_token": "tok", "Key": self.account["userSymmetricKey"],
                                  "PrivateKey": self.account["userAsymmetricKeys"]["encryptedPrivateKey"]})
        if headers.get("Authorization") != "Bearer tok":
            return Response(401, {"message": "Unauthorized"})
        if path.startswith("/api/sync"):
            return Response(200, {"profile": {"organizations": [
                {"id": o["id"], "name": o["name"], "key": o["key"], "type": 0, "status": 2} for o in self.orgs]}})
        if path == "/api/organizations" and method == "POST":
            self.orgs.append({"id": f"org-{len(self.orgs) + 1}", **json})
            return Response(200, {"id": self.orgs[-1]["id"]})
        if path.startswith("/api/organizations/org-1/users/invite"):
            self.members.append({"id": f"m-{len(self.members) + 1}", "userId": "u", "email": json["emails"][0],
                                 "status": INVITED, "type": json["type"]})
            return Response(200, {})
        if path.startswith("/api/organizations/org-1/users"):
            return Response(200, {"data": self.members})
        if path == "/api/organizations/org-1/collections" and method == "POST":
            self.collections.append({"id": f"c-{len(self.collections) + 1}", **json})
            return Response(200, {"id": self.collections[-1]["id"]})
        if path == "/api/organizations/org-1/collections/details":
            return Response(200, {"data": self.collections})
        if path == "/api/organizations/org-1":
            return Response(200, {"name": self.orgs[0]["name"]})
        return Response(404, {"message": "not here"})


@FAST
class VaultClientTests(TestCase):
    def client_for(self, server, password="app-account-password"):
        return VaultClient("http://vault", "Vault-Sync@appliance.invalid", password, session=server)

    def test_register_sign_in_and_make_the_organisation(self):
        server = FakeVaultServer()
        client = self.client_for(server)
        self.assertTrue(client.register(FakeVaultServer.ADMIN_TOKEN))
        self.assertEqual(server.invited, {"vault-sync@appliance.invalid"})
        self.assertNotIn("app-account-password", json.dumps(server.account))  # only the hash leaves
        client.login()
        self.assertEqual(client.organisation(), (None, None))
        org_id, org_key = client.create_organisation("Institute of Cookery")
        self.assertEqual(org_id, "org-1")
        # The collection name and the organisation's private key are sealed with the new key.
        self.assertEqual(bw.decrypt_text(org_key, server.orgs[0]["collectionName"]), "Staff only")
        bw.load_private_key(bw.decrypt(org_key, server.orgs[0]["keys"]["encryptedPrivateKey"]))
        # A second sign-in finds the same organisation and opens the same key.
        again = self.client_for(server).login()
        self.assertEqual(again.organisation()[1].raw, org_key.raw)
        self.assertTrue(all(h.get("Bitwarden-Client-Version") for m, p, h in server.calls if p.startswith("/api/")))

    def test_wrong_password_and_refused_admin_token(self):
        server = FakeVaultServer()
        self.client_for(server).register(FakeVaultServer.ADMIN_TOKEN)
        with self.assertRaisesMessage(VaultError, "incorrect"):
            self.client_for(server, "another-password").login()
        with self.assertRaisesMessage(VaultError, "admin token"):
            VaultClient("http://vault", "other@appliance.invalid", "pw", session=server).register("wrong")

    def test_unreachable_vault_is_a_plain_message(self):
        import requests

        broken = mock.Mock()
        broken.request.side_effect = requests.ConnectionError("refused")
        with self.assertRaisesMessage(VaultError, "does not answer"):
            VaultClient("http://vault", "a@b.test", "pw", session=broken).login()

    def test_setup_makes_account_and_organisation_once(self):
        server = FakeVaultServer()
        first = setup_mod.setup_vault(FakeVaultServer.ADMIN_TOKEN, client=self.client_for(server))
        self.assertIn("account was made", first)
        self.assertIn("made", first)
        second = setup_mod.setup_vault("", client=self.client_for(server))
        self.assertIn("already there", second)
        self.assertEqual(len(server.orgs), 1)
        with self.assertRaisesMessage(VaultError, "no admin token"):
            setup_mod.setup_vault("", client=VaultClient("http://vault", "new@x.test", "pw", session=FakeVaultServer()))


# --- sync rules -----------------------------------------------------------------------------------


class FakeVault:
    """Stand-in for VaultClient at the level the sync uses."""

    email = "vault-sync@appliance.invalid"

    def __init__(self, members=None, collections=None, keys=None):
        self.org_key = bw.SymmetricKey.generate()
        self._members = members or []
        self._collections = collections or []
        self.keys = keys or {}
        self.saved, self.invited, self.confirmed, self.roles = [], [], [], []

    def login(self):
        return self

    def organisation(self):
        return "org", self.org_key

    def members(self, org_id):
        return [dict(m) for m in self._members]

    def collections(self, org_id, org_key):
        return [dict(c, users=list(c["users"])) for c in self._collections]

    def invite(self, org_id, email, role, collections):
        self.invited.append((email, role, list(collections)))
        self._members.append({"id": f"m-{email}", "userId": f"u-{email}", "email": email, "status": INVITED,
                              "type": role})

    def confirm(self, org_id, org_key, member):
        if not self.keys.get(member["userId"]):
            return False
        self.confirmed.append(member["email"])
        for m in self._members:
            if m["id"] == member["id"]:
                m["status"] = CONFIRMED
        return True

    def set_role(self, org_id, member_id, role, collections):
        self.roles.append((member_id, role))
        for m in self._members:
            if m["id"] == member_id:
                m["type"] = role

    def save_collection(self, org_id, org_key, name, external_id, users, collection_id=None):
        self.saved.append({"name": name, "external_id": external_id, "users": users, "id": collection_id})
        if collection_id:
            for c in self._collections:
                if c["id"] == collection_id:
                    c.update(name=name, users=users)
            return collection_id
        self._collections.append({"id": "col-1", "name": name, "external_id": external_id, "users": list(users)})
        return "col-1"


class FakeChat:
    configured = True

    def __init__(self, accounts=(), channel=None, members=()):
        self.accounts = {name: {"id": f"id-{name}", "username": name} for name in accounts}
        self.channel = channel
        self.members = set(members)
        self.created, self.added, self.removed, self.posted, self.teamed = [], [], [], [], []

    def team(self):
        return {"id": "team-1"}

    def me(self):
        return {"id": "bot"}

    def channel_by_id(self, channel_id):
        return self.channel if self.channel and self.channel["id"] == channel_id else None

    def channel_by_name(self, team_id, name):
        for channel in [self.channel, *getattr(self, "others", [])]:
            if channel and channel["name"] == name:
                return channel
        return None

    def create_private_channel(self, team_id, name, display, purpose=""):
        self.channel = {"id": f"ch-{len(self.created) + 1}", "name": name, "team_id": team_id, "type": "P",
                        "creator_id": "bot"}
        self.created.append(name)
        return self.channel

    def restore_channel(self, channel_id):
        self.channel["delete_at"] = 0

    def users_by_username(self, names):
        return {n.lower(): self.accounts[n.lower()] for n in names if n.lower() in self.accounts}

    def channel_member_ids(self, channel_id):
        return set(self.members)

    def channel_members(self, channel_id):
        admins = getattr(self, "admins", set())
        return {m: {"user_id": m, "scheme_admin": m in admins} for m in self.members}

    def set_channel_admin(self, channel_id, user_id, admin):
        self.admins = getattr(self, "admins", set())
        (self.admins.add if admin else self.admins.discard)(user_id)

    def ensure_team_member(self, team_id, user_id, roles=None):
        self.teamed.append(user_id)

    def add_to_channel(self, channel_id, user_id):
        self.added.append(user_id)
        self.members.add(user_id)

    def remove_from_channel(self, channel_id, user_id):
        self.removed.append(user_id)
        self.members.discard(user_id)
        getattr(self, "admins", set()).discard(user_id)

    def post(self, channel_id, message):
        self.posted.append(message)


class SyncBase(TestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.mkdtemp(prefix="pos-sync-")
        self.addCleanup(shutil.rmtree, tmp, True)
        override = override_settings(DATA_DIR=Path(tmp))
        override.enable()
        self.addCleanup(override.disable)

    @classmethod
    def setUpTestData(cls):
        course = Course.objects.create(code="SCI07", title="Cooking")
        version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        cls.lead = make_user("lead.one", source="sso", email="lead.one@dir.test", display_name="Lead One")
        today = timezone.localdate()
        cls.batch = Batch.objects.create(code="SCI07-A", course_version=version, senior_instructor=cls.lead,
                                         start_date=today, end_date=today + datetime.timedelta(days=30),
                                         status="live")
        cls.kiran = make_user("kiran", tier="student", source="sso", email="kiran@dir.test")
        cls.noemail = make_user("noemail", tier="student", source="sso")
        for username in ("kiran", "noemail", "never.here"):
            Enrollment.objects.create(batch=cls.batch, username=username, display_name=username.title(),
                                      status="active")
        Enrollment.objects.create(batch=cls.batch, username="gone", status="left")


@all_features
class ChatSyncTests(SyncBase):
    def test_channel_made_people_added_and_the_rest_pending(self):
        chat = FakeChat(accounts=["kiran", "lead.one"])
        record = sync.sync_chat(self.batch, chat)
        self.assertTrue(record.ok)
        self.assertEqual(chat.created, ["batch-sci07-a"])
        self.assertEqual(sorted(chat.added), ["id-kiran", "id-lead.one"])
        self.assertEqual(sorted(chat.teamed), ["id-kiran", "id-lead.one"])
        self.assertEqual(len(chat.posted), 1)
        self.assertEqual({p["username"]: p["reason"] for p in record.pending},
                         {"noemail": sync.REASONS["no_chat"], "never.here": sync.REASONS["no_chat"]})
        self.assertEqual(record.target_id, "ch-1")
        self.assertIn("1 of 3", record.message)
        # A second run adds nobody twice and posts no second welcome.
        again = sync.sync_chat(self.batch, chat)
        self.assertEqual(len(chat.added), 2)
        self.assertEqual(len(chat.posted), 1)
        self.assertTrue(again.ok)

    def test_course_leads_and_the_lead_instructor_run_the_channel_and_lose_it_when_removed(self):
        """channel administrators are the batch's course leads and its lead instructor;
        nobody else; a removed course lead is taken out at the next sync."""
        from capacity.models import CourseLead

        oic = make_user("oic.dir", source="sso", email="oic@dir.test")
        make_user("coord.dir", source="sso", email="coord@dir.test", is_coordinator=True)
        lead = CourseLead.objects.create(batch=self.batch, user=oic)
        chat = FakeChat(accounts=["kiran", "lead.one", "oic.dir", "coord.dir"])
        record = sync.sync_chat(self.batch, chat)
        self.assertEqual(chat.admins, {"id-lead.one", "id-oic.dir"})
        self.assertEqual(record.admins, ["lead.one", "oic.dir"])
        self.assertNotIn("id-coord.dir", chat.members)
        lead.delete()
        record = sync.sync_chat(self.batch, chat)
        self.assertEqual(chat.admins, {"id-lead.one"})
        self.assertNotIn("id-oic.dir", chat.members, "no longer course lead: out of the channel")
        self.assertEqual(record.admins, ["lead.one"])
        # The lead instructor changes: the old one stays a member only if still in the batch.
        self.batch.senior_instructor = None
        self.batch.save()
        sync.sync_chat(self.batch, chat)
        self.assertEqual(chat.admins, set())

    def test_people_who_left_are_taken_out_and_names_are_cleaned(self):
        self.batch.chat_channel = "Kitchen Crew A!"
        self.batch.save()
        chat = FakeChat(accounts=["kiran"])
        sync.sync_chat(self.batch, chat)
        self.assertEqual(chat.channel["name"], "kitchen-crew-a")
        Enrollment.objects.filter(username="kiran").update(status="left")
        sync.sync_chat(self.batch, chat)
        self.assertEqual(chat.removed, ["id-kiran"])

    def test_a_channel_someone_else_made_under_the_name_is_never_taken_over(self):
        """R2-04: anyone in the team can make a channel called like the next batch's; the app must not
        put the batch's people into it (its maker would read everything)."""
        for squat in ({"id": "evil-1", "name": "batch-sci07-a", "team_id": "team-1", "type": "O",
                       "creator_id": "someone"},
                      {"id": "evil-2", "name": "batch-sci07-a", "team_id": "team-1", "type": "P",
                       "creator_id": "someone"},
                      {"_forbidden": True, "name": "batch-sci07-a"}):
            ServiceSync.objects.all().delete()
            chat = FakeChat(accounts=["kiran"])
            chat.others = [squat]
            record = sync.sync_chat(self.batch, chat)
            self.assertTrue(record.ok, record.message)
            self.assertEqual(chat.created, [f"batch-sci07-a-b{self.batch.pk}"])
            self.assertNotEqual(record.target_id, squat.get("id"))
            self.assertEqual(record.target_id, chat.channel["id"])
        # The app's own channel, found by name (for example after its record was lost), is used.
        ServiceSync.objects.all().delete()
        chat = FakeChat(accounts=["kiran"], channel={"id": "mine", "name": "batch-sci07-a", "team_id": "team-1",
                                                     "type": "P", "creator_id": "bot"})
        record = sync.sync_chat(self.batch, chat)
        self.assertEqual((chat.created, record.target_id), ([], "mine"))
        # A recorded channel that is not (or no longer) the app's private channel is not used either.
        chat.channel["type"] = "O"
        chat.others = []
        record = sync.sync_chat(self.batch, chat)
        self.assertNotEqual(record.target_id, "mine")

    def test_problems_are_recorded_not_raised(self):
        chat = FakeChat()
        chat.team = mock.Mock(side_effect=ChatError("Chat does not answer on the internal network."))
        record = sync.sync_chat(self.batch, chat)
        self.assertFalse(record.ok)
        self.assertIn("does not answer", record.message)
        unconfigured = ChatClient(base_url="http://chat", token="", team="training")
        self.assertIn("no chat token", sync.sync_chat(self.batch, unconfigured).message)


@all_features
class VaultSyncTests(SyncBase):
    def test_collection_invites_confirms_and_pending_reasons(self):
        vault = FakeVault(keys={"u-kiran@dir.test": "pub"})
        session = sync.VaultSession(vault)
        record = sync.sync_vault(self.batch, session)
        self.assertTrue(record.ok, record.message)
        self.assertEqual(vault.saved[0]["external_id"], "batch-sci07-a")
        self.assertEqual(vault.saved[0]["name"], "Batch SCI07-A")
        invited = {email: access[0] for email, role, access in vault.invited}
        self.assertEqual(set(invited), {"kiran@dir.test", "lead.one@dir.test"})
        self.assertTrue(invited["kiran@dir.test"]["readOnly"])
        self.assertFalse(invited["kiran@dir.test"]["manage"])
        self.assertFalse(invited["lead.one@dir.test"]["readOnly"], "the lead instructor can add sign-ins")
        self.assertFalse(invited["lead.one@dir.test"]["manage"], "but does not manage the collection")
        reasons = {p["username"]: p["reason"] for p in record.pending}
        self.assertEqual(reasons, {"kiran": sync.REASONS["no_vault"], "noemail": sync.REASONS["no_email"],
                                   "never.here": sync.REASONS["no_app"]})
        # The student signs in to the vault and chooses a master password: accepted, then confirmed.
        for m in vault._members:
            if m["email"] == "kiran@dir.test":
                m["status"] = ACCEPTED
        record = sync.sync_vault(self.batch, sync.VaultSession(vault))
        self.assertEqual(vault.confirmed, ["kiran@dir.test"])
        self.assertNotIn("kiran", {p["username"] for p in record.pending})
        users = {u["id"]: u for u in vault._collections[0]["users"]}
        self.assertTrue(users["m-kiran@dir.test"]["readOnly"])

    def test_not_finished_setting_up_and_leaving(self):
        vault = FakeVault(members=[{"id": "m-k", "userId": "u-k", "email": "kiran@dir.test", "status": ACCEPTED,
                                    "type": 2}],
                          collections=[{"id": "col-9", "name": "Old name", "external_id": "batch-sci07-a",
                                        "users": [{"id": "m-hand", "readOnly": True, "hidePasswords": False,
                                                   "manage": False}]}])
        record = sync.sync_vault(self.batch, sync.VaultSession(vault))
        self.assertEqual({p["username"]: p["reason"] for p in record.pending}["kiran"], sync.REASONS["vault_setup"])
        saved = vault.saved[-1]
        self.assertEqual(saved["id"], "col-9")
        self.assertEqual(saved["name"], "Batch SCI07-A")
        self.assertEqual({u["id"] for u in saved["users"]}, {"m-hand", "m-k", "m-lead.one@dir.test"})
        # Kiran leaves: the app takes away only what it gave; the hand-added member stays.
        Enrollment.objects.filter(username="kiran").update(status="left")
        sync.sync_vault(self.batch, sync.VaultSession(vault))
        self.assertEqual({u["id"] for u in vault._collections[0]["users"]}, {"m-hand", "m-lead.one@dir.test"})

    def test_rights_in_a_batches_collection_follow_the_nominations(self):
        """students and the assistant view; the lead instructor views and adds; course
        leads and supervisors manage; a coordinator gains nothing for being one. Removing a course
        lead takes the right away at the next sync."""
        from capacity.models import CourseLead

        oic = make_user("oic.dir", source="sso", email="oic@dir.test")
        sup = make_user("sup.dir", source="sso", email="sup@dir.test", is_supervisor=True)
        make_user("coord.dir", source="sso", email="coord@dir.test", is_coordinator=True)
        helper = make_user("asst.dir", source="sso", email="asst@dir.test")
        self.batch.assistant_instructor = helper
        self.batch.save()
        lead = CourseLead.objects.create(batch=self.batch, user=oic)
        rights = {u: r for u, (_, r, _) in sync.vault_rights(self.batch).items()}
        self.assertEqual(rights["oic.dir"], sync.MANAGE)
        self.assertEqual(rights["sup.dir"], sync.MANAGE)
        self.assertEqual(rights["lead.one"], sync.EDIT)
        self.assertEqual(rights["asst.dir"], sync.VIEW)
        self.assertEqual(rights["kiran"], sync.VIEW)
        self.assertNotIn("coord.dir", rights)
        keys = {e: "pub" for e in ("u-oic@dir.test", "u-sup@dir.test", "u-asst@dir.test", "u-lead.one@dir.test")}
        vault = FakeVault(keys=keys)
        sync.sync_vault(self.batch, sync.VaultSession(vault))
        for m in vault._members:
            m["status"] = ACCEPTED
        sync.sync_vault(self.batch, sync.VaultSession(vault))
        users = {u["id"]: u for u in vault._collections[0]["users"]}
        self.assertTrue(users["m-oic@dir.test"]["manage"])
        self.assertTrue(users["m-sup@dir.test"]["manage"])
        self.assertTrue(users["m-asst@dir.test"]["readOnly"])
        lead.delete()
        sup.is_supervisor = False
        sup.save()
        sync.sync_vault(self.batch, sync.VaultSession(vault))
        users = {u["id"]: u for u in vault._collections[0]["users"]}
        self.assertNotIn("m-oic@dir.test", users, "no longer course lead: the app takes its access away")
        self.assertNotIn("m-sup@dir.test", users)
        self.assertIn("m-lead.one@dir.test", users)

    def test_administrators_the_app_made_become_members_and_super_admins_own_the_organisation(self):
        """R2-05: the app makes nobody an organisation administrator any more (one
        sees every batch's lab sign-ins). Coordinators it made administrators become ordinary
        members; the Super Admin becomes owner and the app's own account lowers itself to
        administrator. Hand-made administrators stay."""
        make_user("coord.dir", source="sso", email="coord@dir.test", is_coordinator=True)
        make_user("root.dir", tier="super_admin", source="sso", email="root@dir.test")
        make_user("hand.dir", source="sso", email="hand@dir.test", is_coordinator=True)
        vault = FakeVault(members=[
            {"id": "m-app", "userId": "u-app", "email": FakeVault.email, "status": CONFIRMED, "type": OWNER,
             "collections": []},
            {"id": "m-c", "userId": "u-c", "email": "coord@dir.test", "status": CONFIRMED, "type": ADMIN,
             "collections": []},
            {"id": "m-r", "userId": "u-r", "email": "root@dir.test", "status": CONFIRMED, "type": ADMIN,
             "collections": []},
            {"id": "m-h", "userId": "u-h", "email": "hand@dir.test", "status": CONFIRMED, "type": ADMIN,
             "collections": []}])
        (Path(settings.DATA_DIR) / "integrations").mkdir(parents=True)
        (Path(settings.DATA_DIR) / "integrations" / "vault-admins.json").write_text(
            '["coord@dir.test", "root@dir.test"]')
        sync.sync_vault_staff(sync.VaultSession(vault))
        types = {m["email"]: m["type"] for m in vault._members}
        self.assertEqual(types["coord@dir.test"], USER, "a coordinator is no longer an organisation administrator")
        self.assertEqual(types["root@dir.test"], OWNER, "the Super Admin owns the organisation")
        self.assertEqual(types[FakeVault.email], ADMIN, "the app's own account is not the owner")
        self.assertEqual(types["hand@dir.test"], ADMIN, "an administrator made by hand stays one")
        status = sync.vault_owner_status()
        self.assertEqual((status["app_role"], status["owners"], status["waiting"]), ("administrator", ["root.dir"], []))
        self.assertNotIn("password", json.dumps(status).lower())

    def test_a_super_admin_without_a_vault_account_is_invited_as_owner_and_the_app_stays_owner(self):
        make_user("root.dir", tier="super_admin", source="sso", email="root@dir.test")
        vault = FakeVault(members=[{"id": "m-app", "userId": "u-app", "email": FakeVault.email,
                                    "status": CONFIRMED, "type": OWNER, "collections": []}])
        sync.sync_vault_staff(sync.VaultSession(vault))
        self.assertIn(("root@dir.test", OWNER, []), vault.invited)
        self.assertEqual({m["email"]: m["type"] for m in vault._members}[FakeVault.email], OWNER,
                         "until a Super Admin can take it, the app keeps the organisation")
        self.assertEqual(sync.vault_owner_status()["waiting"], ["root.dir"])

    def test_ownership_moves_at_the_first_vault_sign_in_of_a_super_admin(self):
        """Run-through R2: on a new server the app's account owns the organisation and the directory
        Super Admin waits as an invited owner (a sign-on alone, without the master password the vault
        asks for, does not accept it). Their first full sign-in accepts the invitation; the app's next
        run confirms them and lowers itself to administrator, with no step by hand."""
        from ops.health import check_vault_owner

        make_user("root.dir", tier="super_admin", source="sso", email="root@dir.test", display_name="Root Dir")
        vault = FakeVault(members=[{"id": "m-app", "userId": "u-app", "email": FakeVault.email,
                                    "status": CONFIRMED, "type": OWNER, "collections": []}])
        sync.sync_vault_staff(sync.VaultSession(vault))
        sync.sync_vault_staff(sync.VaultSession(vault))  # a second run before the sign-in changes nothing
        self.assertEqual(len(vault.invited), 1)
        self.assertEqual(vault.confirmed, [])
        status = sync.vault_owner_status()
        self.assertEqual((status["app_role"], status["owners"], status["waiting"]), ("owner", [], ["Root Dir"]))
        self.assertEqual(check_vault_owner().state, "note")
        # The Super Admin signs in to the vault once with single sign-on and chooses a master password:
        # the vault accepts the invitation and the account has its keys.
        for m in vault._members:
            if m["email"] == "root@dir.test":
                m["status"] = ACCEPTED
                vault.keys[m["userId"]] = "public-key"
        sync.sync_vault_staff(sync.VaultSession(vault))
        types = {m["email"]: (m["type"], m["status"]) for m in vault._members}
        self.assertEqual(types["root@dir.test"], (OWNER, CONFIRMED))
        self.assertEqual(types[FakeVault.email][0], ADMIN)
        status = sync.vault_owner_status()
        self.assertEqual((status["app_role"], status["owners"], status["waiting"]),
                         ("administrator", ["Root Dir"], []))
        check = check_vault_owner()
        self.assertEqual(check.state, "ok")
        self.assertIn("Owned by Root Dir; the app's own account is administrator.", check.detail)

    def test_vault_problems_are_recorded(self):
        vault = FakeVault()
        vault.organisation = lambda: (None, None)
        with self.assertRaisesMessage(VaultError, "organisation does not exist"):
            sync.VaultSession(vault)
        with mock.patch.object(sync, "VaultSession", side_effect=VaultError("The password vault does not answer.")), \
                mock.patch.object(sync, "sync_chat", return_value=ServiceSync(ok=True, pending=[])):
            done = sync.sync_batch(self.batch)
        self.assertFalse(done["vault"].ok)
        self.assertIn("does not answer", ServiceSync.objects.get(batch=self.batch, system="vault").message)


@all_features
class RunTests(SyncBase):
    def test_live_batches_only_and_counts(self):
        Batch.objects.create(code="SCI07-B", course_version=self.batch.course_version, status="draft",
                             start_date=self.batch.start_date, end_date=self.batch.end_date)
        chat = FakeChat(accounts=["kiran"])
        vault = FakeVault()
        with mock.patch.object(sync, "ChatClient", return_value=chat), \
                mock.patch.object(sync, "VaultClient", return_value=vault):
            counts = sync.sync_live_batches()
        self.assertEqual(counts["batches"], 1)
        self.assertEqual(counts["ok"], 2)
        self.assertEqual(set(ServiceSync.objects.values_list("batch__code", "system")),
                         {("SCI07-A", "chat"), ("SCI07-A", "vault")})

    def test_command_reports_and_records_the_run(self):
        out = io.StringIO()
        with mock.patch("capacity.integrations.sync.sync_live_batches",
                        return_value={"batches": 1, "ok": 2, "problems": 0, "pending": 3}):
            call_command("sync_services", stdout=out)
        self.assertIn("Pending people: 3", out.getvalue())
        from ops.jobs import last_run

        self.assertIsNotNone(last_run("sync_services"))

    def test_setup_command_reports_problems(self):
        with mock.patch.object(setup_mod, "setup_chat", side_effect=ChatError("no token")), \
                mock.patch.object(setup_mod, "setup_vault", return_value="Vault organisation made."):
            from django.core.management import CommandError

            out = io.StringIO()
            with self.assertRaisesMessage(CommandError, "chat: no token"):
                call_command("setup_services", stdout=out)
            self.assertIn("Vault organisation made.", out.getvalue())


@no_features
class StandaloneTests(SyncBase):
    def test_commands_do_nothing(self):
        out = io.StringIO()
        call_command("sync_services", stdout=out)
        call_command("setup_services", stdout=out)
        self.assertIn("not part of this edition", out.getvalue())
        self.assertFalse(ServiceSync.objects.exists())

    def test_onboarding_has_no_set_up_and_the_route_is_gone(self):
        coord = make_user("coord", is_coordinator=True)
        self.client.force_login(coord)
        page = self.client.get(reverse("batches:onboarding", args=[self.batch.code]))
        self.assertNotContains(page, "Set up now")
        self.assertNotContains(page, "vault", status_code=200)
        self.assertEqual(self.client.post(reverse("batches:onboarding_sync", args=[self.batch.code])).status_code, 404)


class ChatSetupTests(TestCase):
    def test_team_made_open_and_bot_made_its_administrator(self):
        client = mock.Mock(configured=True, team_name="training")
        client.me.return_value = {"id": "bot"}
        client._call.return_value = None
        client.create_team.return_value = {"id": "t1", "type": "O", "allow_open_invite": True}
        self.assertIn("made", setup_mod.setup_chat(client))
        client.create_team.assert_called_once_with(SiteSettings.get().product_name)
        client.ensure_team_member.assert_called_once_with("t1", "bot", roles="team_user team_admin")
        client._call.return_value = {"id": "t1", "type": "I", "allow_open_invite": False, "display_name": "X"}
        self.assertIn("already there", setup_mod.setup_chat(client))
        client.patch_team.assert_called_once_with("t1", "X")

    def test_chat_client_errors_are_plain(self):
        session = mock.Mock()
        session.request.return_value = Response(401, {"message": "Invalid or expired session"})
        with self.assertRaisesMessage(ChatError, "CHAT_BOT_TOKEN"):
            ChatClient("http://chat", "t", "training", session=session).me()
        session.request.return_value = Response(404, {"message": "missing"})
        with self.assertRaisesMessage(ChatError, "does not exist"):
            ChatClient("http://chat", "t", "training", session=session).team()
        session.request.return_value = Response(200, [{"username": "Kiran", "id": "1"},
                                                      {"username": "old", "id": "2", "delete_at": 5}])
        found = ChatClient("http://chat", "t", "training", session=session).users_by_username(["Kiran", "old"])
        self.assertEqual(list(found), ["kiran"])
        sent = session.request.call_args
        self.assertEqual(sent.kwargs["headers"]["Authorization"], "Bearer t")
        self.assertEqual(sent.kwargs["json"], ["kiran", "old"])


# --- the Onboarding page ------------------------------------------------------------------------


@all_features
class OnboardingPageTests(SyncBase):
    def test_status_pending_and_set_up_now(self):
        coord = make_user("coord", is_coordinator=True)
        ServiceSync.objects.create(batch=self.batch, system="chat", ran_at=timezone.now(), ok=True,
                                   message="Channel batch-sci07-a: 1 of 3 in place.",
                                   pending=[{"username": "never.here", "name": "Never", "reason": "has not signed in to chat yet"}])
        self.client.force_login(coord)
        page = self.client.get(reverse("batches:onboarding", args=[self.batch.code]))
        self.assertContains(page, "Set up now")
        self.assertContains(page, "1 of 3 in place")
        self.assertContains(page, "has not signed in to chat yet")
        self.assertContains(page, "Use single sign-on")
        self.assertContains(page, "Sign in with your directory account")
        self.assertContains(page, "installed by IT")
        with mock.patch("capacity.integrations.sync.sync_batch",
                        return_value={"chat": ServiceSync(ok=True, pending=[]),
                                      "vault": ServiceSync(ok=True, pending=[{"username": "x"}])}) as run:
            response = self.client.post(reverse("batches:onboarding_sync", args=[self.batch.code]), follow=True)
        run.assert_called_once()
        self.assertContains(response, "1 still pending")
        self.assertTrue(AuditEvent.objects.filter(action="batch.onboarding_sync").exists())

    def test_only_people_who_manage_students_may_run_it(self):
        self.client.force_login(self.lead)  # can see onboarding, cannot manage students
        with mock.patch("capacity.integrations.sync.sync_batch") as run:
            self.assertEqual(self.client.post(reverse("batches:onboarding_sync", args=[self.batch.code])).status_code,
                             403)
            self.client.force_login(self.kiran)
            self.assertIn(self.client.post(reverse("batches:onboarding_sync", args=[self.batch.code])).status_code,
                          (302, 403))
        run.assert_not_called()
        self.assertEqual(self.client.get(reverse("batches:onboarding_sync", args=[self.batch.code])).status_code, 405)

    def test_problem_message(self):
        coord = make_user("coord", is_coordinator=True)
        self.client.force_login(coord)
        with mock.patch("capacity.integrations.sync.sync_batch",
                        return_value={"chat": ServiceSync(ok=False, pending=[])}):
            response = self.client.post(reverse("batches:onboarding_sync", args=[self.batch.code]), follow=True)
        self.assertContains(response, "something needs a look")


# --- links: the installer's addresses while Settings is blank ---------------------------------


@override_settings(CHAT_URL="https://chat.example.test", CHAT_TEAM="training", VAULT_URL="https://vault.example.test",
                   OIDC_OP_BASE_URL="https://sso.example.test/realms/training")
class LinkDefaultTests(TestCase):
    @all_features
    def test_blank_links_fall_back_to_the_installer(self):
        from config.links import effective_links

        site = SiteSettings.get()
        links = effective_links(site)
        self.assertEqual(links["vault_url"], "https://vault.example.test")
        self.assertEqual(links["chat_url"], "https://chat.example.test/login?redirect_to="
                                            "https%3A%2F%2Fchat.example.test%2Ftraining")
        self.assertEqual(links["sso_account_url"], "https://sso.example.test/realms/training/account/")
        self.assertNotIn("lab_url", links)
        site.links = {"vault_url": "https://other.example.test", "lab_url": "https://lab.example.test"}
        site.save()
        links = effective_links(site)
        self.assertEqual(links["vault_url"], "https://other.example.test")
        self.assertEqual(links["lab_url"], "https://lab.example.test")

    @all_features
    def test_student_sees_both_buttons_straight_away(self):
        student = make_user("kiran", tier="student", source="sso")
        self.client.force_login(student)
        self.assertNotContains(self.client.get(reverse("home")), "https://vault.example.test")  # no live batch yet
        enrol_live(student)
        page = self.client.get(reverse("home"))
        self.assertContains(page, "https://vault.example.test")
        self.assertContains(page, "https://chat.example.test/login")
        root = make_user("root", tier="super_admin")
        self.client.force_login(root)
        form = self.client.get(reverse("ops:settings_section", args=["links"]))
        self.assertContains(form, "installer&#x27;s address, https://vault.example.test")

    @no_features
    def test_standalone_has_no_defaults(self):
        from config.links import default_links, effective_links

        self.assertEqual(default_links(), {})
        self.assertEqual(effective_links(SiteSettings.get()), {})

    @with_features(chat=False)
    def test_a_switched_off_system_gets_no_default(self):
        from config.links import default_links

        self.assertNotIn("chat_url", default_links())
