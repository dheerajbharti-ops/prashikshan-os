#!/usr/bin/env bash
# Change the certificate the proxy shows. Admin -> Certificate hands its requests to this
# script; it can also be run by hand.
#
#   sudo scripts/apply-certificate.sh --builtin
#   sudo scripts/apply-certificate.sh --organisation FULLCHAIN.pem KEY.pem [--ca CA.pem]
#   sudo scripts/apply-certificate.sh --plain-http --yes      (standalone edition only)
#   sudo scripts/apply-certificate.sh --from-app              (run by prashikshan-certificate.service)
#   sudo scripts/apply-certificate.sh --publish               (rewrite the public files only)
#   sudo scripts/apply-certificate.sh --status
#
# --builtin       the built-in certificate (the default): Caddy's local authority, whose root
#                 (10 years) lives in the data folder and is never replaced, so PCs trust it once.
# --organisation  your organisation's certificate: the full chain (server certificate first)
#                 and its unencrypted private key, PEM. Its names must cover training.<domain>
#                 and, in the full edition, sso., chat. and vault. (or a wildcard). Full edition:
#                 the vault must trust it, so give --ca (your root CA) unless the chain ends with it.
#                 A .pfx file: upload it in the app, or convert it first with openssl pkcs12.
# --plain-http    no certificate, plain HTTP: standalone edition only, for a private network where
#                 nobody can intercept traffic. Sign-in cookies lose their Secure flag. Refused in
#                 the full edition: the vault and single sign-on need HTTPS.
#
# How the app hands over (it cannot reload the proxy itself: its container is read-only, has no
# Docker socket and no privileges): the app writes a request folder, <data>/app/certificate/request/
# (request.txt; for --organisation also fullchain.pem, privkey.pem 0600 and ca.pem). The systemd
# path unit prashikshan-certificate.path (installed by install.sh) sees it and starts this script
# as root with --from-app. The script first moves the folder out of the app's reach and locks it,
# checks every file (plain files only, small, the expected names), checks the certificate again
# with openssl, installs it, restarts the proxy, checks what the proxy now shows, and puts the
# previous certificate back if that check fails. The result goes to <data>/certs/public/status.txt,
# which the app reads (read-only); the private key is shredded from the request folder.
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

ACTION=""
CHAIN_IN=""
KEY_IN=""
CA_IN=""
YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --builtin) ACTION=builtin; shift ;;
    --organisation) ACTION=organisation; CHAIN_IN="${2:-}"; KEY_IN="${3:-}"; shift 3 || die "--organisation needs FULLCHAIN.pem KEY.pem" ;;
    --ca) CA_IN="${2:-}"; shift 2 ;;
    --plain-http) ACTION=http; shift ;;
    --yes) YES=1; shift ;;
    --from-app) ACTION=from-app; shift ;;
    --publish) ACTION=publish; shift ;;
    --status) ACTION=status; shift ;;
    -h|--help) sed -n '2,35p' "$0"; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done
[ -n "$ACTION" ] || die "say what to do: --builtin, --organisation, --plain-http, --from-app, --publish or --status (see --help)"
[ "$(id -u)" -eq 0 ] || die "run as root (it changes the certificate and restarts the proxy)"
[ -f "$ENV_FILE" ] || die "$ENV_FILE not found: nothing installed here"
need docker
need openssl
need flock

DATA="$(data_root)"
ED="$(edition)"
REQ="$DATA/app/certificate/request"

if [ "$ACTION" = "status" ]; then
  echo "edition: $ED"
  echo "certificate: $(tls_mode)"
  cat "$DATA/certs/public/status.txt" 2>/dev/null || true
  [ ! -e "$REQ" ] || echo "a request from the app is waiting: run with --from-app"
  exit 0
fi

install -d -m 0755 "$DATA/certs"
exec 9>"$DATA/.certificate.lock"
flock -w 600 9 || die "another certificate change is still running"

if [ "$ACTION" = "publish" ]; then
  publish_certificate_state
  say "public certificate files written to $DATA/certs/public"
  exit 0
fi

WORK="$(mktemp -d "$DATA/.certificate-work.XXXXXX")"
cleanup() {
  local f
  for f in "$WORK/req/privkey.pem" "$WORK/in/privkey.pem" "$WORK/before/privkey.pem"; do
    if [ -f "$f" ] && [ ! -L "$f" ]; then shred -u "$f" 2>/dev/null || rm -f "$f"; fi
  done
  rm -rf "$WORK"
}
trap cleanup EXIT
install -d -m 0700 "$WORK/in" "$WORK/before"

REQ_ID="cli"
REQ_BY="root"
CONFIRM=0

refuse() {
  record_certificate_result "$REQ_ID" refused "${ACTION}" "$REQ_BY" "$1"
  publish_certificate_state
  die "$1"
}

# A plain file inside the locked request folder, at most $2 bytes: copied to $3.
take_file() {
  local src="$WORK/req/$1" max="$2" dest="$3" size
  [ ! -L "$src" ] && [ -f "$src" ] || return 1
  size="$(stat -c %s "$src")"
  [ "$size" -gt 0 ] && [ "$size" -le "$max" ] || return 1
  cat "$src" >"$dest"
}

if [ "$ACTION" = "from-app" ]; then
  if [ ! -e "$REQ" ] && [ ! -L "$REQ" ]; then
    say "no request from the app is waiting"
    exit 0
  fi
  # Out of the app's reach first (the folder is the app's; this one is root-only), then locked,
  # so nothing in it can change under us. A link is moved as a link and refused. The move is made
  # from inside the app's certificate folder after checking that it really is that folder: the app
  # owns it and could swap it for a link, which must never make root move (and then delete) a
  # "request" somewhere else.
  cert_dir="$(cd -P -- "$DATA/app" 2>/dev/null && pwd -P)/certificate"
  (
    cd -P -- "$DATA/app/certificate" 2>/dev/null || exit 1
    [ "$(pwd -P)" = "$cert_dir" ] || exit 1
    mv -T -- request "$WORK/req"
  ) || refuse "the request from the app is not in the app's certificate folder (a link?)"
  if [ -L "$WORK/req" ] || [ ! -d "$WORK/req" ]; then
    refuse "the request from the app is not a plain folder"
  fi
  chown root:root "$WORK/req"
  chmod 0700 "$WORK/req"
  take_file request.txt 4096 "$WORK/in/request.txt" || refuse "the request has no readable request.txt"
  MODE_REQ=""
  while IFS='=' read -r k v; do
    case "$k" in
      id) [[ $v =~ ^[0-9a-f]{32}$ ]] && REQ_ID="$v" ;;
      mode) [[ $v =~ ^(builtin|organisation|http)$ ]] && MODE_REQ="$v" ;;
      by) [[ $v =~ ^[A-Za-z0-9._@+-]{1,150}$ ]] && REQ_BY="$v" ;;
      confirm_plain_http) [ "$v" = "1" ] && CONFIRM=1 ;;
      "") ;;
      *) ;;
    esac
  done <"$WORK/in/request.txt"
  [ "$REQ_ID" != "cli" ] || refuse "the request has no valid id"
  ACTION="$MODE_REQ"
  [ -n "$ACTION" ] || refuse "the request does not say which certificate to use"
  for entry in "$WORK/req"/* "$WORK/req"/.[!.]*; do
    [ -e "$entry" ] || [ -L "$entry" ] || continue
    case "$(basename "$entry")" in
      request.txt|fullchain.pem|privkey.pem|ca.pem) ;;
      *) refuse "unexpected file in the request: $(basename "$entry")" ;;
    esac
  done
  if [ "$ACTION" = "organisation" ]; then
    take_file fullchain.pem 65536 "$WORK/in/fullchain.pem" || refuse "the request has no usable fullchain.pem"
    take_file privkey.pem 16384 "$WORK/in/privkey.pem" || refuse "the request has no usable privkey.pem"
    if [ -e "$WORK/req/ca.pem" ] || [ -L "$WORK/req/ca.pem" ]; then
      take_file ca.pem 65536 "$WORK/in/ca.pem" || refuse "the request has an unusable ca.pem"
    fi
  fi
  [ "$ACTION" != "http" ] || YES="$CONFIRM"
  say "request $REQ_ID from $REQ_BY: $ACTION"
elif [ "$ACTION" = "organisation" ]; then
  [ -f "$CHAIN_IN" ] && [ -f "$KEY_IN" ] || die "--organisation needs FULLCHAIN.pem KEY.pem (files)"
  cat "$CHAIN_IN" >"$WORK/in/fullchain.pem"
  (umask 077; cat "$KEY_IN" >"$WORK/in/privkey.pem")
  if [ -n "$CA_IN" ]; then
    [ -f "$CA_IN" ] || die "--ca: $CA_IN not found"
    cat "$CA_IN" >"$WORK/in/ca.pem"
  fi
fi
chmod 0600 "$WORK/in/privkey.pem" 2>/dev/null || true

# Checks of an organisation certificate; prints the reason when it is not usable.
check_organisation() {
  local chain="$WORK/in/fullchain.pem" key="$WORK/in/privkey.pem" a b h start trust
  openssl x509 -in "$chain" -noout 2>/dev/null || { echo "the certificate file is not a PEM certificate"; return 1; }
  openssl pkey -in "$key" -passin pass: -noout 2>/dev/null || { echo "the key file is not an unencrypted PEM private key"; return 1; }
  a="$(openssl x509 -in "$chain" -noout -pubkey | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum)"
  b="$(openssl pkey -in "$key" -passin pass: -pubout -outform DER 2>/dev/null | sha256sum)"
  [ "$a" = "$b" ] || { echo "the private key does not belong to the certificate (the server certificate must come first in the chain)"; return 1; }
  openssl x509 -in "$chain" -noout -checkend 0 >/dev/null 2>&1 || { echo "the certificate has expired"; return 1; }
  start="$(date -u -d "$(openssl x509 -in "$chain" -noout -startdate | cut -d= -f2)" +%s 2>/dev/null || echo 0)"
  [ "$start" -le "$(date -u +%s)" ] || { echo "the certificate is not valid yet"; return 1; }
  while IFS= read -r h; do
    openssl x509 -in "$chain" -noout -checkhost "$h" 2>/dev/null | grep -q 'does match' \
      || { echo "the certificate does not cover $h"; return 1; }
  done < <(served_hosts "$ED")
  if [ -s "$WORK/in/ca.pem" ]; then
    openssl x509 -in "$WORK/in/ca.pem" -noout 2>/dev/null || { echo "the CA file is not a PEM certificate"; return 1; }
  fi
  if [ "$ED" = "full" ]; then
    # The vault checks the sign-on server's certificate with certs/appliance-ca.pem.
    if [ -s "$WORK/in/ca.pem" ]; then trust="$WORK/in/ca.pem"; else trust="$chain"; fi
    openssl verify -CAfile "$trust" -untrusted "$chain" "$chain" >/dev/null 2>&1 \
      || { echo "the full edition needs the organisation's root CA certificate too (the vault must trust the certificate): add it"; return 1; }
  fi
  return 0
}

# Snapshot of what is in use now, to put back if the new certificate does not work.
snapshot() {
  local f
  for f in fullchain.pem privkey.pem ca.pem; do
    if [ -f "$DATA/certs/$f" ]; then cp -p "$DATA/certs/$f" "$WORK/before/$f"; fi
  done
  {
    echo "TLS_MODE=$(env_get TLS_MODE)"
    echo "TLS_CERT_ARGS=$(env_get TLS_CERT_ARGS)"
    echo "PLAIN_HTTP=$(env_get PLAIN_HTTP)"
  } >"$WORK/before/env"
}

rollback() {
  local f k v
  say "putting the previous certificate back"
  for f in fullchain.pem privkey.pem ca.pem; do
    if [ -f "$WORK/before/$f" ]; then cp -p "$WORK/before/$f" "$DATA/certs/$f"; else rm -f "$DATA/certs/$f"; fi
  done
  while IFS='=' read -r k v; do
    env_set "$k" "$v"
  done <"$WORK/before/env"
  restart_front || true
}

# Recreate what the change touches (the proxy; the app when cookies change), then restart the
# proxy so it reads certificate files whose names did not change. Other services are left alone.
restart_front() {
  compose up -d --no-build --pull never --no-deps proxy app app-jobs >/dev/null
  compose restart proxy >/dev/null
}

# What the proxy shows now, checked from this host for every name of the edition.
verify_front() {
  local mode="$1" port host i ok expected
  if [ "$mode" = "http" ]; then
    port="$(env_get HTTP_PORT)"; port="${port:-80}"
    host="training.$(base_domain)"
    for i in $(seq 1 45); do
      if (exec 3<>"/dev/tcp/127.0.0.1/$port" && printf 'GET /healthz HTTP/1.0\r\nHost: %s\r\n\r\n' "$host" >&3 \
          && head -n1 <&3 | grep -q ' 200') 2>/dev/null; then
        return 0
      fi
      sleep 2
    done
    return 1
  fi
  port="$(env_get HTTPS_PORT)"; port="${port:-443}"
  [ "$mode" != "organisation" ] || expected="$(cert_fingerprint "$DATA/certs/fullchain.pem" sha256)"
  while IFS= read -r host; do
    ok=0
    for i in $(seq 1 45); do
      if [ "$mode" = "builtin" ]; then
        if openssl s_client -connect "127.0.0.1:$port" -servername "$host" -verify_hostname "$host" \
            -CAfile "$(builtin_root_dir)/root.crt" -verify_return_error </dev/null >/dev/null 2>&1; then
          ok=1; break
        fi
      else
        if [ "$(openssl s_client -connect "127.0.0.1:$port" -servername "$host" </dev/null 2>/dev/null \
              | openssl x509 -noout -fingerprint -sha256 2>/dev/null | sed 's/^[^=]*=//; s/://g' | tr 'a-f' 'A-F')" = "$expected" ]; then
          ok=1; break
        fi
      fi
      sleep 2
    done
    [ "$ok" = "1" ] || { echo "$host"; return 1; }
  done < <(served_hosts "$ED")
  return 0
}

# Full edition: the vault must trust the new certificate's CA.
refresh_vault_trust() {
  [ "$ED" = "full" ] || return 0
  if write_appliance_trust; then
    say "vault: trusting the new certificate for single sign-on"
    compose restart vault >/dev/null || say "warning: could not restart the vault; run: docker compose restart vault"
  fi
}

case "$ACTION" in
  organisation)
    reason="$(check_organisation)" || refuse "$reason"
    snapshot
    install -m 0644 "$WORK/in/fullchain.pem" "$DATA/certs/fullchain.pem.new"
    install -m 0600 "$WORK/in/privkey.pem" "$DATA/certs/privkey.pem.new"
    mv -f "$DATA/certs/fullchain.pem.new" "$DATA/certs/fullchain.pem"
    mv -f "$DATA/certs/privkey.pem.new" "$DATA/certs/privkey.pem"
    if [ -s "$WORK/in/ca.pem" ]; then
      install -m 0644 "$WORK/in/ca.pem" "$DATA/certs/ca.pem"
    else
      rm -f "$DATA/certs/ca.pem"
    fi
    env_set TLS_MODE organisation
    env_set TLS_CERT_ARGS "/certs/fullchain.pem /certs/privkey.pem"
    env_set PLAIN_HTTP 0
    ;;
  builtin)
    snapshot
    ensure_builtin_root
    # The organisation's files are kept aside (root-only), not deleted.
    if [ -f "$DATA/certs/fullchain.pem" ] || [ -f "$DATA/certs/privkey.pem" ]; then
      rm -rf "$DATA/certs/previous"
      install -d -m 0700 "$DATA/certs/previous"
      for f in fullchain.pem privkey.pem ca.pem; do
        if [ -f "$DATA/certs/$f" ]; then mv -f "$DATA/certs/$f" "$DATA/certs/previous/$f"; fi
      done
    fi
    env_set TLS_MODE builtin
    env_set TLS_CERT_ARGS internal
    env_set TLS_SELF_SIGNED 1
    env_set PLAIN_HTTP 0
    ;;
  http)
    [ "$ED" = "standalone" ] || refuse "plain HTTP is not offered in the full edition: the vault and single sign-on need HTTPS"
    [ "$YES" = "1" ] || refuse "plain HTTP needs an explicit confirmation (--yes, or the tick in the app)"
    snapshot
    env_set TLS_MODE http
    env_set PLAIN_HTTP 1
    ;;
  *) die "nothing to do" ;;
esac

say "restarting the proxy ($ACTION)"
if ! restart_front; then
  rollback
  record_certificate_result "$REQ_ID" failed "$ACTION" "$REQ_BY" "the proxy did not restart; the previous certificate is back"
  publish_certificate_state
  die "the proxy did not restart; the previous certificate is back"
fi
if ! bad_host="$(verify_front "$ACTION")"; then
  rollback
  msg="the proxy did not serve the new setting${bad_host:+ for $bad_host}; the previous certificate is back"
  record_certificate_result "$REQ_ID" failed "$ACTION" "$REQ_BY" "$msg"
  publish_certificate_state
  die "$msg"
fi
refresh_vault_trust
case "$ACTION" in
  organisation) msg="organisation certificate in use, expires $(openssl x509 -in "$DATA/certs/fullchain.pem" -noout -enddate | cut -d= -f2)" ;;
  builtin) msg="built-in certificate in use" ;;
  http) msg="plain HTTP in use (no certificate)" ;;
esac
record_certificate_result "$REQ_ID" ok "$ACTION" "$REQ_BY" "$msg"
publish_certificate_state
say "$msg"
