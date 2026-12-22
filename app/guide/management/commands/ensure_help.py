from django.core.management.base import BaseCommand, CommandError

from guide.content import ensure_standard_help


class Command(BaseCommand):
    help = ("Make sure the standard help pages, tours and questions exist. Loads only a kind that has "
            "nothing stored, so help that was loaded from a data pack or edited here is never changed. "
            "Safe to run at every start.")

    def handle(self, *args, **options):
        try:
            added = ensure_standard_help()
        except (OSError, ValueError) as exc:
            raise CommandError("The standard help file is missing or damaged.") from exc
        total = sum(added.values())
        if total:
            self.stdout.write(self.style.SUCCESS(f"Standard help loaded: {total} items."))
        else:
            self.stdout.write("Help is already in place: nothing loaded.")
