"""The daily job: stale detection, escalation and reverts of temporary transfers.

    python manage.py run_daily                  # as of now
    python manage.py run_daily --today 2026-12-31   # as of the end of that day

Safe to run more than once a day: a second run changes nothing.
"""
import datetime

from django.core.management.base import BaseCommand, CommandError

from planner.services import run_daily


class Command(BaseCommand):
    help = "Find stale tasks, escalate them and end temporary cover that is due back."

    def add_arguments(self, parser):
        parser.add_argument("--today", help="Run as of this date (YYYY-MM-DD).")

    def handle(self, *args, today=None, **options):
        from org.timezones import activate_site_zone

        activate_site_zone()  # "today" is the site's day, not the server clock's
        day = None
        if today:
            try:
                day = datetime.date.fromisoformat(today)
            except ValueError as exc:
                raise CommandError("Give the date as YYYY-MM-DD, for example 2026-12-31.") from exc
        done = run_daily(today=day)
        # Tell the Health page the job ran. A dated re-run is a rehearsal and is not recorded.
        if day is None:
            from ops.jobs import record_run

            record_run("run_daily")
            from directory.jobs import nightly_sync  # full edition: the nightly directory refresh, when due

            nightly_sync(self.stdout)
        self.stdout.write(
            f"Cover ended: {done['reverted']}. Stale raised: {done['raised']}. "
            f"Escalated: {done['escalated']}. Closed: {done['closed']}."
        )
