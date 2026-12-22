# Identity: Keycloak and the directory

**Full edition only** (`docker-compose.full.yml`, plus `docker-compose.mock-ad.yml` for the stand-in directory). In the standalone edition there is no sign-on server: people and passwords are managed in the app.

Keycloak is the single sign-on service (`sso.` + your base domain). It reads people and groups from your directory **read-only** and signs them in to the training app and to chat.

Files here:

| File | What it does |
|---|---|
| `realm.json` | Imported once, on the first start. Realm `training`, OIDC clients `training-app` and `chat`, a `groups` claim on both, and an LDAP federation component (Active Directory, read-only, groups mapper). Values in `${...}` come from `.env`. |
| `sso-bootstrap.sh` | Run by `scripts/install.sh` inside the `sso` container: gives the `chat` client an `openid` scope (see "Chat" below), creates or updates the `vault` client (confidential, PKCE, redirect `https://vault.<domain>/identity/connect/oidc-signin`, secret `KC_VAULT_CLIENT_SECRET` from `.env`) and runs a directory sync. Safe to run again. |
| `mock-ad/` | The stand-in directory (Samba AD) used by `docker-compose.mock-ad.yml`. Invented accounts only, for demonstrations and tests. |

## What the realm sets

- Sign-in: no self-registration, no password reset by e-mail (passwords belong to the directory), brute-force lockout after 5 failures.
- Sessions: 60 minutes idle, 8 hours at most (matches the app).
- Events and admin events are recorded.
- Directory sync: full sync daily, changed users every 15 minutes. Disabled directory accounts are not imported.
- Group names reach the apps as a flat list in the `groups` claim (for example `["trn-instructors", "trn-supervisors"]`). The training app maps these names to tiers and flags in **Admin → Group mapping**.

## Point it at a real directory (LDAPS)

Do this on a fresh install by setting the `LDAP_*` values in `.env` before the first start, or later in the Keycloak console. Use a dedicated service account with read rights only; it needs no other permission.

### Before you start

1. Get the directory's CA certificate (the root that signed the domain controllers' certificates), as PEM.
2. Upload it in **Admin → Directory sign-on** (step 1, the CA certificate card). The server checks it (`scripts/directory-ca.sh`, started by the `prashikshan-directory-ca.path` unit), copies it to `/srv/data/certs/directory-ca/` and restarts only the sign-on server, which trusts that folder (`KC_TRUSTSTORE_PATHS=/certs/directory-ca`). `sudo scripts/directory-ca.sh --status` shows the result.

### Values in `.env` (first install)

| Key | Example | Notes |
|---|---|---|
| `LDAP_URL` | `ldaps://dc1.corp.example.test:636 ldaps://dc2.corp.example.test:636` | Space-separated list for fail-over. Always `ldaps://` (or StartTLS) for a real directory. |
| `LDAP_BIND_DN` | `svc-training-sso@corp.example.test` | User principal name or full DN of the read-only service account. |
| `LDAP_BIND_PASSWORD` | | The service account's password. Lives only in `.env` and in Keycloak's database. |
| `LDAP_USERS_DN` | `OU=Staff,DC=corp,DC=example,DC=test` | The OU that holds the people who may sign in (searched with sub-tree scope). |
| `LDAP_GROUPS_DN` | `OU=Training Groups,DC=corp,DC=example,DC=test` | An OU holding **only** the groups the training system uses. Keeping them in their own OU keeps sync small and the group-mapping list short. |
| `LDAP_CHAT_ID_ATTRIBUTE` | `uidNumber` or `employeeNumber` | A numeric, unique, never reused value per person. See "Chat" below. |

### Exact console fields (later changes)

Sign in at `https://sso.<base domain>/admin/` with the Keycloak admin (from a permitted address; see `SSO_ADMIN_ALLOW_FROM`). Switch to realm **training** → **User federation** → **directory**.

| Section | Field | Value |
|---|---|---|
| Connection and authentication | Connection URL | `ldaps://dc1.corp.example.test:636` |
| | Enable StartTLS | Off (on only if you use `ldap://` + StartTLS) |
| | Use Truststore SPI | Always |
| | Connection pooling | On |
| | Connection timeout | `10000` |
| | Bind type | simple |
| | Bind DN | `svc-training-sso@corp.example.test` |
| | Bind credentials | the service account password |
| | | Press **Test connection** and **Test authentication**; both must pass. |
| LDAP searching and updating | Edit mode | READ_ONLY |
| | Users DN | `OU=Staff,DC=corp,DC=example,DC=test` |
| | Username LDAP attribute | `sAMAccountName` |
| | RDN LDAP attribute | `cn` |
| | UUID LDAP attribute | `objectGUID` |
| | User object classes | `person, organizationalPerson, user` |
| | User LDAP filter | `(!(userAccountControl:1.2.840.113556.1.4.803:=2))` (skips disabled accounts; add `(memberOf=...)` to narrow further) |
| | Search scope | Subtree |
| | Pagination | On |
| | Referral | ignore |
| Synchronization settings | Import users | On |
| | Sync Registrations | Off |
| | Periodic full sync | On, `86400` |
| | Periodic changed users sync | On, `900` |
| Kerberos integration | Allow Kerberos authentication | Off |

Then **Mappers** tab:

| Mapper | Type | Settings |
|---|---|---|
| groups | group-ldap-mapper | LDAP Groups DN = your groups OU; Group name LDAP attribute `cn`; Group object classes `group`; Membership LDAP attribute `member`; Membership attribute type `DN`; Mode `READ_ONLY`; User groups retrieve strategy `LOAD_GROUPS_BY_MEMBER_ATTRIBUTE`; Preserve group inheritance Off. Press **Sync LDAP groups to Keycloak** after changing it. |
| chat id | user-attribute-ldap-mapper | User model attribute `chat_id`; LDAP attribute = your numeric id attribute; Read only On. |
| username, first name, last name, email | user-attribute-ldap-mapper | `sAMAccountName`, `givenName`, `sn`, `mail` (already set). |

Finally: **Action → Sync all users**. Check **Users** shows your people and **Groups** shows your groups.

### Change the client addresses

If the base domain changes, update in **Clients → training-app** and **Clients → chat**: Root URL, Valid redirect URIs (`https://training.<domain>/oidc/callback/`; `https://chat.<domain>/signup/gitlab/complete` and `https://chat.<domain>/login/gitlab/complete`), Web origins. Change `KC_HOSTNAME` via `SSO_URL` in `.env` and restart `sso`.

## Chat (Mattermost) through Keycloak

Mattermost Team Edition signs in through its **GitLab-compatible connector**: it expects a GitLab-style user record from the userinfo endpoint. Three things make Keycloak answer in that shape; the realm file sets all of them:

1. **`id` claim, numeric** — protocol mapper *chat-id* on the `chat` client: type *User Attribute*, user attribute `chat_id`, token claim name `id`, claim JSON type **long**, add to userinfo On. The `chat_id` attribute is filled from the directory by the *chat id* LDAP mapper (`LDAP_CHAT_ID_ATTRIBUTE`). Mattermost stores this number as the account key, so it must be unique and must never be reused for another person. If your directory has no such attribute, ask the directory team to populate `employeeNumber` (or RFC 2307 `uidNumber`) for everyone who uses chat.
2. **`username` claim** — protocol mapper *chat-username*: type *User Property*, property `username`, claim `username`, add to userinfo On.
3. **`openid` scope** — Mattermost must be configured with an empty scope (a scope of `openid` makes it look for an Enterprise-only provider), while Keycloak's userinfo endpoint only answers tokens that carry `openid`. `sso-bootstrap.sh` adds a client scope named `openid` as a default scope of the `chat` client, which puts it in every chat token.

`email` and `name` come from the default `email` and `profile` scopes.
