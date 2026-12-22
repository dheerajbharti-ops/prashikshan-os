"""{% get_updates_card %}: where to download a release and how to tell it is genuine.

Shown on Admin -> Updates and, for Super Admins, on the licence page. Everything comes from the
server: the releases address (PROJECT_URL), the file name for this edition and the thumbprints of
the release keys the server trusts."""
from django import template

from org.models import SiteSettings
from ops import updates

register = template.Library()


@register.inclusion_tag("ops/updates_get.html")
def get_updates_card(heading_level=2):
    return {
        "heading_level": 3 if heading_level == 3 else 2,
        "releases_url": updates.releases_url(SiteSettings.get()),
        "bundle_name": updates.bundle_file_name(),
        "edition": updates.edition(),
        "version": updates.installed_version(),
        "keys": updates.release_keys(),
        "test_allowed": updates.test_packages_allowed(),
        "test_server": updates.is_test_server(),
    }
