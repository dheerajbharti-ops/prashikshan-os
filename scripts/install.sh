#!/usr/bin/env bash
# Install or update Prashikshan OS on this host.
#
#   sudo scripts/install.sh --domain example.test [--edition standalone|full] [--mock-ad]
#        [--images DIR [--images-key PUB.pem]] [--admin-from "192.0.2.10/32 ..."]
#        [--certificate builtin|organisation|plain-http] [--test-server | --not-test-server]
#
# --edition      standalone (the default): the app alone (proxy, app, app-jobs, db); people
#                and passwords are managed in the app; one name, training.<domain>.
#                full: adds single sign-on through your directory, chat and the password vault
#                (docker-compose.full.yml); names training., sso., chat., vault.<domain>.
#                Kept in .env (EDITION); a later run without --edition keeps it. Changing it
#                on a later run switches edition; data of the other edition stays on disk.
# --mock-ad      full edition with the stand-in directory (tests and demonstrations).
# --admin-from   full edition: operator workstation(s) allowed to open the sign-on console
#                and the vault admin page (later: SSO_ADMIN_ALLOW_FROM in .env).
# --certificate  builtin (the default): the built-in certificate; its root (10 years) is made
#                once in the data folder and kept, so PCs trust it once ("Trust this server"
#                page on http://training.<domain>/). organisation: your certificate, already
#                put at DATA_ROOT/certs/fullchain.pem and privkey.pem (checked here; full edition
#                also ca.pem unless the chain ends with your root CA). plain-http: no
#                certificate, standalone edition only. Kept in .env (TLS_MODE); a later run
#                without it keeps the choice. Change it later in Admin -> Certificate.
#                (--self-signed is the old name of --certificate builtin.)
# --test-server  mark this machine as a test server (TEST_SERVER=1 in .env): Admin -> Updates
#                and update.sh then accept unsigned test packages (each one ticked and audited).
#                Never on a production server. --not-test-server takes the mark away. Kept in
#                .env; a later run without either keeps it. Without the mark only bundles signed
#                with a trusted release key are applied.
# --images       offline package folder (airgap-package.sh); --images-key: public key
#                that SHA256SUMS.sig must verify against (signed with PACKAGE_SIGN_KEY).
#
# 1. loads container images from an offline package (when --images is given):
#    only the files named in SHA256SUMS, after checking them (and its signature);
# 2. writes .env on the first run, with every secret generated here;
# 3. creates the data folders under DATA_ROOT (default /srv/data);
# 4. full: starts chat first (no proxy yet) to make its first, System Admin, account
#    (CHAT_ADMIN_USER / CHAT_ADMIN_PASSWORD in .env) and the training app's chat bot;
#    then starts the stack and waits for it to be healthy;
# 5. full: finishes single sign-on set-up (including the vault's sign-on client), makes the
#    organisation's chat team and vault organisation; both: creates the break-glass Super Admin;
#    installs the hand-over units for Admin -> Certificate and Admin -> Updates (systemd) and the
#    trusted release keys (release-keys/ -> /etc/prashikshan/release-keys/).
# Safe to run again: existing secrets and data are kept.
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

DOMAIN=""
EDITION_ARG=""
MOCK=0
IMAGES=""
IMAGES_KEY=""
ADMIN_FROM=""
CERT_ARG=""
TEST_SERVER_ARG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --edition) EDITION_ARG="${2:-}"; shift 2 ;;
    --mock-ad) MOCK=1; shift ;;
    --images) IMAGES="${2:-}"; shift 2 ;;
    --images-key) IMAGES_KEY="${2:-}"; shift 2 ;;
    --admin-from) ADMIN_FROM="${2:-}"; shift 2 ;;
    --self-signed) CERT_ARG=builtin; shift ;;
    --certificate) CERT_ARG="${2:-}"; shift 2 ;;
    --test-server) TEST_SERVER_ARG=1; shift ;;
    --not-test-server) TEST_SERVER_ARG=0; shift ;;
    -h|--help) sed -n '2,36p' "$0"; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

case "$EDITION_ARG" in
  ""|standalone|full) ;;
  *) die "--edition must be standalone or full" ;;
esac
case "$CERT_ARG" in
  ""|builtin|organisation) ;;
  plain-http) CERT_ARG=http ;;
  *) die "--certificate must be builtin, organisation or plain-http" ;;
esac
if [ "$MOCK" = "1" ]; then
  [ "$EDITION_ARG" != "standalone" ] || die "--mock-ad is for the full edition (it is a stand-in directory for single sign-on)"
  EDITION_ARG=full
fi

need docker
need openssl
docker compose version >/dev/null 2>&1 || die "the Docker Compose plugin is required"
[ "$(id -u)" -eq 0 ] || die "run as root (it creates folders under the data root and sets owners)"

# 1. Images ---------------------------------------------------------------
if [ -n "$IMAGES" ]; then
  [ -f "$IMAGES/SHA256SUMS" ] || die "$IMAGES/SHA256SUMS not found"
  if [ -n "$IMAGES_KEY" ]; then
    say "checking the signature of SHA256SUMS"
    openssl dgst -sha256 -verify "$IMAGES_KEY" -signature "$IMAGES/SHA256SUMS.sig" "$IMAGES/SHA256SUMS" >/dev/null \
      || die "SHA256SUMS is not signed by $IMAGES_KEY"
  else
    say "warning: no --images-key given, so the package's origin is not checked (only its integrity)"
  fi
  say "checking image archives"
  (cd "$IMAGES" && sha256sum --quiet -c SHA256SUMS) || die "checksum mismatch in $IMAGES"
  # Load only what the list names; any other archive in the folder stops the install.
  listed="$(sed -n 's#^[0-9a-f]\{64\} [ *]\(\./\)\{0,1\}\([^/]*\.tar\)$#\2#p' "$IMAGES/SHA256SUMS")"
  [ -n "$listed" ] || die "SHA256SUMS in $IMAGES names no image archives"
  for tarball in "$IMAGES"/*.tar; do
    [ -e "$tarball" ] || continue
    printf '%s\n' "$listed" | grep -Fqx "$(basename "$tarball")" \
      || die "$(basename "$tarball") is in $IMAGES but not in SHA256SUMS; remove it or rebuild the package"
  done
  while IFS= read -r name; do
    say "loading $name"
    docker load -i "$IMAGES/$name" >/dev/null
  done <<<"$listed"
fi

# 2. Settings and secrets -------------------------------------------------
gen() { openssl rand -hex "${1:-24}"; }
# Any secret that is missing or still a placeholder is generated (first run, or a
# standalone install becoming full). Existing values are never replaced. Secrets of the
# full edition are generated in standalone too, unused, so a later switch needs no edit.
fill_secret() {
  local key="$1" len="$2" cur
  cur="$(env_get "$key")"
  if [ -z "$cur" ] || [ "$cur" = "change-me" ]; then
    env_set "$key" "$(gen "$len")"
  fi
}
umask 077
if [ ! -f "$ENV_FILE" ]; then
  [ -n "$DOMAIN" ] || die "first run: give --domain (for example example.test)"
  say "writing $ENV_FILE with new secrets"
  # Copied under a temporary name and renamed: a power cut must not leave an empty .env
  # that the next run would take for a finished one.
  cp "$ROOT/.env.example" "$ENV_FILE.tmp.new"
  sync -- "$ENV_FILE.tmp.new" 2>/dev/null || sync
  mv -f -- "$ENV_FILE.tmp.new" "$ENV_FILE"
  env_set EDITION "${EDITION_ARG:-standalone}"
  env_set BASE_DOMAIN "$DOMAIN"
  env_set APP_URL "https://training.$DOMAIN"
  env_set SSO_URL "https://sso.$DOMAIN"
  env_set CHAT_URL "https://chat.$DOMAIN"
  env_set VAULT_URL "https://vault.$DOMAIN"
  [ ! -s "$ROOT/VERSION" ] || env_set APP_VERSION "$(tr -d '[:space:]' <"$ROOT/VERSION")"
  [ -z "$ADMIN_FROM" ] || env_set SSO_ADMIN_ALLOW_FROM "$ADMIN_FROM"
fi
# A .env without EDITION was installed before editions existed: that was the full design.
CURRENT="$(edition)"
EDITION="${EDITION_ARG:-$CURRENT}"
# Chat's first administrator gets the password in .env; a password new to .env is also
# given to an account that already exists (see step 4).
CHAT_PW_NEW=0
case "$(env_get CHAT_ADMIN_PASSWORD)" in ""|change-me) CHAT_PW_NEW=1 ;; esac
for key in POSTGRES_PASSWORD APP_DB_PASSWORD KC_DB_PASSWORD CHAT_DB_PASSWORD \
           KC_ADMIN_PASSWORD KC_APP_CLIENT_SECRET KC_CHAT_CLIENT_SECRET KC_VAULT_CLIENT_SECRET \
           CHAT_ADMIN_PASSWORD VAULT_SYNC_PASSWORD; do
  fill_secret "$key" 24
done
fill_secret DJANGO_SECRET_KEY 32
# Settings added after a .env was first written get their defaults.
[ -n "$(env_get CHAT_TEAM)" ] || env_set CHAT_TEAM training
[ -n "$(env_get VAULT_SYNC_EMAIL)" ] || env_set VAULT_SYNC_EMAIL vault-sync@appliance.invalid
fill_secret VAULT_ADMIN_TOKEN 32
fill_secret BOOTSTRAP_ADMIN_PASSWORD 12
if [ "$MOCK" = "1" ] && [ "$(env_get USE_MOCK_AD)" != "1" ]; then
  say "stand-in directory: filling the directory settings"
  env_set USE_MOCK_AD 1
  env_set LDAP_URL "ldap://dc1.mockad.test:389"
  env_set LDAP_BIND_DN "svc-keycloak@mockad.test"
  env_set LDAP_BIND_PASSWORD "Kc$(gen 12)"
  env_set LDAP_USERS_DN "OU=Training,DC=mockad,DC=test"
  env_set LDAP_GROUPS_DN "OU=Training,DC=mockad,DC=test"
  env_set LDAP_CHAT_ID_ATTRIBUTE uidNumber
  env_set MOCK_AD_ADMIN_PASSWORD "Ad$(gen 12)"
  env_set MOCK_AD_USER_PASSWORD "Us$(gen 12)"
fi
chmod 600 "$ENV_FILE"
say "edition: $EDITION"

if [ "$EDITION" = "full" ]; then
  if grep -q '=change-me' "$ENV_FILE"; then
    die "$ENV_FILE still has 'change-me' values (directory settings?). Edit them, then run again."
  fi
  # The directory bind password must not cross the network in clear text.
  case "$(env_get LDAP_URL)" in
    ldaps://*) ;;
    *)
      if [ "$(env_get USE_MOCK_AD)" != "1" ] && [ "$(env_get LDAP_ALLOW_PLAIN)" != "1" ]; then
        die "LDAP_URL must start with ldaps:// (set LDAP_ALLOW_PLAIN=1 in .env only if the link is otherwise protected)"
      fi
      ;;
  esac
elif grep -v '^LDAP_' "$ENV_FILE" | grep -q '=change-me'; then
  die "$ENV_FILE still has 'change-me' values. Edit them, then run again."
fi
# The checks passed: record the edition (a switch is kept only now).
if [ "$(env_get EDITION)" != "$EDITION" ]; then
  [ -z "$(env_get EDITION)" ] || say "switching edition: $CURRENT -> $EDITION (data of the $CURRENT edition stays on disk)"
  env_set EDITION "$EDITION"
fi
# Plain "docker compose ..." in this folder then uses the same files as these scripts.
env_set COMPOSE_FILE "$(edition_files "$EDITION" | paste -sd: -)"
# Test server mark: only a machine marked here accepts unsigned test update packages.
if [ -n "$TEST_SERVER_ARG" ]; then
  env_set TEST_SERVER "$TEST_SERVER_ARG"
fi
if [ "$(env_get UPDATE_ALLOW_TEST_PACKAGES)" = "1" ] && [ "$(env_get TEST_SERVER)" != "1" ]; then
  say "note: UPDATE_ALLOW_TEST_PACKAGES is no longer read; unsigned test packages need a test server (install.sh --test-server)"
fi
if [ "$(env_get TEST_SERVER)" = "1" ]; then
  say "this server is marked as a TEST SERVER: unsigned test update packages are accepted (never use this mark in production)"
fi

# 3. Data folders -----------------------------------------------------------
DATA="$(data_root)"
say "data folders under $DATA"
install -d -m 0755 "$DATA"
dirs=(postgres app certs proxy/data proxy/config)
if [ "$EDITION" = "full" ]; then
  dirs+=(chat/config chat/data chat/logs chat/plugins chat/client-plugins vault)
  [ "$(env_get USE_MOCK_AD)" != "1" ] || dirs+=(mock-ad)
fi
for d in "${dirs[@]}"; do
  install -d -m 0750 "$DATA/$d"
done
# Admin -> Updates: bundles uploaded or copied in, kept bundles, and requests to the update unit.
install -d -m 0750 "$DATA/app/updates" "$DATA/app/updates/inbox" "$DATA/app/updates/archive" "$DATA/app/updates/requests"
chown -R 10001:10001 "$DATA/app"      # app container user
[ "$EDITION" != "full" ] || chown -R 2000:2000 "$DATA/chat"   # mattermost container user
# The folder stays readable (sign-on reads directory-ca.pem from it as a non-root user);
# the private key is root-only, so only the proxy (root in its container) can read it.
chmod 0755 "$DATA/certs"

install -d -m 0755 "$DATA/certs/public"   # public files only (app: read-only; port-80 helper page)
# Full edition: the directory CA the sign-on server trusts (root-owned copy, written by
# scripts/directory-ca.sh; sso reads it at /certs/directory-ca), and the folder the wizard stores
# its upload in (the app's own).
if [ "$EDITION" = "full" ]; then
  install -d -m 0755 "$DATA/certs/directory-ca"
  install -d -m 0750 -o 10001 -g 10001 "$DATA/app/directory"
  install -d -m 0755 -o 10001 -g 10001 "$DATA/app/directory/ca"
fi

# Certificate: the choice given now, else the one kept in .env, else (first install, or an
# install made before the choice existed) your certificate when its files are there, else the
# built-in certificate.
if [ -n "$CERT_ARG" ]; then
  TLS="$CERT_ARG"
elif [ -n "$(env_get TLS_MODE)" ]; then
  TLS="$(tls_mode)"
elif [ -f "$DATA/certs/fullchain.pem" ] && [ -f "$DATA/certs/privkey.pem" ]; then
  TLS=organisation
else
  TLS=builtin
fi
if [ "$TLS" = "http" ] && [ "$EDITION" = "full" ]; then
  [ -z "$CERT_ARG" ] || die "--certificate plain-http is for the standalone edition only: the vault and single sign-on need HTTPS"
  say "plain HTTP is not offered in the full edition (the vault and single sign-on need HTTPS): using the built-in certificate"
  TLS=builtin
fi
case "$TLS" in
  organisation)
    [ -f "$DATA/certs/fullchain.pem" ] && [ -f "$DATA/certs/privkey.pem" ] \
      || die "--certificate organisation: put your certificate at $DATA/certs/fullchain.pem and its key at $DATA/certs/privkey.pem first"
    chmod 0600 "$DATA/certs/privkey.pem"
    while IFS= read -r h; do
      openssl x509 -in "$DATA/certs/fullchain.pem" -noout -checkhost "$h" 2>/dev/null | grep -q 'does match' \
        || die "the certificate in $DATA/certs/fullchain.pem does not cover $h"
    done < <(served_hosts "$EDITION")
    openssl x509 -in "$DATA/certs/fullchain.pem" -noout -checkend 0 >/dev/null 2>&1 \
      || die "the certificate in $DATA/certs/fullchain.pem has expired"
    say "certificate: your organisation's, in $DATA/certs"
    env_set TLS_CERT_ARGS "/certs/fullchain.pem /certs/privkey.pem"
    env_set PLAIN_HTTP 0
    ;;
  builtin)
    say "certificate: the built-in one (install its root once on each PC: http://training.$(base_domain)/)"
    ensure_builtin_root
    env_set TLS_CERT_ARGS internal
    env_set TLS_SELF_SIGNED 1
    env_set PLAIN_HTTP 0
    ;;
  http)
    say "certificate: none, plain HTTP (standalone edition, private network only; sign-in cookies are not marked Secure)"
    env_set PLAIN_HTTP 1
    ;;
esac
env_set TLS_MODE "$TLS"

# Every image this edition needs must already be on the host (nothing is pulled).
missing=""
for img in $(compose config --images | sort -u); do
  docker image inspect "$img" >/dev/null 2>&1 || missing="$missing $img"
done
[ -z "$missing" ] || die "images missing for the $EDITION edition:$missing (load the $EDITION package with --images)"

# 4. Start ----------------------------------------------------------------
# The app tree (copied or unpacked just before this run) and .env go to the disk before
# anything restarts: a power cut right after a deploy must not leave zero-byte files.
flush_to_disk
say "database"
compose up -d --no-build --pull never --wait --wait-timeout 300 db
# Creates any database this edition needs that does not exist yet (for example after
# switching from standalone to full); existing ones are left alone.
compose exec -T db bash /docker-entrypoint-initdb.d/10-create-databases.sh

if [ "$EDITION" = "full" ]; then
  # Chat makes its first account System Admin. Start chat (and what it needs) without the
  # proxy, so nobody on the network can reach it, and make that account here: CHAT_ADMIN_USER
  # with CHAT_ADMIN_PASSWORD from .env (never printed). Password sign-in is off in
  # chat/mattermost.env, so it is used with mmctl --local (chat/README.md, "Administrators").
  say "starting chat without the proxy"
  compose up -d --no-build --pull never --wait --wait-timeout 600 chat
  mm() { compose exec -T chat /mattermost/bin/mmctl --local "$@"; }
  # "mmctl user list" prints one "id: name (e-mail)" line per account.
  chat_users="$(mm user list --all 2>/dev/null || true)"
  CHAT_ADMIN="$(env_get CHAT_ADMIN_USER)"
  if [ -z "$CHAT_ADMIN" ]; then
    # Installations made before this setting reserved the first account as "chat-setup".
    case "$chat_users" in *": chat-setup ("*) CHAT_ADMIN=chat-setup ;; *) CHAT_ADMIN=chat-admin ;; esac
    env_set CHAT_ADMIN_USER "$CHAT_ADMIN"
  fi
  case "$chat_users" in
    *": $CHAT_ADMIN ("*)
      if [ "$CHAT_PW_NEW" = "1" ]; then
        say "chat: giving the first administrator the password now in .env"
        mm user change-password "$CHAT_ADMIN" --password "$(env_get CHAT_ADMIN_PASSWORD)" >/dev/null \
          || die "could not set the chat administrator's password"
      else
        say "chat: first administrator already made"
      fi
      ;;
    *)
      case "$chat_users" in
        *@*) say "chat already has accounts made before this check: list its System Admins (chat/README.md)" ;;
      esac
      say "chat: making the first administrator ($CHAT_ADMIN)"
      mm user create --system-admin --username "$CHAT_ADMIN" --email "$CHAT_ADMIN@appliance.invalid" \
        --password "$(env_get CHAT_ADMIN_PASSWORD)" >/dev/null \
        || die "could not create the chat administrator; the proxy is not started"
      ;;
  esac
  mm roles system-admin "$CHAT_ADMIN" >/dev/null || die "could not make $CHAT_ADMIN a chat administrator"
  # One organisation, one team: people join it (it is open to every chat account, and only
  # directory accounts exist) but cannot make teams of their own.
  mm permissions remove system_user create_team >/dev/null 2>&1 \
    || say "warning: could not stop chat users from making teams"
  # The training app's bot: it makes each batch's private channel and adds its people. Its
  # token goes to .env only; the app reads it from there (CHAT_BOT_TOKEN).
  CHAT_BOT="training-app"
  # (mmctl cannot make a bot in local mode: make an account, then turn it into a bot. Its
  # password is random, never kept, and unusable: a bot cannot sign in.)
  case "$(mm bot list --all 2>/dev/null || true)" in
    *": $CHAT_BOT("*) ;;
    *)
      say "chat: making the training app's bot"
      case "$(mm user list --all 2>/dev/null || true)" in
        *": $CHAT_BOT ("*) ;;
        *)
          mm user create --username "$CHAT_BOT" --email "$CHAT_BOT@appliance.invalid" \
            --password "Tb-$(gen 24)" >/dev/null || die "could not create the chat bot"
          ;;
      esac
      mm user convert "$CHAT_BOT" --bot >/dev/null || die "could not turn $CHAT_BOT into a bot"
      ;;
  esac
  if [ -z "$(env_get CHAT_BOT_TOKEN)" ]; then
    bot_token="$(mm token generate "$CHAT_BOT" "training app" --json 2>/dev/null \
      | sed -n 's/.*"token": *"\([A-Za-z0-9]*\)".*/\1/p' | head -n1)"
    [ -n "$bot_token" ] || die "could not make the chat bot's token"
    env_set CHAT_BOT_TOKEN "$bot_token"
    unset bot_token
  fi

  # The vault signs people on through the sign-on server's public name (via the proxy), so it
  # must trust the certificate the proxy shows: certs/appliance-ca.pem (lib.sh).
  write_appliance_trust || true
fi
say "starting the stack"
flush_to_disk
# --remove-orphans: after a switch to standalone, the full edition's containers are
# removed (their data folders are kept).
compose up -d --no-build --pull never --remove-orphans --wait --wait-timeout 600
# The proxy reads its files (Caddyfile, front/) only when it starts: restart it so a new version
# of them takes effect even when its container was not recreated.
compose restart proxy >/dev/null

# 5. Finish set-up ----------------------------------------------------------
if [ "$EDITION" = "full" ]; then
  say "single sign-on: client scope, vault client and first directory sync"
  compose exec -T sso bash -s <"$ROOT/identity/sso-bootstrap.sh"
  if write_appliance_trust; then
    say "vault: trusting the appliance certificate for single sign-on"
    compose restart vault >/dev/null
    compose up -d --no-build --pull never --wait --wait-timeout 300 vault
  fi
  # Admin -> Directory sign-on: the app's own limited client in the sign-on server (made or
  # updated; safe to run again). The administrator's name and password are handed to this one
  # command only and never printed.
  say "directory sign-on: the app's access to the sign-on server"
  KC_ADMIN_USER="$(env_get KC_ADMIN_USER)" KC_ADMIN_PASSWORD="$(env_get KC_ADMIN_PASSWORD)" \
    compose exec -T -e KC_ADMIN_USER -e KC_ADMIN_PASSWORD app python manage.py directory_setup \
    || say "warning: the directory sign-on set-up did not finish; run this script again"
  # The organisation's chat team and vault organisation, made by the app through the services'
  # own interfaces on the internal network. The vault admin token is handed to this one command
  # only (it lets the app's vault account register).
  say "chat and vault: the organisation's team and organisation"
  setup_ok=1
  # The bot never holds System Admin: it needs to make private channels in the organisation's team and
  # add people to them, which a team administrator of that one team can do. The chat administrator
  # makes (or opens) the team and makes the bot its team administrator, with a token made for this
  # one step and revoked straight after (chat's local mode cannot set team roles itself).
  chat_team_setup() {
    local json tok tid rc=0
    json="$(mm token generate "$CHAT_ADMIN" "installer: team set-up (revoked at once)" --json 2>/dev/null)" || return 1
    tok="$(printf '%s\n' "$json" | sed -n 's/.*"token": *"\([A-Za-z0-9]*\)".*/\1/p' | head -n1)"
    tid="$(printf '%s\n' "$json" | sed -n 's/.*"id": *"\([A-Za-z0-9]*\)".*/\1/p' | head -n1)"
    unset json
    [ -n "$tok" ] && [ -n "$tid" ] || return 1
    CHAT_SETUP_TOKEN="$tok" compose exec -T -e CHAT_SETUP_TOKEN -e CHAT_BOT_USER="$CHAT_BOT" app \
      python manage.py shell <"$ROOT/scripts/chat-team-setup.py" || rc=1
    unset tok
    mm token revoke "$tid" >/dev/null 2>&1 \
      || say "warning: could not revoke the installer's chat token: run mmctl --local token revoke $tid"
    return "$rc"
  }
  chat_team_setup || setup_ok=0
  VAULT_ADMIN_TOKEN="$(env_get VAULT_ADMIN_TOKEN)" \
    compose exec -T -e VAULT_ADMIN_TOKEN app python manage.py setup_services || setup_ok=0
  # Older installations made the bot a System Admin for set-up. Take it back. Chat refuses to
  # demote "the last System Admin" counting people only, not bots: when the chat administrator is
  # the only person with the role, the bot is turned into a plain account for a moment (same id;
  # its token stays), demoted, and turned back into a bot.
  bot_is_admin() { mm user search "$CHAT_BOT" --json 2>/dev/null | grep -q '"roles": *"[^"]*system_admin'; }
  if bot_is_admin; then mm roles member "$CHAT_BOT" >/dev/null 2>&1 || true; fi
  if bot_is_admin; then
    mm user convert "$CHAT_BOT" --user --email "$CHAT_BOT@appliance.invalid" --password "Tb-$(gen 24)" >/dev/null 2>&1 || true
    mm roles member "$CHAT_BOT" >/dev/null 2>&1 || true
    mm user convert "$CHAT_BOT" --bot >/dev/null 2>&1 || die "could not turn $CHAT_BOT back into a bot: run mmctl --local user convert $CHAT_BOT --bot"
  fi
  ! bot_is_admin || die "could not take System Admin back from the chat bot ($CHAT_BOT): run mmctl --local roles member $CHAT_BOT"
  [ "$setup_ok" = "1" ] || say "warning: chat or vault set-up did not finish; run this script again (the app retries every few minutes too)"
fi
# Public certificate files for the app and the "Trust this server" page on port 80.
publish_certificate_state
# Release keys the update script trusts (the project's, shipped in release-keys/; an organisation's
# own beside them in /etc/prashikshan/release-keys/), and their public copies for Admin -> Updates.
install_release_keys
publish_update_state
# First-install date for the licence page ("Installed on"); never overwritten.
# Written as the app's user: the folder is the app's, and root never writes through a link there.
if command -v setpriv >/dev/null 2>&1 && ! as_app test -s "$DATA/app/INSTALLED_ON"; then
  date -u +%F | as_app tee -- "$DATA/app/INSTALLED_ON" >/dev/null && as_app chmod 0644 -- "$DATA/app/INSTALLED_ON" \
    || say "note: the install date could not be recorded for the licence page"
fi
# Admin -> Certificate hands its requests to scripts/apply-certificate.sh through a systemd path
# unit (the app itself cannot restart the proxy: no Docker socket, no privileges).
if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
  install -d -m 0750 "$DATA/app/certificate"
  chown 10001:10001 "$DATA/app/certificate"
  cat >/etc/systemd/system/prashikshan-certificate.service <<UNIT
[Unit]
Description=Prashikshan OS: apply a certificate change requested in Admin -> Certificate
After=docker.service
Requires=docker.service
# At most five runs in ten minutes, whatever the app writes.
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
Type=oneshot
ExecStart="$ROOT/scripts/apply-certificate.sh" --from-app
NoNewPrivileges=yes
PrivateTmp=yes
UMask=0077
# Sandboxing that costs the script nothing (it needs docker, its own folders and setpriv only).
ProtectKernelModules=yes
ProtectKernelTunables=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
LockPersonality=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
SystemCallArchitectures=native
TimeoutStartSec=900
UNIT
  cat >/etc/systemd/system/prashikshan-certificate.path <<UNIT
[Unit]
Description=Prashikshan OS: watch for a certificate change requested in the app

[Path]
PathExists=$DATA/app/certificate/request
Unit=prashikshan-certificate.service
TriggerLimitIntervalSec=60
TriggerLimitBurst=5

[Install]
WantedBy=paths.target
UNIT
  chmod 0644 /etc/systemd/system/prashikshan-certificate.service /etc/systemd/system/prashikshan-certificate.path
  systemctl daemon-reload
  systemctl enable --now prashikshan-certificate.path >/dev/null 2>&1 \
    || say "warning: could not start prashikshan-certificate.path; certificate changes from the app then need: sudo scripts/apply-certificate.sh --from-app"
else
  say "note: no systemd here, so certificate changes made in the app are applied with: sudo scripts/apply-certificate.sh --from-app"
fi
# Full edition: a directory CA uploaded in Admin -> Directory sign-on reaches the sign-on server
# through scripts/directory-ca.sh, started by systemd/prashikshan-directory-ca.path when the
# wizard's file changes (it checks the file and restarts only sso). Run once now for an upload
# made before this install.
if [ "$EDITION" = "full" ]; then
  if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
    for unit in prashikshan-directory-ca.service prashikshan-directory-ca.path; do
      sed -e "s|@ROOT@|$ROOT|g" -e "s|@DATA@|$DATA|g" "$ROOT/systemd/$unit" >"/etc/systemd/system/$unit.new"
      chmod 0644 "/etc/systemd/system/$unit.new"
      mv -f "/etc/systemd/system/$unit.new" "/etc/systemd/system/$unit"
    done
    systemctl daemon-reload
    systemctl enable prashikshan-directory-ca.path >/dev/null 2>&1 || true
    systemctl restart prashikshan-directory-ca.path >/dev/null 2>&1 \
      || say "warning: could not start prashikshan-directory-ca.path; after uploading a directory CA run: sudo scripts/directory-ca.sh"
  else
    say "note: no systemd here, so after uploading a directory CA in the app run: sudo scripts/directory-ca.sh"
  fi
  "$ROOT/scripts/directory-ca.sh" || say "warning: the directory CA certificate was not taken over (see above)"
elif [ -f /etc/systemd/system/prashikshan-directory-ca.path ] && command -v systemctl >/dev/null 2>&1; then
  systemctl disable --now prashikshan-directory-ca.path >/dev/null 2>&1 || true
fi
# Admin -> Updates hands Apply and Roll back to scripts/update.sh through a systemd path unit in
# the same way (systemd/prashikshan-update.*): a fixed command, one request at a time.
if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
  command -v setpriv >/dev/null 2>&1 || say "warning: setpriv (util-linux) is missing: updates from the app need it"
  for unit in prashikshan-update.service prashikshan-update.path; do
    sed -e "s|@ROOT@|$ROOT|g" -e "s|@DATA@|$DATA|g" "$ROOT/systemd/$unit" >"/etc/systemd/system/$unit.new"
    chmod 0644 "/etc/systemd/system/$unit.new"
    mv -f "/etc/systemd/system/$unit.new" "/etc/systemd/system/$unit"
  done
  systemctl daemon-reload
  systemctl enable prashikshan-update.path >/dev/null 2>&1 || true
  systemctl restart prashikshan-update.path >/dev/null 2>&1 \
    || say "warning: could not start prashikshan-update.path; updates from the app then need: sudo scripts/update.sh --from-app"
else
  say "note: no systemd here, so updates confirmed in the app are applied with: sudo scripts/update.sh --from-app"
fi

say "break-glass Super Admin"
# The password is handed to this one command only (never part of a container's settings,
# so "docker inspect" does not show it). It must be changed at first sign-in.
BOOTSTRAP_ADMIN_PASSWORD="$(env_get BOOTSTRAP_ADMIN_PASSWORD)" \
  compose exec -T -e BOOTSTRAP_ADMIN_PASSWORD app python manage.py bootstrap_admin

MANIFEST_SHA="$(compose exec -T app sha256sum /app/integrity.sha256 2>/dev/null | cut -d' ' -f1 || true)"

if [ "$EDITION" = "full" ]; then
  cat <<MSG

Prashikshan OS (full edition) is running.
App integrity manifest SHA-256: ${MANIFEST_SHA:-unknown} (compare with the build log of this release).
  Training : $(env_get APP_URL)
  Chat     : $(env_get CHAT_URL)
  Vault    : $(env_get VAULT_URL)   (admin page: /admin, token VAULT_ADMIN_TOKEN in .env)
  Sign-on  : $(env_get SSO_URL)     (console: /admin, user $(env_get KC_ADMIN_USER))
Break-glass Super Admin: $(env_get BOOTSTRAP_ADMIN_USER), password BOOTSTRAP_ADMIN_PASSWORD in
$ENV_FILE (must be changed at first sign-in at /login/local/).
Chat: team $(env_get CHAT_TEAM) is open to every directory account; each live batch gets a private
channel from the app. Chat's first administrator is $(env_get CHAT_ADMIN_USER) (password CHAT_ADMIN_PASSWORD
in .env; chat has no password sign-in, so use mmctl). To make a directory person a chat
administrator after their first chat sign-in:
  docker compose exec chat /mattermost/bin/mmctl --local roles system-admin <user name>
Vault: people sign in with single sign-on; the app gives each batch's people their collection
in the organisation it owns. The browser add-on must be installed by IT (vault/README.md).
Admin pages (sign-on console, vault /admin) answer only: $(env_get SSO_ADMIN_ALLOW_FROM)
Check before going live: LDAP_GROUPS_DN ($(env_get LDAP_GROUPS_DN)) must be an OU that only
directory administrators can write to, because group names there decide roles.
Keep .env readable by root only, and back it up with the data (scripts/backup-data.sh).
MSG
else
  cat <<MSG

Prashikshan OS (standalone edition) is running.
App integrity manifest SHA-256: ${MANIFEST_SHA:-unknown} (compare with the build log of this release).
  Training : $(env_get APP_URL)
Super Admin: $(env_get BOOTSTRAP_ADMIN_USER), first password BOOTSTRAP_ADMIN_PASSWORD in
$ENV_FILE (must be changed at first sign-in). Then add or import people in the app:
each new account gets a one-time temporary password, printable as a first sign-in slip.
Keep .env readable by root only, and back it up with the data (scripts/backup-data.sh).
MSG
fi
