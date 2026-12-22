"""Full edition, once at install: give the app its own limited access to the sign-on server.

    KC_ADMIN_USER=... KC_ADMIN_PASSWORD=... python manage.py directory_setup

Uses the sign-on server's administrator (from the environment, for this command only) to make
or update the client "training-app-directory" in the app's realm: a confidential client with a
service account and only these realm-management roles: view-realm, manage-realm (directory
connection), view-users, manage-users (membership sync), query-groups, view-clients and
manage-clients (switching the app's own sign-on client on and off). Its secret is written to
the app's data folder, readable only by the app (directory/private, 0600), and never printed.
Safe to run again. The administrator password is not kept.
"""
import os

import requests
from django.core.management.base import BaseCommand, CommandError

from config.features import enabled

ROLES = ("view-realm", "manage-realm", "view-users", "manage-users", "query-groups", "view-clients",
         "manage-clients")


class Command(BaseCommand):
    help = "Give the app its own limited access to the sign-on server (full edition). Safe to run again."

    def handle(self, *args, **options):
        if not enabled("sso"):
            self.stdout.write("Directory sign-on is not part of this edition: nothing to set up.")
            return
        from directory import secret_store
        from directory.signon_server import admin_client_id, server_and_realm

        user = os.environ.get("KC_ADMIN_USER", "").strip()
        password = os.environ.get("KC_ADMIN_PASSWORD", "")
        if not user or not password:
            raise CommandError("Give the sign-on server's administrator in KC_ADMIN_USER and KC_ADMIN_PASSWORD "
                               "(environment, for this command only).")
        base, realm = server_and_realm()
        if not base:
            raise CommandError("The sign-on server's internal address is unknown (OIDC_OP_TOKEN_ENDPOINT or "
                               "SSO_ADMIN_URL).")
        http = requests.Session()
        try:
            token = http.post(f"{base}/realms/master/protocol/openid-connect/token", timeout=20, data={
                "grant_type": "password", "client_id": "admin-cli", "username": user, "password": password})
        except requests.RequestException as exc:
            raise CommandError("The sign-on server does not answer on the internal network.") from exc
        if token.status_code != 200:
            raise CommandError(f"The sign-on server refused the administrator sign-in ({token.status_code}).")
        headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
        admin = f"{base}/admin/realms/{realm}"

        def call(method, path, ok=(200, 201, 204), **kwargs):
            response = http.request(method, admin + path, headers=headers, timeout=20, **kwargs)
            if response.status_code not in ok:
                raise CommandError(f"The sign-on server answered {response.status_code} to {method} {path}.")
            return response.json() if response.content else {}

        client_id = admin_client_id()
        settings_ = {"clientId": client_id, "name": "Training app: directory set-up", "enabled": True,
                     "protocol": "openid-connect", "publicClient": False, "clientAuthenticatorType": "client-secret",
                     "serviceAccountsEnabled": True, "standardFlowEnabled": False, "implicitFlowEnabled": False,
                     "directAccessGrantsEnabled": False, "fullScopeAllowed": True,
                     "description": "Used by the training app's Directory sign-on page (internal network only)."}
        found = call("GET", "/clients", params={"clientId": client_id})
        if found:
            internal = found[0]["id"]
            call("PUT", f"/clients/{internal}", json={**found[0], **settings_})
            self.stdout.write(f"directory_setup: client {client_id} up to date")
        else:
            call("POST", "/clients", json=settings_)
            internal = call("GET", "/clients", params={"clientId": client_id})[0]["id"]
            self.stdout.write(f"directory_setup: client {client_id} made")
        # Newer sign-on servers accept admin requests only from tokens meant for the admin API:
        # that audience comes from the realm's "kc-admin-api" scope, when the server has one.
        scopes = call("GET", "/client-scopes")
        admin_scope = next((s["id"] for s in scopes if s.get("name") == "kc-admin-api"), None)
        if admin_scope:
            call("PUT", f"/clients/{internal}/default-client-scopes/{admin_scope}")
        account = call("GET", f"/clients/{internal}/service-account-user")
        management = call("GET", "/clients", params={"clientId": "realm-management"})[0]["id"]
        roles = [call("GET", f"/clients/{management}/roles/{name}") for name in ROLES]
        call("POST", f"/users/{account['id']}/role-mappings/clients/{management}",
             json=[{"id": r["id"], "name": r["name"]} for r in roles])
        secret = call("GET", f"/clients/{internal}/client-secret").get("value", "")
        if not secret:
            secret = call("POST", f"/clients/{internal}/client-secret").get("value", "")
        if not secret:
            raise CommandError("The sign-on server did not give the client's secret.")
        secret_store.put("admin_client_secret", secret)
        self.stdout.write("directory_setup: roles " + ", ".join(ROLES) + "; secret stored in the data folder")
