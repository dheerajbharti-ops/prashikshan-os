# Developer notes: the app foundation

Server-rendered Django. Nine apps: `accounts`, `org`, `planner`, `courses`, `capacity`, `ingest`, `guide`, `ops`, `directory`.
Each app holds its models, migrations, views, services, templates and tests.

## Run it
Python 3.12 or newer. Run everything from this folder (`app/`). Pick any folder outside the code for the data.
```sh
python -m venv ~/.venvs/prashikshan && . ~/.venvs/prashikshan/bin/activate
pip install -r requirements.txt
export PRASHIKSHAN_DATA_DIR=~/prashikshan-data
python manage.py migrate
BOOTSTRAP_ADMIN_USER=admin BOOTSTRAP_ADMIN_PASSWORD='<choose one>' python manage.py bootstrap_admin
python manage.py runserver 127.0.0.1:8000    # sign in as the break-glass Super Admin; it must change its password
python manage.py test                        # whole suite; or: test planner
```
On Windows PowerShell set variables with `$env:NAME="value"` and activate the environment with `Scripts\Activate.ps1`.

The suite must pass in **both editions** before a change is merged (the default is standalone):
```sh
EDITION=standalone python manage.py test
EDITION=full python manage.py test
```
Nothing is written inside the code folder: database, uploads and collected static files go to `PRASHIKSHAN_DATA_DIR`.

## Environment variables
| Name | Meaning |
|---|---|
| `PRASHIKSHAN_DATA_DIR` | Writable folder (default `/srv/data`). Dev database is `dev.sqlite3` here. |
| `DATABASE_HOST` `_PORT` `_NAME` `_USER` `_PASSWORD` | Setting the host switches to PostgreSQL and production mode. |
| `DJANGO_ENV` | `dev` or `production` (the image sets `production`). Without `DATABASE_HOST` the app starts in development mode (SQLite, DEBUG, fixed key) only with `DJANGO_ENV=dev`, under the test runner, or with a `PRASHIKSHAN_DATA_DIR` other than `/srv/data`; otherwise it refuses to start. |
| `SSO_RECHECK_MINUTES` | Default 5. How often an open single sign-on session is renewed silently with the sign-on server; the fresh `groups` claim then re-applies the group mapping, so removal from a directory group takes effect within this time. Mapping changes in the console take effect on the next page. |
| `DJANGO_SECRET_KEY` | Required in production. |
| `DJANGO_DEBUG` | `1`/`0`. Default on in development, off in production. |
| `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma lists. |
| `STATIC_ROOT` | Where `collectstatic` writes (default `<data dir>/static`). |
| `EDITION` | `standalone` (default: just the app) or `full` (single sign-on with group mapping, chat and the password vault as well). Anything else refuses to start. |
| `FEATURE_SSO`, `FEATURE_CHAT`, `FEATURE_VAULT` | `1`/`0`. Each overrides the edition's default for one feature; unset or empty means the default. |
| `OIDC_*` | Read only when `FEATURE_SSO` is on (`OIDC_ENABLED` no longer exists): `OIDC_OP_BASE_URL` (realm address seen by the browser), optional `OIDC_OP_INTERNAL_URL`, `OIDC_RP_CLIENT_ID`, `OIDC_RP_CLIENT_SECRET`, optional `OIDC_RP_SIGN_ALGO`, `OIDC_GROUPS_CLAIM`, `OIDC_CA_BUNDLE`, `OIDC_VERIFY_SSL`. |
| `PASSWORD_MIN_LENGTH` | Shortest password people may choose. Default 12, never below 8. |
| `BOOTSTRAP_ADMIN_USER`, `BOOTSTRAP_ADMIN_PASSWORD` | Read only by `bootstrap_admin`. Locked out later: `manage.py reset_admin_password [username]` prints a new temporary password once on the console. |
| `SESSION_ABSOLUTE_HOURS`, `SESSION_IDLE_MINUTES`, `TIME_ZONE`, `LOG_LEVEL`, `APP_VERSION`, `INSECURE_COOKIES` | Optional. |

## Add a page
1. Write the view in `<app>/views.py` and guard it:
   `@tier_required("instructor")`, `@supervisor_required`, `@coordinator_required` or `@super_admin_required`
   (class-based views: `TierRequiredMixin` with `tiers = (...)`, and so on) from `accounts/permissions.py`.
   Every view already needs sign-in; mark a public one with Django's `@login_not_required`.
   For one object, call a `can_*` function (same file) and `raise PermissionDenied` when it says no.
2. Add the route in `<app>/urls.py` (`planner` also owns `tasks_urls.py`, `capacity` owns `batches_urls.py`). Reverse as `planner:index`, `tasks:index`, `batches:index`, `ingest:…`, `guide:…`, `ops:…`.
3. Template in `templates/<app>/…` extending `base.html`. Blocks: `title`, `heading`, `subtitle`, `page_actions` (or replace all three with `page_head`), `content`, `overlays`, `extra_head`.
   Partials: `partials/field.html` (`with field=form.x`), `form_errors.html`, `empty.html`, `pagination.html`, `confirm_dialog.html`.
   Only classes from the design kit. No inline `<script>`, `<style>` or `style=`: the content policy blocks them.
4. Labels that an organisation may rename never appear as fixed words: `{% load org_tags %}{% term "task.target_date" %}` or `term("…")` from `org/terms.py`. Other forms: `{% term "batch" "plural" %}` / `term_form("batch", "plural")` with `lower`, `plural`, `plural_lower`, `a`, `a_cap`. Text stored as data (help, tours) and literal strings passed to `partials/empty.html` write `{term:batch}` or `{term:batch:plural}`; `resolve_terms` fills them in when shown. `org/tests/test_terms_everywhere.py` renames every term and reads the main pages as each role: add new pages to its list.
5. Every page gets `site`, `terms`, `nav_items`, `unread_count`, `role_label` and `page_key` in its context.

## Add a home section
In your app's `apps.py`:
```python
def ready(self):
    from config.home import register_home_section
    from .home import today            # today(request) -> HTML string, or "" for nothing
    register_home_section("planner.today", ["instructor"], today, order=10)
```

## Add a nav item
The rail is already complete. If it must change: `org.nav.register_nav_item(key, label, url_name, test, order)` from `ready()`; `key` is the URL namespace that lights the item up and `test(user, site)` decides who sees it.

## Record an audit event and notify someone
```python
from accounts.audit import audit, snapshot
from accounts.notify import notify
before = snapshot(activity)
form.save()
audit(request.user, "activity.update", activity, before, snapshot(activity), request)
notify(activity.owner, "activity.changed", "Your activity was changed", link=url)
```
Action names are `<thing>.<verb>`. Audit rows cannot be changed or deleted.

## Tests
`accounts.testing.make_user("pat", tier="instructor", is_supervisor=True)` creates a user; `self.client.force_login(user)` signs in.

## Design choices worth knowing
- `User.tier` may be blank: signed in through single sign-on but in no mapped group. Such a user only sees the no-access page.
- Group mapping: the highest mapped tier wins; flags from all matching groups combine and apply to instructors only. Group names ignore case and a leading `/`. A local account is never taken over by a sign-on account of the same name.
- A Super Admin passes every role guard. Home sections show for a Super Admin only when `"super_admin"` is listed.
- `AuditEvent` has `created_at` only (it is never updated) and protects its actor: deactivate users, do not delete them.
- Tasks live in the `planner` app and are served under `/tasks/` with namespace `tasks`; batches likewise from `capacity` under `/batches/`. Imports light up the Admin rail item.
- Task codes are `<DEPT>-<NNN>`, numbered per department, fixed once given; department codes are 2 to 8 capitals or digits. `Task.target_date` is required. `move_to()` raises `ValidationError`, saves on success and sets progress to 100 on completed/closed.
- `InstructorProfile.prep_pct` and `admin_periods_per_week` may be empty, meaning "use the site default" (`effective_prep_pct(site)`, `effective_admin_periods(site)`).
- Added status choices: `Project` active/on_hold/done; `Subtask` open/done; `BackupRecord.kind` manual/scheduled/pre_restore. Help `audience` is one of the three tiers or `supervisor`/`coordinator`.
- Extra constraints: one current version per course, one open stale alert per task, assignment standby differs from main, unique leave per user and dates, unique enrollment per batch and user name, `TopicRow.day` 1 to 7 and unique (week, day, order).
- `SiteSettings`: `week_pattern` is `{"mon": 8, …}`; `closed_day_rules` is a list like `[{"weekday": "sat", "weeks": [1, 3]}]`. The site theme is fixed for all users (`data-theme-lock`); light/dark mode stays a personal choice.
- Extra routes: `/password/`, `/no-access/`, `/notifications/`, `/media/brand/<file>` (uploaded logo only), `/oidc/authenticate/` and `/oidc/callback/` when single sign-on is on.
- Hooks filled by other apps: `templates/guide/_tour.html` (end of every page) and `templates/ops/_banner.html` (top of every page); `load_sample` hands the pack to `ingest.datapack.apply_data_pack(pack, actor=None)` once that exists.

## Conventions across the screens
- **Back links**: a child page puts its way back in `{% block back %}<a class="back-link" href="…">← Parent</a>{% endblock %}`; it shows above the title. Do not put back links in the page body.
- **Demo data**: `python manage.py load_demo` (after `load_sample`) fills the invented school with people, batches, leave, activities and tasks dated around today. The second sample, a coaching institute, is `load_sample --path sample_data/coaching-pack.json` then `load_demo --profile coaching` (on its own database). Safe to run again. It refuses once setup is finished and real records exist, unless `--force`. Demo accounts have no password.
- **Cross-links**: `Activity.batch` is on the activity form (`/planner/activity/new/?batch=CODE` prefills it); the batch page lists its coming activities and open tasks; a task opened from an activity (`?from=activity`) returns there.
- **Deactivated users**: `is_active=False` blocks local and single sign-on, and `AccessMiddleware` ends any session they still hold.
- **Sign-on roles stay current**: `SignOnRecheckMiddleware` re-derives tier and flags of a sign-on session from the groups stored at sign-on on every request, and renews the session silently every `SSO_RECHECK_MINUTES` (mozilla-django-oidc `SessionRefresh`). Tests sign such a session in with `accounts.testing.sso_login(client, user, groups)`.
- **Data pack group mappings**: shown row by row in the preview; rows that give Super Admin or a flag are applied only when ticked (`apply_data_pack(..., grant={indexes})`); names match ignoring capitals; each written row is audited. `load_sample` leaves such rows out unless `--with-privileged-mappings`.
- **Backup formats**: `ops/backup.py` documents the three modes. The portable copy (PostgreSQL without `pg_dump`) is versioned in `manifest.json` and restores only onto the same release.
- **Daily job**: `run_daily` records its run for the Health page (not when rehearsed with `--today`).
- **Shared CSS added** (section 12 of `app.css`): bare controls take the kit look anywhere on a page; controls in a `.row` sit side by side; `.back-link`, `.guide-steps`, `.list-text`, `.split`, `details.card`, styled file inputs; between 800 and 1100 px the rail narrows and `.grid-2`/`.grid-3` stack.

## Time, imports, audit and other shared behaviour
- **Site time zone**: times are stored in UTC and shown in the site's zone. `SiteSettings.time_zone` (Admin → Settings → Calendar; empty means the server's `TIME_ZONE`, else UTC; setup step 1 asks for it too) is switched on per request by `org.timezones.SiteTimeZoneMiddleware`; commands that write dates call `activate_site_zone()`. Put `{% time_zone_note %}` once on a page where the exact time matters.
- **Setup never overwrites saved settings**: `apply_data_pack(..., keep_saved=True)` (setup step 2, `load_sample`, a pack applied before setup is finished) skips the branding, terminology, calendar and threshold values a person has already saved, and returns what it kept in `kept` (`kept_notes()` gives the sentences).
- **Import headings**: `read_table` never drops a column silently. Unrecognised headings come back in `ParseResult.unknown` with the closest expected name; the preview requires the `ignore_columns` tick before Apply. Templates carry one example row whose first cell starts with `# example:`; a row marked like that is left out and the preview says so. No row is ever left out for what its values are. Commas, tabs and semicolons are all read. The roster's `supervisor`/`coordinator` (yes/no) and `sign_in` (local/directory; default `ingest.apply.default_sign_in()`, so directory only while `directory.service.sign_on_offered()`) are applied by `_roster`; the preview shows the way per new row (`outcome["detail"]`), and `ops:slips?job=<id>` makes the slips for the people one import added (`ingest.views.people_made_by`).
- **Audit in plain words**: `accounts/audit_words.py` turns action codes, record types and field names into words for the screen; the code stays in the CSV download. Add a line there when you add an `audit()` action.
- **Restore**: audit events newer than the backup are read before the restore and put back after it (all three backup modes); the safety copy is listed as "Before restore"; the sign-in page confirms the restore.
- **Tours**: the backdrop has a hole over the spotlit control, so it can be pressed; on a page that is not the step's page the card is replaced by a small "Resume tour" chip. A tick on a tour offer acknowledges that tour only.
- **Students and timetables**: a student sees a timetable only for a batch that is live or closed (`courses.views.STUDENT_VISIBLE`); otherwise "not confirmed yet".
- **Assignments page**: one form and one "Save assignments" for the page (`capacity:assign_all`); only changed rows are written and audited.
- **Capacity checks on a batch's pages**: count them with `Snapshot.batch_issues(batch)` (`capacity.services.issues_for_batch`), never by filtering on the batch code: an overload belongs to a person and a week. Making a batch live past critical problems needs the answer from the warning (`seen_critical`), and that is audited.
- **After setup**: `ops.home.next_steps_for(site)` lists what is still to do; the Super Admin's Home shows the first with its button until nothing is left.
- **Audit detail and features**: `accounts.audit_words.FIELD_FEATURES` names stored fields that belong to a feature; they are left off the screen when it is off. Add a line there with any new feature-only field.
- **Stale notices**: one notice per person per daily run, naming up to five task codes.

## Editions and in-app accounts
- **Switches**: `config/features.py`. `enabled("chat")` in Python; `{% feature "chat" %}…{% else %}…{% endfeature %}` in any template (a built-in tag, no `{% load %}`; `"!sso"` means "only without"); `features.chat` and `edition` in every template context; `@feature_required("sso")` on a view that exists only for a feature (404 when off). `settings.FEATURES` is what the screens read and can be overridden in a test; `settings.SSO_LOADED` says whether this process loaded the sign-on library, backend, middleware and `/oidc/` routes, which is fixed at start.
- **The rule**: when a feature is off, nothing on any screen, form, download, help page, tour or health check mentions it. Gate the whole sentence, not one word, and give the standalone reader a sentence that stands on its own (`{% else %}`). `guide/tests/test_editions.py` crawls every main page for every role with everything off and fails on the words of an absent feature: add a new page to `TermsEverywhereCrawl._urls` and it is covered by both crawls.
- **Tests in both editions**: decorate a test that needs a feature with `accounts.testing.all_features`, `no_features` or `with_features(chat=True)` (class or method) so it means the same in both runs. A test of the sign-on backend or middleware itself uses `override_settings(**sign_on_settings(), ROOT_URLCONF=__name__)` with `urlpatterns = urls_with_sign_on_stubs()`; `needs_sign_on_loaded` skips a test unless the real routes are loaded (`EDITION=full`).
- **Tagged help**: `HelpTopic.feature`, `WalkthroughStep.feature`, `Faq.feature`, and `"feature"` on a block inside `HelpTopic.blocks` (`""`, `sso`, `chat`, `vault`, `!sso`, `!chat`, `!vault`; the list is `config.features.TAGS`). `config.features.shown(tag)` decides. Hidden items stay in the database; the help editor passes hidden blocks through a save unchanged. The data pack reads and writes the key; `group_mappings` is ignored with a notice when `sso` is off.
- **Setup steps** are named, not numbered: `ops/setup.py` `ALL_STEPS` (each with a feature), `steps()` for this installation, `mark_step("data", …)`, `number_of("people")`. Old progress recorded by number is still read.
- **Launch buttons and links**: `config.views.launch_items(site)` (the practice lab, term `lab`, always; vault and chat per feature) and `ops.forms.link_fields()`. Saved addresses of a feature that is off are kept.
- **Temporary passwords**: `accounts/passwords.py`. `issue_temporary_password(person, actor, request, reason)` returns a `Slip` (name, user name, password): the only copy. Show it with `ops.views._show_slips` (a `no-store` page, `templates/ops/slips.html`, print and client-side download in `static/js/slips.js`) and let it go. Never put a `Slip` or its password in a message, the session, a log line, the audit trail, a notification or a file; `Slip.__repr__` leaves the password out on purpose. `waiting_for_first_password()` lists local accounts nobody can sign in to yet.
- **New pages**: `password_forgotten` ("Ask an administrator", open to signed-out people, same answer for any name), `account` (My account: recent sign-ins, Change password), `ops:slips` (GET says who gets a slip, POST makes them; `?batch=<code>` from the onboarding page), `ops:user_unlock`, `ops:password_request_dismiss`. The Super Admin's Home shows waiting password requests (`ops.home.password_requests`).
- **Help is always there**: `manage.py ensure_help` (run by `entrypoint.sh` at every start; also after any data pack) loads the standard help pages, tour steps and questions, each only when none of that kind is stored (`guide.content.ensure_standard_help`). It never changes or puts back help that exists.
- **Tour steps need their control**: a step is shown only when its `data-tour` control is on the page. `guide.tours.tour_steps` leaves out a launch button with no address; the engine in `ui.js` checks the rest against the real pages before the tour starts and again when a step is reached, so the count is of steps that show. A step about a whole page has the target `none`.
- **Setup progress** is the wizard's record plus what is really stored (`ops.setup.state_keys`); the strip goes when every step is done or the Super Admin selects "Hide this".
- **Backups made on the server**: `scripts/backup-data.sh` adds a line per run to `<data dir>/backups/server-backups.log`; `ops.backup.server_backups()` reads it for the Backup page (listed only) and Health (`latest_backup()`).
- **Hints are neutral**: help texts, placeholders and import examples say what to type and never name a sample subject, course or person; `guide/tests/test_always_there.py` scans for them.
- **Password rules**: `accounts/validators.py` (wording only; the checks are Django's, plus "not your user name"). `OwnPasswordForm` refuses the current password as the new one.
