#!/usr/bin/env bash
# Apply an update bundle to this server, or roll the last update back.
#
#   sudo scripts/update.sh BUNDLE [--key PUB.pem] [--test-package] [--force] [--yes]
#   sudo scripts/update.sh --rollback [--yes]
#   sudo scripts/update.sh --from-app        (run by prashikshan-update.service)
#   sudo scripts/update.sh --status
#
# BUNDLE  prashikshan-<version>-<edition>.update: one file with everything a release changes (the
#         app image, third-party images whose versions changed, the platform files, the client
#         kit in the full edition), or prashikshan-client-kit-<version>.update (the client kit
#         only). Looked for in <data root>/app/updates/inbox/, or give a path. A BUNDLE.sha256
#         beside it is checked when present.
# --key   one more release public key (PEM) to trust for this run. Trusted keys: the files in
#         /etc/prashikshan/release-keys/ (install.sh puts the project's key there; an organisation
#         may add its own) and UPDATE_RELEASE_KEY in .env. When a key is trusted, the bundle's
#         signature must verify with one of them.
# --test-package  accept a bundle whose origin cannot be checked (unsigned, or no key here): a
#         test build. Accepted only on a server marked as a test server (TEST_SERVER=1 in .env,
#         set by install.sh --test-server), from the command line and from the app alike; on
#         every other server a bundle signed with a trusted release key is required. Root reads
#         .env itself: the app's own reading is never trusted.
# --force allow an older or equal version, a bundle that needs a newer base, or one for the
#         other edition (command line only, never from the app). Checksums, the signature and
#         the content checks are never skipped, and a database is never migrated backwards.
# --rollback  go back to the version before the last update: its platform files, its version and
#         the backup taken just before that update. Data entered since then is lost, so a backup
#         of the current state is taken first.
# --yes   do not ask before starting.
#
# Steps of an update: 1 check the bundle (its SHA-256, the signature of its manifest, the SHA-256
# and size of every file in it, edition, version)  2 maintenance page on, back up (backup-data.sh)
# 3 load the images it carries  4 put the new platform files in place (the previous ones are kept)
# 5 migrate the database on the new version and restart  6 install the client kit  7 check health
# 8 record the result, maintenance page off. If anything in 3 to 7 fails, the previous files,
# version, data and client kit are put back and the roll back is recorded.
#
# From the app (Admin -> Updates): the app writes ONE file into <data>/app/updates/requests/:
# apply.request or apply-test.request (lines bundle=NAME and sha256=HEX), or rollback.request
# (line version=X.Y.Z: the version to go back to). The systemd path unit prashikshan-update.path
# starts this script as root with --from-app. It reads that file and the bundle as the app's user
# (never following anything the app planted), takes only those fields, and checks everything again
# itself. Progress, results and history go to <data>/certs/public/update/ (read-only in the app).
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

MODE=apply
FROM_APP=0
BUNDLE_ARG=""
KEY_ARG=""
FORCE=0
YES=0
TEST=0
while [ $# -gt 0 ]; do
  case "$1" in
    --rollback) MODE=rollback; shift ;;
    --from-app) MODE=from-app; shift ;;
    --status) MODE=status; shift ;;
    --key) KEY_ARG="${2:-}"; shift 2 ;;
    --test-package) TEST=1; shift ;;
    --force) FORCE=1; shift ;;
    --yes) YES=1; shift ;;
    -h|--help) sed -n '2,42p' "$0"; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) [ -z "$BUNDLE_ARG" ] || die "give one bundle"; BUNDLE_ARG="$1"; shift ;;
  esac
done
if [ "$MODE" = "apply" ]; then
  [ -n "$BUNDLE_ARG" ] || die "usage: update.sh BUNDLE [--key PUB.pem] [--test-package] [--force] [--yes] | --rollback | --from-app | --status"
else
  [ -z "$BUNDLE_ARG" ] || die "--$MODE takes no bundle"
fi

[ "$(id -u)" -eq 0 ] || die "run as root (it backs up, loads images and restarts the stack)"
[ -f "$ENV_FILE" ] || die "$ENV_FILE not found: nothing installed here (use install.sh)"

SCHEMA="prashikshan-update/2"
VER='[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(-[0-9A-Za-z]{1,20}(\.[0-9A-Za-z]{1,20}){0,3})?'
VER_RE="^${VER}$"
RELEASE_RE="^prashikshan-(${VER})-(standalone|full)\.update$"
KIT_RE="^prashikshan-client-kit-(${VER})\.update$"
SHA_RE='^[0-9a-f]{64}$'
DATA="$(data_root)"
UPD="$DATA/app/updates"
PUB="$(update_public_dir)"
STATE_DIR="$DATA/.update"
LOG="$PUB/updates.json"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
ED="$(edition)"
CUR="$(env_get APP_VERSION)"
MAX_BYTES="$(env_get UPDATE_MAX_BYTES)"
[[ ${MAX_BYTES:-} =~ ^[0-9]{1,12}$ ]] || MAX_BYTES=2147483648

if [ "$MODE" = "status" ]; then
  echo "edition: $ED, version: ${CUR:-not recorded}"
  if [ -f "$PUB/progress.json" ]; then echo "last run:"; cat "$PUB/progress.json"; fi
  if [ -f "$PUB/rollback.txt" ]; then echo "roll back:"; cat "$PUB/rollback.txt"; fi
  if [ -f "$PUB/maintenance.on" ]; then echo "the maintenance page is ON"; fi
  exit 0
fi

need docker
need tar
need sha256sum
need flock
need openssl
need setpriv
need timeout

install -d -m 0700 "$STATE_DIR" "$STATE_DIR/work" "$STATE_DIR/logs"
install -d -m 0755 "$DATA/certs" "$DATA/certs/public" "$PUB"

# One update at a time (the app's requests, the command line and roll backs share the lock).
exec 9>/run/prashikshan-update.lock
flock -n 9 || die "another update is running"

# Everything this run prints also goes to a root-only log.
RUN_LOG="$STATE_DIR/logs/$STAMP.log"
exec > >(tee -a "$RUN_LOG") 2>&1
find "$STATE_DIR/logs" -name '*.log' -mtime +90 -delete 2>/dev/null || true

WORK="$(mktemp -d "$STATE_DIR/work/run.XXXXXX")"
X="$WORK/x"         # the bundle's files, after checking
MAINT=0
cleanup() {
  [ "$MAINT" != "1" ] || maintenance_off
  if [ "$P_STATE" = "running" ]; then
    P_STATE=stopped; P_TITLE="Stopped before the end; see the server's update log"
    write_progress 2>/dev/null || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

# --------------------------------------------------------------------------- progress and history

ACTION=""; P_STATE=""; P_STEP=0; STEPS=8; P_TITLE=""; NAME=""; BUNDLE_SHA=""; TO_VERSION=""
STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
: >"$WORK/lines"

json_str() {
  local s="$1"
  s="$(printf '%s' "$s" | tr -d '\000-\037')"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  printf '"%s"' "$s"
}

# A line for people: printable, short.
clean_line() {
  printf '%s' "$1" | sed 's/\xe2\x80\x94/-/g' | tr -d '\r' | tr '\n\t' '  ' | tr -cd '[:print:]' | cut -c1-200
}

write_progress() {
  local tmp lines="" l
  while IFS= read -r l; do
    lines="$lines${lines:+, }$(json_str "$l")"
  done < <(tail -n 40 "$WORK/lines")
  tmp="$(mktemp "$PUB/.progress.XXXXXX")"
  printf '{"id": %s, "action": %s, "state": %s, "step": %s, "steps": %s, "title": %s, "bundle": %s, "sha256": %s, "from_version": %s, "to_version": %s, "edition": %s, "started": %s, "updated": %s, "lines": [%s]}\n' \
    "$(json_str "$STAMP")" "$(json_str "$ACTION")" "$(json_str "$P_STATE")" "$P_STEP" "$STEPS" \
    "$(json_str "$P_TITLE")" "$(json_str "$NAME")" "$(json_str "$BUNDLE_SHA")" "$(json_str "${CUR:-}")" \
    "$(json_str "$TO_VERSION")" "$(json_str "$ED")" "$(json_str "$STARTED")" \
    "$(json_str "$(date -u +%Y-%m-%dT%H:%M:%SZ)")" "$lines" >"$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$PUB/progress.json"
  [ "$MAINT" != "1" ] || write_maintenance_page
}

# note TEXT: print it and add it to the live progress the Updates page shows.
note() {
  say "$*"
  printf '%s\n' "$(clean_line "$*")" >>"$WORK/lines"
  write_progress || true
}

step() {  # step N TITLE
  P_STEP="$1"; P_TITLE="$2"; P_STATE=running
  printf '%s\n' "$1" >"$WORK/step"
  note "$1/$STEPS $2"
}

# The maintenance page the proxy shows while maintenance.on exists: refreshes itself, no script.
write_maintenance_page() {
  local tpl="$ROOT/proxy/maintenance/index.html" tmp title
  [ -f "$tpl" ] || return 0
  title="$(printf '%s' "$P_TITLE" | tr -cd 'A-Za-z0-9 .,:()-')"
  tmp="$(mktemp "$PUB/.index.XXXXXX")"
  sed -e "s|__TITLE__|$title|g" -e "s|__STEP__|$P_STEP|g" -e "s|__STEPS__|$STEPS|g" \
    -e "s|__FROM__|$(printf '%s' "${CUR:-}" | tr -cd 'A-Za-z0-9.-')|g" \
    -e "s|__TO__|$(printf '%s' "$TO_VERSION" | tr -cd 'A-Za-z0-9.-')|g" "$tpl" >"$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$PUB/index.html"
  [ ! -f "$ROOT/proxy/maintenance/maintenance.css" ] || install -m 0644 "$ROOT/proxy/maintenance/maintenance.css" "$PUB/maintenance.css"
}

maintenance_on() {
  MAINT=1
  write_maintenance_page
  install -m 0644 /dev/null "$PUB/maintenance.on"
  note "maintenance page on: people see 'being updated' until this finishes"
}

maintenance_off() {
  rm -f "$PUB/maintenance.on"
  MAINT=0
}

# Append one entry to the history (a JSON array, one entry per line), written only here.
log_result() {
  local action="$1" result="$2" note_text="$3" entry tmp
  entry="{\"time\": $(json_str "$(date -u +%Y-%m-%dT%H:%M:%SZ)"), \"action\": $(json_str "$action"),"
  entry="$entry \"result\": $(json_str "$result"), \"from_version\": $(json_str "${CUR:-}"),"
  entry="$entry \"to_version\": $(json_str "$TO_VERSION"), \"edition\": $(json_str "$ED"),"
  entry="$entry \"package\": $(json_str "$NAME"), \"sha256\": $(json_str "$BUNDLE_SHA"), \"id\": $(json_str "$STAMP"),"
  entry="$entry \"note\": $(json_str "$(clean_line "$note_text")")}"
  tmp="$(mktemp "$PUB/.updates.XXXXXX")"
  if [ -s "$LOG" ] && [ "$(head -n1 "$LOG")" = "[" ] && [ "$(tail -n1 "$LOG")" = "]" ]; then
    if [ "$(wc -l <"$LOG")" -le 2 ]; then
      printf '[\n%s\n]\n' "$entry" >"$tmp"
    else
      { head -n -1 "$LOG"; printf ',%s\n]\n' "$entry"; } >"$tmp"
    fi
  else
    if [ -s "$LOG" ]; then mv "$LOG" "$LOG.unreadable-$STAMP"; fi
    printf '[\n%s\n]\n' "$entry" >"$tmp"
  fi
  chmod 0644 "$tmp"
  mv -f "$tmp" "$LOG"
}

# finish STATE NOTE: the final progress and history entry.
finish() {
  P_STATE="$1"
  [ "$P_STATE" = "running" ] || P_TITLE="$2"
  log_result "$ACTION" "$1" "$2" || echo "note: the result could not be recorded in $LOG" >&2
  note "$2"
}

# Refuse before anything changed: record it, then stop.
refuse() {
  P_STEP=1
  finish refused "$1"
  die "$1"
}

# ver_cmp A B prints -1, 0 or 1 (semantic-version order: a release sorts after its pre-releases).
ver_cmp() {
  local a="$1" b="$2" ac bc ap="" bp="" i x y
  local -a A B
  ac="${a%%-*}"; bc="${b%%-*}"
  [ "$ac" = "$a" ] || ap="${a#*-}"
  [ "$bc" = "$b" ] || bp="${b#*-}"
  IFS=. read -r -a A <<<"$ac"
  IFS=. read -r -a B <<<"$bc"
  for i in 0 1 2; do
    x=$((10#${A[$i]})); y=$((10#${B[$i]}))
    if [ "$x" -lt "$y" ]; then echo -1; return; fi
    if [ "$x" -gt "$y" ]; then echo 1; return; fi
  done
  if [ -z "$ap" ] && [ -z "$bp" ]; then echo 0; return; fi
  if [ -z "$ap" ]; then echo 1; return; fi
  if [ -z "$bp" ]; then echo -1; return; fi
  IFS=. read -r -a A <<<"$ap"
  IFS=. read -r -a B <<<"$bp"
  for ((i = 0; i < ${#A[@]} || i < ${#B[@]}; i++)); do
    x="${A[$i]:-}"; y="${B[$i]:-}"
    if [ -z "$x" ]; then echo -1; return; fi
    if [ -z "$y" ]; then echo 1; return; fi
    if [[ $x =~ ^[0-9]+$ && $y =~ ^[0-9]+$ ]]; then
      if ((10#$x < 10#$y)); then echo -1; return; fi
      if ((10#$x > 10#$y)); then echo 1; return; fi
    elif [[ $x =~ ^[0-9]+$ ]]; then echo -1; return
    elif [[ $y =~ ^[0-9]+$ ]]; then echo 1; return
    elif [[ $x < $y ]]; then echo -1; return
    elif [[ $x > $y ]]; then echo 1; return
    fi
  done
  echo 0
}

# One string field of the manifest (make-update.sh writes one key per line).
mget() {
  sed -n 's/^[[:space:]]*"'"$1"'"[[:space:]]*:[[:space:]]*"\([^"\\]*\)"[[:space:]]*,\{0,1\}[[:space:]]*$/\1/p' \
    "$WORK/manifest.json" | head -n1
}

healthy() {
  local i bad
  for i in $(seq 1 36); do
    if compose exec -T app python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)" >/dev/null 2>&1 \
       && compose exec -T proxy wget -q -O /dev/null http://127.0.0.1:8088/healthz >/dev/null 2>&1 \
       && compose exec -T proxy wget -q -O /dev/null --header 'Host: localhost' http://app:8000/healthz >/dev/null 2>&1; then
      bad="$(compose ps --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null | awk '$2 != "running" || ($3 != "" && $3 != "healthy") {print $1}' | tr '\n' ' ')"
      if [ -z "$bad" ]; then return 0; fi
    fi
    sleep 5
  done
  echo "not healthy: ${bad:-app or proxy}" >&2
  return 1
}

# The version the running app reports (from its image), or "".
running_version() {
  compose exec -T app python -c "from config import version; print(version.read_version())" 2>/dev/null | tr -d '\r' | tail -n1
}

kit_version() {  # the version recorded in a client kit's manifest.json, or ""
  [ -f "$1" ] || return 0
  sed -n 's/^  "version"[[:space:]]*:[[:space:]]*"\([0-9A-Za-z.-]\{1,40\}\)",\{0,1\}[[:space:]]*$/\1/p' "$1" | head -n1
}

free_bytes() {
  df -PB1 "$1" | awk 'NR==2 {print $4}'
}

# --------------------------------------------------------------------------- 1. the bundle

# fetch_from_inbox NAME: a copy of the bundle (and its .sha256, if any) in the work folder,
# read as the app's user: a link or anything else the app planted gives nothing.
fetch_from_inbox() {
  local src="$UPD/inbox/$1" size
  as_app test -f "$src" && ! as_app test -L "$src" || refuse "$1 is not in the inbox (or not a plain file)"
  size="$(as_app stat -c %s -- "$src")" || refuse "$1 cannot be read"
  [[ $size =~ ^[0-9]+$ ]] && [ "$size" -gt 0 ] && [ "$size" -le "$MAX_BYTES" ] || refuse "$1 is empty or larger than this server accepts ($MAX_BYTES bytes)"
  [ "$(free_bytes "$STATE_DIR")" -gt $((size * 3 + 1073741824)) ] || refuse "not enough free disk space for $1 (needs about three times its size plus 1 GB)"
  note "copying $1 out of the inbox ($size bytes)"
  as_app timeout 1800 head -c "$((MAX_BYTES + 1))" -- "$src" >"$WORK/bundle" || refuse "$1 could not be copied"
  if as_app test -f "$src.sha256" && ! as_app test -L "$src.sha256"; then
    as_app timeout 30 head -c 1025 -- "$src.sha256" >"$WORK/bundle.sha256" || rm -f "$WORK/bundle.sha256"
  fi
}

fetch_from_path() {
  local src="$1" size
  [ -f "$src" ] && [ ! -L "$src" ] || refuse "$src not found (or not a plain file)"
  size="$(stat -c %s -- "$src")"
  [ "$size" -gt 0 ] && [ "$size" -le "$MAX_BYTES" ] || refuse "$NAME is empty or larger than this server accepts ($MAX_BYTES bytes)"
  [ "$(free_bytes "$STATE_DIR")" -gt $((size * 3 + 1073741824)) ] || refuse "not enough free disk space for $NAME (needs about three times its size plus 1 GB)"
  note "copying $NAME ($size bytes)"
  head -c "$((MAX_BYTES + 1))" -- "$src" >"$WORK/bundle"
  if [ -f "$src.sha256" ] && [ ! -L "$src.sha256" ]; then head -c 1025 -- "$src.sha256" >"$WORK/bundle.sha256"; fi
}

check_bundle() {
  local line expected named members first m types keys k verified=0 origin count path size sha got listed ref f
  [ "$(stat -c %s "$WORK/bundle")" -le "$MAX_BYTES" ] || refuse "$NAME is larger than this server accepts"
  BUNDLE_SHA="$(sha256sum "$WORK/bundle" | cut -d' ' -f1)"
  if [ -n "${REQ_SHA:-}" ]; then
    [ "$BUNDLE_SHA" = "$REQ_SHA" ] || refuse "the bundle in the inbox is not the one that was checked and confirmed (SHA-256 differs)"
  fi
  if [ -f "$WORK/bundle.sha256" ]; then
    [ "$(wc -c <"$WORK/bundle.sha256")" -le 1024 ] || refuse "the checksum file is too large to be one"
    line="$(tr -d '\r' <"$WORK/bundle.sha256" | grep -v '^[[:space:]]*$' || true)"
    [ "$(printf '%s\n' "$line" | wc -l)" -eq 1 ] || refuse "the checksum file must hold exactly one line"
    [[ $line =~ ^([0-9a-fA-F]{64})([[:space:]]+\*?(\./)?([^[:space:]]+))?[[:space:]]*$ ]] || refuse "the checksum file is not a plain SHA-256 line"
    expected="${BASH_REMATCH[1],,}"
    named="${BASH_REMATCH[4]}"
    [ -z "$named" ] || [ "$named" = "$NAME" ] || refuse "the checksum file is for $named, not for $NAME"
    [ "$BUNDLE_SHA" = "$expected" ] || refuse "SHA-256 mismatch: the copy of $NAME is damaged or changed"
  fi
  note "SHA-256 of the bundle: $BUNDLE_SHA"

  # What is inside: plain files and folders with expected names only, manifest first.
  members="$(tar -tf "$WORK/bundle" 2>/dev/null)" || refuse "$NAME is not a tar archive this system can read"
  count="$(printf '%s\n' "$members" | wc -l)"
  [ "$count" -le 512 ] || refuse "the bundle holds too many files"
  first="$(printf '%s\n' "$members" | head -n1)"
  [ "$first" = "manifest.json" ] || refuse "manifest.json is not the first file in the bundle"
  while IFS= read -r m; do
    case "$m" in
      manifest.json|manifest.sig|images/|platform/|client-kit/|client-kit/it-pack/|platform/prashikshan-core.tar.gz) ;;
      *)
        [[ $m =~ ^images/[A-Za-z0-9._-]{1,120}\.tar$ ]] || [[ $m =~ ^client-kit/(it-pack/)?[A-Za-z0-9][A-Za-z0-9._-]{0,119}$ ]] \
          || refuse "unexpected file in the bundle: $(clean_line "$m")"
        ;;
    esac
  done <<<"$members"
  if printf '%s\n' "$members" | grep -qx 'manifest.sig'; then
    [ "$(printf '%s\n' "$members" | sed -n 2p)" = "manifest.sig" ] || refuse "manifest.sig must come right after the manifest"
  fi
  [ -z "$(printf '%s\n' "$members" | sort | uniq -d)" ] || refuse "the bundle holds a file twice"
  types="$(tar -tvf "$WORK/bundle" | cut -c1 | sort -u | tr -d '\n')"
  case "$types" in
    -|-d|d-) ;;
    *) refuse "the bundle holds links or special files" ;;
  esac
  # A plain tar is never smaller than its files: a "sparse" member (a few KB that unpack to
  # terabytes of zeros) is refused before anything is unpacked or hashed.
  [ "$(tar -tvf "$WORK/bundle" | awk '{s += $3} END {printf "%.0f", s}')" -le "$(stat -c %s "$WORK/bundle")" ] \
    || refuse "the bundle's files add up to more than the bundle itself (sparse files are not accepted)"

  { tar -xOf "$WORK/bundle" manifest.json 2>/dev/null || true; } | head -c 65537 >"$WORK/manifest.json"
  [ "$(wc -c <"$WORK/manifest.json")" -le 65536 ] || refuse "the manifest is too large"
  rm -f "$WORK/manifest.sig"
  if printf '%s\n' "$members" | grep -qx 'manifest.sig'; then
    { tar -xOf "$WORK/bundle" manifest.sig 2>/dev/null || true; } | head -c 8193 >"$WORK/manifest.sig"
    [ "$(wc -c <"$WORK/manifest.sig")" -le 8192 ] || refuse "the signature is too large to be one"
  fi

  # Origin: the manifest's signature, by a trusted release key.
  keys="$(trusted_release_keys)"
  if [ -n "$KEY_ARG" ]; then
    [ -f "$KEY_ARG" ] || refuse "release key $KEY_ARG not found"
    keys="$keys${keys:+$'\n'}$KEY_ARG"
  fi
  if [ -n "$keys" ] && [ -s "$WORK/manifest.sig" ]; then
    while IFS= read -r k; do
      if openssl dgst -sha256 -verify "$k" -signature "$WORK/manifest.sig" "$WORK/manifest.json" >/dev/null 2>&1; then
        verified=1; note "signature verified with $(basename "$k")"; break
      fi
    done <<<"$keys"
    [ "$verified" = "1" ] || refuse "the signature does not match any trusted release key: the bundle was not made by the project, or it was changed"
  fi
  if [ "$verified" != "1" ]; then
    if [ -z "$keys" ]; then origin="no release key is installed here, so the origin cannot be checked"
    else origin="the bundle is not signed"; fi
    if ! is_test_server; then
      refuse "$origin, and this server is not marked as a test server: only bundles signed with a trusted release key are accepted here (a test machine is marked with install.sh --test-server)"
    fi
    [ "$TEST" = "1" ] || refuse "$origin: on this test server it can be applied only as a test package (--test-package, or the tick on the Updates page)"
    note "warning: $origin; applying it as a test package"
  fi

  # The manifest.
  [ "$(mget schema)" = "$SCHEMA" ] || refuse "the manifest is not a $SCHEMA manifest"
  KIND="$(mget kind)"
  TO_VERSION="$(mget to_version)"
  [[ $TO_VERSION =~ $VER_RE ]] || refuse "the manifest's to_version is not a version"
  CREATOR="$(mget creator)"
  [ -n "$CREATOR" ] || refuse "the manifest carries no creator attribution"
  FROM="$(mget from_version)"
  [ -z "$FROM" ] || [[ $FROM =~ $VER_RE ]] || refuse "the manifest's from_version is not a version"
  PKG_EDITION="$(mget edition)"
  if [[ $NAME =~ $RELEASE_RE ]]; then
    [ "$KIND" = "release" ] || refuse "the manifest does not describe a release"
    [ "$TO_VERSION" = "${BASH_REMATCH[1]}" ] && [ "$PKG_EDITION" = "${BASH_REMATCH[4]}" ] \
      || refuse "the manifest does not match the bundle's name: the file may have been renamed"
  else
    [[ $NAME =~ $KIT_RE ]] || refuse "$NAME is not the name of an update bundle"
    [ "$KIND" = "client-kit" ] || refuse "the manifest does not describe a client kit"
    [ "$TO_VERSION" = "${BASH_REMATCH[1]}" ] || refuse "the manifest does not match the bundle's name: the file may have been renamed"
  fi

  # Every file listed with its size and SHA-256, and nothing else in the bundle.
  sed -n 's/^[[:space:]]*{"path": "\([A-Za-z0-9._/-]\{1,200\}\)", "size": \([0-9]\{1,12\}\), "sha256": "\([0-9a-f]\{64\}\)"},\{0,1\}[[:space:]]*$/\1 \2 \3/p' \
    "$WORK/manifest.json" >"$WORK/files.txt"
  [ -s "$WORK/files.txt" ] || refuse "the manifest lists no files"
  listed="$(cut -d' ' -f1 "$WORK/files.txt" | sort)"
  [ -z "$(printf '%s\n' "$listed" | uniq -d)" ] || refuse "the manifest lists a file twice"
  [ "$listed" = "$(printf '%s\n' "$members" | grep -v '/$' | grep -vx 'manifest.json' | grep -vx 'manifest.sig' | sort)" ] \
    || refuse "the files in the bundle are not the files its manifest lists"
  note "checking the SHA-256 of every file in the bundle"
  install -d -m 0700 "$X"
  (umask 022; tar -xf "$WORK/bundle" -C "$X" --no-same-owner --no-same-permissions) \
    || refuse "the bundle could not be unpacked"
  while read -r path size sha; do
    f="$X/$path"
    [ -f "$f" ] && [ ! -L "$f" ] || refuse "$path is missing from the bundle"
    [ "$(stat -c %s "$f")" = "$size" ] || refuse "$path has the wrong size: the bundle is damaged or changed"
    got="$(sha256sum "$f" | cut -d' ' -f1)"
    [ "$got" = "$sha" ] || refuse "$path has the wrong SHA-256: the bundle is damaged or changed"
  done <"$WORK/files.txt"

  # Images: file -> reference, each file listed above.
  sed -n 's/^[[:space:]]*{"file": "\(images\/[A-Za-z0-9._-]\{1,120\}\.tar\)", "ref": "\([a-z0-9][a-z0-9._\/-]\{0,200\}:[A-Za-z0-9._-]\{1,128\}\)"},\{0,1\}[[:space:]]*$/\1 \2/p' \
    "$WORK/manifest.json" >"$WORK/images.txt"
  while read -r f ref; do
    grep -q "^$f " "$WORK/files.txt" || refuse "the manifest names an image file that is not in the bundle: $f"
  done <"$WORK/images.txt"
  [ "$(grep -c '^images/' "$WORK/files.txt" || true)" = "$(wc -l <"$WORK/images.txt")" ] \
    || refuse "every image file in the bundle must be named in the manifest's images"

  if [ "$KIND" = "release" ]; then
    grep -q " prashikshan/app:$TO_VERSION$" "$WORK/images.txt" || refuse "the bundle does not carry the app image prashikshan/app:$TO_VERSION"
    if [ -d "$X/client-kit" ] && [ "$PKG_EDITION" != "full" ]; then
      refuse "a standalone bundle cannot carry the client kit"
    fi
  else
    [ ! -s "$WORK/images.txt" ] && [ ! -d "$X/platform" ] || refuse "a client kit bundle carries only the client kit"
  fi
  if [ -d "$X/client-kit" ]; then check_kit; fi
  note "every file matches its SHA-256 ($(wc -l <"$WORK/files.txt") files)"

  # Edition and version.
  if [ "$KIND" = "client-kit" ]; then
    [ "$ED" = "full" ] || refuse "the client kit is used by the full edition only; this server runs $ED"
    local installed
    installed="$(kit_version "$DATA/app/client-kit/manifest.json")"
    if [ -n "$installed" ] && [[ $installed =~ $VER_RE ]] && [ "$(ver_cmp "$TO_VERSION" "$installed")" -le 0 ]; then
      [ "$FORCE" = "1" ] || refuse "client kit $TO_VERSION is not newer than the installed kit $installed"
    fi
  else
    if [ "$PKG_EDITION" != "$ED" ]; then
      [ "$FORCE" = "1" ] || refuse "this bundle is for the $PKG_EDITION edition; this server runs $ED"
      note "warning: applying a $PKG_EDITION-edition bundle to the $ED edition (--force)"
    fi
    if [[ $CUR =~ $VER_RE ]]; then
      if [ "$(ver_cmp "$TO_VERSION" "$CUR")" -le 0 ]; then
        [ "$FORCE" = "1" ] || refuse "version $TO_VERSION is not newer than the installed $CUR (going back is the Roll back button, or --rollback)"
        note "warning: $TO_VERSION is not newer than $CUR (--force); the database is not migrated backwards"
      fi
      if [ -n "$FROM" ] && [ "$(ver_cmp "$CUR" "$FROM")" -lt 0 ]; then
        [ "$FORCE" = "1" ] || refuse "this update needs $FROM or later installed first (this server has $CUR)"
      fi
    else
      note "the installed version is not recorded (APP_VERSION=${CUR:-unset}); treating it as older"
    fi
  fi
  note "bundle checked: $KIND $TO_VERSION${PKG_EDITION:+, $PKG_EDITION edition}, dated $(mget date)"
  note "$CREATOR"
}

check_kit() {
  local d="$X/client-kit" line f
  [ -f "$d/manifest.json" ] || refuse "the client kit in the bundle has no manifest.json"
  grep -q '"schema": "prashikshan-client-kit/1"' "$d/manifest.json" || refuse "the client kit's manifest is not one this version reads"
  [ -f "$d/SHA256SUMS" ] || refuse "the client kit in the bundle has no SHA256SUMS"
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    [[ $line =~ ^[0-9a-f]{64}\ [\ *]([A-Za-z0-9][A-Za-z0-9._-]{0,119})$ ]] || refuse "the client kit's SHA256SUMS has a line this system does not accept"
    f="${BASH_REMATCH[1]}"
    [ -f "$d/$f" ] || refuse "the client kit's SHA256SUMS names $f, which is not in the bundle"
  done <"$d/SHA256SUMS"
  (cd "$d" && sha256sum --quiet -c SHA256SUMS) || refuse "a client kit file does not match the kit's own SHA256SUMS"
}

confirm() {
  [ "$YES" = "1" ] && return 0
  [ -t 0 ] || die "not run from a terminal: add --yes to go ahead"
  local answer
  read -r -p "$1 Type yes: " answer
  [ "$answer" = "yes" ] || die "stopped; nothing changed"
}

# --------------------------------------------------------------------------- platform files

PREV_TREE=""
NEW_TREE=""

# Unpack the platform files (core/ of the release) beside the current folder, with .env.
stage_tree() {
  local tgz="$X/platform/prashikshan-core.tar.gz" bad
  NEW_TREE="$ROOT.new-$STAMP"
  bad="$(tar -tzvf "$tgz" | awk '{print substr($1,1,1)}' | sort -u | tr -d '\n')"
  case "$bad" in -|-d|d-|d) ;; *) die "the platform files hold links or special files" ;; esac
  while IFS= read -r m; do
    case "$m" in core|core/) continue ;; esac
    [[ $m =~ ^core/ ]] || die "the platform files are not all under core/"
    case "/${m%/}/" in
      */../*|*/./*|*//*) die "unsafe name in the platform files: $(clean_line "$m")" ;;
    esac
  done < <(tar -tzf "$tgz")
  rm -rf "$NEW_TREE"
  install -d -m 0755 "$NEW_TREE"
  (umask 022; tar -xzf "$tgz" -C "$NEW_TREE" --no-same-owner --strip-components=1)
  chmod -R u-s,g-s,go-w "$NEW_TREE"
  for f in docker-compose.yml scripts/update.sh scripts/lib.sh VERSION; do
    [ -f "$NEW_TREE/$f" ] || die "the platform files lack $f"
  done
  [ "$(tr -d '[:space:]' <"$NEW_TREE/VERSION")" = "$TO_VERSION" ] || die "the platform files are for version $(tr -cd '0-9A-Za-z.-' <"$NEW_TREE/VERSION"), not $TO_VERSION"
  install -m 0600 "$ENV_FILE" "$NEW_TREE/.env"
  [ ! -f "$ROOT/docker-compose.override.yml" ] || cp -p "$ROOT/docker-compose.override.yml" "$NEW_TREE/"
}

# Every image the new files need must now be on this host (nothing is pulled).
check_images() {  # check_images TREE ENVFILE
  local missing="" img
  for img in $(ROOT="$1" ENV_FILE="$2" compose config --images | sort -u); do
    docker image inspect "$img" >/dev/null 2>&1 || missing="$missing $img"
  done
  [ -z "$missing" ] || die "images missing for version $TO_VERSION:$missing (the bundle should carry them)"
}

swap_in_new_tree() {
  PREV_TREE="$ROOT.prev-$STAMP"
  flush_to_disk   # the unpacked tree and its .env are on the disk before they are used
  mv -T "$ROOT" "$PREV_TREE"
  mv -T "$NEW_TREE" "$ROOT"
  flush_to_disk
  printf '%s\n' "$PREV_TREE" >"$WORK/swapped"
  note "new platform files in place (previous ones kept in $PREV_TREE)"
}

swap_back_tree() {
  local prev
  prev="$(cat "$WORK/swapped" 2>/dev/null || true)"
  [ -n "$prev" ] && [ -d "$prev" ] || return 0
  mv -T "$ROOT" "$ROOT.failed-$STAMP"
  mv -T "$prev" "$ROOT"
  rm -f "$WORK/swapped"
  rm -f "$ROOT.failed-$STAMP/.env"
  flush_to_disk
  note "previous platform files put back"
}

# --------------------------------------------------------------------------- client kit

# Install the checked kit into <data>/app/client-kit/ (as the app's user); the previous kit is
# kept as client-kit.previous.
install_kit() {
  local src="$X/client-kit" dest="$DATA/app/client-kit" new="$DATA/app/client-kit.new" prev="$DATA/app/client-kit.previous" f rel
  as_app rm -rf -- "$new"
  as_app mkdir -m 0755 -- "$new"
  [ ! -d "$src/it-pack" ] || as_app mkdir -m 0755 -- "$new/it-pack"
  while IFS= read -r f; do
    rel="${f#"$src"/}"
    as_app tee -- "$new/$rel" >/dev/null <"$f"
    as_app chmod 0644 -- "$new/$rel"
  done < <(find "$src" -type f | sort)
  as_app rm -rf -- "$prev"
  if as_app test -d "$dest"; then as_app mv -T -- "$dest" "$prev"; fi
  as_app mv -T -- "$new" "$dest"
  note "client kit $(kit_version "$dest/manifest.json") installed for the Downloads page"
}

restore_previous_kit() {
  local dest="$DATA/app/client-kit" prev="$DATA/app/client-kit.previous"
  as_app test -d "$prev" || return 1
  as_app rm -rf -- "$dest.rolled-back"
  if as_app test -d "$dest"; then as_app mv -T -- "$dest" "$dest.rolled-back"; fi
  as_app mv -T -- "$prev" "$dest"
  as_app rm -rf -- "$dest.rolled-back"
}

# --------------------------------------------------------------------------- record

# Keep the verified copy in the archive (as the app's user) and take it out of the inbox.
archive_bundle() {
  as_app mkdir -p -m 0750 -- "$UPD/archive"
  as_app tee -- "$UPD/archive/$NAME.part" >/dev/null <"$WORK/bundle"
  as_app mv -f -- "$UPD/archive/$NAME.part" "$UPD/archive/$NAME"
  printf '%s  %s\n' "$BUNDLE_SHA" "$NAME" | as_app tee -- "$UPD/archive/$NAME.sha256" >/dev/null
  as_app chmod 0644 -- "$UPD/archive/$NAME" "$UPD/archive/$NAME.sha256"
  as_app rm -f -- "$UPD/inbox/$NAME" "$UPD/inbox/$NAME.sha256"
  # Keep the three newest bundles of each kind.
  as_app find "$UPD/archive" -maxdepth 1 -type f -name 'prashikshan-client-kit-*.update' -printf '%T@ %f\n' | sort -rn | tail -n +4 | cut -d' ' -f2 \
    | while IFS= read -r f; do as_app rm -f -- "$UPD/archive/$f" "$UPD/archive/$f.sha256"; done
  as_app find "$UPD/archive" -maxdepth 1 -type f -name 'prashikshan-[0-9]*.update' -printf '%T@ %f\n' | sort -rn | tail -n +4 | cut -d' ' -f2 \
    | while IFS= read -r f; do as_app rm -f -- "$UPD/archive/$f" "$UPD/archive/$f.sha256"; done
}

# What a roll back needs: root-only state, and a public summary for the app's button.
save_rollback_state() {  # KIND FROM TO BACKUP PREV_TREE
  local tmp
  tmp="$(mktemp "$STATE_DIR/.last.XXXXXX")"
  printf 'kind=%s\nfrom=%s\nto=%s\nbackup=%s\ntree=%s\ntime=%s\nbundle=%s\n' "$1" "$2" "$3" "$4" "$5" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$NAME" >"$tmp"
  chmod 0600 "$tmp" && mv -f "$tmp" "$STATE_DIR/last-update"
  tmp="$(mktemp "$PUB/.rollback.XXXXXX")"
  printf 'available=1\nkind=%s\ncurrent=%s\nprevious=%s\ntime=%s\n' "$1" "$3" "$2" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$PUB/rollback.txt"
}

clear_rollback_state() {
  rm -f "$STATE_DIR/last-update"
  printf 'available=0\n' >"$PUB/rollback.txt"
  chmod 0644 "$PUB/rollback.txt"
}

state_get() {
  sed -n "s/^$1=//p" "$STATE_DIR/last-update" 2>/dev/null | head -n1
}

# Platform folders kept from earlier updates: only the one a roll back needs stays; the others go
# (their .env, which holds every secret, is shredded first).
prune_old_trees() {
  local keep="$1" d
  touch "$STATE_DIR/trees"
  [ -z "$keep" ] || printf '%s\n' "$keep" >>"$STATE_DIR/trees"
  while IFS= read -r d; do
    [ -n "$d" ] && [ "$d" != "$keep" ] || continue
    case "$d" in "$ROOT".prev-*|"$ROOT".rolledback-*|"$ROOT".failed-*) ;; *) continue ;; esac
    if [ -d "$d" ]; then
      [ ! -f "$d/.env" ] || shred -u "$d/.env" 2>/dev/null || rm -f "$d/.env"
      rm -rf "$d"
    fi
  done <"$STATE_DIR/trees"
  if [ -n "$keep" ]; then printf '%s\n' "$keep" >"$STATE_DIR/trees"; else : >"$STATE_DIR/trees"; fi
  if [ -n "$keep" ] && [ -f "$keep/.env" ]; then shred -u "$keep/.env" 2>/dev/null || rm -f "$keep/.env"; fi
}

# Restore a backup made by backup-data.sh, keeping the bundles (they are not in backups) and the
# update history (the backup's copy is older). The bundles are moved out and back as the app's user,
# into a holding folder that only root can create: the app's folders (and anything restored into
# them) may hold links, and root must never follow one there.
restore_backup() {  # BACKUP_DIR
  local hold="$DATA/.update-hold-$STAMP" d rc
  rm -rf "$hold"
  install -d -m 0700 -o "$APP_UID" -g "$APP_UID" "$hold"
  for d in inbox archive; do
    if as_app test -d "$UPD/$d" && ! as_app test -L "$UPD/$d"; then as_app mv -T -- "$UPD/$d" "$hold/$d" || true; fi
  done
  [ ! -f "$LOG" ] || cp -p "$LOG" "$STATE_DIR/updates.json.hold-$STAMP"
  set +e
  "$ROOT/scripts/restore-data.sh" "$1" --yes
  rc=$?
  set -e
  if [ -d "$DATA/app" ] && [ ! -L "$DATA/app" ]; then
    as_app mkdir -p -m 0750 -- "$UPD" 2>/dev/null || true
    for d in inbox archive; do
      if as_app test -d "$hold/$d" && ! as_app test -e "$UPD/$d" && ! as_app test -L "$UPD/$d"; then
        as_app mv -T -- "$hold/$d" "$UPD/$d" || true
      fi
    done
  fi
  install -d -m 0755 "$PUB"
  if [ -f "$STATE_DIR/updates.json.hold-$STAMP" ]; then
    cp -p "$STATE_DIR/updates.json.hold-$STAMP" "$LOG"
    rm -f "$STATE_DIR/updates.json.hold-$STAMP"
  fi
  # The restored certs/ came without the switch: keep showing "being updated" until the end.
  if [ "$MAINT" = "1" ]; then write_maintenance_page; install -m 0644 /dev/null "$PUB/maintenance.on"; fi
  rm -rf "$hold" 2>/dev/null || echo "note: bundles left in $hold (could not be put back)" >&2
  return "$rc"
}

# --------------------------------------------------------------------------- apply

apply_release() {
  local backup="${UPDATE_BACKUP_ROOT:-/srv/backups}/pre-update-$STAMP" rc
  confirm "Apply $NAME (${CUR:-unrecorded} -> $TO_VERSION, $ED edition)? The site is unavailable for a few minutes."
  step 2 "Backing up"
  maintenance_on
  if ! "$ROOT/scripts/backup-data.sh" "$backup"; then
    finish failed "the backup failed; nothing changed"
    die "the backup failed; nothing changed"
  fi
  note "backup: $backup"

  set +e
  (
    set -e
    step 3 "Loading the new images"
    while read -r f ref; do
      note "loading $ref"
      docker load -i "$X/$f" >/dev/null
      docker image inspect "$ref" >/dev/null 2>&1 || die "$f did not provide $ref"
    done <"$WORK/images.txt"
    step 4 "Putting the new platform files in place"
    if [ -f "$X/platform/prashikshan-core.tar.gz" ]; then
      stage_tree
      ENV_FILE="$NEW_TREE/.env" env_set APP_VERSION "$TO_VERSION"
      check_images "$NEW_TREE" "$NEW_TREE/.env"
      swap_in_new_tree
    else
      note "this bundle carries no platform files; the current ones stay"
    fi
    step 5 "Updating the database and restarting"
    touch "$WORK/switched"
    env_set APP_VERSION "$TO_VERSION"
    check_images "$ROOT" "$ENV_FILE"
    flush_to_disk   # before any service restarts
    compose stop app-jobs app
    compose run --rm --no-deps -T app manage migrate --noinput
    install -d -m 0755 "$DATA/certs/public"
    compose up -d --no-build --pull never --remove-orphans --wait --wait-timeout 600
    compose restart proxy >/dev/null   # it reads its configuration only when it starts
    publish_certificate_state || note "note: the certificate status for the app could not be written"
    publish_update_state
    step 6 "Installing the client kit"
    if [ -d "$X/client-kit" ]; then install_kit; else note "this bundle carries no client kit"; fi
    step 7 "Checking health"
    healthy
    [ "$(running_version)" = "$TO_VERSION" ] || die "the app reports version '$(running_version)', not $TO_VERSION"
    note "all services healthy; the app reports version $TO_VERSION"
  )
  rc=$?
  set -e

  if [ "$rc" -eq 0 ]; then
    step 8 "Recording the result"
    archive_bundle || note "note: the bundle could not be kept in the archive"
    PREV_TREE="$(cat "$WORK/swapped" 2>/dev/null || true)"
    install_release_keys || true
    publish_update_state || true
    save_rollback_state release "${CUR:-}" "$TO_VERSION" "$backup" "$PREV_TREE"
    prune_old_trees "$PREV_TREE"
    maintenance_off
    finish applied "updated to $TO_VERSION ($ED edition); backup taken before: $backup"
    say "$CREATOR"
    exit 0
  fi

  # Roll back: previous platform files, version, data and client kit.
  P_STEP="$(cat "$WORK/step" 2>/dev/null || echo 3)"
  P_STATE=running; P_TITLE="Rolling back"
  note "the update did not finish (step $P_STEP): rolling back to ${CUR:-the previous version}"
  swap_back_tree
  if [ -f "$WORK/switched" ]; then
    env_set APP_VERSION "$CUR"
    flush_to_disk
    if restore_backup "$backup" && healthy; then
      maintenance_off
      finish "rolled back" "update to $TO_VERSION failed at step $P_STEP and was rolled back to ${CUR:-the previous version}; data restored from $backup"
      die "the update failed and was rolled back. The bundle stays in the inbox; send the system report (Admin, Updates) to the maintainer."
    fi
    maintenance_off
    finish "rollback failed" "update to $TO_VERSION failed and the roll back did not come up healthy; restore by hand: sudo scripts/restore-data.sh $backup --yes"
    die "the roll back did not come up healthy. APP_VERSION is back to '${CUR}'. Restore by hand: sudo scripts/restore-data.sh $backup --yes, then: docker compose ps"
  fi
  compose up -d --no-build --pull never --remove-orphans --wait --wait-timeout 600 >/dev/null 2>&1 || true
  maintenance_off
  finish failed "update to $TO_VERSION failed at step $P_STEP before anything was switched; nothing changed"
  die "the update failed before anything was switched; nothing changed"
}

apply_kit() {
  STEPS=3
  confirm "Install client kit $TO_VERSION from $NAME?"
  step 2 "Installing the client kit"
  local prev_kit
  prev_kit="$(kit_version "$DATA/app/client-kit/manifest.json")"
  if ! (set -e; install_kit); then
    restore_previous_kit || true
    finish failed "the client kit could not be installed; the previous kit stays"
    die "the client kit could not be installed"
  fi
  step 3 "Recording the result"
  archive_bundle || note "note: the bundle could not be kept in the archive"
  save_rollback_state client-kit "$prev_kit" "$TO_VERSION" "" ""
  finish applied "client kit $TO_VERSION installed (previous: ${prev_kit:-none recorded})"
  exit 0
}

run_apply() {
  ACTION=apply
  P_STATE=running
  step 1 "Checking the bundle"
  check_bundle
  if [ "$KIND" = "client-kit" ]; then ACTION=kit; apply_kit; fi
  apply_release
}

# --------------------------------------------------------------------------- roll back

run_rollback() {  # [EXPECTED_VERSION]
  local want="${1:-}" kind from to backup tree now_backup
  ACTION=rollback
  P_STATE=running
  STEPS=5
  step 1 "Checking what can be rolled back"
  [ -f "$STATE_DIR/last-update" ] || refuse "there is no update to roll back (only the last update can be rolled back, once)"
  kind="$(state_get kind)"; from="$(state_get from)"; to="$(state_get to)"
  backup="$(state_get backup)"; tree="$(state_get tree)"; NAME="$(state_get bundle)"
  TO_VERSION="$from"
  [ -z "$want" ] || [ "$want" = "${from:-0.0.0}" ] || refuse "the roll back asked for $want, but the version before the last update is $from"
  if [ "$kind" = "client-kit" ]; then
    STEPS=2
    confirm "Put back the previous client kit (${from:-none recorded}) instead of $to?"
    step 2 "Putting back the previous client kit"
    restore_previous_kit || refuse "the previous client kit is no longer there"
    clear_rollback_state
    finish "rolled back" "client kit $to rolled back to ${from:-the previous kit}"
    exit 0
  fi
  [ "$kind" = "release" ] && [[ $from =~ $VER_RE ]] || refuse "the record of the last update is not usable"
  [ "$CUR" = "$to" ] || refuse "the installed version is $CUR, not $to: the record of the last update is out of date"
  [ -n "$backup" ] && [ -f "$backup/SHA256SUMS" ] || refuse "the backup taken before the last update ($backup) is no longer there"
  [ -z "$tree" ] || [ -d "$tree" ] || refuse "the previous platform files ($tree) are no longer there"
  confirm "Roll back from $to to $from? Data entered since the update ($(state_get time)) is lost (a backup of it is taken first)."
  step 2 "Backing up the current state"
  maintenance_on
  now_backup="${UPDATE_BACKUP_ROOT:-/srv/backups}/pre-rollback-$STAMP"
  if ! "$ROOT/scripts/backup-data.sh" "$now_backup"; then
    finish failed "the backup before the roll back failed; nothing changed"
    die "the backup before the roll back failed; nothing changed"
  fi
  step 3 "Putting the previous version back"
  if [ -n "$tree" ]; then
    install -m 0600 "$ENV_FILE" "$tree/.env"
    ENV_FILE="$tree/.env" env_set APP_VERSION "$from"
    mv -T "$ROOT" "$ROOT.rolledback-$STAMP"
    mv -T "$tree" "$ROOT"
    printf '%s\n' "$ROOT.rolledback-$STAMP" >>"$STATE_DIR/trees"
    flush_to_disk
  else
    env_set APP_VERSION "$from"
  fi
  step 4 "Restoring the data from before the update"
  if restore_backup "$backup" && healthy; then
    step 5 "Recording the result"
    publish_update_state || true
    clear_rollback_state
    prune_old_trees ""
    maintenance_off
    finish "rolled back" "rolled back from $to to $from; data restored from $backup (the state before the roll back is in $now_backup)"
    exit 0
  fi
  maintenance_off
  finish "rollback failed" "the roll back did not come up healthy; restore by hand: sudo scripts/restore-data.sh $now_backup --yes (state before the roll back) or $backup"
  die "the roll back did not come up healthy"
}

# --------------------------------------------------------------------------- from the app

# Take the one request the app left (read as the app's user), then empty the requests folder.
from_app() {
  local dir="$UPD/requests" kind="" body k v
  for k in apply apply-test rollback; do
    if as_app test -f "$dir/$k.request" && ! as_app test -L "$dir/$k.request"; then kind="$k"; break; fi
  done
  if [ -z "$kind" ]; then
    as_app find "$dir" -mindepth 1 -delete 2>/dev/null || true
    say "no request from the app is waiting"
    exit 0
  fi
  body="$(as_app timeout 10 head -c 1025 -- "$dir/$kind.request" || true)"
  as_app find "$dir" -mindepth 1 -delete 2>/dev/null || true
  ACTION=apply
  [ "${#body}" -le 1024 ] || refuse "the request from the app is too large"
  REQ_SHA=""; REQ_NAME=""; REQ_VERSION=""
  while IFS='=' read -r k v; do
    v="${v%$'\r'}"
    case "$k" in
      bundle) [[ $v =~ $RELEASE_RE || $v =~ $KIT_RE ]] && REQ_NAME="$v" ;;
      sha256) [[ $v =~ $SHA_RE ]] && REQ_SHA="$v" ;;
      version) [[ $v =~ $VER_RE ]] && REQ_VERSION="$v" ;;
      *) ;;   # anything else is ignored
    esac
  done <<<"$body"
  YES=1
  FORCE=0
  FROM_APP=1
  KEY_ARG=""
  if [ "$kind" = "rollback" ]; then
    [ -n "$REQ_VERSION" ] || { ACTION=rollback; refuse "the roll back request names no version"; }
    say "request from the app: roll back to $REQ_VERSION"
    run_rollback "$REQ_VERSION"
  fi
  [ -n "$REQ_NAME" ] && [ -n "$REQ_SHA" ] || refuse "the request from the app does not name a bundle and its SHA-256"
  NAME="$REQ_NAME"
  [ "$kind" = "apply-test" ] && TEST=1 || TEST=0
  say "request from the app: apply $NAME (SHA-256 $REQ_SHA)"
  ACTION=apply; P_STATE=running
  step 1 "Checking the bundle"
  fetch_from_inbox "$NAME"
  check_bundle
  if [ "$KIND" = "client-kit" ]; then ACTION=kit; apply_kit; fi
  apply_release
}

# --------------------------------------------------------------------------- main

case "$MODE" in
  from-app) from_app ;;
  rollback) run_rollback "" ;;
  apply)
    case "$BUNDLE_ARG" in
      */*) NAME="$(basename "$BUNDLE_ARG")" ;;
      *) NAME="$BUNDLE_ARG" ;;
    esac
    ACTION=apply
    [[ $NAME =~ $RELEASE_RE || $NAME =~ $KIT_RE ]] || die "$NAME is not the name of an update bundle (prashikshan-<version>-<edition>.update or prashikshan-client-kit-<version>.update)"
    P_STATE=running
    step 1 "Checking the bundle"
    case "$BUNDLE_ARG" in
      */*) fetch_from_path "$BUNDLE_ARG" ;;
      *) fetch_from_inbox "$NAME" ;;
    esac
    check_bundle
    if [ "$KIND" = "client-kit" ]; then ACTION=kit; apply_kit; fi
    apply_release
    ;;
esac
