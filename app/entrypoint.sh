#!/usr/bin/env bash
# Container entry point for the app image.
#   web          migrate (when RUN_MIGRATIONS=1), make sure the standard help exists, then gunicorn on :8000
#   jobs         run "manage.py run_daily" now and then every JOBS_INTERVAL_SECONDS; full edition:
#                also "manage.py sync_services" every SYNC_INTERVAL_SECONDS (chat and vault)
#   manage ARGS  run any manage.py command (for example: manage bootstrap_admin);
#                "manage collectstatic" only reports: static files are collected at build
set -euo pipefail
cd /app

case "${1:-web}" in
  web)
    if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
      python manage.py migrate --noinput
    fi
    # Help pages and tours are part of the product: load the standard ones when none are
    # stored (never changes help that exists). A failure here must not stop the app.
    python manage.py ensure_help || echo "web: ensure_help failed; load the standard help from Help, then Edit help" >&2
    # The access log leaves out query strings: sign-on callbacks carry one-time codes.
    exec gunicorn config.wsgi:application \
      --bind 0.0.0.0:8000 \
      --workers "${GUNICORN_WORKERS:-3}" \
      --timeout "${GUNICORN_TIMEOUT:-300}" \
      --worker-tmp-dir /tmp \
      --forwarded-allow-ips "*" \
      --access-logfile - --error-logfile - \
      --access-logformat '%(h)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s %(M)sms'
    ;;
  jobs)
    interval="${JOBS_INTERVAL_SECONDS:-3600}"
    # Full edition: every SYNC_INTERVAL_SECONDS, add people who have since signed in to chat or
    # the vault to their batch's channel and collection (sync_services). Standalone: run_daily only.
    sync=0
    if [ "${EDITION:-standalone}" = "full" ] || [ "${FEATURE_CHAT:-}" = "1" ] || [ "${FEATURE_VAULT:-}" = "1" ]; then
      sync="${SYNC_INTERVAL_SECONDS:-300}"
      [ "$sync" -ge 60 ] 2>/dev/null || sync=300
    fi
    next_daily=0
    while true; do
      now="$(date +%s)"
      if [ "$now" -ge "$next_daily" ]; then
        python manage.py run_daily || echo "jobs: run_daily failed; will retry next cycle" >&2
        next_daily=$((now + interval))
      fi
      if [ "$sync" -gt 0 ]; then
        python manage.py sync_services || echo "jobs: sync_services failed; will retry next cycle" >&2
        sleep "$sync"
      else
        sleep "$interval"
      fi
    done
    ;;
  manage)
    shift
    if [ "${1:-}" = "collectstatic" ]; then
      # The image is read-only: static files were collected (and compressed)
      # when it was built. Rebuild the image to change them.
      echo "collectstatic: done at image build; $(find "${STATIC_ROOT:-/app/staticfiles}" -type f | wc -l) files in ${STATIC_ROOT:-/app/staticfiles}"
      exit 0
    fi
    exec python manage.py "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
