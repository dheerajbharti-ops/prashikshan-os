#!/usr/bin/env bash
# Build an update bundle (maintainer, on the build machine).
#
#   [PACKAGE_SIGN_KEY=private.pem] scripts/make-update.sh --release DIR --version X.Y.Z
#        [--previous OLD_IMAGES.txt] [--kit KIT_DIR] [--from X.Y.Z] [--notes TEXT]
#        [--minutes N] [--date YYYY-MM-DD] [OUTPUT_DIR]
#   [PACKAGE_SIGN_KEY=private.pem] scripts/make-update.sh --kit-only KIT_DIR [--version X.Y.Z]
#        [--notes TEXT] [OUTPUT_DIR]
#
# --release  the folder airgap-package.sh made for this version and edition (built with
#            APP_VERSION=X.Y.Z): images/ (*.tar, SHA256SUMS, IMAGES.txt), prashikshan-core.tar.gz
#            (the platform files) and EDITION. Its checksums are checked; it must hold
#            prashikshan/app:X.Y.Z.
# --previous IMAGES.txt of the release servers have now: only images that changed are carried
#            (the app image always), and the summary says "from ... to ...". Without it every
#            image of the edition is carried (a large bundle).
# --kit      full edition: the client kit folder made by make-client-kit.sh (manifest.json,
#            SHA256SUMS, the files, it-pack/). The full bundle is a superset of standalone's.
# --kit-only a bundle with the client kit only: prashikshan-client-kit-<version>.update, where the
#            version is the kit's own (manifest.json "version"; --version to give one).
# --from     the oldest installed version this update may be applied to (optional).
# --notes    release notes in plain words for the Updates page (at most 2000 characters).
# --minutes  how long the site is unavailable while it is applied (default: estimated from size).
#
# Output (default dist/): the bundle (a tar: manifest.json first, then manifest.sig when signed,
# images/, platform/, client-kit/), BUNDLE.sha256, and prashikshan-<edition>.latest (or
# prashikshan-client-kit.latest): the same line as the .sha256, under a fixed name, so a download
# helper can find the newest release. Publish all three on the releases page.
# The manifest lists every file with its size and SHA-256, the version of each component before
# and after, the release notes and the creator attribution from NOTICE (Apache-2.0: keep it).
# With PACKAGE_SIGN_KEY (RSA >= 2048 or EC private key, PEM) the manifest is signed
# (openssl dgst -sha256): servers trusting the matching public key (release-keys/ in this folder,
# copied to /etc/prashikshan/release-keys/ by install.sh) check it before anything else. Without a
# key the bundle is a test package: servers accept it only with an explicit "test package" tick.
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

SCHEMA="prashikshan-update/2"
VER_RE='^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(-[0-9A-Za-z]{1,20}(\.[0-9A-Za-z]{1,20}){0,3})?$'
VERSION=""
RELEASE=""
PREVIOUS=""
KIT=""
KIT_ONLY=""
FROM=""
NOTES=""
MINUTES=""
DATE="$(date -u +%Y-%m-%d)"
OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="${2:-}"; shift 2 ;;
    --release) RELEASE="${2:-}"; shift 2 ;;
    --previous) PREVIOUS="${2:-}"; shift 2 ;;
    --kit) KIT="${2:-}"; shift 2 ;;
    --kit-only) KIT_ONLY="${2:-}"; shift 2 ;;
    --from) FROM="${2:-}"; shift 2 ;;
    --notes) NOTES="${2:-}"; shift 2 ;;
    --minutes) MINUTES="${2:-}"; shift 2 ;;
    --date) DATE="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,37p' "$0"; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) OUT="$1"; shift ;;
  esac
done
need tar
need sha256sum
[ -z "$FROM" ] || [[ $FROM =~ $VER_RE ]] || die "--from must be a version"
[[ $DATE =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die "--date must be YYYY-MM-DD"
[ "${#NOTES}" -le 2000 ] || die "--notes is longer than 2000 characters"
[ -z "$MINUTES" ] || [[ $MINUTES =~ ^[0-9]{1,3}$ ]] || die "--minutes must be a whole number"
if [ -n "$KIT_ONLY" ]; then
  [ -z "$RELEASE" ] && [ -z "$KIT" ] || die "--kit-only cannot be combined with --release or --kit"
  KIT="$KIT_ONLY"
else
  [ -n "$RELEASE" ] && [ -d "$RELEASE" ] || die "--release DIR is required (the folder airgap-package.sh made), or --kit-only KIT_DIR"
  [[ $VERSION =~ $VER_RE ]] || die "--version X.Y.Z is required (for example 1.2.0 or 1.2.0-rc.1)"
fi

json_str() {
  local s="$1"
  s="$(printf '%s' "$s" | tr '\n\t' '  ' | tr -d '\000-\037')"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  printf '"%s"' "$s"
}

# A kit manifest's top-level version, and the version of one of its files.
kit_top_version() {
  sed -n 's/^  "version"[[:space:]]*:[[:space:]]*"\([0-9A-Za-z.-]\{1,40\}\)",\{0,1\}[[:space:]]*$/\1/p' "$1" | head -n1
}
kit_file_version() {  # MANIFEST KEY
  tr -d '\n' <"$1" | sed 's/},/}\n/g' | grep "\"key\": \"$2\"" | sed -n 's/.*"version": "\([^"]*\)".*/\1/p' | head -n1
}

OUT="${OUT:-$ROOT/../dist}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
components=""
add_component() {  # KEY TITLE FROM TO
  components="$components${components:+,
}    {\"key\": $(json_str "$1"), \"title\": $(json_str "$2"), \"from\": $(json_str "$3"), \"to\": $(json_str "$4")}"
}

# ---- client kit ------------------------------------------------------------------------------
KIT_VERSION=""
if [ -n "$KIT" ]; then
  [ -d "$KIT" ] || die "$KIT is not a folder"
  [ -f "$KIT/manifest.json" ] && [ -f "$KIT/SHA256SUMS" ] || die "$KIT has no manifest.json and SHA256SUMS (make it with make-client-kit.sh)"
  grep -q '"schema": "prashikshan-client-kit/1"' "$KIT/manifest.json" || die "$KIT/manifest.json is not a client kit manifest"
  say "checking the client kit in $KIT"
  (cd "$KIT" && sha256sum --quiet -c SHA256SUMS) || die "a client kit file does not match its SHA256SUMS"
  KIT_VERSION="$(kit_top_version "$KIT/manifest.json")"
  [ -n "$KIT_ONLY" ] && [ -n "$VERSION" ] && KIT_VERSION="$VERSION"
  [[ $KIT_VERSION =~ $VER_RE ]] || die "the client kit has no version (remake it with make-client-kit.sh, or give --version)"
  mkdir -p "$STAGE/client-kit"
  for f in "$KIT"/*; do
    [ -f "$f" ] && [ ! -L "$f" ] || continue
    [[ $(basename "$f") =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$ ]] || die "client kit file with an unusable name: $(basename "$f")"
    cp "$f" "$STAGE/client-kit/"
  done
  if [ -d "$KIT/it-pack" ]; then
    mkdir -p "$STAGE/client-kit/it-pack"
    for f in "$KIT/it-pack"/*; do
      [ -f "$f" ] && [ ! -L "$f" ] || continue
      [[ $(basename "$f") =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$ ]] || die "IT pack file with an unusable name: $(basename "$f")"
      cp "$f" "$STAGE/client-kit/it-pack/"
    done
  fi
  add_component client-kit "Client kit" "" "$KIT_VERSION"
  for key in vault-firefox vault-edge chat-windows; do
    v="$(kit_file_version "$KIT/manifest.json" "$key")"
    case "$key" in
      vault-firefox) t="Vault extension for Firefox" ;;
      vault-edge) t="Vault extension for Edge" ;;
      chat-windows) t="Chat desktop app for Windows" ;;
    esac
    if grep -q "\"key\": \"$key\"" "$KIT/manifest.json"; then add_component "$key" "$t" "" "$v"; fi
  done
fi

# ---- release: images and platform files -------------------------------------------------------
image_lines=""
EDITION=""
if [ -n "$RELEASE" ]; then
  EDITION="$(tr -d '[:space:]' <"$RELEASE/EDITION" 2>/dev/null || true)"
  case "$EDITION" in standalone|full) ;; *) die "$RELEASE/EDITION must say standalone or full" ;; esac
  [ "$EDITION" = "full" ] || [ -z "$KIT" ] || die "the client kit belongs in the full edition's bundle only"
  IMAGES="$RELEASE/images"
  [ -f "$IMAGES/SHA256SUMS" ] && [ -f "$IMAGES/IMAGES.txt" ] || die "$IMAGES has no SHA256SUMS and IMAGES.txt"
  [ -f "$RELEASE/prashikshan-core.tar.gz" ] || die "$RELEASE has no prashikshan-core.tar.gz (the platform files)"
  say "checking the images in $IMAGES"
  (cd "$IMAGES" && sha256sum --quiet -c SHA256SUMS) || die "checksum mismatch in $IMAGES"
  (cd "$RELEASE" && [ ! -f SHA256SUMS ] || sha256sum --quiet --ignore-missing -c SHA256SUMS) || die "checksum mismatch in $RELEASE"
  grep -q "^prashikshan/app:$VERSION " "$IMAGES/IMAGES.txt" \
    || die "$IMAGES holds no prashikshan/app:$VERSION image: build it with APP_VERSION=$VERSION (airgap-package.sh)"
  tar -xOzf "$RELEASE/prashikshan-core.tar.gz" core/VERSION 2>/dev/null | grep -qx "$VERSION" \
    || die "the platform files in $RELEASE are not version $VERSION (core/VERSION)"
  mkdir -p "$STAGE/images" "$STAGE/platform"
  cp "$RELEASE/prashikshan-core.tar.gz" "$STAGE/platform/"
  while read -r ref id; do
    [ -n "$ref" ] || continue
    repo="${ref%:*}"; tag="${ref##*:}"
    file="$(printf '%s' "$ref" | tr '/:@' '___').tar"
    [ -f "$IMAGES/$file" ] || die "$IMAGES/$file (for $ref) is missing"
    old=""; old_id=""
    if [ -n "$PREVIOUS" ]; then
      old="$(awk -v r="$repo:" 'index($1, r) == 1 { print $1; exit }' "$PREVIOUS")"
      old_id="$(awk -v r="$old" '$1 == r { print $2; exit }' "$PREVIOUS")"
    fi
    case "$repo" in
      prashikshan/app) title="Training app" ;;
      prashikshan/mock-ad) title="Stand-in directory (tests)" ;;
      postgres) title="Database" ;;
      caddy) title="Web proxy" ;;
      quay.io/keycloak/keycloak) title="Single sign-on" ;;
      mattermost/mattermost-team-edition) title="Chat" ;;
      vaultwarden/server) title="Password vault" ;;
      *) title="$repo" ;;
    esac
    if [ "$repo" != "prashikshan/app" ] && [ -n "$PREVIOUS" ] && [ "$old" = "$ref" ] && [ "$old_id" = "$id" ]; then
      continue   # unchanged: servers already have it
    fi
    cp "$IMAGES/$file" "$STAGE/images/$file"
    image_lines="$image_lines${image_lines:+,
}    {\"file\": $(json_str "images/$file"), \"ref\": $(json_str "$ref")}"
    add_component "$(printf '%s' "$repo" | tr '/.' '--')" "$title" "${old##*:}" "$tag"
  done <"$IMAGES/IMAGES.txt"
  NAME="prashikshan-$VERSION-$EDITION.update"
  LATEST="prashikshan-$EDITION.latest"
  KIND=release
  TITLE="Prashikshan OS $VERSION ($EDITION edition)"
else
  VERSION="$KIT_VERSION"
  EDITION="full"
  NAME="prashikshan-client-kit-$VERSION.update"
  LATEST="prashikshan-client-kit.latest"
  KIND=client-kit
  TITLE="Client kit $VERSION"
fi

CREATOR="$(grep -m1 -i 'created by' "$ROOT/NOTICE" 2>/dev/null | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' || true)"
[ -n "$CREATOR" ] || die "NOTICE has no 'created by' line: the creator attribution must travel with every bundle"

file_lines=""
total=0
while IFS= read -r f; do
  rel="${f#"$STAGE"/}"
  size="$(stat -c %s "$f")"
  sha="$(sha256sum "$f" | cut -d' ' -f1)"
  total=$((total + size))
  file_lines="$file_lines${file_lines:+,
}    {\"path\": $(json_str "$rel"), \"size\": $size, \"sha256\": $(json_str "$sha")}"
done < <(find "$STAGE" -type f | sort)
[ -n "$file_lines" ] || die "nothing to put in the bundle"
if [ -z "$MINUTES" ]; then
  if [ "$KIND" = "client-kit" ]; then MINUTES=0; else MINUTES=$((3 + total / 209715200)); fi
fi

# One key per line, one file per line: scripts/update.sh reads it without a JSON tool.
cat >"$STAGE/manifest.json" <<JSON
{
  "schema": $(json_str "$SCHEMA"),
  "kind": $(json_str "$KIND"),
  "name": $(json_str "$TITLE"),
  "edition": $(json_str "$EDITION"),
  "to_version": $(json_str "$VERSION"),
  "from_version": $(json_str "$FROM"),
  "date": $(json_str "$DATE"),
  "minutes": $MINUTES,
  "creator": $(json_str "$CREATOR"),
  "notes": $(json_str "$NOTES"),
  "components": [
$components
  ],
  "images": [
$image_lines
  ],
  "files": [
$file_lines
  ]
}
JSON
[ "$(wc -c <"$STAGE/manifest.json")" -le 65536 ] || die "the manifest is larger than 64 KB"

members=(manifest.json)
if [ -n "${PACKAGE_SIGN_KEY:-}" ]; then
  need openssl
  say "signing the manifest"
  openssl dgst -sha256 -sign "$PACKAGE_SIGN_KEY" -out "$STAGE/manifest.sig" "$STAGE/manifest.json"
  members+=(manifest.sig)
else
  say "note: PACKAGE_SIGN_KEY is not set, so the bundle is NOT signed: servers accept it only as a test package"
fi
for d in images platform client-kit; do
  [ ! -d "$STAGE/$d" ] || members+=("$d")
done

say "packing $NAME (manifest first)"
rm -f "$OUT/$NAME" "$OUT/$NAME.sha256"
tar --format=ustar --owner=0 --group=0 --numeric-owner --mode='u=rwX,go=rX' -C "$STAGE" -cf "$OUT/$NAME" "${members[@]}"
(cd "$OUT" && sha256sum "$NAME" >"$NAME.sha256" && cp "$NAME.sha256" "$LATEST")
# The Windows download helper is published with every release.
[ ! -f "$ROOT/client-kit/it-pack/Get-PrashikshanUpdate.ps1" ] || cp "$ROOT/client-kit/it-pack/Get-PrashikshanUpdate.ps1" "$OUT/"
size="$(stat -c %s "$OUT/$NAME")"
[ "$size" -le 2147483648 ] || say "warning: the bundle is larger than 2 GiB, the servers' default limit (UPDATE_MAX_BYTES)"
say "done: $OUT/$NAME ($size bytes), $NAME.sha256, $LATEST"
say "$CREATOR"
echo "Servers apply it from Admin -> Updates (upload, check, Apply), or: sudo scripts/update.sh $NAME"
