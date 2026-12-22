"""Write the catalogue mapping sheet (the same CSV as Courses → catalogue → mapping sheet).

    manage.py export_topic_links                       # rows not linked yet, to the screen
    manage.py export_topic_links --all --out sheet.csv
    manage.py export_topic_links --out sheet.csv --topics topics.csv
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from courses import catalogue as cat


class Command(BaseCommand):
    help = "Write the mapping sheet for linking course topics to the catalogue (CSV, UTF-8 with BOM)."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Every course topic, linked ones too.")
        parser.add_argument("--out", help="File to write; without it the sheet goes to the screen.")
        parser.add_argument("--topics", help="Also write the topic list (the names to use) to this file.")

    def _write(self, path, text):
        path = Path(path)
        if not path.parent.exists():
            raise CommandError(f"The folder {path.parent} does not exist.")
        with path.open("w", encoding="utf-8", newline="") as fh:
            fh.write(text)

    def handle(self, *args, **options):
        text, counts = cat.mapping_csv(all_rows=options["all"])
        if options.get("out"):
            self._write(options["out"], text)
        else:
            self.stdout.write(text.lstrip("\ufeff"), ending="")
        if options.get("topics"):
            self._write(options["topics"], cat.topic_list_csv())
        summary = (f"{counts['rows']} row{'s' if counts['rows'] != 1 else ''}: {counts['high']} high, "
                   f"{counts['check']} check, {counts['none']} none.")
        (self.stderr if not options.get("out") else self.stdout).write(summary)
