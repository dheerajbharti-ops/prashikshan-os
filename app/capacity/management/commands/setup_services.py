"""Full edition: make the organisation's chat team and vault organisation.

    VAULT_ADMIN_TOKEN=... python manage.py setup_services

scripts/install.sh runs it (handing it the vault admin token for this command only). Safe to
run again: what exists is left as it is.
"""
import os

from django.core.management.base import BaseCommand, CommandError

from config.features import enabled


class Command(BaseCommand):
    help = "Make the organisation's chat team and vault organisation (full edition). Safe to run again."

    def handle(self, *args, **options):
        from capacity.integrations.chat import ChatError
        from capacity.integrations.setup import setup_chat, setup_vault
        from capacity.integrations.vault import VaultError

        if not (enabled("chat") or enabled("vault")):
            self.stdout.write("Chat and the vault are not part of this edition: nothing to set up.")
            return
        problems = []
        if enabled("chat"):
            try:
                self.stdout.write(setup_chat())
            except ChatError as exc:
                problems.append(f"chat: {exc}")
        if enabled("vault"):
            try:
                self.stdout.write(setup_vault(os.environ.get("VAULT_ADMIN_TOKEN", "")))
            except VaultError as exc:
                problems.append(f"vault: {exc}")
        if problems:
            raise CommandError(" ".join(problems))
