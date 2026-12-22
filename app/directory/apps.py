from django.apps import AppConfig


class DirectoryConfig(AppConfig):
    """Directory sign-on wizard (full edition): connect the directory, map its groups to roles,
    try a person, turn sign-on on or off, and keep membership in step."""

    name = "directory"
    verbose_name = "Directory sign-on"
    default_auto_field = "django.db.models.BigAutoField"
