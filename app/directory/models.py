"""What the directory sign-on wizard remembers. No password or other secret is kept here:
the service account's password goes to the sign-on server (and, until then, to a file in the
data folder that only the app can read; see `directory.secrets`)."""
from django.db import models

from config.base import TimeStamped

# The access levels the wizard maps groups to, in the order they are shown.
LEVELS = ("student", "instructor", "supervisor", "coordinator", "super_admin")


def empty_mapping():
    return {level: [] for level in LEVELS}


class DirectorySignOn(TimeStamped):
    """Singleton (always pk=1). Read with `DirectorySignOn.get()`."""

    class State(models.TextChoices):
        # Never changed through the wizard: sign-on works as the installer set it up.
        INSTALLER = "", "As installed"
        ON = "on", "On"
        OFF = "off", "Off"

    state = models.CharField(max_length=8, choices=State.choices, blank=True, default="")
    # Connection (what the Connect step shows). The password is never stored in this table.
    connection_url = models.CharField(max_length=500, blank=True)
    domain = models.CharField(max_length=200, blank=True)
    bind_dn = models.CharField(max_length=300, blank=True)
    users_dn = models.CharField(max_length=500, blank=True)
    groups_dn = models.CharField(max_length=500, blank=True)
    allow_plain = models.BooleanField(default=False)
    # The sign-on server's record of this directory (its id), once saved there.
    component_id = models.CharField(max_length=64, blank=True)
    connection_saved_at = models.DateTimeField(null=True, blank=True)
    # Groups chosen per level, not yet in use until Turn on / Apply changes.
    draft_mapping = models.JSONField(default=empty_mapping, blank=True)
    draft_admin_confirmed = models.BooleanField(default=False)
    draft_saved_at = models.DateTimeField(null=True, blank=True)
    # The last Test connection result, in plain words.
    last_test = models.JSONField(default=dict, blank=True)
    # The last membership refresh (Sync now or the nightly job).
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_sync_ok = models.BooleanField(default=False)
    last_sync_people = models.PositiveIntegerField(null=True, blank=True)
    last_sync_groups = models.PositiveIntegerField(null=True, blank=True)
    last_sync_roles_changed = models.PositiveIntegerField(null=True, blank=True)
    last_sync_error = models.CharField(max_length=300, blank=True)
    last_sync_how = models.CharField(max_length=20, blank=True)
    turned_on_at = models.DateTimeField(null=True, blank=True)
    turned_off_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "directory sign-on"
        verbose_name_plural = "directory sign-on"

    def __str__(self):
        return "Directory sign-on"

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def is_plain(self):
        return self.connection_url.strip().lower().startswith("ldap://")

    def mapping(self):
        """The draft as {level: [group, ...]} with every level present."""
        data = self.draft_mapping if isinstance(self.draft_mapping, dict) else {}
        return {level: [str(g) for g in (data.get(level) or [])] for level in LEVELS}
