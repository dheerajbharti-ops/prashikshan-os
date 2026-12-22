# Vault (Vaultwarden)

**Full edition only** (`docker-compose.full.yml`). The standalone edition has no vault service, and the app shows no vault link or step.

`vault.` + your base domain. A self-hosted password vault compatible with the Bitwarden clients. Practice lab credentials live here and nowhere else; the training app never stores them.

Settings: `vaultwarden.env` (open sign-up closed, invitations on, no icon downloads, no Send, no emergency access) plus, in `docker-compose.full.yml`, `DOMAIN`, `ADMIN_TOKEN`, single sign-on and `ORG_CREATION_USERS` (only the training app's own vault account may create an organisation).

## How people get in: single sign-on, by invitation only

The vault signs people in through the same directory sign-on as the app (Keycloak client `vault`, made by `identity/sso-bootstrap.sh`; `SSO_ENABLED=true`, `SSO_SIGNUPS_ALLOWED=false`, `SSO_SIGNUPS_MATCH_EMAIL=true`, PKCE on). A directory account gets a vault account only if the vault holds an invitation for its e-mail address; everyone else is told they need an invitation. The training app sends those invitations, so nobody uses the admin page for day-to-day work.

On the vault's sign-in page a person types their directory e-mail address and selects **Use single sign-on**. The first time, the vault asks them to choose a **master password**: it unlocks their vault and is never sent anywhere, so nobody can reset it. Tell people to untick **Check known data breaches** (it needs the internet). The vault reaches the sign-on service over the internal network; it trusts the appliance's certificate through `appliance-ca.pem` in the data folder's `certs/` (written by `install.sh` from the proxy's local root or your `certs/ca.pem`).

## The organisation's organisation and one collection per batch (done by the app)

- **At install** `install.sh` runs `manage.py setup_services`, which creates the app's own vault account (`VAULT_SYNC_EMAIL` / `VAULT_SYNC_PASSWORD` in the root-only `.env`; the admin token is handed to this one command to invite that address) and the organisation, named after the product name in **Settings**.
- **Every few minutes** (`app-jobs`, `SYNC_INTERVAL_SECONDS`) and on **Set up now** on a batch's **Onboarding** page, the app makes the batch's collection (named as on that page, external reference `batch-<code>`) and invites its students and assistant instructor (*can view*), its lead instructor (*can view and add*, not manage), its course leads and every supervisor (*can manage*). Coordinators get nothing for being coordinators. Nobody is made an organisation administrator by the app; administrators it made earlier (Super Admins and coordinators, in earlier versions) become members. The directory Super Admins are invited as **owners**; once one is a confirmed owner the app lowers its own account to administrator, so the organisation belongs to the Super Admin (Health, "Vault organisation owner", shows the state). After that only an owner can make owners or administrators. Removing a course lead or supervisor takes their access away at the next run. When someone has signed in and chosen a master password, the next run confirms them and the collection appears for them. People marked as left are taken out of the collection; members added by hand are left alone.
- The app never reads or writes vault items: it handles only membership. People not yet able to be added are shown as pending on the Onboarding page, with the reason.

## Lab sign-in details

On a batch's **Onboarding** page the coordinator can type each student's lab user name and password: the app then makes one Login item per student in the batch's collection (name `<lab user name> (<batch code>)`, the lab address in the URL field), or writes a one-time Bitwarden CSV import file instead. Passwords pass through and are never stored by the app. The app reads only item names, to avoid making an entry twice. By hand: a coordinator (or the batch's lead instructor) signs in to the vault, opens the organisation, then the batch's collection → **New item → Login**: name, username, password (use the generator) and the lab address in the URL field, so the browser add-on can fill it in. Everyone in the batch can read every item in its collection. At the end of a batch, change the lab passwords.

## Admin page

`https://vault.<domain>/admin` — sign in with `VAULT_ADMIN_TOKEN` from `.env` (root-only file). For checks and repairs only, for example deleting the vault account of someone who has forgotten their master password (the app invites them again at the next run). The page rate-limits sign-ins.

## Browser add-on, offline (Firefox)

The appliance has no internet. The add-on is part of the offline client kit (`scripts/make-client-kit.sh`, served on the app's **Downloads** page, Firefox and Edge only; `client-kit/README.md` has the Group Policy pack). Otherwise **IT must supply it to students' and instructors' machines** (lab computers included), installed from a file:

1. On a connected machine, download the **Bitwarden** extension package (`.xpi`) from the official Firefox add-ons site, check it, and copy it to the offline network (for example on the training share). Note its version and SHA-256 in your change log.
2. On each Firefox: menu → **Add-ons and themes** → gear icon → **Install Add-on From File…** → choose the `.xpi` → **Add**. (For many machines, deploy it with Firefox enterprise policies: `ExtensionSettings` with `installation_mode: force_installed` and `install_url: file:///path/to/bitwarden.xpi`.)
3. Make Firefox trust the appliance certificate (your organisation CA, or the proxy's self-signed root in a mock setup) — otherwise the add-on cannot connect.
4. Open the add-on → on the sign-in screen choose **Accessing: self-hosted** (in older versions the gear icon → **Self-hosted environment**) → **Server URL** `https://vault.<domain>` → **Save**.
5. Sign in: e-mail address, then **Use single sign-on**, then the master password. Turn off "Show website icons" in the add-on settings (icons are not downloaded on the appliance anyway).

## Health

`/alive` answers 200. The image has its own health check.

## Admin token

`ADMIN_TOKEN` is a long random value generated by `install.sh`. Keep `VAULT_ADMIN_TOKEN` in `.env` as that plain value: `install.sh` hands it to `setup_services` (for that one command, never to the running app) to invite the app's own vault account on a new installation. The vault logs a note that a hashed token is preferred; if you hash it (`docker compose exec vault /vaultwarden hash`, every `$` doubled to `$$`), keep the plain value in your password records and put it back before re-installing on fresh data.
