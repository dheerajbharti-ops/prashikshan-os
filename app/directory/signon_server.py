"""Talks to the sign-on server's admin interface on the internal network.

The app signs in as its own client (client credentials) and only ever works in the app's
realm. It reads and changes the directory connection (user federation and its group mapper),
lists groups and their members, looks a person up, starts membership syncs, asks the server
to test a directory connection, and switches the app's own sign-on client on or off. The app
never speaks the directory's protocol itself.

Settings (environment; all optional):
- SSO_ADMIN_URL: the server's internal address (default: taken from OIDC_OP_TOKEN_ENDPOINT,
  for example http://sso:8080).
- SSO_ADMIN_CLIENT_ID (default "training-app-directory") and SSO_ADMIN_CLIENT_SECRET; without
  the secret, the one `manage.py directory_setup` stored in the data folder is used.
"""
import os
from urllib.parse import quote

import requests
from django.conf import settings

from . import secret_store

DEFAULT_CLIENT_ID = "training-app-directory"
APP_CLIENT_ID_DEFAULT = "training-app"
PROVIDER_TYPE = "org.keycloak.storage.UserStorageProvider"
MAPPER_TYPE = "org.keycloak.storage.ldap.mappers.LDAPStorageMapper"
GROUP_MAPPER = "group-ldap-mapper"
SECRET_VALUE = "**********"  # what the server shows (and accepts back) for a stored secret
MEMBER_CAP = 5000
PEOPLE_CAP = 20000


class SignOnServerError(Exception):
    """Something the sign-on server refused or could not do. The message is plain words and
    safe to show and to log (it never carries a password, token or secret)."""


def _token_endpoint():
    return str(getattr(settings, "OIDC_OP_TOKEN_ENDPOINT", "") or "")


def server_and_realm():
    """(internal base address, realm name), for example ("http://sso:8080", "training")."""
    base = os.environ.get("SSO_ADMIN_URL", "").strip().rstrip("/")
    endpoint = _token_endpoint()
    realm = os.environ.get("SSO_REALM", "").strip()
    if "/realms/" in endpoint:
        derived_base, _, rest = endpoint.partition("/realms/")
        base = base or derived_base.rstrip("/")
        realm = realm or rest.split("/", 1)[0]
    return base, (realm or "training")


def public_realm_url():
    """The realm's address as browsers see it ("" when unknown)."""
    return str(getattr(settings, "OIDC_OP_BASE_URL", "") or "").rstrip("/")


def app_client_id():
    return str(getattr(settings, "OIDC_RP_CLIENT_ID", "") or APP_CLIENT_ID_DEFAULT)


def admin_client_id():
    return os.environ.get("SSO_ADMIN_CLIENT_ID", "").strip() or DEFAULT_CLIENT_ID


def admin_client_secret():
    return os.environ.get("SSO_ADMIN_CLIENT_SECRET", "").strip() or secret_store.get("admin_client_secret")


class SignOnServer:
    def __init__(self, base=None, realm=None, client_id=None, secret=None, session=None, timeout=20):
        default_base, default_realm = server_and_realm()
        self.base = (base or default_base).rstrip("/")
        self.realm = realm or default_realm
        self.client_id = client_id or admin_client_id()
        self.secret = secret if secret is not None else admin_client_secret()
        self.http = session or requests.Session()
        self.timeout = timeout
        self._token = None

    # --- plumbing -----------------------------------------------------------------------------

    @property
    def configured(self):
        return bool(self.base and self.realm and self.client_id and self.secret)

    def _get_token(self):
        if self._token:
            return self._token
        if not self.configured:
            raise SignOnServerError(
                "The app has no access to the sign-on server's settings yet. Whoever looks after the "
                "server runs the directory set-up step of the installer once (manage.py directory_setup).")
        try:
            response = self.http.post(
                f"{self.base}/realms/{quote(self.realm)}/protocol/openid-connect/token",
                data={"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.secret},
                timeout=self.timeout)
        except requests.RequestException as exc:
            raise SignOnServerError("The sign-on server does not answer on the internal network.") from exc
        if response.status_code != 200:
            raise SignOnServerError(
                "The sign-on server did not accept the app's own access (answer "
                f"{response.status_code}). Run the directory set-up step of the installer again.")
        try:
            self._token = response.json()["access_token"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SignOnServerError("The sign-on server gave an answer the app does not understand.") from exc
        return self._token

    def _url(self, path):
        return f"{self.base}/admin/realms/{quote(self.realm)}{path}"

    def _call(self, method, path, json=None, params=None, ok=(200, 201, 204), missing_ok=False, raw=False):
        try:
            response = self.http.request(method, self._url(path), json=json, params=params, timeout=self.timeout,
                                         headers={"Authorization": f"Bearer {self._get_token()}"})
        except requests.RequestException as exc:
            raise SignOnServerError("The sign-on server does not answer on the internal network.") from exc
        if missing_ok and response.status_code == 404:
            return None
        if raw:
            return response
        if response.status_code not in ok:
            raise SignOnServerError(self._refusal(response))
        if response.status_code == 204 or not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {}

    @staticmethod
    def error_code(response):
        try:
            body = response.json()
        except ValueError:
            return ""
        if isinstance(body, dict):
            return str(body.get("errorMessage") or body.get("error") or "")[:200]
        return ""

    def _refusal(self, response):
        if response.status_code in (401, 403):
            return ("The sign-on server refused the app's request (no permission). Run the directory set-up step "
                    "of the installer again.")
        code = self.error_code(response)
        return f"The sign-on server answered {response.status_code}" + (f" ({code})." if code else ".")

    # --- directory connection -----------------------------------------------------------------

    def test_ldap(self, action, config):
        """Ask the server to test a directory connection. action: testConnection or
        testAuthentication. Returns "" when it worked, otherwise the server's short code."""
        body = {"action": action, **config}
        response = self._call("POST", "/testLDAPConnection", json=body, raw=True)
        if response.status_code in (200, 204):
            return ""
        if response.status_code in (401, 403):
            raise SignOnServerError(self._refusal(response))
        return self.error_code(response) or f"HTTP{response.status_code}"

    def realm_id(self):
        found = self._call("GET", "")
        return str(found.get("id") or "")

    def providers(self):
        rows = self._call("GET", "/components", params={"type": PROVIDER_TYPE}) or []
        return [r for r in rows if r.get("providerId") == "ldap"]

    def component(self, component_id):
        return self._call("GET", f"/components/{quote(component_id)}", missing_ok=True)

    def update_component(self, rep):
        self._call("PUT", f"/components/{quote(rep['id'])}", json=rep)

    def create_component(self, rep):
        response = self._call("POST", "/components", json=rep, raw=True)
        if response.status_code not in (201, 204):
            raise SignOnServerError(self._refusal(response))
        location = response.headers.get("Location", "")
        return location.rstrip("/").rsplit("/", 1)[-1]

    def mappers(self, parent_id):
        return self._call("GET", "/components", params={"parent": parent_id, "type": MAPPER_TYPE}) or []

    def group_mapper(self, parent_id):
        for mapper in self.mappers(parent_id):
            if mapper.get("providerId") == GROUP_MAPPER:
                return mapper
        return None

    def sync_people(self, component_id, full=True):
        action = "triggerFullSync" if full else "triggerChangedUsersSync"
        return self._call("POST", f"/user-storage/{quote(component_id)}/sync", params={"action": action}) or {}

    def sync_groups(self, component_id, mapper_id):
        return self._call("POST", f"/user-storage/{quote(component_id)}/mappers/{quote(mapper_id)}/sync",
                          params={"direction": "fedToKeycloak"}) or {}

    # --- groups and people --------------------------------------------------------------------

    def groups(self):
        """Every group (sub-groups flattened) as [{"id", "name", "path"}], sorted by name."""
        found, first = [], 0
        while True:
            page = self._call("GET", "/groups", params={"first": first, "max": 500, "briefRepresentation": "true"}) or []
            found.extend(page)
            if len(page) < 500 or first > 20000:
                break
            first += 500
        out = []

        def walk(rows):
            for row in rows:
                out.append({"id": str(row.get("id", "")), "name": str(row.get("name", "")),
                            "path": str(row.get("path", ""))})
                walk(row.get("subGroups") or [])

        walk(found)
        return sorted(out, key=lambda g: g["name"].lower())

    def group_members(self, group_id, cap=MEMBER_CAP):
        """User names of a group's members (at most `cap`)."""
        names, first = [], 0
        while len(names) < cap:
            page = self._call("GET", f"/groups/{quote(group_id)}/members",
                              params={"first": first, "max": 500, "briefRepresentation": "true"}) or []
            names.extend(str(u.get("username", "")) for u in page if u.get("username"))
            if len(page) < 500:
                break
            first += 500
        return names[:cap]

    def count_people(self, component_id, cap=PEOPLE_CAP):
        """How many people the server holds from this directory."""
        count, first = 0, 0
        while first < cap:
            page = self._call("GET", "/users", params={"first": first, "max": 500, "briefRepresentation": "true"}) or []
            count += sum(1 for u in page if u.get("federationLink") == component_id)
            if len(page) < 500:
                break
            first += 500
        return count

    def find_person(self, username):
        rows = self._call("GET", "/users", params={"username": username, "exact": "true",
                                                   "briefRepresentation": "true"}) or []
        for row in rows:
            if str(row.get("username", "")).lower() == username.lower():
                return row
        return None

    def person_groups(self, user_id):
        rows = self._call("GET", f"/users/{quote(user_id)}/groups", params={"briefRepresentation": "true"}) or []
        return [str(r.get("name", "")) for r in rows if r.get("name")]

    # --- the app's own sign-on client ---------------------------------------------------------

    def client(self, client_id):
        rows = self._call("GET", "/clients", params={"clientId": client_id}) or []
        return rows[0] if rows else None

    def set_client_enabled(self, client_id, on):
        found = self.client(client_id)
        if not found:
            raise SignOnServerError("The app's sign-on client is missing on the sign-on server. Run the installer again.")
        if bool(found.get("enabled")) != bool(on):
            self._call("PUT", f"/clients/{quote(found['id'])}", json={**found, "enabled": bool(on)})
        return found

    def ensure_groups_claim(self, client_id):
        """Make sure the app's client puts the person's groups in the sign-in token."""
        found = self.client(client_id)
        if not found:
            raise SignOnServerError("The app's sign-on client is missing on the sign-on server. Run the installer again.")
        mappers = found.get("protocolMappers") or []
        if any(m.get("protocolMapper") == "oidc-group-membership-mapper" for m in mappers):
            return False
        self._call("POST", f"/clients/{quote(found['id'])}/protocol-mappers/models", json={
            "name": "groups", "protocol": "openid-connect", "protocolMapper": "oidc-group-membership-mapper",
            "config": {"claim.name": "groups", "full.path": "false", "id.token.claim": "true",
                       "access.token.claim": "true", "userinfo.token.claim": "true"}})
        return True
