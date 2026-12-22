#!/usr/bin/env bash
# First start: provision a test domain, add an OU with invented users and
# groups, and a read-only service account for Keycloak. Later starts: add any
# user or group the seed file has gained, then run.
set -euo pipefail

REALM="${MOCK_AD_REALM:-MOCKAD.TEST}"
DOMAIN="${MOCK_AD_DOMAIN:-MOCKAD}"
: "${MOCK_AD_ADMIN_PASSWORD:?MOCK_AD_ADMIN_PASSWORD is required}"
: "${MOCK_AD_USER_PASSWORD:?MOCK_AD_USER_PASSWORD is required}"
: "${MOCK_AD_BIND_PASSWORD:?MOCK_AD_BIND_PASSWORD is required}"

CONF=/var/lib/samba/etc/smb.conf
SEED=/etc/mock-ad/seed.tsv
realm_lc="$(printf '%s' "$REALM" | tr '[:upper:]' '[:lower:]')"
base_dn="DC=$(printf '%s' "$realm_lc" | sed 's/\./,DC=/g')"

# Every group and user named in the seed file that the directory does not have yet: all of
# them at the first start; on later starts only what was added to the seed since (existing
# users, passwords and memberships are never changed or removed).
seed_directory() {
  local user given surname uid groups grp
  grep -v '^#' "$SEED" | cut -f5 | tr ',' '\n' | sed '/^$/d' | sort -u |
  while read -r grp; do
    samba-tool group show "$grp" >/dev/null 2>&1 ||
      samba-tool group add "$grp" --groupou="OU=Training" >/dev/null
  done
  grep -v '^#' "$SEED" | while IFS=$'\t' read -r user given surname uid groups; do
    [ -n "$user" ] || continue
    samba-tool user show "$user" >/dev/null 2>&1 && continue
    echo "mock-ad: adding $user"
    samba-tool user create "$user" "$MOCK_AD_USER_PASSWORD" \
      --userou="OU=Training" --given-name="$given" --surname="$surname" \
      --mail-address="$user@$realm_lc" \
      --nis-domain="$(printf '%s' "$DOMAIN" | tr '[:upper:]' '[:lower:]')" \
      --uid-number="$uid" --gid-number=20000 \
      --unix-home="/home/$user" --login-shell=/usr/sbin/nologin >/dev/null
    IFS=',' read -r -a list <<<"$groups"
    for grp in "${list[@]}"; do
      samba-tool group addmembers "$grp" "$user" >/dev/null
    done
  done
}

if [ ! -f /var/lib/samba/private/sam.ldb ]; then
  echo "mock-ad: provisioning $REALM"
  mkdir -p /var/lib/samba/etc
  rm -f /etc/samba/smb.conf
  samba-tool domain provision \
    --realm="$REALM" --domain="$DOMAIN" \
    --server-role=dc --dns-backend=SAMBA_INTERNAL \
    --use-rfc2307 \
    --adminpass="$MOCK_AD_ADMIN_PASSWORD" \
    --option="acl_xattr:security_acl_name = user.NTACL" >/dev/null
  # Keep the generated config with the data so later starts find it.
  mv /etc/samba/smb.conf "$CONF"
  # Mock only: plain LDAP binds on the internal network, no DNS service.
  sed -i -E '/^\s*(dns forwarder|server services|dns update command|ldap server require strong auth)\s*=/d' "$CONF"
  sed -i '/^\[global\]/a\
\tldap server require strong auth = no\
\tserver services = -dns\
\tdns update command = /bin/true' "$CONF"
  ln -sf "$CONF" /etc/samba/smb.conf

  tool() { samba-tool "$@"; }
  tool domain passwordsettings set --complexity=off --min-pwd-length=8 \
    --max-pwd-age=0 --history-length=0 >/dev/null
  tool ou create "OU=Training,$base_dn"
  tool ou create "OU=Service,$base_dn"

  seed_directory
  # Read-only bind account for Keycloak (no extra rights in AD).
  tool user create svc-keycloak "$MOCK_AD_BIND_PASSWORD" \
    --userou="OU=Service" --given-name=Directory --surname=Reader >/dev/null
  echo "mock-ad: ready (users and groups under OU=Training,$base_dn)"
fi

ln -sf "$CONF" /etc/samba/smb.conf
seed_directory
exec samba --foreground --no-process-group --debug-stdout
