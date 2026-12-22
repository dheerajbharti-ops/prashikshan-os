"""Refresh people and groups from the directory now (full edition).

    python manage.py directory_sync            # now
    python manage.py directory_sync --if-due   # only when the nightly refresh is due
"""
from django.core.management.base import BaseCommand, CommandError

from config.features import enabled


class Command(BaseCommand):
    help = "Refresh directory people and groups through the sign-on server, and bring stored roles in line."

    def add_arguments(self, parser):
        parser.add_argument("--if-due", action="store_true", help="Only when the nightly refresh is due.")

    def handle(self, *args, if_due=False, **options):
        if not enabled("sso"):
            self.stdout.write("Directory sign-on is not part of this edition: nothing to do.")
            return
        if if_due:
            from directory.jobs import nightly_sync

            self.stdout.write(nightly_sync() or "Directory: nothing due.")
            return
        from directory.models import DirectorySignOn
        from directory.service import server, sync_now
        from directory.signon_server import SignOnServerError

        try:
            outcome = sync_now(server(), DirectorySignOn.get(), None, None, how="Command")
        except SignOnServerError as exc:
            raise CommandError(str(exc)) from exc
        if not outcome.ok:
            raise CommandError(outcome.message)
        self.stdout.write(outcome.message)
