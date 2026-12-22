#!/usr/bin/env bash
# Make the offline client kit (maintainer, on a CONNECTED machine).
#
#   scripts/make-client-kit.sh [--accept-new] [--kit-version X.Y.Z] [OUTPUT_DIR]
#   scripts/make-client-kit.sh --manifest-only [--accept-new] [--kit-version X.Y.Z] KIT_DIR
#
# Downloads exactly three files and writes them, with a manifest, into OUTPUT_DIR
# (default ./client-kit):
#   bitwarden-firefox.xpi                    vault browser extension, Firefox (Mozilla's add-on site)
#   bitwarden-edge.crx                       vault browser extension, Edge (Microsoft's add-on store)
#   mattermost-desktop-<ver>-win-x64.msi     chat desktop app for Windows (project's GitHub release)
# plus manifest.json (the kit's version; per file: version, size, SHA-256, licence, source),
# SHA256SUMS and a copy of the IT pack (core/client-kit/it-pack). Chrome, phone apps and anything
# else are not fetched.
#
# The extensions' versions come from the manifest.json inside each package (.xpi is a zip; .crx is
# a zip after its CRX3 header), read in memory with size limits: nothing is unpacked to disk or
# run. The Edge self-hosted update list needs that version.
# --kit-version  the kit's own version (default: today, YYYY.M.D); update bundles of the kit
#                (make-update.sh --kit-only) carry it, and the appliance refuses an older kit.
# --manifest-only  no downloads: check the three files already in KIT_DIR against the pins and
#                write manifest.json, SHA256SUMS and it-pack/ again (for example to record the
#                versions in a kit made before this script read them).
#
# Each download is checked against the SHA-256 pinned below. A different file (a newer
# release, say) stops the run: test the new files against the installed vault and chat, then
# put the new checksum in the pin, or run once with --accept-new, which only prints it.
#
# Carry the folder to the appliance and copy it to <data>/client-kit/ (standard install:
# /srv/data/app/client-kit/). The appliance never downloads anything itself.
# Needs: curl (not with --manifest-only), python3, sha256sum. Licences: vault extension GPL-3.0,
# chat desktop Apache-2.0.
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

# ---- pins (change them here, and only after testing the new files) ------------------------
FIREFOX_ID='{446900e4-71c2-419f-a6a7-df9c091e268b}'
FIREFOX_SLUG='bitwarden-password-manager'
FIREFOX_FILE='bitwarden-firefox.xpi'
FIREFOX_VERSION=''   # empty: the add-on site's current version; the SHA-256 below is the real pin
FIREFOX_SHA256='ef8bf79f0deb003ff4b1a888327e4dc5122d4e6f8cc14e4920e8246266c815ee'

EDGE_ID='jbkfoedolllekgbhcbcoahefnbanhhlh'
EDGE_FILE='bitwarden-edge.crx'
EDGE_SHA256='52ec3b1bdd9199c42e786c36c0a551cc48c70d368c51df19358e0f3e42609c12'

CHAT_VERSION='6.4.1'
CHAT_FILE="mattermost-desktop-${CHAT_VERSION}-win-x64.msi"
CHAT_SHA256='ead655b5a4968b5aeaeb767576de1fd9db30983b403ab2999623640ba031177f'
# -------------------------------------------------------------------------------------------

ACCEPT_NEW=0
MANIFEST_ONLY=0
KIT_VERSION=""
OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --accept-new) ACCEPT_NEW=1; shift ;;
    --manifest-only) MANIFEST_ONLY=1; shift ;;
    --kit-version) KIT_VERSION="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,36p' "$0"; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) OUT="$1"; shift ;;
  esac
done
need python3
need sha256sum
[ "$MANIFEST_ONLY" = "1" ] || need curl
KIT_VERSION="${KIT_VERSION:-$(date -u +%Y.%-m.%-d)}"
[[ $KIT_VERSION =~ ^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$ ]] || die "--kit-version must look like 2026.12.12 or 1.2.0"

if [ "$MANIFEST_ONLY" = "1" ]; then
  [ -n "$OUT" ] && [ -d "$OUT" ] || die "--manifest-only needs the kit folder"
fi
OUT="${OUT:-./client-kit}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

fetch() {  # fetch URL DESTINATION
  curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 2 --output "$2" "$1" \
    || die "could not download $1"
}

checked() {  # checked FILE EXPECTED_SHA256 LABEL  -> prints the real SHA-256
  local got
  got="$(sha256sum "$1" | cut -d' ' -f1)"
  if [ "$got" != "$2" ]; then
    if [ "$ACCEPT_NEW" -eq 1 ]; then
      echo "note: $3 differs from the pin; accepted this once. New SHA-256: $got" >&2
    else
      die "$3 does not match its pinned SHA-256 (pinned $2, got $got). Test the new file, then update the pin in this script or use --accept-new."
    fi
  fi
  echo "$got"
}

# Version of a browser extension, from the manifest.json inside its package: .xpi is a zip, .crx
# is a CRX3 header ("Cr24", version 3, header length) followed by a zip. Read in memory with
# limits (package 256 MB, header 1 MB, manifest 1 MB uncompressed); nothing is written or run.
# Prints the version, or nothing when it cannot be read safely.
ext_version() {
  python3 -I - "$1" <<'PY' || true
import io, json, re, struct, sys, zipfile
MAX_PACKAGE, MAX_HEADER, MAX_MANIFEST = 256 * 1024 * 1024, 1024 * 1024, 1024 * 1024
def fail(why):
    sys.stderr.write("note: extension version not read: %s\n" % why)
    sys.exit(0)
with open(sys.argv[1], "rb") as fh:
    fh.seek(0, 2)
    size = fh.tell()
    if size > MAX_PACKAGE:
        fail("package too large")
    fh.seek(0)
    head = fh.read(12)
    start = 0
    if head[:4] == b"Cr24":
        version, header_len = struct.unpack("<II", head[4:12])
        if version != 3 or header_len > MAX_HEADER:
            fail("not a CRX3 package")
        start = 12 + header_len
    elif head[:4] != b"PK\x03\x04":
        fail("not a zip or CRX3 package")
    fh.seek(start)
    data = fh.read(MAX_PACKAGE + 1)
try:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        info = z.getinfo("manifest.json")
        if info.file_size > MAX_MANIFEST:
            fail("manifest.json too large")
        with z.open(info) as m:
            raw = m.read(MAX_MANIFEST + 1)
except (KeyError, zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
    fail("no readable manifest.json")
if len(raw) > MAX_MANIFEST:
    fail("manifest.json too large")
try:
    version = json.loads(raw.decode("utf-8-sig")).get("version", "")
except (ValueError, AttributeError):
    fail("manifest.json is not JSON")
if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,5}(\.[0-9]{1,5}){0,3}", version):
    fail("no plain version number")
print(version)
PY
}

if [ "$MANIFEST_ONLY" = "1" ]; then
  for f in "$FIREFOX_FILE" "$EDGE_FILE" "$CHAT_FILE"; do
    [ -f "$OUT/$f" ] && [ ! -L "$OUT/$f" ] || die "$OUT/$f is missing"
    cp "$OUT/$f" "$WORK/$f"
  done
  FIREFOX_REAL="$(checked "$WORK/$FIREFOX_FILE" "$FIREFOX_SHA256" "the Firefox extension")"
  EDGE_REAL="$(checked "$WORK/$EDGE_FILE" "$EDGE_SHA256" "the Edge extension")"
  CHAT_REAL="$(checked "$WORK/$CHAT_FILE" "$CHAT_SHA256" "the chat desktop app")"
else
say "Firefox extension"
api="https://addons.mozilla.org/api/v5/addons/addon/${FIREFOX_SLUG}/"
fetch "$api" "$WORK/firefox.json"
url="$(python3 - "$WORK/firefox.json" "$FIREFOX_VERSION" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
want = sys.argv[2]
version = data["current_version"]
if want and version.get("version") != want:
    sys.exit("the add-on site's current version is %s, not the pinned %s" % (version.get("version"), want))
print(version["file"]["url"])
PY
)" || die "Firefox add-on lookup failed"
case "$url" in https://addons.mozilla.org/*|https://addons.cdn.mozilla.net/*) ;; *) die "unexpected Firefox download address" ;; esac
fetch "$url" "$WORK/$FIREFOX_FILE"
FIREFOX_REAL="$(checked "$WORK/$FIREFOX_FILE" "$FIREFOX_SHA256" "the Firefox extension")"

say "Edge extension"
fetch "https://edge.microsoft.com/extensionwebstorebase/v1/crx?response=redirect&acceptformat=crx3&x=id%3D${EDGE_ID}%26installsource%3Dondemand%26uc" "$WORK/$EDGE_FILE"
EDGE_REAL="$(checked "$WORK/$EDGE_FILE" "$EDGE_SHA256" "the Edge extension")"

say "Chat desktop app ${CHAT_VERSION}"
fetch "https://github.com/mattermost/desktop/releases/download/v${CHAT_VERSION}/${CHAT_FILE}" "$WORK/$CHAT_FILE"
CHAT_REAL="$(checked "$WORK/$CHAT_FILE" "$CHAT_SHA256" "the chat desktop app")"
fi
FIREFOX_VER="$(ext_version "$WORK/$FIREFOX_FILE")"
EDGE_VER="$(ext_version "$WORK/$EDGE_FILE")"
say "versions: Firefox extension ${FIREFOX_VER:-not read}, Edge extension ${EDGE_VER:-not read}, chat desktop $CHAT_VERSION"

say "writing $OUT (kit version $KIT_VERSION)"
if [ "$MANIFEST_ONLY" = "0" ]; then
  for f in "$FIREFOX_FILE" "$EDGE_FILE" "$CHAT_FILE"; do
    cp "$WORK/$f" "$OUT/$f"
    chmod 0644 "$OUT/$f"
  done
fi
python3 - "$OUT/manifest.json" \
  "$FIREFOX_FILE" "$FIREFOX_VER" "$FIREFOX_REAL" "$FIREFOX_ID" "$EDGE_FILE" "$EDGE_VER" "$EDGE_REAL" "$EDGE_ID" \
  "$CHAT_FILE" "$CHAT_VERSION" "$CHAT_REAL" "$KIT_VERSION" "$OUT" <<'PY'
import datetime, json, os, sys
a = sys.argv[1:]
out = a[-1]
def entry(key, file, version, sha, ident, licence, source):
    return {"key": key, "file": file, "version": version, "size": os.path.getsize(os.path.join(out, file)),
            "sha256": sha, "licence": licence, "extension_id": ident, "source": source}
manifest = {
    "schema": "prashikshan-client-kit/1",
    "version": a[-2],
    "made": datetime.date.today().isoformat(),
    "files": [
        entry("vault-firefox", a[1], a[2], a[3], a[4], "GPL-3.0", "Mozilla add-on site"),
        entry("vault-edge", a[5], a[6], a[7], a[8], "GPL-3.0", "Microsoft Edge add-ons"),
        entry("chat-windows", a[9], a[10], a[11], "", "Apache-2.0", "the project's GitHub release"),
    ],
}
with open(a[0], "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, indent=2)
    fh.write("\n")
PY
( cd "$OUT" && sha256sum "$FIREFOX_FILE" "$EDGE_FILE" "$CHAT_FILE" > SHA256SUMS )
chmod 0644 "$OUT/manifest.json" "$OUT/SHA256SUMS"
if [ -d "$ROOT/client-kit/it-pack" ]; then
  mkdir -p "$OUT/it-pack"
  cp "$ROOT/client-kit/it-pack/"* "$OUT/it-pack/"
  chmod 0644 "$OUT/it-pack/"*
fi
say "kit ready in $OUT"
echo "Bring it to the appliance in an update bundle: scripts/make-update.sh --kit-only $OUT (or --kit with a release),"
echo "then upload it in Admin -> Updates. (Copying the folder to <data root>/app/client-kit/ by hand also works.)"
