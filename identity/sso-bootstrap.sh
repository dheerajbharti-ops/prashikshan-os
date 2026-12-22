#!/usr/bin/env bash
# Runs INSIDE the sso container after the realm import (scripts/install.sh calls it):
#   docker compose exec -T sso bash -s < identity/sso-bootstrap.sh
# Idempotent. It:
#  1. adds a client scope named "openid" as a default scope of the "chat" client.
#     Mattermost's GitLab-compatible connector must not request the "openid"
#     scope (that would select an Enterprise-only provider), but Keycloak's
#     userinfo endpoint answers only tokens that carry it. A default scope with
#     that name puts it in every chat token.
#  2. runs a first full user and group sync from the directory (later syncs
#     are periodic: full daily, changes every 15 minutes).
#  3. adds (or brings up to date) the "vault" client used by the password vault's
#     single sign-on.
set -euo pipefail

KC=/opt/keycloak/bin/kcadm.sh
CFG="$(mktemp)"
trap 'rm -f "$CFG"' EXIT
REALM=training
kc() { "$KC" "$@" --config "$CFG"; }

kc config credentials --server http://localhost:8080 --realm master \
  --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1

# The image has no awk/grep; plain bash only.
scope_id=""
while IFS=, read -r sid sname; do
  if [ "$sname" = "openid" ]; then scope_id="$sid"; fi
done < <(kc get client-scopes -r "$REALM" --fields id,name --format csv --noquotes)
if [ -z "$scope_id" ]; then
  scope_id="$(kc create client-scopes -r "$REALM" -i \
    -s name=openid -s protocol=openid-connect \
    -s 'attributes."include.in.token.scope"=true' \
    -s 'attributes."display.on.consent.screen"=false')"
  echo "sso-bootstrap: created client scope openid"
fi
chat_id="$(kc get clients -r "$REALM" -q clientId=chat --fields id --format csv --noquotes)"
kc update "clients/$chat_id/default-client-scopes/$scope_id" -r "$REALM"
echo "sso-bootstrap: chat client carries the openid scope"

# 3. The password vault signs people on through this realm too (client "vault"). Made here,
#    not in realm.json, so that an installation imported before it existed gets it as well;
#    its address and secret are set again on every run.
if [ -n "${VAULT_URL:-}" ] && [ -n "${KC_VAULT_CLIENT_SECRET:-}" ]; then
  vault_settings=(
    -s name=Vault -s enabled=true -s protocol=openid-connect -s publicClient=false
    -s clientAuthenticatorType=client-secret -s "secret=$KC_VAULT_CLIENT_SECRET"
    -s standardFlowEnabled=true -s implicitFlowEnabled=false -s directAccessGrantsEnabled=false
    -s serviceAccountsEnabled=false -s frontchannelLogout=true -s fullScopeAllowed=false
    -s "rootUrl=$VAULT_URL" -s baseUrl=/
    -s "redirectUris=[\"$VAULT_URL/identity/connect/oidc-signin\"]" -s "webOrigins=[\"$VAULT_URL\"]"
    -s 'attributes."pkce.code.challenge.method"=S256'
    -s "attributes.\"post.logout.redirect.uris\"=$VAULT_URL/*"
  )
  vault_id="$(kc get clients -r "$REALM" -q clientId=vault --fields id --format csv --noquotes)"
  if [ -z "$vault_id" ]; then
    kc create clients -r "$REALM" -s clientId=vault "${vault_settings[@]}" >/dev/null
    echo "sso-bootstrap: created the vault client"
  else
    kc update "clients/$vault_id" -r "$REALM" "${vault_settings[@]}"
    echo "sso-bootstrap: vault client up to date"
  fi
fi

provider_id="$(kc get components -r "$REALM" \
  -q type=org.keycloak.storage.UserStorageProvider --fields id --format csv --noquotes)"
provider_id="${provider_id%%$'\n'*}"
if [ -n "$provider_id" ]; then
  mapper_id="$(kc get components -r "$REALM" -q parent="$provider_id" -q name=groups \
    --fields id --format csv --noquotes)"
  if kc create "user-storage/$provider_id/sync?action=triggerFullSync" -r "$REALM" -o &&
     { [ -z "$mapper_id" ] || kc create "user-storage/$provider_id/mappers/$mapper_id/sync?direction=fedToKeycloak" -r "$REALM" -o; }; then
    echo "sso-bootstrap: directory users and groups synced"
  else
    echo "sso-bootstrap: directory sync failed; check the LDAP settings in the console" >&2
  fi
fi
