from django.core.management.base import BaseCommand, CommandError

from ops import backup
from ops.models import BackupRecord


class Command(BaseCommand):
    help = "Back up the database and uploaded files into <data dir>/backups."

    def add_arguments(self, parser):
        parser.add_argument("--scheduled", action="store_true", help="Mark this as a scheduled backup.")
        parser.add_argument("--keep", type=int, default=0,
                            help="With --scheduled: keep only this many scheduled backups, deleting the oldest.")

    def handle(self, *args, scheduled=False, keep=0, **options):
        kind = BackupRecord.Kind.SCHEDULED if scheduled else BackupRecord.Kind.MANUAL
        try:
            record = backup.create_backup(None, kind)
        except (backup.BackupError, OSError) as exc:
            raise CommandError(f"Backup failed: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"Backup made: {record.path} ({record.size} bytes)"))
        if scheduled and keep > 0:
            gone = backup.prune(keep)
            if gone:
                self.stdout.write(f"Removed {gone} older scheduled backup(s).")
