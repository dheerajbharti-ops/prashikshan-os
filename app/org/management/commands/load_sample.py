import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

SCHEMA = "training-os-datapack/1"


class Command(BaseCommand):
    help = "Load the generic sample data pack (sample_data/sample-pack.json)."

    def add_arguments(self, parser):
        parser.add_argument("--path", default=str(Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json"))
        parser.add_argument(
            "--with-privileged-mappings", action="store_true",
            help="Also load group mappings that give Super Admin or a flag (for a test directory only).")

    def handle(self, *args, **options):
        path = Path(options["path"])
        if not path.exists():
            self.stdout.write(f"No sample pack at {path}. Nothing loaded.")
            return
        try:
            pack = json.loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"{path.name} is not valid JSON: {exc}") from exc
        if not isinstance(pack, dict) or pack.get("schema") != SCHEMA:
            raise CommandError(f'{path.name} must be a data pack with "schema": "{SCHEMA}".')
        try:
            # Provided by the ingest app: apply_data_pack(pack, actor=None) -> summary dict.
            from ingest.datapack import apply_data_pack
        except ImportError:
            sections = ", ".join(k for k in pack if k != "schema") or "none"
            self.stdout.write(f"Pack found (sections: {sections}) but the pack importer is not installed yet.")
            return
        grant = range(len(pack.get("group_mappings") or [])) if options.get("with_privileged_mappings") else ()
        from ingest.datapack import kept_notes

        summary = apply_data_pack(pack, actor=None, grant=grant, keep_saved=True)
        self.stdout.write(self.style.SUCCESS(f"Sample pack loaded: {summary}"))
        for note in kept_notes(summary):
            self.stdout.write(note)
        held = [r["group"] for r in summary.get("group_mappings", []) if r.get("outcome") == "held"]
        if held:
            self.stdout.write("Not loaded (they give Super Admin or a flag): " + ", ".join(held)
                              + ". Map them in the admin console, or run again with --with-privileged-mappings.")
