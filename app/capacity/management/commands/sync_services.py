"""Full edition: put each live batch's people into its chat channel and vault collection.

    python manage.py sync_services              # every live batch (the job runner, every few minutes)
    python manage.py sync_services --batch A-01 # one batch, whatever its status

People who have not signed in to chat or the vault yet are left pending and tried again next
time. Safe to run as often as wanted.
"""
from django.core.management.base import BaseCommand, CommandError

from config.features import enabled


class Command(BaseCommand):
    help = "Add each live batch's people to its chat channel and vault collection (full edition)."

    def add_arguments(self, parser):
        parser.add_argument("--batch", help="Only this batch (its code).")

    def handle(self, *args, batch=None, **options):
        if not (enabled("chat") or enabled("vault")):
            self.stdout.write("Chat and the vault are not part of this edition: nothing to do.")
            return
        from capacity.integrations.sync import sync_batch, sync_live_batches
        from capacity.models import Batch
        from ops.jobs import record_run

        if batch:
            found = Batch.objects.filter(code=batch).first()
            if found is None:
                raise CommandError(f"No batch with the code {batch}.")
            for system, record in sync_batch(found).items():
                self.stdout.write(f"{system}: {record.message} Pending: {len(record.pending)}.")
            return
        counts = sync_live_batches()
        record_run("sync_services")
        self.stdout.write(f"Live batches: {counts['batches']}. Done: {counts['ok']}. "
                          f"Problems: {counts['problems']}. Pending people: {counts['pending']}.")
