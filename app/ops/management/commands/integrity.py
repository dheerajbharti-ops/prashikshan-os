from django.core.management.base import BaseCommand, CommandError

from ops import integrity


class Command(BaseCommand):
    help = "Write or check integrity.sha256, the list of SHA-256 values for the app's own files."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--write", action="store_true", help="Build the list from the files as they are now.")
        group.add_argument("--check", action="store_true", help="Compare the files with the list.")
        parser.add_argument("--path", help="Use this manifest file instead of the default.")

    def handle(self, *args, write=False, check=False, path=None, **options):
        if write:
            count = integrity.write_manifest(path)
            self.stdout.write(self.style.SUCCESS(f"Wrote {count} files to {path or integrity.manifest_path()}"))
            return
        result = integrity.check_manifest(path)
        if result["status"] == "missing":
            raise CommandError("There is no integrity list to check against. Run: manage.py integrity --write")
        if result["status"] == "ok":
            self.stdout.write(self.style.SUCCESS(f"All {result['files']} files match."))
            return
        for label, names in (("Changed", result["changed"]), ("Missing", result["removed"]), ("Not listed", result["added"])):
            for name in names:
                self.stdout.write(f"{label}: {name}")
        raise CommandError("The files do not match the integrity list.")
