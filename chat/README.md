# Chat (Mattermost Team Edition)

**Full edition only.** The standalone edition has no chat service, and the app shows no chat link or step.

`chat.` + your base domain. Settings come from environment variables only:

- `mattermost.env` — fixed settings: offline (no plugin marketplace, no bundled plugins, no telemetry, no link previews, no GIF picker, no push or e-mail), sign-up by e-mail off, sign-in with e-mail or user name and password off (directory sign-in only).
- `docker-compose.full.yml` — database connection, site address and the sign-in connector, built from `.env`.

## Sign-in through Keycloak

Mattermost's GitLab connector is pointed at Keycloak:

| Setting (env) | Value |
|---|---|
| `MM_GITLABSETTINGS_ENABLE` | `true` |
| `MM_GITLABSETTINGS_ID` | `chat` (Keycloak client) |
| `MM_GITLABSETTINGS_SECRET` | `KC_CHAT_CLIENT_SECRET` from `.env` |
| `MM_GITLABSETTINGS_SCOPE` | empty (must not be `openid`) |
| `MM_GITLABSETTINGS_AUTHENDPOINT` | `https://sso.<domain>/realms/training/protocol/openid-connect/auth` (browser) |
| `MM_GITLABSETTINGS_TOKENENDPOINT` | `http://sso:8080/realms/training/protocol/openid-connect/token` (internal) |
| `MM_GITLABSETTINGS_USERAPIENDPOINT` | `http://sso:8080/realms/training/protocol/openid-connect/userinfo` (internal) |

The login page shows one button, **Sign in with your directory account** (`MM_GITLABSETTINGS_BUTTONTEXT` in `mattermost.env`); it keeps GitLab's small fox logo, which cannot be changed in Team Edition. The app's help and Onboarding page name the button.

On the Keycloak side the `chat` client needs the user-id attribute mapper: claim `id`, JSON type **long**, taken from the `chat_id` user attribute, which the directory fills from a numeric, unique attribute. Details and the other two mappers are in `../identity/README.md`, section "Chat".

## Version note

GitLab sign-in was removed from Mattermost **Team Edition** from version 11. The appliance therefore pins the 10.11 Extended Support Release (10.11.26, tested). Moving to a later version needs a different sign-in route; see "Choosing a chat server" below.

## First administrator, the team and the app's bot

`scripts/install.sh` sets chat up before anyone on the network can reach it (chat starts before the proxy):

- **First administrator.** A reserved account, `CHAT_ADMIN_USER` (`chat-admin`; `chat-setup` on installations made earlier), is made and given the System Admin role. Its password, `CHAT_ADMIN_PASSWORD`, is generated into the root-only `.env` and never printed. Password sign-in is off, so it is a break-glass record: day-to-day administration is with `mmctl --local` (below) or by giving a person the role.
- **The app's bot** (`training-app`) and its access token, `CHAT_BOT_TOKEN` in `.env`. The app uses it only on the internal network (`http://chat:8065`). It is a System Admin only while `setup_services` runs at install, then an ordinary member that administers the organisation's team.
- **The organisation's team**, URL name `CHAT_TEAM` (`training`), display name from **Settings → product name**, open to every chat account (only directory accounts exist). People cannot make teams of their own. The app's Chat button opens the sign-in page and then this team, which a person joins on arrival.
- **A private channel per batch**, made by the app every few minutes for live batches and on **Set up now** on the batch's Onboarding page. It adds the batch's students and instructors who have signed in to chat once; the rest are shown as pending and added at a later run. People marked as left are taken out. The batch's course leads are added too, and they and the lead instructor are made **channel administrators** of that channel only (channel scheme role, which the bot can set as team administrator); when a nomination is removed the person is made an ordinary member again or taken out at the next run.

To make a person chat administrator, have them sign in to chat once with their directory account, then on the host:

```sh
docker compose exec chat /mattermost/bin/mmctl --local roles system-admin <user name>
```

`mmctl --local` works only inside the container (a local socket), so it is also the way back in if sign-on is broken. Check who is System Admin with `mmctl --local user list --all` before going live and remove a role with `mmctl --local roles member <user name>`.

Because chat has no passwords, disabling a person in the directory stops new chat sign-ins; an open chat session lasts until it expires (Mattermost session settings) or is revoked with `mmctl --local user deactivate <user name>`.

## Health

`/api/v4/system/ping` answers `{"status":"OK"}`. The container's health check uses `mmctl --local` (a socket inside the container only).

## Choosing a chat server

A short comparison for the full edition: an offline appliance, sign-on through the directory, open source preferred. Only Mattermost has been installed and tested here (no other image was downloaded); the other two columns are from the projects' published documentation and should be confirmed before a switch.

| | Mattermost Team Edition (in use) | Rocket.Chat Community | Zulip Server |
|---|---|---|---|
| Licence | Source AGPL-3.0 / Apache-2.0; Team Edition binaries MIT. From v11 Team Edition is capped at 250 users. | MIT core; enterprise features under a commercial licence in the same build. | Apache-2.0, all of it. |
| Offline install | One image plus PostgreSQL. Works with no route out once bundled plugins, marketplace and telemetry are off (done here). | Needs MongoDB (replica set) as well; recent versions expect workspace registration with the vendor cloud, and air-gapped use has licence conditions: check before choosing. | Several containers (Zulip, PostgreSQL, RabbitMQ, Redis, memcached). Runs offline; only mobile push and update checks need the internet, and both can be off. |
| Sign-on in the free edition | Only the GitLab connector, and only up to 10.11 ESR (tested with Keycloak). OpenID Connect, SAML and LDAP are paid. | Custom OAuth (works with Keycloak) and basic LDAP are free; advanced LDAP sync is paid. | LDAP, SAML and generic OpenID Connect are in the free server. |
| Account management | Accounts made at first sign-on; administration with `mmctl --local` or the System Console; deactivation by hand. | Accounts at first sign-on (OAuth) or from LDAP; admin panel. | Accounts at first sign-on or synced from LDAP (deactivation follows the directory); admin panel and management commands. |
| Resource use | Measured here: about 430 MiB at idle, one container. | Typically 1 GiB or more with MongoDB (not measured). | Typically 2 GiB or more across its containers (vendor guidance; not measured). |

**Recommendation.** Keep Mattermost 10.11 ESR for the full edition now: it is installed, tested end to end with the directory sign-on, is the lightest of the three and needs no new download. Its weak point is time: 10.11 is the last Team Edition with free sign-on, and its support window is limited. Before that window closes, decide the successor; on paper **Zulip** fits best (fully Apache-2.0, LDAP/SAML/OIDC free, deactivation follows the directory, fully offline) at the cost of more containers and memory. Rocket.Chat is the least suitable here (an extra database engine and licence and registration conditions for air-gapped use). A Zulip trial needs its images downloaded and an owner decision.
