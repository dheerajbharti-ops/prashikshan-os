#!/usr/bin/env bash
# Restore a backup made by backup-data.sh. Replaces the current data.
#
#   sudo scripts/restore-data.sh BACKUP_DIR --yes [--with-env] [--any-edition]
#
# --with-env  also put back the backed-up .env (needed on a fresh host); the
#             edition (EDITION) comes back with it.
# Works for both editions. Without --with-env the edition in the current .env is
# used; a backup of the other edition is refused unless --any-edition is given
# (standalone keeps sign-on, chat and vault data of a full backup on disk, unused).
# A backup from before editions existed is a full-edition backup.
# The current data folders are moved aside to <name>.pre-restore-<time>,
# not deleted; remove them yourself once the restore is checked.
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"
need docker
need tar
need sha256sum

SRC="${1:-}"
[ -n "$SRC" ] && [ -d "$SRC" ] || die "usage: restore-data.sh BACKUP_DIR --yes [--with-env] [--any-edition]"
shift
YES=0
WITH_ENV=0
ANY_EDITION=0
for a in "$@"; do
  case "$a" in
    --yes) YES=1 ;;
    --with-env) WITH_ENV=1 ;;
    --any-edition) ANY_EDITION=1 ;;
    *) die "unknown option: $a" ;;
  esac
done
[ "$YES" = "1" ] || die "this replaces the current data; add --yes to go ahead"

say "checking the backup"
(cd "$SRC" && sha256sum --quiet -c SHA256SUMS) || die "checksum mismatch in $SRC"

if [ "$WITH_ENV" = "1" ]; then
  [ -f "$ENV_FILE" ] && cp "$ENV_FILE" "$ENV_FILE.pre-restore"
  install -m 600 "$SRC/env" "$ENV_FILE"
fi
[ -f "$ENV_FILE" ] || die "no .env here: run again with --with-env"

# Edition of the backup: its EDITION file, else the EDITION in its env, else full.
BACKUP_ED="$(cat "$SRC/EDITION" 2>/dev/null || true)"
[ -n "$BACKUP_ED" ] || BACKUP_ED="$(sed -n 's/^EDITION=//p' "$SRC/env" | tail -n1)"
BACKUP_ED="${BACKUP_ED:-full}"
ED="$(edition)"
if [ "$BACKUP_ED" != "$ED" ]; then
  [ "$ANY_EDITION" = "1" ] || die "the backup is of the $BACKUP_ED edition, this host runs $ED: use --with-env to take the backup's edition, or --any-edition to restore into $ED"
  say "warning: restoring a $BACKUP_ED-edition backup into the $ED edition"
fi

DATA="$(data_root)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

say "stopping the stack ($ED edition)"
compose down --remove-orphans

say "restoring files"
for d in $(tar -tzf "$SRC/files.tar.gz" | cut -d/ -f1 | sort -u); do
  if [ -e "$DATA/$d" ]; then
    mv "$DATA/$d" "$DATA/$d.pre-restore-$STAMP"
  fi
done
tar -C "$DATA" -xzpf "$SRC/files.tar.gz"
# The built-in certificate's root came back with proxy/ (PCs that trusted it still do). The
# public certificate folder is mounted into the app: it must exist (older backups lack it).
install -d -m 0755 "$DATA/certs" "$DATA/certs/public"

say "restoring databases"
compose up -d --no-build --pull never --wait db
gunzip -c "$SRC/db.sql.gz" | compose exec -T db psql -q -v ON_ERROR_STOP=0 -U postgres -d postgres >/dev/null

say "starting the stack"
compose up -d --no-build --pull never --remove-orphans --wait --wait-timeout 600
publish_certificate_state || say "note: the certificate status for the app could not be written"
say "restore finished; old data kept as *.pre-restore-$STAMP under $DATA"
