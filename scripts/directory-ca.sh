#!/usr/bin/env bash
# Full edition: make the sign-on server trust the directory's CA certificate uploaded in
# Admin -> Directory sign-on.
#
#   sudo scripts/directory-ca.sh            (run by prashikshan-directory-ca.service, or by hand)
#   sudo scripts/directory-ca.sh --status
#
# How the app hands over (its container has no Docker socket and cannot restart anything): the
# wizard writes one public file, <data>/app/directory/ca/directory-ca.pem. The systemd path unit
# prashikshan-directory-ca.path (installed by install.sh) sees it change and starts this script as
# root. The script reads that one fixed file as the app's user (a link or anything else the app
# planted gives nothing), at most 64 KB, and accepts it only when it is PEM holding certificates
# and nothing else (no private key) that openssl can read. It then installs a root-owned copy in
# <data>/certs/directory-ca/ (mounted read-only into sso at /certs/directory-ca, which is in
# KC_TRUSTSTORE_PATHS) and restarts only the sso service, which reads trust when it starts.
# Nothing happens when the copy is already the same. When the wizard's file is gone, the copy is
# removed too. The result goes to <data>/certs/public/directory-ca.txt (public, read-only for the app).
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

STATUS_ONLY=0
case "${1:-}" in
  "") ;;
  --status) STATUS_ONLY=1 ;;
  -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
  *) die "unknown option: $1" ;;
esac
[ "$(id -u)" -eq 0 ] || die "run as root (it restarts the sign-on server)"
[ -f "$ENV_FILE" ] || die "$ENV_FILE not found: nothing installed here"
DATA="$(data_root)"
SRC="$DATA/app/directory/ca/directory-ca.pem"
DEST_DIR="$DATA/certs/directory-ca"
DEST="$DEST_DIR/directory-ca.pem"
STATUS="$DATA/certs/public/directory-ca.txt"
if [ "$STATUS_ONLY" = "1" ]; then
  if [ -f "$STATUS" ]; then cat "$STATUS"; else echo "state=none"; fi
  exit 0
fi
[ "$(edition)" = "full" ] || { say "the standalone edition has no sign-on server: nothing to do"; exit 0; }
need docker
need openssl
need flock
need setpriv

exec 9>/run/prashikshan-directory-ca.lock
flock -w 600 9 || die "another run is still going"
install -d -m 0755 "$DATA/certs" "$DATA/certs/public" "$DEST_DIR"

status() {  # STATE TEXT [FINGERPRINT]
  local tmp
  tmp="$(mktemp "$DATA/certs/public/.directory-ca.XXXXXX")"
  printf 'state=%s\nmessage=%s\nfingerprint=%s\ntime=%s\n' "$1" "$2" "${3:-}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$STATUS"
}

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

restart_sso() {
  say "restarting the sign-on server so it reads its trusted certificates again"
  compose restart sso >/dev/null
  compose up -d --no-build --pull never --wait --wait-timeout 300 sso >/dev/null \
    || { status failed "the sign-on server did not come back healthy after the restart" "${1:-}"; die "sso is not healthy: docker compose ps; docker compose logs sso"; }
}

if ! as_app test -e "$SRC"; then
  if [ -f "$DEST" ]; then
    rm -f "$DEST"
    restart_sso
    status none "the directory CA certificate was removed; the sign-on server no longer trusts it"
    say "directory CA certificate removed"
  else
    status none "no directory CA certificate uploaded"
    say "no directory CA certificate uploaded: nothing to do"
  fi
  exit 0
fi

as_app test -f "$SRC" && ! as_app test -L "$SRC" || { status refused "directory-ca.pem is not a plain file"; die "$SRC is not a plain file"; }
as_app timeout 10 head -c 65537 -- "$SRC" >"$WORK/ca.pem" || { status refused "directory-ca.pem could not be read"; die "could not read $SRC"; }
[ "$(wc -c <"$WORK/ca.pem")" -le 65536 ] || { status refused "directory-ca.pem is larger than 64 KB"; die "$SRC is too large"; }
tr -d '\r' <"$WORK/ca.pem" >"$WORK/clean.pem"

# Certificates only: every line is base64 or a CERTIFICATE begin/end line, and at least one block.
if grep -vqE '^([A-Za-z0-9+/=]{1,76}|-----(BEGIN|END) CERTIFICATE-----|)$' "$WORK/clean.pem"; then
  status refused "directory-ca.pem holds something other than certificates"
  die "$SRC holds something other than PEM certificates"
fi
blocks="$(grep -c '^-----BEGIN CERTIFICATE-----$' "$WORK/clean.pem" || true)"
[ "$blocks" -ge 1 ] && [ "$blocks" -le 10 ] && [ "$blocks" = "$(grep -c '^-----END CERTIFICATE-----$' "$WORK/clean.pem" || true)" ] \
  || { status refused "directory-ca.pem does not hold 1 to 10 whole certificates"; die "$SRC does not hold 1 to 10 whole certificates"; }
openssl x509 -in "$WORK/clean.pem" -noout 2>/dev/null || { status refused "openssl cannot read the certificate"; die "openssl cannot read $SRC"; }
fp="$(openssl x509 -in "$WORK/clean.pem" -noout -fingerprint -sha256 | sed 's/^.*=//')"
subject="$(openssl x509 -in "$WORK/clean.pem" -noout -subject -nameopt RFC2253 | sed 's/^subject=//' | tr -cd '[:print:]' | cut -c1-200)"

if [ -f "$DEST" ] && cmp -s "$WORK/clean.pem" "$DEST"; then
  status trusted "the sign-on server trusts $subject" "$fp"
  say "the sign-on server already has this certificate ($fp): nothing to do"
  exit 0
fi
install -m 0644 "$WORK/clean.pem" "$DEST.new"
mv -f "$DEST.new" "$DEST"
restart_sso "$fp"
status trusted "the sign-on server trusts $subject" "$fp"
say "the sign-on server now trusts $subject ($fp)"
