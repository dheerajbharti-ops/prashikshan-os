#!/usr/bin/env bash
# Build an offline installation package (run on a connected build machine).
#
#   [PACKAGE_SIGN_KEY=private.pem] scripts/airgap-package.sh [--edition standalone|full] [OUTPUT_DIR]
#
# --edition standalone (default): images for proxy, app and db only (caddy, the app
#           image, postgres).
# --edition full: also sign-on, chat, vault and the stand-in directory (keycloak,
#           mattermost, vaultwarden, the mock directory image).
# Output (default dist/prashikshan-<version>-<edition>): images/*.tar (docker save of
# exactly the images that edition uses), images/IMAGES.txt, images/SHA256SUMS
# (+ .sig when PACKAGE_SIGN_KEY is set), EDITION, prashikshan-core.tar.gz (this folder,
# without .env or data; the same for both editions), LICENSES/ (licence texts, LICENSE,
# NOTICE) and SHA256SUMS. Copy the folder
# to the appliance and run:
#   sudo scripts/install.sh --edition <edition> --images OUTPUT_DIR/images ...
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

EDITION="standalone"
OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --edition) EDITION="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) OUT="$1"; shift ;;
  esac
done
case "$EDITION" in
  standalone|full) ;;
  *) die "--edition must be standalone or full" ;;
esac
need docker
need sha256sum
need tar

VERSION="$(env_get APP_VERSION)"
# A fresh checkout has no .env yet: use the VERSION file, as install.sh does.
[ -n "$VERSION" ] || [ ! -s "$ROOT/VERSION" ] || VERSION="$(tr -d '[:space:]' <"$ROOT/VERSION")"
VERSION="${VERSION:-dev}"
OUT="${OUT:-$ROOT/../dist/prashikshan-$VERSION-$EDITION}"
mkdir -p "$OUT/images"
OUT="$(cd "$OUT" && pwd)"
# A package holds only this edition's images: clear archives of an earlier run.
rm -f "$OUT/images/"*.tar "$OUT/images/SHA256SUMS.sig"

# Compose needs values for every required variable just to list images: use
# .env.example with each placeholder or empty value replaced by a dummy (never a
# real secret). Ports and the other example values stay valid as they are.
DUMMY="$(mktemp)"
STAMP="$ROOT/app/BUILD_STAMP"  # read by the app (config/version.py); the build context is app/
trap 'rm -f "$DUMMY" "$STAMP" "$ROOT/app/NOTICE" "$ROOT/app/LICENSE"' EXIT
grep -v -e '^#' -e '^COMPOSE_FILE=' "$ROOT/.env.example" | sed -e 's/=change-me$/=x/' -e 's/=$/=x/' >"$DUMMY"
echo "APP_VERSION=$VERSION" >>"$DUMMY"
files=(-f "$ROOT/docker-compose.yml")
if [ "$EDITION" = "full" ]; then
  files+=(-f "$ROOT/docker-compose.full.yml" -f "$ROOT/docker-compose.mock-ad.yml")
fi
lc() {
  docker compose --project-directory "$ROOT" --env-file "$DUMMY" "${files[@]}" "$@"
}

say "edition: $EDITION"
say "building local images"
printf 'VERSION=%s\nBUILD_DATE=%s\nBUILD_REF=%s\n' "$(head -n1 "$ROOT/VERSION" 2>/dev/null || echo "$VERSION")" \
  "$(date -u +%F)" "${BUILD_REF:-}" >"$STAMP"
# The licence page shows NOTICE and the full LICENSE text: both go into the build context (app/).
cp "$ROOT/NOTICE" "$ROOT/app/NOTICE"
cp "$ROOT/LICENSE" "$ROOT/app/LICENSE"
lc build --pull=false
images="$(lc config --images | sort -u)"
say "pulling pinned upstream images that are not on this machine yet"
# Not "compose pull --ignore-buildable": app-jobs uses the app image without a build
# section of its own, so Compose tried to pull the locally built image and stopped.
for img in $images; do
  docker image inspect "$img" >/dev/null 2>&1 || docker pull "$img"
done
: >"$OUT/images/IMAGES.txt"
for img in $images; do
  file="$(printf '%s' "$img" | tr '/:@' '___').tar"
  say "saving $img"
  docker save -o "$OUT/images/$file" "$img"
  printf '%s %s\n' "$img" "$(docker image inspect --format '{{.Id}}' "$img")" >>"$OUT/images/IMAGES.txt"
done
(cd "$OUT/images" && sha256sum ./*.tar >SHA256SUMS)
# Optional origin check: PACKAGE_SIGN_KEY=/path/private.pem signs the list. Carry the
# matching public key separately and install with --images-key.
if [ -n "${PACKAGE_SIGN_KEY:-}" ]; then
  say "signing SHA256SUMS"
  openssl dgst -sha256 -sign "$PACKAGE_SIGN_KEY" -out "$OUT/images/SHA256SUMS.sig" "$OUT/images/SHA256SUMS"
fi

say "packing the appliance files"
# Packed as "core/..." whatever this folder is called on the build machine
# (for example /opt/prashikshan); it used to assume the folder was named "core".
tar -C "$ROOT" -czf "$OUT/prashikshan-core.tar.gz" \
  --exclude='./.env' --exclude='./.env.pre-restore' \
  --exclude='*/__pycache__' --exclude='./app/staticfiles' \
  --transform='s,^\.,core,' .
echo "$EDITION" >"$OUT/EDITION"
# Licence texts at the top of the package, beside the images they cover.
rm -rf "$OUT/LICENSES"
cp -R "$ROOT/LICENSES" "$OUT/LICENSES"
cp "$ROOT/LICENSE" "$ROOT/NOTICE" "$OUT/LICENSES/"
(cd "$OUT" && sha256sum prashikshan-core.tar.gz EDITION LICENSES/* >SHA256SUMS)

say "done: $OUT ($EDITION edition)"
cat "$OUT/images/IMAGES.txt"
