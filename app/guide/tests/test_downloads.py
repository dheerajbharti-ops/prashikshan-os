"""Downloads: the offline client kit. The page lists what the kit's manifest names and what is
really in the folder, serves it and fetches nothing. Files here are tiny stand-ins."""
import hashlib
import json
import tempfile
from pathlib import Path

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.testing import all_features, make_user, no_features, with_features
from guide import downloads
from org.models import SiteSettings

BODY = {"vault-firefox": ("bitwarden-firefox.xpi", b"firefox-bytes"),
        "vault-edge": ("bitwarden-edge.crx", b"edge-bytes"),
        "chat-windows": ("chat-desktop-1.0-win-x64.msi", b"msi-bytes")}


def make_kit(folder, with_version=True, it_pack=True):
    files = []
    for key, (name, data) in BODY.items():
        (folder / name).write_bytes(data)
        files.append({"key": key, "file": name, "version": "9.9.9" if with_version else "", "size": len(data),
                      "sha256": hashlib.sha256(data).hexdigest(), "licence": "GPL-3.0",
                      "extension_id": {"vault-firefox": "{aaaa-bbbb}", "vault-edge": "abcdefghijklmnopabcdefghijklmnop"}
                      .get(key, "")})
    (folder / "manifest.json").write_text(json.dumps({"schema": downloads.SCHEMA, "files": files}), encoding="utf-8")
    if it_pack:
        pack = folder / "it-pack"
        pack.mkdir()
        (pack / "firefox-policies.json.template").write_text(
            '{"url": "@@FIREFOX_XPI_URL@@", "vault": "@@VAULT_URL@@", "app": "@@APP_URL@@", "x": "@@UNKNOWN@@"}',
            encoding="utf-8")
        (pack / "group-policy-notes.txt.template").write_text("Notes for @@EDGE_UPDATE_URL@@", encoding="utf-8")


@all_features
class DownloadsTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "client-kit"
        self.folder.mkdir()
        override = override_settings(DATA_DIR=Path(self.tmp.name))
        override.enable()
        self.addCleanup(override.disable)
        site = SiteSettings.get()
        site.links = {"vault_url": "https://vault.prashikshan.test"}
        site.save()
        self.student = make_user("kit.student", tier="student")
        self.admin = make_user("kit.admin", tier="super_admin")

    def test_page_lists_each_file_with_its_checksum(self):
        make_kit(self.folder)
        self.client.force_login(self.student)
        page = self.client.get(reverse("downloads:index"))
        for key, (name, data) in BODY.items():
            self.assertContains(page, name)
            self.assertContains(page, hashlib.sha256(data).hexdigest())
        self.assertContains(page, "GPL-3.0")
        self.assertContains(page, "https://vault.prashikshan.test")
        self.assertContains(page, "Phone apps")
        self.assertNotContains(page, "redirect_to")  # the chat app takes the plain server address
        self.assertNotContains(page, "For IT: policy files")  # Super Admin only

    def test_signed_out_goes_to_sign_in_and_a_user_without_a_role_is_refused(self):
        make_kit(self.folder)
        self.assertEqual(self.client.get(reverse("downloads:index")).status_code, 302)
        self.client.force_login(make_user("norole", tier=""))
        refused = self.client.get(reverse("downloads:index"))
        self.assertIn(refused.status_code, (302, 403))
        if refused.status_code == 302:
            self.assertIn("no-access", refused["Location"])

    def test_empty_folder_says_so_and_never_reaches_out(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("downloads:index"))
        self.assertContains(page, "not been added")
        self.assertContains(page, "make-client-kit.sh")

    def test_file_is_served_byte_for_byte(self):
        make_kit(self.folder)
        self.client.force_login(self.student)
        response = self.client.get(reverse("downloads:file", args=["chat-desktop-1.0-win-x64.msi"]))
        self.addCleanup(response.close)
        self.assertEqual(b"".join(response.streaming_content), b"msi-bytes")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_extensions_are_open_but_the_chat_app_is_not(self):
        make_kit(self.folder)
        ok = self.client.get(reverse("downloads:file", args=["bitwarden-firefox.xpi"]))
        self.addCleanup(ok.close)
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok["Content-Type"], "application/x-xpinstall")
        edge = self.client.get(reverse("downloads:file", args=["bitwarden-edge.crx"]))
        self.addCleanup(edge.close)
        self.assertEqual(edge.status_code, 200)
        self.assertEqual(self.client.get(reverse("downloads:file", args=["chat-desktop-1.0-win-x64.msi"])).status_code, 302)

    def test_only_listed_files_are_served(self):
        make_kit(self.folder)
        (self.folder / "stray.msi").write_bytes(b"x")
        (self.folder / "SHA256SUMS").write_text("x")
        self.client.force_login(self.admin)
        for name in ("stray.msi", "SHA256SUMS", "manifest.json", "..%2Fsecret", "nothing.xpi"):
            self.assertEqual(self.client.get("/downloads/files/" + name).status_code, 404, name)

    def test_a_file_that_does_not_match_the_manifest_is_marked_missing(self):
        make_kit(self.folder)
        (self.folder / "bitwarden-edge.crx").write_bytes(b"swapped-and-longer")
        self.client.force_login(self.student)
        page = self.client.get(reverse("downloads:index"))
        self.assertContains(page, "File missing")
        self.assertEqual(self.client.get(reverse("downloads:file", args=["bitwarden-edge.crx"])).status_code, 404)

    def test_bad_manifest_entries_are_ignored(self):
        make_kit(self.folder)
        data = json.loads((self.folder / "manifest.json").read_text())
        data["files"] += [{"key": "vault-edge", "file": "../x.crx", "sha256": "0" * 64, "size": 1},
                          {"key": "other", "file": "a.msi", "sha256": "0" * 64, "size": 1},
                          {"key": "vault-edge", "file": "ok.crx", "sha256": "nothex", "size": 1}]
        (self.folder / "manifest.json").write_text(json.dumps(data))
        self.assertEqual([i["file"] for i in downloads.read_kit()],
                         ["bitwarden-firefox.xpi", "bitwarden-edge.crx", "chat-desktop-1.0-win-x64.msi"])
        (self.folder / "manifest.json").write_text("{not json")
        self.assertEqual(downloads.read_kit(), [])

    def test_it_pack_is_for_the_super_admin_and_is_filled_in(self):
        make_kit(self.folder)
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse("downloads:it_file", args=["policies.json"])).status_code, 403)
        self.client.force_login(self.admin)
        page = self.client.get(reverse("downloads:index"))
        self.assertContains(page, "For IT: policy files")
        response = self.client.get(reverse("downloads:it_file", args=["policies.json"]))
        text = response.content.decode()
        self.assertIn("http://testserver/downloads/files/bitwarden-firefox.xpi", text)
        self.assertIn("https://vault.prashikshan.test", text)
        self.assertIn("http://testserver/", text)
        self.assertIn("@@UNKNOWN@@", text)
        self.assertIn("attachment", response["Content-Disposition"])
        notes = self.client.get(reverse("downloads:it_file", args=["GROUP-POLICY-NOTES.txt"])).content.decode()
        self.assertIn("http://testserver/downloads/edge-update.xml", notes)
        self.assertEqual(self.client.get(reverse("downloads:it_file", args=["edge-extension-policy.reg"])).status_code, 404)
        self.assertEqual(self.client.get("/downloads/it-pack/..%2Fmanifest.json").status_code, 404)

    def test_edge_update_list_names_our_own_file(self):
        make_kit(self.folder)
        response = self.client.get(reverse("downloads:edge_update"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('appid="abcdefghijklmnopabcdefghijklmnop"', body)
        self.assertIn('codebase="http://testserver/downloads/files/bitwarden-edge.crx"', body)
        self.assertIn('version="9.9.9"', body)

    def test_edge_update_list_needs_a_recorded_version(self):
        make_kit(self.folder, with_version=False)
        self.assertEqual(self.client.get(reverse("downloads:edge_update")).status_code, 404)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("downloads:index")), "not recorded yet")


@no_features
class DownloadsStandaloneTests(TestCase):
    def test_nothing_exists_in_the_standalone_edition(self):
        user = make_user("sa.student", tier="student")
        self.client.force_login(user)
        for name in ("downloads:index", "downloads:edge_update"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)
        self.assertEqual(self.client.get("/downloads/files/bitwarden-firefox.xpi").status_code, 404)
        self.assertNotContains(self.client.get(reverse("home")), "/downloads/")


@with_features(vault=False, chat=True)
class ChatOnlyTests(TestCase):
    def test_the_vault_part_is_left_out_without_a_vault(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            folder = Path(tmp) / "client-kit"
            folder.mkdir()
            make_kit(folder)
            self.client.force_login(make_user("chat.student", tier="student"))
            page = self.client.get(reverse("downloads:index"))
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, "The vault browser extension")
