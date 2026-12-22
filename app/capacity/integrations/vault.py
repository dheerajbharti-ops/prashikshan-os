"""Talks to the password vault (Vaultwarden) on the internal network, as the app's own vault
account. That account creates the organisation's organisation (so it owns it at first), hands
ownership to the Super Admins as soon as one of them has a vault account, and then stays an
administrator only (capacity.integrations.sync.sync_vault_staff). It creates one collection per
batch and gives the batch's people access. It never reads a stored sign-in; the only items
it writes are the practice-lab sign-ins a coordinator asks for (`add_login`, the password
passes straight through), and it reads only item names, to avoid making one twice.

Settings (full edition): VAULT_API_URL (internal address), VAULT_SYNC_EMAIL and
VAULT_SYNC_PASSWORD (the app's vault account; only in the root-only .env). The vault's
admin token is used once, by `manage.py setup_services`, to let that account register.
"""
import uuid

import requests
from django.conf import settings

from . import bwcrypto as bw

# Organisation roles and member states as the vault numbers them.
OWNER, ADMIN, USER = 0, 1, 2
INVITED, ACCEPTED, CONFIRMED = 0, 1, 2
DEFAULT_COLLECTION = "Staff only"


class VaultError(Exception):
    """Something the vault refused or could not do; the message is safe to show and log."""


def _get(data, name, default=None):
    """The vault answers in camelCase or PascalCase depending on the endpoint."""
    if not isinstance(data, dict):
        return default
    if name in data:
        return data[name]
    lowered = name.lower()
    for key, value in data.items():
        if key.lower() == lowered:
            return value
    return default


def _items(data):
    if isinstance(data, list):
        return data
    return _get(data, "data", []) or []


class VaultClient:
    def __init__(self, base_url=None, email=None, password=None, session=None, timeout=15):
        self.base = (base_url or settings.VAULT_API_URL).rstrip("/")
        self.email = (email if email is not None else settings.VAULT_SYNC_EMAIL).strip().lower()
        self.password = password if password is not None else settings.VAULT_SYNC_PASSWORD
        self.http = session or requests.Session()
        self.timeout = timeout
        self.token = ""
        self.user_key = None
        self.private_key = None
        self.public_key = ""

    # --- plumbing -----------------------------------------------------------------------------

    def _call(self, method, path, json=None, data=None, auth=True, ok=(200, 204), headers=None):
        head = {"Accept": "application/json", "Device-Type": "25", "Bitwarden-Client-Version": "2026.10.0",
                **(headers or {})}
        if auth:
            head["Authorization"] = f"Bearer {self.token}"
        try:
            response = self.http.request(method, f"{self.base}{path}", json=json, data=data, headers=head,
                                         timeout=self.timeout, allow_redirects=False)
        except requests.RequestException as exc:
            raise VaultError("The password vault does not answer on the internal network.") from exc
        if response.status_code not in ok:
            raise VaultError(self._reason(response))
        if response.status_code == 204 or not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {}

    @staticmethod
    def _reason(response):
        try:
            body = response.json()
        except ValueError:
            body = {}
        message = _get(body, "message") or _get(_get(body, "errorModel", {}), "message") or ""
        if not message and isinstance(body, dict):
            message = body.get("error_description") or body.get("error") or ""
        text = f"The password vault answered {response.status_code}"
        return f"{text}: {str(message)[:200]}" if message else f"{text}."

    @property
    def configured(self):
        return bool(self.base and self.email and self.password)

    # --- the app's own account ----------------------------------------------------------------

    def _iterations(self):
        answer = self._call("POST", "/identity/accounts/prelogin", json={"email": self.email}, auth=False)
        if _get(answer, "kdf", 0) not in (0, None):
            raise VaultError("The app's vault account uses a key setting this app does not handle.")
        return int(_get(answer, "kdfIterations", bw.DEFAULT_ITERATIONS) or bw.DEFAULT_ITERATIONS)

    def register(self, admin_token):
        """Create the app's vault account (once). Sign-up is closed, so the admin token invites
        the address first; an invited address may then register. Returns False if it exists."""
        key = bw.master_key(self.password, self.email, bw.DEFAULT_ITERATIONS)
        user_key = bw.SymmetricKey.generate()
        _, public_b64, private_der = bw.new_key_pair()
        body = {
            "email": self.email, "name": "Training app", "kdf": 0, "kdfIterations": bw.DEFAULT_ITERATIONS,
            "masterPasswordHash": bw.password_hash(key, self.password), "masterPasswordHint": None,
            "userSymmetricKey": bw.encrypt(bw.stretch(key), user_key.raw),
            "userAsymmetricKeys": {"publicKey": public_b64, "encryptedPrivateKey": bw.encrypt(user_key, private_der)},
        }
        # Without a mail server the vault hands the verification token straight back, and only
        # to an invited address: invite it with the admin token when it is not yet.
        ask = {"email": self.email, "name": "Training app", "receiveMarketingEmails": False}
        try:
            token = self._text("POST", "/identity/accounts/register/send-verification-email", ask)
        except VaultError as exc:
            if "not allowed" not in str(exc):
                raise
            self._admin_invite(admin_token, self.email)
            try:
                token = self._text("POST", "/identity/accounts/register/send-verification-email", ask)
            except VaultError as again:
                if "already exists" in str(again):
                    return False
                raise
        try:
            self._call("POST", "/identity/accounts/register/finish", json={**body, "emailVerificationToken": token},
                       auth=False)
        except VaultError as exc:
            if "already exists" in str(exc):
                return False
            raise
        return True

    def _text(self, method, path, json):
        try:
            response = self.http.request(method, f"{self.base}{path}", json=json, timeout=self.timeout,
                                         allow_redirects=False, headers={"Accept": "text/plain, application/json"})
        except requests.RequestException as exc:
            raise VaultError("The password vault does not answer on the internal network.") from exc
        if response.status_code != 200:
            raise VaultError(self._reason(response))
        text = response.text.strip().strip('"')
        if not text:
            raise VaultError("The password vault sent no verification token (is a mail server set?).")
        return text

    def _admin_invite(self, admin_token, email):
        try:
            answer = self.http.request("POST", f"{self.base}/admin", data={"token": admin_token},
                                       timeout=self.timeout, allow_redirects=False)
        except requests.RequestException as exc:
            raise VaultError("The password vault does not answer on the internal network.") from exc
        cookie = answer.cookies.get("VW_ADMIN") if answer is not None else None
        if not cookie:
            if answer.status_code == 429:
                raise VaultError("The vault's admin page is resting after several sign-ins. Try again in 5 minutes.")
            raise VaultError("The vault refused the admin token (VAULT_ADMIN_TOKEN in .env).")
        try:
            self._call("POST", "/admin/invite", json={"email": email}, auth=False, ok=(200,),
                       headers={"Cookie": f"VW_ADMIN={cookie}"})
        except VaultError as exc:
            if "already exists" not in str(exc).lower():
                raise

    def login(self):
        if not self.configured:
            raise VaultError("The app's vault account is not set (VAULT_SYNC_EMAIL, VAULT_SYNC_PASSWORD).")
        key = bw.master_key(self.password, self.email, self._iterations())
        form = {
            "grant_type": "password", "username": self.email, "password": bw.password_hash(key, self.password),
            "scope": "api offline_access", "client_id": "cli", "deviceType": "25",
            "deviceIdentifier": str(uuid.uuid5(uuid.NAMESPACE_URL, f"prashikshan-sync:{self.email}")),
            "deviceName": "training-app",
        }
        answer = self._call("POST", "/identity/connect/token", data=form, auth=False)
        self.token = _get(answer, "access_token", "")
        try:
            self.user_key = bw.SymmetricKey(bw.decrypt(bw.stretch(key), _get(answer, "Key", "")))
            self.private_key = bw.load_private_key(bw.decrypt(self.user_key, _get(answer, "PrivateKey", "")))
        except bw.CryptoError as exc:
            raise VaultError("The app's vault account keys could not be opened.") from exc
        from cryptography.hazmat.primitives import serialization

        self.public_key = bw.b64(self.private_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))
        return self

    # --- organisation -------------------------------------------------------------------------

    def organisation(self):
        """(id, key) of the organisation this account owns or administers, or (None, None).
        `self.org_role` says which (OWNER or ADMIN)."""
        profile = _get(self._call("GET", "/api/sync?excludeDomains=true"), "profile", {})
        self.org_role = None
        orgs = sorted(_get(profile, "organizations", []) or [], key=lambda o: _get(o, "type", 9))
        for org in orgs:
            if _get(org, "type") in (OWNER, ADMIN) and _get(org, "status") == CONFIRMED:
                self.org_role = _get(org, "type")
                try:
                    return _get(org, "id"), bw.SymmetricKey(bw.rsa_decrypt(self.private_key, _get(org, "key")))
                except bw.CryptoError as exc:
                    raise VaultError("The organisation key could not be opened.") from exc
        return None, None

    def create_organisation(self, name):
        org_key = bw.SymmetricKey.generate()
        _, public_b64, private_der = bw.new_key_pair()
        self._call("POST", "/api/organizations", json={
            "name": name[:50], "billingEmail": self.email, "planType": 0,
            "collectionName": bw.encrypt(org_key, DEFAULT_COLLECTION),
            "key": bw.rsa_encrypt(self.public_key, org_key.raw),
            "keys": {"publicKey": public_b64, "encryptedPrivateKey": bw.encrypt(org_key, private_der)},
        })
        return self.organisation()

    def rename_organisation(self, org_id, name):
        self._call("PUT", f"/api/organizations/{org_id}", json={"name": name[:50], "billingEmail": self.email})

    def organisation_name(self, org_id):
        return _get(self._call("GET", f"/api/organizations/{org_id}"), "name", "")

    # --- members ------------------------------------------------------------------------------

    def members(self, org_id):
        return _items(self._call("GET", f"/api/organizations/{org_id}/users?includeCollections=true"))

    def invite(self, org_id, email, role=USER, collections=()):
        self._call("POST", f"/api/organizations/{org_id}/users/invite", json={
            "emails": [email], "type": role, "collections": list(collections), "groups": [],
            "accessAll": False, "permissions": {},
        })

    def set_role(self, org_id, member_id, role, collections):
        self._call("PUT", f"/api/organizations/{org_id}/users/{member_id}", json={
            "type": role, "collections": list(collections), "groups": [], "accessAll": False, "permissions": {},
        })

    def public_key_of(self, user_id):
        return _get(self._call("GET", f"/api/users/{user_id}/public-key"), "publicKey") or ""

    def confirm(self, org_id, org_key, member):
        """Hand the organisation key to a member who has accepted. False when they have not
        finished setting up their vault account yet (no key to encrypt it for)."""
        public = self.public_key_of(_get(member, "userId"))
        if not public:
            return False
        self._call("POST", f"/api/organizations/{org_id}/users/{_get(member, 'id')}/confirm",
                   json={"key": bw.rsa_encrypt(public, org_key.raw)})
        return True

    # --- collections --------------------------------------------------------------------------

    def collections(self, org_id, org_key):
        """[{"id", "name", "external_id", "users": [{"id", "readOnly", "hidePasswords", "manage"}]}]."""
        found = []
        for item in _items(self._call("GET", f"/api/organizations/{org_id}/collections/details")):
            try:
                name = bw.decrypt_text(org_key, _get(item, "name", ""))
            except bw.CryptoError:
                name = ""
            users = [{"id": _get(u, "id"), "readOnly": bool(_get(u, "readOnly")),
                      "hidePasswords": bool(_get(u, "hidePasswords")), "manage": bool(_get(u, "manage"))}
                     for u in _get(item, "users", []) or []]
            found.append({"id": _get(item, "id"), "name": name, "external_id": _get(item, "externalId") or "",
                          "users": users})
        return found

    def save_collection(self, org_id, org_key, name, external_id, users, collection_id=None):
        body = {"name": bw.encrypt(org_key, name), "externalId": external_id, "groups": [], "users": users}
        if collection_id:
            self._call("PUT", f"/api/organizations/{org_id}/collections/{collection_id}", json=body)
            return collection_id
        return _get(self._call("POST", f"/api/organizations/{org_id}/collections", json=body), "id")

    # --- items --------------------------------------------------------------------------------

    def cipher_names(self, org_id, org_key):
        """The names of the items in the organisation (names only; nothing else is opened)."""
        names = set()
        for item in _items(self._call("GET", f"/api/ciphers/organization-details?organizationId={org_id}")):
            try:
                names.add(bw.decrypt_text(org_key, _get(item, "name", "")))
            except bw.CryptoError:
                continue
        return names

    def add_login(self, org_id, org_key, collection_id, name, uri, username, password, notes=""):
        """One Login item in one collection, encrypted here with the organisation key."""
        if not getattr(self, "user_id", ""):
            profile = self._call("GET", "/api/accounts/profile")
            self.user_id = _get(profile, "id") or ""
        login = {"username": bw.encrypt(org_key, username), "password": bw.encrypt(org_key, password),
                 "totp": None, "uris": [{"uri": bw.encrypt(org_key, uri), "match": None}] if uri else []}
        self._call("POST", "/api/ciphers/create", json={
            "cipher": {"type": 1, "organizationId": org_id, "folderId": None, "favorite": False, "reprompt": 0,
                       "name": bw.encrypt(org_key, name), "notes": bw.encrypt(org_key, notes) if notes else None,
                       "login": login, "fields": None, "encryptedFor": self.user_id},
            "collectionIds": [collection_id],
        })
