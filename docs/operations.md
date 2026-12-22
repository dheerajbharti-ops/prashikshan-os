# Operations guide

Installing, running and updating Prashikshan OS on one server. Start with the README for what it is and the quick start.


## Offline install (either edition)

1. **On a connected build machine:** `scripts/airgap-package.sh --edition standalone /path/to/package` (or `--edition full`). It builds the app image, saves exactly the images that edition uses with `docker save` (standalone: Caddy, the app, PostgreSQL; full adds Keycloak, Mattermost, Vaultwarden and the stand-in directory), packs this folder, and writes SHA-256 checksums (signed when `PACKAGE_SIGN_KEY` is set).
2. **Carry the package** to the appliance. Check `SHA256SUMS` on arrival.
3. **Certificate (optional):** the built-in certificate is the default. To start with your organisation's certificate instead, put it at `/srv/data/certs/fullchain.pem` and its key at `/srv/data/certs/privkey.pem` (full edition: also your root CA as `ca.pem`). Standalone needs the one name `training.<domain>`; full needs the four names (or a wildcard). Either can be changed later in **Admin → Certificate**.
4. **Full edition only — directory:** copy `.env.example` to `.env` and fill in the `LDAP_*` section (read-only service account, LDAPS). See `identity/README.md`.
5. **Install:** `sudo scripts/install.sh --edition standalone --domain <your base domain> --images /path/to/package/images` (full: `--edition full ... --admin-from "<operator workstation>/32"`; add `--images-key public.pem` when the package was signed). It checks the image list (and its signature), loads only the listed images, checks that every image the edition needs is present, generates every secret into `.env` (root-only), creates the data folders under `/srv/data`, starts the stack, and creates the first Super Admin (full: also finishes single sign-on set-up).
6. **Check:** `scripts/airgap-verify.sh --running` — no external URLs in the app, only the proxy publishes ports, only the edition's services run, no egress from the internal network.

## Full edition

An optional edition for organisations that already run a directory (Active Directory or LDAP): single sign-on through Keycloak in front of your directory, roles from directory groups (**Admin → Group mapping**), chat and the password vault. It is an overlay, `docker-compose.full.yml`, on top of the standalone file; the stand-in directory, `docker-compose.mock-ad.yml`, applies only on top of the full overlay.

| Name | Service | What it is |
|---|---|---|
| `training.<domain>` | app, app-jobs | The application and its job runner |
| `sso.<domain>` | sso | Single sign-on (Keycloak), reading people and groups from your directory, read-only |
| `chat.<domain>` | chat | Team chat (Mattermost Team Edition), signed in through single sign-on |
| `vault.<domain>` | vault | Password vault for practice lab credentials (Vaultwarden) |
| — | proxy, db | As in standalone; db also holds the sign-on and chat databases |

### Quick start with the stand-in directory

For a demonstration or a test: a Samba Active Directory with invented users and groups (`trn-admins`, `trn-instructors` (teachers), `trn-supervisors`, `trn-coordinators`, `trn-batch-a`) and the built-in certificate.

```bash
scripts/airgap-package.sh --edition full ../prashikshan-package-full
sudo scripts/install.sh --edition full --domain example.test --mock-ad --images ../prashikshan-package-full/images
```

Add the four names to your DNS (or the client's hosts file) pointing at the host, then open `https://training.example.test`. Test accounts: `admin.one`, `instructor.one`, `instructor.two` (supervisor), `coordinator.one`, `student.one`, `student.two`, and `super.admin` in `trn-super-admins`, a group no data pack maps (map it by hand in **Group mapping** to try a directory Super Admin); their shared password is `MOCK_AD_USER_PASSWORD` in `.env`. The sample data pack maps these five groups to roles. Mappings that give Super Admin or a Supervisor/Coordinator flag are never loaded silently: setup step 2 loads only the plain ones and names the rest, so add those in **Group mapping**, or, for this test directory only, run `docker compose exec app python manage.py load_sample --with-privileged-mappings`. To change a mapping, sign in with the break-glass Super Admin at `/login/local/` and open **Admin → Group mapping**.

### Chat and vault for each batch

The installer makes chat's first administrator (password only in `.env`), the organisation's chat team, the app's chat bot and vault account, and the vault organisation. After that the app does the per-batch work: every few minutes for live batches, or at once with **Set up now** on a batch's **Onboarding** page, it makes the batch's private chat channel and vault collection and adds the people who have signed in there once; the page lists who is still pending and why. Students press **Chat**, then **Sign in with your directory account**; and **Password vault**, then type their e-mail address and **Use single sign-on**, and choose a master password the first time. The Chat and Password vault buttons on Home use the installer's addresses until **Settings → Links** says otherwise; the practice-lab link is always set by hand. The vault's browser add-on (Firefox, Edge) and the optional chat desktop app are not downloaded by the appliance: make an offline client kit on a connected machine with `scripts/make-client-kit.sh`, copy it to `<data>/client-kit/`, and the **Downloads** page serves it, with a Group Policy pack for IT (see `client-kit/README.md`). Each batch can have its own practice-lab address and per-student lab user names; on the Onboarding page the coordinator, a course lead or the lead teacher types lab passwords, which go straight into the batch's vault collection (or a one-time import file) and are never kept by the app. Rights per batch: course leads manage its vault collection and, with the lead teacher, administer its chat channel; the lead teacher can add to the collection; students and other staff on the batch can view; supervisors manage every batch's collection; coordinators get nothing extra. The vault organisation is owned by the directory Super Admins: the app's vault account hands ownership over once one of them has a vault account and keeps only administrator rights (Health shows the owner). Details: `chat/README.md`, `vault/README.md`.

### Switching edition

Run `sudo scripts/install.sh --edition full` (after filling in the directory section of `.env`) or `--edition standalone` on an installed host. Secrets for both editions are generated at the first install, missing databases are created, and the other edition's containers are removed; its data folders stay on disk. People with local accounts keep them in both editions.

## Roles

The Super Admin installs and sets up, and names the supervisors (**Admin → Supervisors**, at most `SUPERVISOR_LIMIT`, default 4) and which of them approve training plans. Supervisors run the day-to-day and name each batch's course leads; for a batch to go live, its lead teacher submits it and its course lead approves; for a lesson-plan change, the lead teacher drafts it, the course lead recommends it and an approving supervisor approves it. Supervisors and the Super Admin may override any step with a reason. Names of roles are terms (Settings → Terminology): a school can call a batch a "Section", a coaching institute can call a teacher "Tutor".

## Day-to-day

`install.sh` writes `COMPOSE_FILE` into `.env`, so plain `docker compose` commands in this folder use the installed edition's files.

| Task | Command |
|---|---|
| Status | `docker compose ps` |
| Logs | `docker compose logs -f app` |
| Back up | `sudo scripts/backup-data.sh` (databases, files, certificates and `.env`, with the edition; keep it offline). Backups hold password hashes and personal data unencrypted: keep them root-only and encrypt any copy that leaves the host, for example `gpg --symmetric --cipher-algo AES256 <file>`. Update bundles (`app/updates/inbox` and `app/updates/archive`) are left out of the backup; the update log is kept |
| Restore | `sudo scripts/restore-data.sh /srv/backups/<time> --yes` (a backup of the other edition needs `--with-env` or `--any-edition`) |
| Stop / start | `docker compose down` / `docker compose up -d` (data is kept) |

All data is under `/srv/data`; all settings and secrets are in `.env`. Those two are the whole state of the appliance.

## Importing people

Admin, then Import, takes spreadsheets (CSV): get the template, fill it in, check the preview, apply. The teacher roster has optional columns beside the name and department: `supervisor` and `coordinator` (`yes` or `no`; empty means no) and `sign_in` (`local` or `directory`). `sign_in` only applies to new people and is read in the full edition; standalone people are always `local`. Empty means `directory` in the full edition while directory sign-on is on, otherwise `local`. The preview shows the way each new person signs in. After applying, **Make first sign-in slips** prints one slip per new person: a local person gets a one-time temporary password (and must choose their own at first sign-in) and the local sign-in address; a directory person gets no password, a slip that says to sign in with their organisation account, and the main address. Their access follows their directory groups at each sign-in. Re-importing a file changes nothing that is already saved.

## Certificates

**Admin → Certificate** (Super Admin; also `install.sh --certificate builtin|organisation|plain-http`):

| Choice | What it means |
|---|---|
| **Built-in certificate** (default) | The proxy's own local authority. Its root lasts 10 years (made once by `install.sh`; installs from before kept Caddy's own 3600-day root) and lives in the data folder (`proxy/data/caddy/pki/authorities/local/`), so it survives reinstalls, updates, restores and edition switches and is in every backup. Each PC trusts it once: `http://training.<domain>/` shows a "Trust this server" page with the root certificate, its thumbprint, four clicks for Windows and the Firefox setting, and says whether the browser already trusts the server. The Certificate page also offers the root download, a printable guide and a Group Policy note for IT. Server certificates renew by themselves. |
| **Your organisation's certificate** | Upload certificate + key (PEM) or a `.pfx` with its password, plus your root CA (needed in the full edition: the vault checks the sign-on server with it). The app checks the key, every name the edition serves, the dates, key type and chain; Health reminds 30 and 7 days before expiry. PCs that trust your CA need nothing. |
| **No certificate (plain HTTP)** | Standalone edition only, for a private network where nobody can intercept traffic: explicit tick, audited, sign-in cookies lose the Secure flag. Refused in the full edition (the vault and single sign-on need HTTPS). |

On port 80 only the helper page, its two files and the root certificate are served (built-in mode); every other request goes to HTTPS. The page tells people to compare the thumbprint with the one IT announced, because a file fetched over HTTP could be swapped on an untrusted network.

**How the app applies a change without privileges.** The app container stays read-only, non-root, without the Docker socket. The app checks the upload, then writes a request folder in its own data folder (`app/certificate/request/`: `request.txt`, and for an organisation certificate `fullchain.pem`, `privkey.pem` 0600, `ca.pem`). A systemd path unit installed by `install.sh` (`prashikshan-certificate.path`) starts `scripts/apply-certificate.sh --from-app` as root. The script moves the folder out of the app's reach and locks it, accepts only the expected plain files (no links, size limits, strict `key=value` request), checks the certificate again with openssl (key match, names, dates; full edition: chain against the CA), installs it (`certs/privkey.pem` 0600), sets `TLS_MODE`/`TLS_CERT_ARGS`/`PLAIN_HTTP` in `.env`, restarts the proxy (and the app when cookies change), checks from the host what the proxy now presents for every name, and puts the previous certificate back if that check fails. Full edition: `certs/appliance-ca.pem` is refreshed and the vault restarted when it changes. The result and the public files (`status.txt`, `in-use.pem`, `root.crt`, the helper page) go to `certs/public/`, mounted read-only into the app. The key is shredded from the request; it never reaches the database, logs, the audit trail or backups (a waiting request is left out of backups). Without systemd, or if a change waits: `sudo scripts/apply-certificate.sh --from-app`. By hand: `--builtin`, `--organisation FULLCHAIN KEY [--ca CA]`, `--plain-http --yes`, `--status`.

## Rebrand

The product name, logo, colours and terms are settings, not code:

- **In the app:** Admin → Settings (name, logo, theme) and the data pack (terminology, categories, templates). No rebuild needed.
- **Full edition, sign-on page title:** `PRODUCT_NAME` in `.env` before the first start, or Keycloak console → realm **training** → Realm settings → Display name.
- **Full edition, vault invitations:** `INVITATION_ORG_NAME` in `vault/vaultwarden.env`. The vault organisation and the chat team take the product name at install.
- **Full edition, chat:** System Console → Site Configuration → Customization (site name, description, brand image).

## Layout

```text
docker-compose.yml          standalone edition: proxy, app, app-jobs, db
docker-compose.full.yml     full edition overlay: sso, chat, vault, their sites and settings
docker-compose.mock-ad.yml  adds the stand-in directory (on top of the full overlay only)
.env.example                every setting, grouped by edition, with placeholders only
proxy/      Caddyfile (snippets, health probe); front/ (one front door per certificate choice);
            helper/ (the port-80 "Trust this server" page); full.caddy (sso., chat., vault.)
identity/   full: Keycloak realm, sign-on bootstrap, directory guide, mock directory
chat/       full: Mattermost settings, sign-in guide, chat server comparison
vault/      full: Vaultwarden settings and batch-credential guide
db/         first-start database creation (app; full adds sign-on and chat)
scripts/    install, air-gap package and verify, backup, restore (both editions)
systemd/    the root unit the app hands updates to (path + service)
release-keys/ public keys that sign releases (copied to /etc/prashikshan/release-keys/)
client-kit/ full: IT pack templates and README for the offline client kit (made by scripts/make-client-kit.sh)
app/        the application (Django)
```

## Updates

A release is one file, `prashikshan-<version>-<edition>.update`, with its `.sha256` file. It carries everything the release changes: the app image, any service image whose version changed (a full-edition bundle is a superset of the standalone one), the platform files (compose files, proxy, scripts) and, in the full edition, the client kit. The client kit also comes alone, as `prashikshan-client-kit-<version>.update`.

1. **Get it:** Admin, then Updates (or the licence page), shows the releases address, the exact file name and the release key thumbprints. Windows IT can use `client-kit/it-pack/Get-PrashikshanUpdate.ps1` (also published with each release): given the server's system report and a drive, it downloads the newest bundle for the edition, checks its checksum and signature and writes it there.
2. **Upload and check:** upload the bundle (and its `.sha256`) on the Updates page, or copy them to `<data>/app/updates/inbox/` and select Check. The page shows what it updates, from which version to which, and how long the site will be unavailable.
3. **Apply:** tick the confirmation and select Apply. The server's `prashikshan-update.path` unit runs `scripts/update.sh --from-app` as root, which checks the bundle again, shows a "being updated" page, backs up, loads the images, swaps in the new platform files, migrates, restarts, checks health and installs the kit. If health fails it puts the previous files, images and backup back by itself. The page shows each step live and keeps a history with who confirmed it.
4. **Roll back:** the Roll back button (one level) returns to the version before the last update with the backup taken just before it; the server backs up the current state first. A client kit rolls back to the previous kit.

The command line does the same: `sudo scripts/update.sh <bundle>`, `sudo scripts/update.sh --rollback`, `sudo scripts/update.sh --status`. Only there can a downgrade or a bundle for the other edition be forced (`--force`).

Making a release (on a connected build machine): `scripts/airgap-package.sh` builds the release folder; `PACKAGE_SIGN_KEY=<private key> scripts/make-update.sh --release <folder> --version X.Y.Z --previous <old IMAGES.txt> [--kit <client kit>]` writes the bundle, its `.sha256` and `prashikshan-<edition>.latest`. `scripts/make-update.sh --kit-only <client kit>` makes a kit-only bundle; `scripts/make-client-kit.sh --manifest-only <kit>` re-records an existing kit's versions (it reads each browser extension's `manifest.json` from inside the package, without unpacking it).

**Release keys:** the installer copies `release-keys/*.pem` (the project's public key, when one ships) to `/etc/prashikshan/release-keys/`; an organisation may add its own key there. With any key installed, only bundles signed by one of them are accepted; with none, every bundle is a test package. A test package runs its own scripts as root, so it is accepted only on a server marked as a test server: `TEST_SERVER=1` in the root-only `.env`, set by `sudo scripts/install.sh --test-server` (and cleared with `--not-test-server`). The update service (root) reads the mark itself; the app only shows it on the Updates page. On a test server Admin → Updates applies a test package with an extra tick (audited), and root can apply one with `sudo scripts/update.sh <bundle> --test-package`. On any other server only bundles signed with an installed release key are applied, from the app or the command line alike. The older `UPDATE_ALLOW_TEST_PACKAGES` setting is no longer read.

## Security notes: updates

- **Who:** only the Super Admin (other roles get 403, signed-out visitors go to sign-in), in both editions. Every form is protected against cross-site requests; uploads, checks, refusals, apply and roll-back requests, withdrawals, removals, downloads and system reports are in the audit trail.
- **Nothing is run by the app:** the app never unpacks, loads or executes a bundle. Its own minimal tar reader hashes every member and reads only the manifest, the signature and the kit manifest, bounded in size: no links, devices, unexpected names or duplicates; compressed and non-tar files are refused.
- **The hand-over:** Apply writes one small file into `<data>/app/updates/requests/` holding only the bundle name and its SHA-256 (or, for Roll back, the version to return to). The root unit runs one fixed command, one request at a time (a lock, systemd start and trigger limits), reads the request as the app user with a size limit and ignores every other field. It reads the bundle as the app user too, copies it into a root-only folder, and checks the copy's SHA-256 against the request, the signature against the keys in `/etc/prashikshan/release-keys/` (outside anything the app can write), every member against the signed manifest, the edition and the version, before it changes anything. The app cannot choose a command, a path or an option.
- **Names and paths:** file names are checked against a strict allow-list and must resolve directly inside the inbox or archive folder; links are not followed.
- **Size:** the upload is streamed straight into the inbox, never held in memory, and stops at `UPDATE_MAX_BYTES` (default 2 GiB). The proxy accepts a large body on that one address only (4 MB everywhere else), and `GUNICORN_TIMEOUT` (default 300 s) has to cover a slow upload. The server refuses a bundle when the disk lacks room for three copies.
- **While applying:** the proxy serves a static "being updated" page (no script, `default-src 'none'`, 503 with Retry-After) for every request to the training site (in the full edition, sign-on, chat and vault may be briefly unreachable while they restart); the app page refreshes itself without script. Progress, results and the history are written by root into a folder the app can only read.
- **System report:** version, edition, build date, releases address, public release keys, feature switches and health states only: no names, addresses or counts of people.
- **Directory CA (full edition):** the app cannot restart the sign-on server. The certificate uploaded in Admin → Directory sign-on is one fixed file in the app's data folder; `prashikshan-directory-ca.path` starts `scripts/directory-ca.sh` as root when it changes, which reads it as the app user (64 KB at most), accepts PEM certificates only (no keys, 1 to 10 certificates, readable by openssl), installs a root-owned copy in `<data>/certs/directory-ca/` and restarts only `sso`. Its result is in `<data>/certs/public/directory-ca.txt`.
- **Test server mark:** `TEST_SERVER` lives in the root-only `.env`; `scripts/update.sh` (run by the root unit) reads it with `env_get` and refuses an unsigned bundle without it, whatever the request or the app's policy file say. The app reads only the published `policy.txt` to show the mark.
- **Vault ownership:** the app's vault account is an administrator, not the owner, once a Super Admin has taken the organisation over; it can still make collections and add members, but no longer make owners or administrators.
- **Chat bot:** the app's chat bot is never a Mattermost system administrator. It is a team administrator of the organisation's team, which is enough to make private channels and add members. The installer sets that up with a short-lived token for the chat administrator, used once inside the app container and revoked at once; Mattermost's local mode cannot change team roles, and Team Edition cannot give a custom system role.

## Credits and attribution

Prashikshan OS is developed by Dheeraj Bharti and released under the Apache License 2.0. Section 4 of the licence asks you to keep the `NOTICE` file with any copy or derived work. The product shows this quietly: one small muted line at the foot of every page, the sign-in page and printouts, "<product name> v<version> · Licensed under Apache-2.0". The licence link opens the **Licence and credits** page (open without signing in; the old `/help/about/` address redirects to it). It holds the product, version, edition and release date (the build date from the build stamp, labelled "Released"), the installation date if the data folder records one (`INSTALLED_ON`), the licence summary and full text (the bundled `LICENSE`), "Developed by Dheeraj Bharti" with the `NOTICE` text, "Licensed for use by <organisation>" when an organisation name is set in Identity settings, how to find the latest version (Super Admins are pointed to Updates and its history), and third-party notices. Renaming the product, its logo or its terms (Settings or a data pack) never removes any of this; none of it is a setting. Keep `NOTICE`, `LICENSE` and the in-app credit in any rebranded or redistributed build. Set `PROJECT_URL` in the environment to list where the latest releases are published; the server is offline and does not check by itself.
