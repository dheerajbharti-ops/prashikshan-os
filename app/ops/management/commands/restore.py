from django.core.management.base import BaseCommand, CommandError

from ops import backup


class Command(BaseCommand):
    help = "Restore the database and uploaded files from a backup in <data dir>/backups."

    def add_arguments(self, parser):
        parser.add_argument("name", nargs="?", help="File name of the backup, for example backup-20260301-020000-ab12cd.zip")
        parser.add_argument("--confirm", default="", help=f"Must be the word {backup.CONFIRM_WORD}.")

    def handle(self, *args, name=None, confirm="", **options):
        if not name:
            backup.sync_records()
            names = sorted(p.name for p in backup.backup_dir().glob("backup-*.zip"))
            self.stdout.write("Backups:\n" + ("\n".join(names) if names else "(none)"))
            return
        if confirm != backup.CONFIRM_WORD:
            raise CommandError(f"Restoring replaces all current data. Add --confirm {backup.CONFIRM_WORD} to go ahead.")
        try:
            safety = backup.restore_backup(name)
        except (backup.BackupError, OSError) as exc:
            raise CommandError(f"Restore failed: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"Restored from {name}. The state just before is kept as {safety.path}."))
