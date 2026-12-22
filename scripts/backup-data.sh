#!/usr/bin/env bash
# Back up everything needed to rebuild the appliance.
#
#   sudo scripts/backup-data.sh [DEST_DIR]      (default /srv/backups/<timestamp>)
#
# Works for both editions (EDITION in .env).
# Contents: db.sql.gz (all databases: app; full edition also sign-on and chat),
# files.tar.gz (app uploads, certificates, the built-in certificate's root; full edition also chat files
# and config, vault, mock directory; not the update packages in app/updates/inbox and
# app/updates/archive), env (the .env with all secrets, including
# EDITION), EDITION, SHA256SUMS.
# Each run is also noted in <data root>/app/backups/server-backups.log so that the
# app's Health and Backup pages show it ("made on the server").
# Full edition: chat and vault are paused for the few seconds the file copy takes.
# The backup holds every secret: keep it offline, root-only, ideally encrypted.
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"
need docker
need tar
need sha256sum
[ -f "$ENV_FILE" ] || die "$ENV_FILE not found: nothing installed here"

DATA="$(data_root)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="${1:-/srv/backups/$STAMP}"
umask 077
mkdir -p "$DEST"

say "database dump"
compose exec -T db pg_dumpall -U postgres --clean --if-exists | gzip -9 >"$DEST/db.sql.gz"

ED="$(edition)"
dirs=(app certs proxy)
if [ "$ED" = "full" ]; then
  say "files (chat and vault paused)"
  compose stop chat vault >/dev/null
  restart() { compose start chat vault >/dev/null || true; }
  trap restart EXIT
  dirs+=(chat vault mock-ad)
else
  say "files"
fi
present=()
for d in "${dirs[@]}"; do
  if [ -d "$DATA/$d" ]; then present+=("$d"); fi
done
[ "${#present[@]}" -gt 0 ] || die "no data folders under $DATA"
# Update packages (inbox and archive) are large and can be fetched again: left out.
# The update log (updates.json) stays in. A certificate change still waiting in the app
# (app/certificate/request, with its private key) is left out too. The built-in
# certificate's root (proxy/data/caddy/pki) and the certificates in certs/ are in.
# Requests to the update unit, the client kit kept from before the last kit update, and the
# maintenance switch are left out too (a restored backup must never come back "being updated").
tar -C "$DATA" --exclude='app/updates/inbox' --exclude='app/updates/archive' \
  --exclude='app/updates/requests/*' --exclude='app/client-kit.previous' --exclude='app/client-kit.new' \
  --exclude='certs/public/update/maintenance.on' \
  --exclude='app/certificate/request' --exclude='app/certificate/request.*' \
  -czf "$DEST/files.tar.gz" "${present[@]}"
if [ "$ED" = "full" ]; then
  restart
  trap - EXIT
fi

cp "$ENV_FILE" "$DEST/env"
echo "$ED" >"$DEST/EDITION"
(cd "$DEST" && sha256sum db.sql.gz files.tar.gz env EDITION >SHA256SUMS)

# Tell the app about this backup: one line in a small log inside the app's own data
# folder (time in UTC, size in bytes, edition, where it is), which the app's Health
# and Backup pages read. The app only lists it; it never opens the backup itself.
# The folder is the app's (it could hold a link planted there), so the line is written as the
# app's user: root never writes, creates or changes permissions through it.
note_backup() {
  local dir="$DATA/app/backups" log size where
  [ -d "$DATA/app" ] && [ ! -L "$DATA/app" ] || return 0
  command -v setpriv >/dev/null 2>&1 || return 1
  log="$dir/server-backups.log"
  as_app mkdir -p -m 0750 -- "$dir" || return 1
  # A log written by root before this change: hand it to the app's user (-h: never through a link).
  if [ "$(stat -c %u -- "$log" 2>/dev/null || echo none)" = "0" ]; then chown -h "$APP_UID:$APP_UID" -- "$log"; fi
  size="$(du -sb "$DEST" 2>/dev/null | cut -f1)"
  where="$(printf '%s' "$DEST" | tr '\t\n' '  ')"
  printf '%s\t%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${size:-0}" "$ED" "$where" \
    | as_app tee -a -- "$log" >/dev/null || return 1
  as_app chmod 0644 -- "$log"
}
note_backup || echo "note: the backup is complete, but it could not be recorded for the app's Health page" >&2
say "backup ($ED edition) written to $DEST"
ls -l "$DEST"
