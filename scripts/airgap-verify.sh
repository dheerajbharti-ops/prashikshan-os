#!/usr/bin/env bash
# Check that the appliance is offline-clean.
#
#   scripts/airgap-verify.sh            static checks only
#   scripts/airgap-verify.sh --running  also check the running stack
#
# Static: no external URL in the app's code, templates or static files (only
#   the allow-list below), no CDN, web-font or analytics reference; licence texts present.
# Running (edition from .env): only the proxy publishes ports; only the services of
#   the installed edition run (standalone: proxy, app, app-jobs, db); the backend
#   network is internal; a container on it cannot reach an outside address.
# Exit code 0 = clean, 1 = findings.
set -euo pipefail
# shellcheck source=scripts/lib.sh
. "$(dirname "$0")/lib.sh"

RUNNING=0
[ "${1:-}" = "--running" ] && RUNNING=1
fail=0

say "static check: external URLs in core/app"
# Allowed: local names, reserved documentation and test names (RFC 2606, RFC 6761:
# example.*, .test, .example, .invalid, .localhost), XML namespaces, licence texts.
# Single-label hosts (no dot) are the compose service names on the internal network
# (sso, chat, vault, app) and "testserver", the host of Django's test client; a name
# without a dot cannot be resolved on the internet. A host that starts with a template
# ("{host}", "{{ ... }}", "training.{$BASE_DOMAIN}") is filled in with this server's own
# name. An optional "user:password@" before the host is skipped. The one Google address
# is the XML namespace of the extension update list ("gupdate", guide/downloads.py):
# browsers match it as text, nothing fetches it; only that exact URL is allowed.
# Matched against each URL found (file:line:url). Keep in step with AIRGAP_ALLOW in
# app/ops/tests/test_updates.py, which runs the same check in the test suite.
allow=':https?://([^/@?#]*@)?((localhost|127\.0\.0\.1|\[::1\]|[A-Za-z0-9-]+)(:[0-9]+)?([/?#]|$)|([A-Za-z0-9-]+\.)*\{|[A-Za-z0-9.-]*(example\.(test|com|org|net)|\.test|\.example|\.invalid|\.localhost)(:[0-9]+)?([/?#]|$)|www\.w3\.org/|www\.apache\.org/licenses|www\.google\.com/update2/response$)'
if [ -d "$ROOT/app" ]; then
  hits="$(grep -RInoE --binary-files=without-match 'https?://[^]["'"'"' )<>]+' \
            --include='*.py' --include='*.html' --include='*.js' --include='*.css' \
            --include='*.json' --include='*.txt' --include='*.md' --include='*.svg' \
            --exclude-dir=staticfiles --exclude-dir=__pycache__ "$ROOT/app" |
          grep -vE "$allow" || true)"
  if [ -n "$hits" ]; then
    echo "$hits"
    echo "FAIL: external URLs found (above)"
    fail=1
  else
    echo "ok: none"
  fi
  # Test files are left out of this one: they hold hostile payloads on purpose (for
  # example an SVG with "@import url(...)" that the logo filter must refuse); they are
  # never served. Their URLs are still checked above.
  hits="$(grep -RInE --binary-files=without-match \
            'fonts\.googleapis|fonts\.gstatic|cdn\.|cdnjs|unpkg\.com|jsdelivr|googletagmanager|google-analytics|@import +url\(' \
            --exclude-dir=staticfiles --exclude-dir=__pycache__ --exclude-dir=tests \
            --exclude='test_*.py' --exclude='tests.py' "$ROOT/app" || true)"
  if [ -n "$hits" ]; then
    echo "$hits"
    echo "FAIL: CDN, web-font or analytics references (above)"
    fail=1
  fi
else
  echo "skip: core/app not present"
fi

say "static check: licence texts"
missing=""
for f in LICENSE NOTICE LICENSES/README.md LICENSES/GPL-3.0.txt LICENSES/AGPL-3.0.txt LICENSES/MIT-three.js.txt; do
  [ -s "$ROOT/$f" ] || missing="$missing $f"
done
if [ -n "$missing" ]; then
  echo "FAIL: licence files missing:$missing"
  fail=1
else
  echo "ok: LICENSE, NOTICE and LICENSES/ present"
fi

if [ "$RUNNING" = "1" ]; then
  need docker
  say "running check: published ports"
  # One line per service: "name addr:published->target ..." (published ports only;
  # the plain {{.Publishers}} form prints "8000/tcp -> :0" and hid real ones).
  published="$(compose ps --format '{{.Service}}{{range .Publishers}}{{if .PublishedPort}} {{.URL}}:{{.PublishedPort}}->{{.TargetPort}}{{end}}{{end}}' |
               grep -v '^proxy ' | grep -E -- '->' || true)"
  if [ -n "$published" ]; then
    echo "$published"
    echo "FAIL: services other than the proxy publish ports"
    fail=1
  else
    echo "ok: only the proxy publishes ports"
  fi

  ed="$(edition)"
  say "running check: only the services of the $ed edition run"
  project="$(env_get COMPOSE_PROJECT_NAME)"
  expected="$(compose config --services | sort -u)"
  running="$(docker ps --filter "label=com.docker.compose.project=${project:-prashikshan}" \
               --format '{{.Label "com.docker.compose.service"}}' | sort -u)"
  extra="$(comm -13 <(printf '%s\n' "$expected") <(printf '%s\n' "$running") | grep -v '^$' || true)"
  if [ -n "$extra" ]; then
    echo "$extra"
    echo "FAIL: services running that the $ed edition does not use (above); run scripts/install.sh again"
    fail=1
  else
    echo "ok: running services belong to the $ed edition"
  fi

  say "running check: backend network is internal"
  db_id="$(compose ps -q db)"
  [ -n "$db_id" ] || die "the db service is not running"
  backend="$(docker inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$db_id" | grep '_backend$' | head -n1)"
  internal="$(docker network inspect --format '{{.Internal}}' "$backend" 2>/dev/null || echo missing)"
  if [ "$internal" = "true" ]; then
    echo "ok: $backend is internal"
  else
    echo "FAIL: backend network '$backend' internal=$internal"
    fail=1
  fi

  say "running check: no egress from the backend"
  # 192.0.2.1 is TEST-NET-1 and 9.9.9.9 a public resolver; both must be unreachable.
  # A missing wget would look like "no egress", so check that the tool is there first.
  if ! compose exec -T db sh -c 'command -v wget' >/dev/null 2>&1; then
    echo "FAIL: cannot test egress: wget is missing in the db container"
    fail=1
  fi
  for target in 9.9.9.9 192.0.2.1; do
    if compose exec -T db wget -q -T 4 -O /dev/null "http://$target/" 2>/dev/null; then
      echo "FAIL: db container reached $target"
      fail=1
    else
      echo "ok: no route from the backend to $target"
    fi
  done
fi

if [ "$fail" = "0" ]; then say "air-gap check passed"; else say "air-gap check FAILED"; fi
exit "$fail"
