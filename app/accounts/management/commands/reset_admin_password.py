from django.core.management.base import BaseCommand, CommandError

from accounts.audit import audit
from accounts.models import User
from accounts.passwords import issue_temporary_password


class Command(BaseCommand):
    help = (
        "Console recovery: give a Super Admin account whose password is kept here a new temporary "
        "password. It is printed once, on this console only, and must be changed at first sign-in. "
        "The account is also unlocked and, if needed, switched back on."
    )

    def add_arguments(self, parser):
        parser.add_argument("username", nargs="?", help="Needed only when there is more than one such account.")

    def handle(self, *args, **options):
        admins = User.objects.filter(tier="super_admin", source=User.Source.LOCAL)
        wanted = (options.get("username") or "").strip()
        if wanted:
            person = admins.filter(username__iexact=wanted).first()
            if person is None:
                raise CommandError(f"There is no Super Admin account named {wanted} with a password kept here.")
        else:
            found = list(admins.order_by("username")[:10])
            if not found:
                raise CommandError("There is no Super Admin account with a password kept here. "
                                   "Create one with the bootstrap_admin command.")
            if len(found) > 1:
                raise CommandError("There is more than one. Name the account: "
                                   + ", ".join(u.username for u in found))
            person = found[0]
        if not person.is_active:
            person.is_active = True
            person.save(update_fields=["is_active", "updated_at"])
            audit(None, "user.role_change", person, {"is_active": False}, {"is_active": True},
                  summary=f"{person.username}: switched back on from the server console")
        slip = issue_temporary_password(person, actor=None, request=None, reason="console")
        self.stdout.write(self.style.SUCCESS(f"New temporary password for {slip.username} (shown once):"))
        self.stdout.write(slip.password)
        self.stdout.write("Sign in with it now. You will be asked to choose your own password straight away.")
