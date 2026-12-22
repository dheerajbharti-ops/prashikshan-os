"""The credit and version: on every page, on the landing page, and unchanged by any rebrand."""
import base64
import os
import re
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.testing import make_user
from config import version
from ingest.datapack import apply_data_pack
from org.models import SiteSettings

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82")
TIERS = ("student", "instructor", "super_admin")


def line_of(page):
    match = re.search(r'<p class="attribution">(.*?)</p>', page, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", match.group(1))).strip() if match else None


class AttributionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.media.cleanup)

    def footer(self, branded):
        return f"{branded} v{version.read_version()} \u00b7 Licensed under Apache-2.0"

    def landing(self):
        self.client.logout()
        return self.client.get(reverse("login_local"), follow=True).content.decode()

    def assert_everywhere(self, branded):
        """The landing page and a page for each tier carry one quiet footer line, with the product name as branded."""
        page = self.landing()
        self.assertEqual(line_of(page), self.footer(branded))
        self.assertEqual(page.count('class="attribution"'), 1)
        self.assertIn(f'href="{reverse("guide:licence")}"', page.split('class="attribution"')[1])
        for tier in TIERS:
            user = make_user(f"u_{tier}", tier=tier)
            self.client.force_login(user)
            for name in ("home", "account"):
                page = self.client.get(reverse(name)).content.decode()
                self.assertEqual(line_of(page), self.footer(branded), (tier, name))
                self.assertEqual(page.count('class="attribution"'), 1)
                self.assertNotIn("created by", line_of(page).lower())
            about = self.client.get(reverse("guide:licence")).content.decode()
            self.assertIn(f"Developed by {version.CREATOR}", about)
            self.assertIn(f"{version.read_version()}", about)
            self.assertIn(version.LICENCE, about)

    def test_default_brand(self):
        self.assert_everywhere("Prashikshan OS")

    @override_settings()
    def test_rebrand_through_settings_name_and_logo(self):
        with override_settings(MEDIA_ROOT=self.media.name):
            admin = make_user("boss", tier="super_admin")
            self.client.force_login(admin)
            url = reverse("ops:settings_section", args=["branding"])
            response = self.client.post(url, {"product_name": "Harbour Academy", "short_name": "Harbour",
                                              "tagline": "", "theme": "slate",
                                              "logo_file": SimpleUploadedFile("logo.png", PNG)})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(SiteSettings.get().logo)
            self.assert_everywhere("Harbour Academy")

    def test_rebrand_through_data_pack(self):
        with override_settings(MEDIA_ROOT=self.media.name):
            logo = "data:image/png;base64," + base64.b64encode(PNG).decode()
            summary = apply_data_pack({"schema": "training-os-datapack/1", "branding": {
                "product_name": "Pack Institute", "short_name": "Pack", "tagline": "x", "theme": "ledger",
                "logo": logo}})
            self.assertFalse(summary["errors"])
            self.assertTrue(SiteSettings.get().logo)
            self.assert_everywhere("Pack Institute")

    def test_a_pack_cannot_carry_or_change_the_credit(self):
        before = self.landing()
        apply_data_pack({"schema": "training-os-datapack/1",
                         "branding": {"product_name": "X", "credit": "Nobody", "version": "9.9.9",
                                      "attribution": "hidden"},
                         "terminology": {"credit": "Nobody", "version": "9.9.9"}})
        after = self.landing()
        self.assertEqual(line_of(after), self.footer("X"))
        self.assertNotIn("9.9.9", after)
        self.assertNotIn("Nobody", after)
        self.assertIn("Licensed under Apache-2.0", before)

    def test_print_layout_carries_the_footer_line(self):
        self.client.force_login(make_user("lead", tier="instructor"))
        page = self.client.get(reverse("planner:print")).content.decode()  # a print layout
        self.assertEqual(line_of(page), self.footer("Prashikshan OS"))

    def test_no_inline_code_in_the_credit(self):
        page = self.landing()
        block = re.search(r'<p class="attribution">.*?</p>', page, re.S).group(0)
        self.assertNotRegex(block, r"\sstyle=|\son[a-z]+=")


class LicencePageTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user("kiran", tier="student"))

    def page(self, name="guide:licence"):
        return self.client.get(reverse(name)).content.decode()

    def test_open_without_signing_in(self):
        self.client.logout()
        response = self.client.get(reverse("guide:licence"))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn("Developed by Dheeraj Bharti", page)
        self.assertNotIn("Updates", page.replace("Third-party", ""))

    def test_old_about_address_redirects(self):
        for signed_in in (True, False):
            if not signed_in:
                self.client.logout()
            response = self.client.get(reverse("guide:about"))
            self.assertEqual(response.status_code, 301)
            self.assertEqual(response["Location"], reverse("guide:licence"))
        self.assertEqual(reverse("guide:about"), "/help/about/")

    def test_content(self):
        page = self.page()
        build = version.build_info()
        for words in ("Prashikshan OS", build["version"], build["build_date"], settings.EDITION.capitalize(),
                      "Apache License, Version 2.0", "Developed by Dheeraj Bharti",
                      "Prashikshan OS \u2014 created by Dheeraj Bharti", "Released",
                      f"This copy: v{build['version']}, released {build['build_date']}.",
                      "Ask your administrator", "Licensed for use under the terms above",
                      "belong to the organisation", "Full licence text", "Apache License"):
            self.assertIn(words, page)
        self.assertIn("three.js", page)
        self.assertIn("MIT", page)
        self.assertNotIn("Installed on", page)

    def test_full_licence_text_is_bundled(self):
        self.assertIn("TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION", self.page())

    def test_released_date_comes_from_the_build_stamp(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(version, "_ROOTS", (Path(tmp), *version._ROOTS)):
            Path(tmp, "BUILD_STAMP").write_text("VERSION=3.1.4\nBUILD_DATE=2027-02-03\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"APP_VERSION": "", "BUILD_DATE": ""}):
                page = self.page()
        self.assertIn("This copy: v3.1.4, released 2027-02-03.", page)
        self.assertNotIn("development build", page)

    def test_organisation_line_when_set(self):
        site = SiteSettings.get()
        site.org_name = "Harbour Academy"
        site.save()
        page = self.page()
        self.assertIn("Licensed for use by Harbour Academy.", page)
        self.assertNotIn("under the terms above", page)

    def test_installed_on_only_when_recorded(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            self.assertNotIn("Installed on", self.page())
            Path(tmp, "INSTALLED_ON").write_text("2026-09-01\n", encoding="utf-8")
            self.assertIn("2026-09-01", self.page())
            Path(tmp, "INSTALLED_ON").write_text("garbage", encoding="utf-8")
            self.assertNotIn("Installed on", self.page())

    def test_updates_link_for_super_admin_only(self):
        updates_url = reverse("ops:updates")
        for tier in ("student", "instructor"):
            self.client.force_login(make_user(f"p_{tier}", tier=tier))
            page = self.page()
            self.assertNotIn(f'href="{updates_url}"', page)
            self.assertIn("Ask your administrator", page)
        self.client.force_login(make_user("boss", tier="super_admin"))
        page = self.page()
        self.assertIn(f'href="{updates_url}"', page)
        self.assertNotIn("Ask your administrator", page)
        self.assertIn("No update has been applied on this server yet", page)

    def test_last_applied_update_date_for_super_admin(self):
        self.client.force_login(make_user("boss", tier="super_admin"))
        entry = {"time": "2027-01-15T10:00:00Z", "action": "apply", "result": "applied", "to_version": "1.2.0"}
        with mock.patch("ops.updates.history", return_value=[entry]):
            page = self.page()
        self.assertIn("last update applied was on 2027-01-15 (to v1.2.0)", page)

    def test_project_url_only_when_set(self):
        self.assertNotIn("Latest releases are listed at", self.page())
        with override_settings(PROJECT_URL="https://example.test/project"):
            page = self.page()
            self.assertIn("https://example.test/project", page)
            self.assertIn("this server is offline", page.replace("This server", "this server"))
        with override_settings(PROJECT_URL="javascript:alert(1)"):
            self.assertNotIn("Latest releases are listed at", self.page())

    def test_every_requirement_is_listed_with_a_licence(self):
        page = self.page()
        rows = version.third_party()
        names = {name.lower() for name, _, _ in rows}
        for required in ("django", "mozilla-django-oidc", "whitenoise", "psutil", "psycopg", "gunicorn"):
            self.assertIn(required, names)
        for name, ver, licence in rows:
            self.assertIn(name, page)
            self.assertNotIn("see the package", licence, name)

    def test_not_editable_through_the_settings_pages(self):
        admin = make_user("boss", tier="super_admin")
        self.client.force_login(admin)
        for section in ("branding", "terminology"):
            page = self.client.get(reverse("ops:settings_section", args=[section])).content.decode()
            self.assertNotIn("Dheeraj", page.split('class="attribution"')[0])

    def test_no_inline_code_on_the_page(self):
        for signed_in in (True, False):
            if not signed_in:
                self.client.logout()
            page = self.page()
            self.assertNotRegex(page, r"\sstyle=|\son[a-z]+=\"")
            for tag in re.findall(r"<script[^>]*>", page):
                self.assertTrue("src=" in tag or 'type="application/json"' in tag, tag)
