import os

from django.core.management.base import BaseCommand, CommandError

from accounts.audit import audit
from accounts.models import User


class Command(BaseCommand):
    help = (
        "Create the break-glass Super Admin from BOOTSTRAP_ADMIN_USER and "
        "BOOTSTRAP_ADMIN_PASSWORD. The password must be changed at first sign-in."
    )

    def handle(self, *args, **options):
        username = os.environ.get("BOOTSTRAP_ADMIN_USER", "").strip()
        password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")
        if not username or not password:
            raise CommandError("Set BOOTSTRAP_ADMIN_USER and BOOTSTRAP_ADMIN_PASSWORD first.")
        if User.objects.filter(username__iexact=username).exists():
            self.stdout.write(f"User {username} already exists. Nothing changed.")
            return
        user = User(
            username=username,
            display_name="Administrator",
            tier="super_admin",
            source=User.Source.LOCAL,
            must_change_password=True,
        )
        user.set_password(password)
        user.save()
        audit(None, "user.create", user, after={"tier": "super_admin", "source": "local"}, summary="Bootstrap admin")
        self.stdout.write(self.style.SUCCESS(f"Created Super Admin {username}. Password change is required at first sign-in."))
