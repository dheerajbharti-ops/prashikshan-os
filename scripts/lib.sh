#!/usr/bin/env bash
# Shared helpers for the appliance scripts. Source it; do not run it.
# shellcheck disable=SC2034  # variables are used by the scripts that source this file

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/.env"

die() { echo "error: $*" >&2; exit 1; }
say() { echo "==> $*"; }

need() {
  command -v "$1" >/dev/null 2>&1 || die "'$1' is required but not installed"
}

# Read one KEY=value from .env without sourcing it (values may contain $).
env_get() {
  local key="$1"
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^${key}=//p" "$ENV_FILE" | tail -n1
}

# Write what is still in memory to the disk. A host that loses power right after a
# deploy otherwise keeps files whose names exist but whose content was never written
# (found on a VM: every file of the tree, .env included, zero bytes after a hard reset).
flush_to_disk() {
  sync
}

# Set KEY=value in .env (adds the line if it is missing). The new content goes to a
# temporary file beside .env, is flushed, and then renamed over it, so a power cut
# leaves either the old .env or the new one, never an empty or half-written one.
env_set() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp "${ENV_FILE}.tmp.XXXXXX")"
  chmod --reference="$ENV_FILE" "$tmp" 2>/dev/null || chmod 600 "$tmp"
  if grep -q "^${key}=" "$ENV_FILE"; then
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$ENV_FILE" >"$tmp"
  else
    cat "$ENV_FILE" >"$tmp"
    printf '%s=%s\n' "$key" "$value" >>"$tmp"
  fi
  sync -- "$tmp" 2>/dev/null || sync
  mv -f -- "$tmp" "$ENV_FILE"
  sync -- "$(dirname -- "$ENV_FILE")" 2>/dev/null || sync
}

# Edition from .env: "standalone" or "full". A .env without EDITION comes from an
# install made before editions existed, which was the full design.
edition() {
  local e
  [ -f "$ENV_FILE" ] || { echo standalone; return 0; }
  e="$(env_get EDITION)"
  case "${e:-full}" in
    standalone|full) echo "${e:-full}" ;;
    *) die "EDITION in $ENV_FILE must be standalone or full (is '$e')" ;;
  esac
}

# The compose file names for edition $1, one per line, relative to $ROOT. The full
# overlay is added for full; the stand-in directory only on top of it (USE_MOCK_AD=1
# in .env); a local docker-compose.override.yml, when present, last.
edition_files() {
  local ed="$1"
  echo docker-compose.yml
  if [ "$ed" = "full" ]; then
    echo docker-compose.full.yml
    if [ "$(env_get USE_MOCK_AD)" = "1" ]; then
      echo docker-compose.mock-ad.yml
    fi
  fi
  if [ -f "$ROOT/docker-compose.override.yml" ]; then
    echo docker-compose.override.yml
  fi
}

# The same as -f arguments, one per line.
compose_files() {
  local f
  while IFS= read -r f; do
    printf '%s\n' -f "$ROOT/$f"
  done < <(edition_files "$1")
}

# docker compose with the right files for the edition in .env.
compose() {
  local ed files=()
  ed="$(edition)" || exit 1
  mapfile -t files < <(compose_files "$ed")
  docker compose --project-directory "$ROOT" --env-file "$ENV_FILE" "${files[@]}" "$@"
}

data_root() {
  local d
  d="$(env_get DATA_ROOT)"
  echo "${d:-/srv/data}"
}

# --- Certificates (Admin -> Certificate; scripts/apply-certificate.sh) -----------------
# TLS_MODE in .env: builtin (default), organisation or http (standalone only). Installs made
# before TLS_MODE existed had only TLS_CERT_ARGS ("internal" or the two file names).
tls_mode() {
  local m
  m="$(env_get TLS_MODE)"
  if [ -z "$m" ]; then
    case "$(env_get TLS_CERT_ARGS)" in ""|internal) m=builtin ;; *) m=organisation ;; esac
  fi
  case "$m" in
    builtin|organisation|http) echo "$m" ;;
    *) die "TLS_MODE in $ENV_FILE must be builtin, organisation or http (is '$m')" ;;
  esac
}

# BASE_DOMAIN from .env, refused when it is not a plain DNS name (it goes into the helper page).
base_domain() {
  local b
  b="$(env_get BASE_DOMAIN)"
  [[ $b =~ ^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$ ]] || die "BASE_DOMAIN in $ENV_FILE is not a DNS name"
  echo "$b"
}

# The names the proxy serves for edition $1, one per line.
served_hosts() {
  local b
  b="$(base_domain)"
  echo "training.$b"
  if [ "$1" = "full" ]; then
    printf '%s\n' "sso.$b" "chat.$b" "vault.$b"
  fi
}

# Where Caddy keeps the built-in local authority: the data folder, so it survives reinstalls,
# updates, restores (it is in every backup) and edition switches.
builtin_root_dir() {
  echo "$(data_root)/proxy/data/caddy/pki/authorities/local"
}

# Make the built-in root before the proxy first starts, valid 10 years (3653 days; Caddy's own
# default is 3600). An existing root is never replaced: client PCs trust it once. Caddy loads
# root.crt and root.key from its storage and makes its short-lived intermediate from them.
ensure_builtin_root() {
  local dir cfg
  dir="$(builtin_root_dir)"
  [ ! -e "$dir/root.crt" ] || return 0
  [ ! -e "$dir/root.key" ] || die "$dir has root.key but no root.crt: put the backed-up root.crt back (do not delete root.key)"
  say "built-in certificate: making the local root (valid 10 years, kept in the data folder)"
  install -d -m 0700 "$(data_root)/proxy/data/caddy" "$(data_root)/proxy/data/caddy/pki" \
    "$(data_root)/proxy/data/caddy/pki/authorities" "$dir"
  cfg="$(mktemp)"
  cat >"$cfg" <<CFG
[req]
distinguished_name = dn
prompt = no
x509_extensions = v3
[dn]
CN = Prashikshan OS Local Authority - $(date -u +%Y) ECC Root
[v3]
basicConstraints = critical,CA:TRUE,pathlen:1
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
CFG
  (
    umask 077
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$dir/root.key.new" 2>/dev/null
    openssl req -x509 -new -key "$dir/root.key.new" -sha256 -days 3653 -config "$cfg" -out "$dir/root.crt.new" 2>/dev/null
  ) || { rm -f "$cfg" "$dir/root.key.new" "$dir/root.crt.new"; die "could not make the built-in root"; }
  rm -f "$cfg"
  chmod 0600 "$dir/root.key.new" "$dir/root.crt.new"
  mv -f "$dir/root.key.new" "$dir/root.key"
  mv -f "$dir/root.crt.new" "$dir/root.crt"
}

# Full edition: the vault signs people on through the sign-on server's public name (via the
# proxy), so it must trust the certificate the proxy shows: its issuing CA, kept as
# certs/appliance-ca.pem. Built-in: the local root. Organisation: certs/ca.pem (the
# organisation's root CA) if present, else the chain in fullchain.pem. Returns 0 when the
# file changed (the vault then needs a restart).
write_appliance_trust() {
  local data src dest
  data="$(data_root)"
  dest="$data/certs/appliance-ca.pem"
  if [ "$(tls_mode)" = "organisation" ]; then
    if [ -f "$data/certs/ca.pem" ]; then src="$data/certs/ca.pem"; else src="$data/certs/fullchain.pem"; fi
  else
    src="$(builtin_root_dir)/root.crt"
  fi
  [ -f "$dest" ] || install -m 0644 /dev/null "$dest"
  if [ -s "$src" ] && ! cmp -s "$src" "$dest"; then
    install -m 0644 "$src" "$dest"
    return 0
  fi
  return 1
}

# Upper-case hex fingerprint of a PEM certificate: cert_fingerprint FILE sha1|sha256
cert_fingerprint() {
  openssl x509 -in "$1" -noout -fingerprint "-$2" 2>/dev/null | sed 's/^[^=]*=//; s/://g' | tr 'a-f' 'A-F'
}

# Public certificate files, read by the app (read-only mount) and by the proxy's port-80
# helper page: certs/public/root.crt (the built-in root), in-use.pem (the certificate whose
# expiry matters: the organisation's chain, or the built-in root), status.txt (mode and the
# last change's result) and helper/ (the "Trust this server" page). Never a private key.
publish_certificate_state() {
  local data pub mode host root sha1 sha256 until tmp
  data="$(data_root)"
  pub="$data/certs/public"
  mode="$(tls_mode)"
  host="training.$(base_domain)"
  install -d -m 0755 "$data/certs" "$pub" "$pub/helper"
  root="$(builtin_root_dir)/root.crt"
  if [ -s "$root" ]; then
    install -m 0644 "$root" "$pub/root.crt.new" && mv -f "$pub/root.crt.new" "$pub/root.crt"
  fi
  case "$mode" in
    organisation)
      if [ -s "$data/certs/fullchain.pem" ]; then
        install -m 0644 "$data/certs/fullchain.pem" "$pub/in-use.pem.new" && mv -f "$pub/in-use.pem.new" "$pub/in-use.pem"
      fi
      ;;
    builtin)
      if [ -s "$pub/root.crt" ]; then
        install -m 0644 "$pub/root.crt" "$pub/in-use.pem.new" && mv -f "$pub/in-use.pem.new" "$pub/in-use.pem"
      fi
      ;;
    http) rm -f "$pub/in-use.pem" ;;
  esac
  if [ -s "$pub/root.crt" ]; then
    sha1="$(cert_fingerprint "$pub/root.crt" sha1)"
    sha256="$(cert_fingerprint "$pub/root.crt" sha256)"
    until="$(date -u -d "$(openssl x509 -in "$pub/root.crt" -noout -enddate | cut -d= -f2)" +%F 2>/dev/null || echo unknown)"
    tmp="$pub/helper/index.html.new"
    sed -e "s/__APP_HOST__/$host/g" -e "s/__SHA1__/$sha1/g" -e "s/__SHA256__/$sha256/g" \
      -e "s/__NOT_AFTER__/$until/g" "$ROOT/proxy/helper/index.html" >"$tmp"
    chmod 0644 "$tmp" && mv -f "$tmp" "$pub/helper/index.html"
    install -m 0644 "$ROOT/proxy/helper/helper.css" "$pub/helper/helper.css"
    install -m 0644 "$ROOT/proxy/helper/helper.js" "$pub/helper/helper.js"
  fi
  tmp="$pub/status.txt.new"
  {
    echo "mode=$mode"
    echo "edition=$(edition)"
    echo "published=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    grep '^last_' "$pub/status.txt" 2>/dev/null || true
  } >"$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$pub/status.txt"
}

# --- Updates (Admin -> Updates; scripts/update.sh) -----------------------------------------
# The app's container user. Files the scripts put into the app's own folders are written as this
# user (as_app), so a link planted there can never make root write or read somewhere else.
APP_UID=10001

as_app() {
  setpriv --reuid="$APP_UID" --regid="$APP_UID" --clear-groups -- "$@" 9>&-   # not the update lock
}

# Root-written, app-readable (read-only mount) update files: progress.json, updates.json (history),
# rollback.txt, policy.txt, release-keys/, and the maintenance page the proxy shows while
# maintenance.on exists (proxy/Caddyfile, snippet training_app).
update_public_dir() {
  echo "$(data_root)/certs/public/update"
}

# Trusted release public keys (PEM), root-only. install.sh copies the project's keys (release-keys/
# in this folder) here; an organisation may add its own. UPDATE_RELEASE_KEY in .env (older
# installs) is trusted too.
release_keys_dir() {
  echo "${RELEASE_KEYS_DIR:-/etc/prashikshan/release-keys}"
}

# The trusted keys, one path per line. Only RSA >= 2048 bits and EC keys count.
trusted_release_keys() {
  local k legacy bits
  for k in "$(release_keys_dir)"/*.pem; do
    [ -f "$k" ] && [ ! -L "$k" ] || continue
    printf '%s\n' "$k"
  done | while IFS= read -r k; do
    if openssl pkey -pubin -in "$k" -noout 2>/dev/null; then
      bits="$(openssl pkey -pubin -in "$k" -noout -text 2>/dev/null | sed -n 's/.*Public-Key: (\([0-9]*\) bit).*/\1/p' | head -n1)"
      if openssl pkey -pubin -in "$k" -noout -text 2>/dev/null | grep -q '^Modulus\|RSA'; then
        [ "${bits:-0}" -ge 2048 ] || { echo "warning: ignoring $k (RSA keys need 2048 bits or more)" >&2; continue; }
      fi
      printf '%s\n' "$k"
    else
      echo "warning: ignoring $k (not a PEM public key)" >&2
    fi
  done
  legacy="$(env_get UPDATE_RELEASE_KEY)"
  if [ -n "$legacy" ] && [ -f "$legacy" ]; then printf '%s\n' "$legacy"; fi
}

# Copy the project's public keys shipped in release-keys/ into the trusted folder (never removes
# a key already there: an organisation's own keys stay).
install_release_keys() {
  local dir k
  dir="$(release_keys_dir)"
  install -d -m 0755 "$(dirname "$dir")"
  install -d -m 0755 "$dir"
  for k in "$ROOT/release-keys"/*.pem; do
    [ -f "$k" ] && [ ! -L "$k" ] || continue
    openssl pkey -pubin -in "$k" -noout 2>/dev/null || { echo "warning: $k is not a PEM public key; not installed" >&2; continue; }
    install -m 0644 "$k" "$dir/$(basename "$k")"
  done
}

# Test server: TEST_SERVER=1 in the root-only .env, set at install time with
# install.sh --test-server. Only a server marked so accepts unsigned "test packages", whether
# they come from the app (Admin -> Updates) or from root's own shell: a test package runs its own
# scripts as root, so everywhere else a bundle signed with a trusted release key is required.
# The app only shows the mark (published in policy.txt); root reads .env itself every time.
is_test_server() {
  [ "$(env_get TEST_SERVER)" = "1" ]
}

# Prints allowed or refused (the test-package policy the app shows).
test_packages_policy() {
  if is_test_server; then
    echo allowed
  else
    echo refused
  fi
}

# Public copies for the app: the trusted keys (so it can check signatures and show thumbprints),
# the test-package policy and the maintenance page's style sheet.
publish_update_state() {
  local pub k tmp
  pub="$(update_public_dir)"
  install -d -m 0755 "$(data_root)/certs" "$(data_root)/certs/public" "$pub"
  rm -rf "$pub/release-keys.new"
  install -d -m 0755 "$pub/release-keys.new"
  while IFS= read -r k; do
    [ -n "$k" ] || continue
    install -m 0644 "$k" "$pub/release-keys.new/$(basename "$k" .pem | tr -c 'A-Za-z0-9._-' '_').pem"
  done < <(trusted_release_keys 2>/dev/null)
  rm -rf "$pub/release-keys"
  mv -T "$pub/release-keys.new" "$pub/release-keys"
  tmp="$pub/policy.txt.new"
  { printf 'test_packages=%s\n' "$(test_packages_policy)"
    if is_test_server; then echo "test_server=yes"; else echo "test_server=no"; fi; } >"$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$pub/policy.txt"
  if [ -f "$ROOT/proxy/maintenance/maintenance.css" ]; then
    install -m 0644 "$ROOT/proxy/maintenance/maintenance.css" "$pub/maintenance.css"
  fi
}

# Record the result of a certificate change for the app: record_certificate_result ID RESULT MODE BY MESSAGE
record_certificate_result() {
  local pub tmp clean
  pub="$(data_root)/certs/public"
  install -d -m 0755 "$pub"
  clean() { printf '%s' "$1" | tr -d '\r\n' | tr -c 'A-Za-z0-9 .,:;()/_@+=-' '?' | cut -c1-300; }
  tmp="$pub/status.txt.new"
  {
    grep -v '^last_' "$pub/status.txt" 2>/dev/null || true
    echo "last_id=$(clean "$1")"
    echo "last_result=$(clean "$2")"
    echo "last_mode=$(clean "$3")"
    echo "last_by=$(clean "$4")"
    echo "last_message=$(clean "$5")"
    echo "last_time=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  } >"$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$pub/status.txt"
}
