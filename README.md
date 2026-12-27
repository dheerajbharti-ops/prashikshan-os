# Prashikshan OS: offline lesson planner and timetable for schools and coaching institutes [![CI](https://github.com/dheerajbharti-ops/prashikshan-os/actions/workflows/ci.yml/badge.svg)](https://github.com/dheerajbharti-ops/prashikshan-os/actions/workflows/ci.yml)

> **My role:** I build small working systems so I can judge where technology pays off, where it breaks, and where a human approval gate has to stay. I am not applying for software engineering roles.

Prashikshan OS is a self-hosted school management system for small schools, coaching institutes and training centres. It keeps lesson plans, weekly class timetables and teacher workload in one place, on one small server, with no internet connection, cloud service or monthly fee.

## Who it is for and what problem it solves

**Who it is for:** a small school (one to a few sections per class), a coaching institute running exam-prep batches, or a training centre running short courses, with one person who can look after a small Ubuntu machine.

**The problem:** in most small institutions the lesson plan lives in a register or a spreadsheet, the timetable is redrawn by hand every time a teacher is away or a holiday moves, and nobody can see at a glance who is overloaded or which periods have no teacher. Changes to the plan are made without a record, and students learn about them late.

**What it does about it:** the lesson plan becomes the single source. A change to it is drafted, checked and approved, with old versions kept. The approved plan is laid onto real dates as each batch's weekly timetable, skipping weekends and holidays, and teacher workload and cover gaps are worked out from that timetable. Students and teachers each see their own week.

## Features: lesson planner, timetable and teacher workload

- **Customisable lesson plans** by week, day and period (lessons, demonstrations, practicals, assessments), with an approval step and version history.
- **Weekly class timetables** for each batch, built from the plan, with a configurable working-day and holiday calendar (for example the 1st and 3rd Saturday closed).
- **Batches** for class sections or coaching batches. The word is a setting, so you can call them "Section" or "Group".
- **Teacher workload and cover**: who teaches what, who is away, who is overloaded, which periods are unassigned.
- **Student onboarding**: import from a spreadsheet, print first sign-in slips, give each batch its practice-lab details.
- **Events, tasks and checklists**: parents' meetings, tests and staff meetings, with owners and due dates.
- **Offline and self-hosted**: one Ubuntu machine with Docker Compose, no CDN, web fonts, analytics or update checks.

Every label (teacher, batch, lesson types, leave types) can be renamed in **Settings → Terminology**. Holidays, working days and period length are in **Settings → Calendar**.

## Architecture

Everything runs as containers on one machine. Only the proxy is reachable from your network; the rest talk on a private Docker network. PostgreSQL holds the app's data and, in the Full edition, the sign-on and chat data; the vault keeps its own encrypted store.

```text
                 PCs and phones on the school network
                               |
                               v  HTTP 80 / HTTPS 443
                   +-----------------------+
                   |  proxy (Caddy)        |
                   +-----------------------+
                     |                   |
                     v                   v  (Full edition only)
    +------------------------+   +------------------------------+
    | app (Django)           |   | sso   (Keycloak, sign-on)    |
    | web pages              |   | chat  (Mattermost)           |
    +------------------------+   | vault (Vaultwarden)          |
    | app-jobs               |   +------------------------------+
    | daily checks: quiet    |           |  sso <-> directory
    | tasks, cover ending;   |           |  (Active Directory/LDAP)
    | chat/vault sync (Full) |           |
    +------------------------+           |
                |                         |
                v                         v
           +--------------------------------------+
           |  db (PostgreSQL)                     |
           +--------------------------------------+
```

The main flow, from plan to classroom:

```text
  lesson plan draft  -->  review and approval  -->  weekly timetable  -->  classes
  (lead teacher)          (course lead, then         (plan laid onto       (students and
                           supervisor; old            real dates for        teachers see
                           version kept)              each batch, minus     their own week;
                                                      weekends/holidays)    workload and
                                                                            cover updated)
```

## Editions

Both editions come from the same code; you choose at install time.

| Edition | What runs | Sign-in |
|---|---|---|
| **Standalone** (start here) | web proxy (Caddy), the app, a job runner, PostgreSQL | Accounts are managed in the app: import people, print one-time passwords, forced change, lockout, resets |
| **Full** | the above, plus single sign-on (Keycloak), chat (Mattermost) and a password vault (Vaultwarden) | For organisations that already have a directory (Active Directory or LDAP): sign in with directory accounts, roles from directory groups |

Most small schools and coaching institutes need only Standalone. The Full edition is described in [docs/operations.md](docs/operations.md).

## Quick start: self-hosted install (Standalone)

You need an Ubuntu 24.04 machine (a 2 GB virtual machine is a reasonable start) with Docker Engine and the Compose plugin. It needs the internet once, to fetch the pinned Caddy and PostgreSQL images; after that it runs offline.

```bash
git clone https://github.com/dheerajbharti-ops/prashikshan-os.git
cd prashikshan-os
scripts/airgap-package.sh --edition standalone ../prashikshan-package
sudo scripts/install.sh --domain example.test --images ../prashikshan-package/images
```

The first script builds the app image, fetches the other images and saves them as an install package; the installer loads them and starts everything. The same package installs a machine with no internet (see [Deploy offline](#deploy-offline-on-your-own-server)).

Then:

1. Point `training.example.test` at the machine (your DNS, or the hosts file on each PC). Use your own domain in place of `example.test`.
2. On each PC open `http://training.example.test/` once. It offers the server's certificate with its thumbprint and the clicks to trust it. After that, use `https://training.example.test`.
3. Sign in as `admin` with the first password `BOOTSTRAP_ADMIN_PASSWORD` from `.env` (readable by root only). You must change it straight away.
4. The setup wizard asks for your school's name and logo, offers to load the sample data, and helps you add people.

Forgotten admin password: `docker compose exec app python manage.py reset_admin_password`.

## Try the demo: a small school and a coaching institute

The demo data is invented. Nothing in it is a real school, person or exam result.

**A small school** (subject courses for classes 6, 7, 8 and 10, ten teachers, three batches, weekly timetables, leave, events and tasks):

```bash
docker compose exec app python manage.py load_sample
docker compose exec app python manage.py load_demo
```

**A coaching institute** (engineering-entrance, medical-entrance and board-exam batches, eight teachers). Use a fresh install, as one server holds one organisation:

```bash
docker compose exec app python manage.py load_sample --path sample_data/coaching-pack.json
docker compose exec app python manage.py load_demo --profile coaching
```

All demo dates are set relative to today, so there is always something happening this week. Running `load_demo` again moves the same records to new dates and adds nothing twice. It refuses to run on a set-up system that holds real records unless you add `--force`. Demo people have no password; the Super Admin can set one.

### Without Docker

To look around on a laptop (Python 3.12 or newer, SQLite, no Docker):

```bash
cd app
python3 -m venv ../.venv && . ../.venv/bin/activate
pip install -r requirements.txt
export PRASHIKSHAN_DATA_DIR=../.data
python manage.py migrate
BOOTSTRAP_ADMIN_USER=admin BOOTSTRAP_ADMIN_PASSWORD='choose-a-long-one' python manage.py bootstrap_admin
python manage.py load_sample
python manage.py load_demo
python manage.py runserver 127.0.0.1:8000
```

Open `http://127.0.0.1:8000` and sign in as `admin`. This is development mode; do not use it for real data.

## Run the tests

The suite must pass in both editions. From `app/`, in the environment above:

```bash
EDITION=standalone python manage.py test
EDITION=full python manage.py test
```

The tests include a run of each demo profile. More in [app/README-DEV.md](app/README-DEV.md).

## Deploy offline on your own server

For a school or institute with no internet on the server, build an offline package on a connected machine and carry it across:

```bash
scripts/airgap-package.sh --edition standalone /path/to/package
sudo scripts/install.sh --edition standalone --domain <your domain> --images /path/to/package/images
scripts/airgap-verify.sh --running
```

The package includes the licence texts. Backups, restores, certificates (built-in, your own, or plain HTTP on a private network), updates and the Full edition are covered in [docs/operations.md](docs/operations.md).

Day to day:

| Task | Command |
|---|---|
| Status | `docker compose ps` |
| Logs | `docker compose logs -f app` |
| Back up | `sudo scripts/backup-data.sh` (keep the copy offline and encrypted: it holds personal data) |
| Restore | `sudo scripts/restore-data.sh /srv/backups/<time> --yes` |

All data lives under `/srv/data` and all settings and secrets in `.env`. Those two are the whole state of the server.

## Limits

- One server serves one organisation. Two schools need two installs.
- It is a planning and staffing tool. It has no fees, marks, report cards, attendance registers or parent app.
- There are no phone apps; it works in a browser on the local network.
- The server never fetches updates by itself. Updates are files you bring in and apply from **Admin → Updates**.
- The Full edition needs a directory and more memory (at least 4 GB; 6 to 8 GB is better).
- The interface is in English. Labels can be renamed, but there are no translations yet.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Bundled and separately run components keep their own licences; see [LICENSES/README.md](LICENSES/README.md). Keep `NOTICE`, `LICENSE` and the in-app credit line in any copy or derived work.
