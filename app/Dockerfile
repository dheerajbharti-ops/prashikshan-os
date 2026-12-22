# Prashikshan OS application image.
# Runs read-only, as a non-root user; only /srv/data and /tmp are writable.
FROM python:3.12.16-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PRASHIKSHAN_DATA_DIR=/srv/data \
    DJANGO_ENV=production \
    STATIC_ROOT=/app/staticfiles

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-compile -r /app/requirements.txt

COPY . /app
# Build stamp read by config/version.py (later lines win over a stamp already copied in).
ARG BUILD_DATE=""
ARG BUILD_REF=""
RUN set -eu; \
    { [ -z "$BUILD_DATE" ] || printf 'BUILD_DATE=%s\n' "$(printf %s "$BUILD_DATE" | tr -cd 'A-Za-z0-9._:+-')"; \
      [ -z "$BUILD_REF" ] || printf 'BUILD_REF=%s\n' "$(printf %s "$BUILD_REF" | tr -cd 'A-Za-z0-9._:+-')"; } >> /app/BUILD_STAMP; \
    chmod 0644 /app/BUILD_STAMP
COPY entrypoint.sh /usr/local/bin/app-entrypoint

# Static files are collected at build time (served by whitenoise) with the same
# storage the running app uses (DATABASE_HOST switches settings to production
# mode, which adds the compressed copies; no database is contacted), byte code is
# compiled ahead (the root filesystem is read-only at run time), and an
# integrity manifest of everything under /app is written last.
RUN set -eu; \
    chmod 0755 /usr/local/bin/app-entrypoint; \
    rm -f /app/Dockerfile /app/entrypoint.sh /app/.dockerignore; \
    mkdir -p /tmp/build-data; \
    DJANGO_SECRET_KEY=build-time-only PRASHIKSHAN_DATA_DIR=/tmp/build-data \
      DATABASE_HOST=build-time-unused DJANGO_ALLOWED_HOSTS=localhost \
      python manage.py collectstatic --noinput --verbosity 0; \
    rm -rf /tmp/build-data; \
    PYTHONDONTWRITEBYTECODE= python -m compileall -q /app; \
    cd /app; find . -type f ! -name integrity.sha256 -printf '%P\0' | sort -z | xargs -0 sha256sum > /app/integrity.sha256; cd /; \
    echo "integrity manifest SHA-256: $(sha256sum /app/integrity.sha256 | cut -d' ' -f1)"; \
    groupadd --system --gid 10001 app; \
    useradd --system --uid 10001 --gid app --home-dir /srv/data --no-create-home --shell /usr/sbin/nologin app; \
    mkdir -p /srv/data && chown app:app /srv/data; \
    chmod -R a-w /app

USER 10001:10001
VOLUME ["/srv/data"]
EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/app-entrypoint"]
CMD ["web"]
