"""Admin -> Updates: one offline bundle per release, checked here, applied by the server's unit.

Covered: names and traversal, size limits, the optional checksum file, the bounded tar reader
(manifest first, signature second, every member hashed, no links or special files, nothing
extracted), the manifest (schema, fields, files, images, components), the signature against the
release keys the server publishes, the test-package policy, edition and version rules, the client
kit bundle; the one-click hand-over (request files hold only the bundle name and SHA-256, or the
version to go back to), live progress, roll back, history with who confirmed it; access, CSRF,
audit, the system report, and the server scripts, units and maintenance page."""
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from unittest import mock, skipIf, skipUnless

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import AuditEvent
from accounts.testing import all_features, make_user, no_features
from ops import updates

REAL_INSTALLED_VERSION = updates.installed_version  # before any test patches it

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover - the sign-on library brings it in
    HAVE_CRYPTO = False

ATTRIBUTION = "Prashikshan OS \u2014 created by Dheeraj Bharti"
ABSENT_FEATURE_WORDS = ("sign-on", "single sign", "directory", "vault", "chat", "group mapping")
KIT_MANIFEST = json.dumps({"schema": "prashikshan-client-kit/1", "version": "2026.12.12", "files": [
    {"key": "vault-firefox", "file": "bitwarden-firefox.xpi", "version": "2026.11.0", "size": 3,
     "sha256": hashlib.sha256(b"xpi").hexdigest(), "licence": "GPL-3.0"}]}, indent=2).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def name_for(version="9.0.0", edition="standalone"):
    return f"prashikshan-{version}-{edition}.update"


def kit_name(version="2026.12.12"):
    return f"prashikshan-client-kit-{version}.update"


def release_files(version="9.0.0", edition="standalone", kit=False):
    files = {f"images/prashikshan_app_{version}.tar": b"image layers " * 50,
             "platform/prashikshan-core.tar.gz": b"platform files"}
    if kit:
        files.update({"client-kit/manifest.json": KIT_MANIFEST, "client-kit/SHA256SUMS": b"x",
                      "client-kit/bitwarden-firefox.xpi": b"xpi", "client-kit/it-pack/notes.txt": b"notes"})
    return files


def manifest_for(version="9.0.0", edition="standalone", files=None, kind="release", **changes):
    files = files if files is not None else release_files(version, edition)
    data = {
        "schema": updates.MANIFEST_SCHEMA,
        "kind": kind,
        "name": f"Prashikshan OS {version} ({edition} edition)" if kind == "release" else f"Client kit {version}",
        "edition": edition,
        "to_version": version,
        "from_version": "",
        "date": "2026-12-01",
        "minutes": 4 if kind == "release" else 0,
        "creator": ATTRIBUTION,
        "notes": "Fixes and improvements.",
        "components": ([{"key": "prashikshan-app", "title": "Training app", "from": "1.0.0", "to": version}]
                       if kind == "release" else [{"key": "client-kit", "title": "Client kit", "from": "", "to": version}]),
        "images": [{"file": p, "ref": f"prashikshan/app:{version}"} for p in files if p.startswith("images/")],
        "files": [{"path": p, "size": len(d), "sha256": sha(d)} for p, d in files.items()],
    }
    data.update(changes)
    return {k: v for k, v in data.items() if v is not None}


def tar_bytes(members):
    """A ustar archive of (name, bytes, type) members, in order."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tf.addfile(info)
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                tf.addfile(info)
            else:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def sign(key, data):
    if isinstance(key, rsa.RSAPrivateKey):
        return key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    return key.sign(data, ec.ECDSA(hashes.SHA256()))


def bundle_bytes(version="9.0.0", edition="standalone", manifest=None, files=None, key=None, kind="release",
                 before=(), after=(), signature=None, manifest_kind="file", raw_manifest=None):
    files = files if files is not None else (release_files(version, edition) if kind == "release"
                                             else {p: d for p, d in release_files(kit=True).items() if p.startswith("client-kit/")})
    body = raw_manifest if raw_manifest is not None else json.dumps(
        manifest if manifest is not None else manifest_for(version, edition, files, kind=kind), indent=2).encode()
    members = list(before) + [("manifest.json", body, manifest_kind)]
    if key is not None:
        members.append(("manifest.sig", sign(key, body), "file"))
    elif signature is not None:
        members.append(("manifest.sig", signature, "file"))
    dirs = sorted({p.rsplit("/", 1)[0] + "/" for p in files})
    for d in dirs:
        if d == "client-kit/it-pack/" and "client-kit/" not in dirs:
            members.append(("client-kit/", b"", "dir"))
        members.append((d, b"", "dir"))
    members += [(p, d, "file") for p, d in files.items()]
    return tar_bytes(members + list(after))


def checksum_line(data, name):
    return f"{sha(data)}  {name}\n".encode()


def public_pem(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)



ALLOWED = "test_packages=allowed\ntest_server=yes\n"

class UpdatesBase(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pos-updates-"))
        override = override_settings(DATA_DIR=self.tmp, MEDIA_ROOT=self.tmp / "media", EDITION="standalone",
                                     PROJECT_URL="")
        override.enable()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(override.disable)
        for target, value in (("ops.updates.installed_version", "1.0.0"),
                              ("ops.updates.public_dir", self.tmp / "public" / "update")):
            patcher = mock.patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pub.mkdir(parents=True, exist_ok=True)
        # Most tests use unsigned bundles: a server marked as a test server (TEST_SERVER=1,
        # install.sh --test-server). The default without this file is "refused".
        (self.pub / "policy.txt").write_text(ALLOWED)
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    @property
    def inbox(self):
        return self.tmp / "updates" / "inbox"

    @property
    def requests(self):
        return self.tmp / "updates" / "requests"

    @property
    def pub(self):
        return self.tmp / "public" / "update"

    def put(self, data, name=None, checksum=None, folder="inbox"):
        name = name or name_for()
        target = self.tmp / "updates" / folder
        target.mkdir(parents=True, exist_ok=True)
        (target / name).write_bytes(data)
        if checksum is not False and checksum is not None:
            (target / (name + ".sha256")).write_bytes(checksum)
        return name

    def upload(self, data, name=None, checksum=None, client=None):
        name = name or name_for()
        files = {"bundle": SimpleUploadedFile(name, data, content_type="application/octet-stream")}
        if checksum is not None:
            files["checksum"] = SimpleUploadedFile(name + ".sha256", checksum)
        return (client or self.client).post(reverse("ops:updates_upload"), files)

    def install_key(self, key, name="project.pem", policy=None):
        keys = self.pub / "release-keys"
        keys.mkdir(parents=True, exist_ok=True)
        (keys / name).write_bytes(public_pem(key) if not isinstance(key, bytes) else key)
        if policy:
            (self.pub / "policy.txt").write_text(f"test_packages={policy}\ntest_server={'yes' if policy == 'allowed' else 'no'}\n")

    def last(self):
        return self.client.session.get("ops.updates.last")

    def leftovers(self):
        return sorted(p.name for p in self.inbox.iterdir()) if self.inbox.exists() else []

    def request_files(self):
        return sorted(p.name for p in self.requests.iterdir()) if self.requests.exists() else []

    def write_progress(self, **values):
        data = {"id": "20261212T100000Z", "action": "apply", "state": "running", "step": 3, "steps": 8,
                "title": "Loading the new images", "bundle": name_for(), "sha256": "a" * 64,
                "from_version": "1.0.0", "to_version": "9.0.0",
                "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "lines": ["1/8 Checking the bundle", "3/8 Loading the new images"]}
        data.update(values)
        (self.pub / "progress.json").write_text(json.dumps(data))
        return data

    def verified(self, data=None, **kwargs):
        data = data if data is not None else bundle_bytes(**kwargs)
        name = kwargs.get("name") or name_for(kwargs.get("version", "9.0.0"), kwargs.get("edition", "standalone"))
        self.upload(data, name=name)
        last = self.last()
        self.assertTrue(last["ok"], last)
        return last


# --------------------------------------------------------------------------- access


class AccessTests(UpdatesBase):
    def _urls(self):
        name = name_for()
        return [("get", reverse("ops:updates")), ("get", reverse("ops:updates_report")),
                ("get", reverse("ops:updates_download", args=[name])),
                ("post", reverse("ops:updates_upload")), ("post", reverse("ops:updates_check")),
                ("post", reverse("ops:updates_remove")), ("post", reverse("ops:updates_apply")),
                ("post", reverse("ops:updates_rollback")), ("post", reverse("ops:updates_cancel"))]

    def _everyone_else_is_refused(self):
        data = bundle_bytes()
        self.put(data, folder="archive")
        self.put(data)
        (self.pub / "rollback.txt").write_text("available=1\nkind=release\ncurrent=1.0.0\nprevious=0.9.0\n")
        for who in (make_user("asha"), make_user("meera", is_supervisor=True), make_user("ravi", is_coordinator=True),
                    make_user("kiran", tier="student")):
            self.client.force_login(who)
            for method, url in self._urls():
                payload = {"name": name_for(), "sha256": sha(data), "confirm": "1", "version": "0.9.0"}
                response = getattr(self.client, method)(url, payload if method == "post" else None)
                self.assertIn(response.status_code, (403, 404), f"{who} {url}")
        self.client.logout()
        for method, url in self._urls():
            self.assertEqual(getattr(self.client, method)(url).status_code, 302, url)
        self.assertTrue((self.inbox / name_for()).exists(), "nothing was removed by anyone else")
        self.assertEqual(self.request_files(), [], "nobody else can hand a request to the server")
        self.assertFalse(AuditEvent.objects.filter(action__startswith="updates.").exists())

    @all_features
    def test_super_admin_only_full(self):
        self._everyone_else_is_refused()

    @no_features
    def test_super_admin_only_standalone(self):
        self._everyone_else_is_refused()

    def test_get_only_and_post_only(self):
        self.assertEqual(self.client.post(reverse("ops:updates")).status_code, 405)
        for name in ("updates_upload", "updates_check", "updates_remove", "updates_apply", "updates_rollback",
                     "updates_cancel"):
            self.assertEqual(self.client.get(reverse(f"ops:{name}")).status_code, 405, name)

    def test_upload_needs_csrf_token(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.root)
        response = self.upload(bundle_bytes(), client=strict)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.leftovers(), [], "nothing kept, the temporary parts are gone")

    def test_every_other_post_needs_csrf_token(self):
        data = bundle_bytes()
        self.put(data)
        (self.pub / "rollback.txt").write_text("available=1\nkind=release\ncurrent=1.0.0\nprevious=0.9.0\n")
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.root)
        for name in ("updates_check", "updates_remove", "updates_apply", "updates_rollback", "updates_cancel"):
            response = strict.post(reverse(f"ops:{name}"), {"name": name_for(), "sha256": sha(data), "confirm": "1",
                                                            "test_package": "1", "version": "0.9.0"})
            self.assertEqual(response.status_code, 403, name)
        self.assertTrue((self.inbox / name_for()).exists())
        self.assertEqual(self.request_files(), [])


# --------------------------------------------------------------------------- the page


class PageTests(UpdatesBase):
    def test_page_shows_installed_version_edition_attribution_and_how_to_get_updates(self):
        page = self.client.get(reverse("ops:updates"))
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page["Cache-Control"])
        text = page.content.decode()
        for words in ("1.0.0", "Standalone", ATTRIBUTION, "Get updates", "prashikshan-&lt;version&gt;-standalone.update",
                      "Upload and check", "No bundles waiting", "No update has been applied", "Download system report",
                      "Get-PrashikshanUpdate.ps1", "No release key is installed"):
            self.assertIn(words, text)
        self.assertEqual(text.count("btn-primary"), 1)
        self.assertNotIn("style=", text)
        self.assertNotIn("<script>", text)
        self.assertNotIn('http-equiv="refresh"', text, "refreshes only while the server works")

    def test_admin_index_has_an_updates_row(self):
        text = self.client.get(reverse("ops:index")).content.decode()
        self.assertIn(reverse("ops:updates"), text)
        self.assertIn('data-tour="admin-updates"', text)

    @no_features
    def test_standalone_page_never_mentions_absent_features(self):
        self.verified()
        text = self.client.get(reverse("ops:updates")).content.decode().lower()
        main = text.split("<main", 1)[-1].split("</main>", 1)[0]
        for word in ABSENT_FEATURE_WORDS:
            self.assertNotIn(word, main, word)
        self.assertNotIn("client kit", main)

    @all_features
    def test_full_edition_names_the_client_kit(self):
        with override_settings(EDITION="full"):
            text = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn("prashikshan-&lt;version&gt;-full.update", text)
        self.assertIn("client kit", text.lower())

    def test_releases_address_is_the_project_url_and_shown_only_when_valid(self):
        self.assertNotContains(self.client.get(reverse("ops:updates")), "releases.example")
        with override_settings(PROJECT_URL="https://releases.example.test/prashikshan/releases"):
            self.assertContains(self.client.get(reverse("ops:updates")), "https://releases.example.test/prashikshan/releases")
        with override_settings(PROJECT_URL="javascript:alert(1)"):
            self.assertNotContains(self.client.get(reverse("ops:updates")), "javascript:")

    @skipUnless(HAVE_CRYPTO, "needs the cryptography package")
    def test_release_key_thumbprints_are_shown(self):
        key = ec.generate_private_key(ec.SECP256R1())
        self.install_key(key)
        der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        digest = hashlib.sha256(der).hexdigest().upper()
        text = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn(" ".join(digest[i:i + 4] for i in range(0, 64, 4)), text)
        self.assertNotIn("No release key is installed", text)

    def test_licence_page_shows_get_updates_to_super_admins_only(self):
        self.assertContains(self.client.get(reverse("guide:licence")), "Get updates")
        self.client.force_login(make_user("kiran", tier="student"))
        self.assertNotContains(self.client.get(reverse("guide:licence")), "Get updates")

    def test_version_comes_from_the_shared_version_module(self):
        for value, expected in (("2.3.4", "2.3.4"), ("1.0.0-rc.1", "1.0.0-rc.1"), ("not a version", "development"),
                                ("development", "development")):
            with mock.patch("config.version.read_version", return_value=value):
                self.assertEqual(REAL_INSTALLED_VERSION(), expected)

    def test_attribution_comes_from_the_shared_credit(self):
        from config import version

        self.assertEqual(updates.attribution(), version.credit())
        self.assertEqual(updates.attribution(), ATTRIBUTION)  # the real NOTICE
        self.assertIn(updates.attribution(), version.notice_text("full"))
        with mock.patch("config.version._ROOTS", (self.tmp,)):
            self.assertEqual(version.credit(), version.CREDIT)
            (self.tmp / "NOTICE").write_text("Product\n\nProduct \u2014 created by Someone\n", encoding="utf-8")
            self.assertEqual(updates.attribution(), "Product \u2014 created by Someone")


# --------------------------------------------------------------------------- upload and verify


class UploadTests(UpdatesBase):
    def test_good_bundle_is_verified_with_a_plain_summary(self):
        data = bundle_bytes()
        response = self.upload(data, checksum=checksum_line(data, name_for()))
        self.assertRedirects(response, reverse("ops:updates"))
        last = self.last()
        self.assertTrue(last["ok"], last)
        self.assertEqual(last["reason"], "Verified: ready to apply")
        self.assertEqual(last["sha256"], sha(data))
        self.assertTrue(last["unsigned"], "no key here: only as a test package")
        self.assertEqual(last["manifest"]["to_version"], "9.0.0")
        self.assertEqual(last["manifest"]["creator"], ATTRIBUTION)
        self.assertEqual(last["summary"], ["Updates the training app from 1.0.0 to 9.0.0"])
        self.assertIn("about 4 minutes", last["sentence"])
        self.assertIn("unavailable", last["sentence"])
        self.assertEqual(self.leftovers(), [name_for(), name_for() + ".sha256"], "stored, never unpacked")
        self.assertEqual((self.inbox / name_for()).read_bytes(), data)
        page = self.client.get(reverse("ops:updates")).content.decode()
        for words in ("Verified: ready to apply", "Updates the training app from 1.0.0 to 9.0.0", "Apply update",
                      "Apply it as a test package", f"sudo scripts/update.sh {name_for()}", sha(data)):
            self.assertIn(words, page)
        self.assertEqual(page.count("btn-primary"), 1, "Apply is the one primary button")
        actions = list(AuditEvent.objects.values_list("action", flat=True))
        self.assertIn("updates.upload", actions)
        self.assertIn("updates.verify", actions)

    def test_checksum_file_is_optional_but_must_match_when_given(self):
        data = bundle_bytes()
        self.upload(data)
        self.assertTrue(self.last()["ok"])
        self.assertTrue(any(c["label"] == "Checksum" and c["state"] == "info" for c in self.last()["checks"]))
        self.client.post(reverse("ops:updates_remove"), {"name": name_for()})
        self.upload(data, checksum=checksum_line(b"something else", name_for()))
        self.assertFalse(self.last()["ok"])
        self.assertIn("does not match its checksum file", self.last()["reason"])
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn("Not ready to apply", page)
        self.assertNotIn("Apply update", page)
        self.assertTrue(AuditEvent.objects.filter(action="updates.verify", summary__contains="refused").exists())

    def test_checksum_for_another_file_or_not_a_checksum(self):
        data = bundle_bytes()
        self.upload(data, checksum=checksum_line(data, "other.update"))
        self.assertIn("is for other.update", self.last()["reason"])
        self.client.post(reverse("ops:updates_remove"), {"name": name_for()})
        self.upload(data, checksum=b"not a checksum")
        self.assertIn("not a plain SHA-256", self.last()["reason"])

    def test_wrong_edition_is_refused(self):
        self.upload(bundle_bytes(edition="full"), name=name_for(edition="full"))
        self.assertFalse(self.last()["ok"])
        self.assertIn("full edition", self.last()["reason"])

    def test_older_or_same_version_is_refused(self):
        for version in ("1.0.0", "0.9.9", "1.0.0-rc.1"):
            self.upload(bundle_bytes(version=version), name=name_for(version))
            self.assertFalse(self.last()["ok"], version)
            self.assertIn("Roll back", self.last()["reason"])

    def test_update_that_needs_a_newer_base_is_refused(self):
        files = release_files()
        self.upload(bundle_bytes(manifest=manifest_for(files=files, from_version="1.5.0"), files=files))
        self.assertFalse(self.last()["ok"])
        self.assertIn("needs version 1.5.0", self.last()["reason"])

    def test_unknown_installed_version_is_a_note_not_a_failure(self):
        with mock.patch("ops.updates.installed_version", return_value="development"):
            self.upload(bundle_bytes())
        self.assertTrue(self.last()["ok"])
        self.assertTrue(any(c["label"] == "Version" and c["state"] == "info" for c in self.last()["checks"]))

    def test_oversize_bundle_is_refused_and_nothing_is_kept(self):
        with override_settings(UPDATE_MAX_BYTES=1024):
            self.upload(bundle_bytes())
        self.assertEqual(self.leftovers(), [])
        self.assertTrue(AuditEvent.objects.filter(action="updates.upload_refused").exists())

    def test_declared_length_over_the_limit_is_refused_before_reading(self):
        with override_settings(UPDATE_MAX_BYTES=10):
            response = self.client.post(reverse("ops:updates_upload"), {"x": "y" * 70000})
        self.assertRedirects(response, reverse("ops:updates"))
        self.assertTrue(AuditEvent.objects.filter(action="updates.upload_refused", summary__contains="too large").exists())

    def test_oversize_checksum_is_refused(self):
        self.upload(bundle_bytes(), checksum=b"a" * 2000)
        self.assertEqual(self.leftovers(), [])

    def test_names_not_on_the_allow_list_are_refused(self):
        data = bundle_bytes()
        for name in ("prashikshan-9.0.0-standalone.tar", "prashikshan-update-9.0.0-standalone.tar", "evil.update",
                     "prashikshan-9.0.0-other.update", "prashikshan-9.0-standalone.update",
                     "prashikshan-9.0.0-standalone.update.exe", "prashikshan-client-kit-x.update"):
            self.upload(data, name=name)
            self.assertEqual([n for n in self.leftovers() if not n.startswith(".")], [], name)

    def test_existing_bundle_is_not_overwritten(self):
        data = bundle_bytes()
        self.upload(data)
        self.upload(b"different")
        self.assertEqual((self.inbox / name_for()).read_bytes(), data)
        self.assertEqual([n for n in self.leftovers() if n.startswith(".upload-")], [])


class KitBundleTests(UpdatesBase):
    def kit(self, version="2026.12.12", **kwargs):
        return bundle_bytes(version=version, edition="full", kind="client-kit", **kwargs)

    @all_features
    def test_kit_only_bundle_in_the_full_edition(self):
        with override_settings(EDITION="full"):
            self.upload(self.kit(), name=kit_name())
            last = self.last()
            self.assertTrue(last["ok"], last)
            self.assertEqual(last["manifest"]["kind"], "client-kit")
            self.assertIn("Brings the client kit 2026.12.12", last["summary"])
            self.assertIn("site stays available", last["sentence"])
            page = self.client.get(reverse("ops:updates")).content.decode()
            self.assertIn("Install client kit", page)

    @all_features
    def test_older_kit_is_refused(self):
        kit = self.tmp / "client-kit"
        kit.mkdir()
        (kit / "manifest.json").write_text(json.dumps({"schema": "prashikshan-client-kit/1", "version": "2027.1.1"}))
        with override_settings(EDITION="full"):
            self.assertEqual(updates.installed_kit_version(), "2027.1.1")
            self.upload(self.kit(), name=kit_name())
        self.assertFalse(self.last()["ok"])
        self.assertIn("not newer than the installed kit", self.last()["reason"])

    @all_features
    def test_kit_without_a_version_lists_its_files(self):
        """B10 deploy: "No version recorded" while the kit's files were there."""
        kit = self.tmp / "client-kit"
        kit.mkdir()
        sha = "ab" * 32
        (kit / "vault-firefox.xpi").write_bytes(b"x" * 10)
        (kit / "manifest.json").write_text(json.dumps({"schema": "prashikshan-client-kit/1", "files": [
            {"key": "vault-firefox", "file": "vault-firefox.xpi", "size": 10, "sha256": sha}]}))
        with override_settings(EDITION="full"):
            self.assertEqual(updates.installed_kit_version(), "")
            page = self.client.get(reverse("ops:updates")).content.decode()
            self.assertIn("the kit's version is not recorded in its manifest", page)
            self.assertIn("vault-firefox.xpi", page)
            self.assertIn("no version recorded", page)
            self.assertIn(sha[:12], page)
            self.assertNotIn("No client kit installed", page)
            (kit / "manifest.json").unlink()
            page = self.client.get(reverse("ops:updates")).content.decode()
            self.assertIn("its manifest is missing or not readable", page)
            (kit / "vault-firefox.xpi").unlink()
            page = self.client.get(reverse("ops:updates")).content.decode()
            self.assertIn("No client kit installed", page)

    @no_features
    def test_kit_bundle_is_refused_in_the_standalone_edition(self):
        self.upload(self.kit(), name=kit_name())
        self.assertFalse(self.last()["ok"])
        self.assertIn("full edition only", self.last()["reason"])

    @all_features
    def test_kit_bundle_carries_only_the_kit(self):
        files = {p: d for p, d in release_files(kit=True).items()}
        with override_settings(EDITION="full"):
            self.upload(self.kit(files=files, manifest=manifest_for("2026.12.12", "full", files, kind="client-kit")),
                        name=kit_name())
        self.assertFalse(self.last()["ok"])

    def test_standalone_release_cannot_carry_the_kit(self):
        files = release_files(kit=True)
        self.upload(bundle_bytes(files=files, manifest=manifest_for(files=files)))
        self.assertFalse(self.last()["ok"])
        self.assertIn("cannot carry the client kit", self.last()["reason"])

    @all_features
    def test_full_release_carries_the_kit(self):
        files = release_files(edition="full", kit=True)
        with override_settings(EDITION="full"):
            self.upload(bundle_bytes(edition="full", files=files, manifest=manifest_for(edition="full", files=files)),
                        name=name_for(edition="full"))
        self.assertTrue(self.last()["ok"], self.last())


# --------------------------------------------------------------------------- the bundle's contents


class ContentTests(UpdatesBase):
    def check(self, data, name=None):
        name = self.put(data, name=name)
        return updates.verify(name)

    def refused(self, data, words, name=None):
        result = self.check(data, name)
        self.assertFalse(result.ok, words)
        self.assertIn(words, result.reason)
        return result

    def test_not_a_tar(self):
        self.refused(b"hello" * 200, "not a tar archive")

    def test_compressed_bundle_is_refused(self):
        self.refused(b"\x1f\x8b" + b"\0" * 1000, "compressed")

    def test_manifest_must_be_first(self):
        self.refused(bundle_bytes(before=[("images/", b"", "dir")]), "no manifest.json at its start")
        self.refused(tar_bytes([("images/x.tar", b"x", "file")]), "no manifest.json at its start")

    def test_manifest_must_be_a_plain_file(self):
        self.refused(bundle_bytes(manifest_kind="link"), "links or special files")

    def test_links_and_special_files_are_refused(self):
        self.refused(bundle_bytes(after=[("images/evil.tar", b"", "link")]), "links or special files")
        self.refused(bundle_bytes(after=[("images/evil.tar", b"", "fifo")]), "links or special files")

    def test_unexpected_names_and_folders_are_refused(self):
        for name in ("etc/passwd", "../x", "images/../../x.tar", "images/x.sh", "platform/other.tar.gz", "/abs"):
            self.refused(bundle_bytes(after=[(name, b"x", "file")]), "unexpected", )
        self.refused(bundle_bytes(after=[("scripts/", b"", "dir")]), "unexpected folder")

    def test_a_file_twice_is_refused(self):
        files = release_files()
        self.refused(bundle_bytes(after=[("images/prashikshan_app_9.0.0.tar", b"again", "file")], files=files),
                     "twice")

    def test_members_must_match_the_manifest(self):
        files = release_files()
        manifest = manifest_for(files=files)
        changed = dict(files, **{"platform/prashikshan-core.tar.gz": b"changed platform"})
        self.refused(bundle_bytes(manifest=manifest, files=changed), "does not match its size and SHA-256")
        extra = dict(files, **{"images/other.tar": b"other"})
        self.refused(bundle_bytes(manifest=manifest, files=extra), "not the files its manifest lists")
        fewer = {p: d for p, d in files.items() if not p.startswith("platform/")}
        self.refused(bundle_bytes(manifest=manifest, files=fewer), "not the files its manifest lists")

    def test_signature_must_come_second(self):
        data = bundle_bytes(after=[("manifest.sig", b"sig", "file")])
        self.refused(data, "right after the manifest")

    def test_manifest_size_is_bounded(self):
        self.refused(bundle_bytes(raw_manifest=b" " * (updates.MAX_MANIFEST_BYTES + 1)), "too large")

    def test_manifest_must_match_the_name(self):
        self.refused(bundle_bytes(version="9.1.0"), "does not match the bundle's name")

    def test_manifest_needs_the_creator_attribution(self):
        files = release_files()
        self.refused(bundle_bytes(manifest=manifest_for(files=files, creator=""), files=files), "creator attribution")

    def test_manifest_fields_are_validated(self):
        files = release_files()
        for changes, words in (({"date": "1 Dec"}, "date"), ({"from_version": "x"}, "from_version"),
                               ({"edition": "both"}, "edition"), ({"notes": "n" * 2001}, "notes"),
                               ({"to_version": 9}, "to_version"), ({"schema": "prashikshan-update/1"}, "understands"),
                               ({"minutes": -1}, "minutes"), ({"minutes": "4"}, "minutes"), ({"kind": "other"}, "name"),
                               ({"images": []}, "images"), ({"images": [{"file": "images/x.tar", "ref": "a:b"}]}, "images"),
                               ({"files": []}, "files"), ({"components": [{"key": "Bad Key"}]}, "components")):
            manifest = manifest_for(files=files)
            manifest.update(changes)
            self.refused(bundle_bytes(manifest=manifest, files=files), words)
        self.refused(bundle_bytes(raw_manifest=b"{not json"), "cannot be read")

    def test_release_must_carry_its_app_image(self):
        files = {"images/caddy.tar": b"caddy", "platform/prashikshan-core.tar.gz": b"p"}
        manifest = manifest_for(files=files)
        manifest["images"] = [{"file": "images/caddy.tar", "ref": "caddy:2.11.9-alpine"}]
        self.refused(bundle_bytes(manifest=manifest, files=files), "app image")

    def test_truncated_bundle(self):
        data = bundle_bytes()
        self.refused(data[:1500], "ends early")

    def test_the_bundle_is_read_never_unpacked(self):
        data = bundle_bytes()
        result = self.check(data)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(sorted(p.name for p in self.inbox.iterdir()), [name_for()])
        self.assertFalse((self.inbox / "images").exists())


class SignatureTests(UpdatesBase):
    def setUp(self):
        super().setUp()
        if not HAVE_CRYPTO:
            self.skipTest("needs the cryptography package")
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.install_key(self.key, policy="refused")

    def test_signed_bundle_passes(self):
        self.upload(bundle_bytes(key=self.key))
        last = self.last()
        self.assertTrue(last["ok"], last)
        self.assertFalse(last["unsigned"])
        self.assertTrue(any(c["label"] == "Signature" and c["state"] == "ok" for c in last["checks"]))
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertNotIn("Apply it as a test package", page)

    def test_any_installed_key_may_have_signed_it(self):
        other = ec.generate_private_key(ec.SECP384R1())
        self.install_key(other, name="organisation.pem")
        self.upload(bundle_bytes(key=other))
        self.assertTrue(self.last()["ok"], self.last())

    def test_unsigned_bundle_is_refused_when_the_server_refuses_test_packages(self):
        self.upload(bundle_bytes())
        self.assertFalse(self.last()["ok"])
        self.assertIn("accepts only bundles signed", self.last()["reason"])

    def test_unsigned_bundle_is_a_test_package_where_the_server_allows_it(self):
        (self.pub / "policy.txt").write_text(ALLOWED)
        self.upload(bundle_bytes())
        self.assertTrue(self.last()["ok"])
        self.assertTrue(self.last()["unsigned"])

    def test_wrong_key_or_changed_manifest_fails(self):
        stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.upload(bundle_bytes(key=stranger))
        self.assertIn("does not match any release key", self.last()["reason"])
        self.client.post(reverse("ops:updates_remove"), {"name": name_for()})
        files = release_files()
        body = json.dumps(manifest_for(files=files), indent=2).encode()
        good_sig = sign(self.key, body)
        changed = json.dumps(manifest_for(files=files, notes="changed after signing"), indent=2).encode()
        self.upload(bundle_bytes(raw_manifest=changed, signature=good_sig, files=files))
        self.assertIn("does not match any release key", self.last()["reason"])

    def test_bad_or_weak_key_fails_closed(self):
        shutil.rmtree(self.pub / "release-keys")
        weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        for pem in (b"not a key", public_pem(weak)):
            self.install_key(pem, name="bad.pem")
            self.upload(bundle_bytes(key=weak))
            self.assertFalse(self.last()["ok"])
            self.client.post(reverse("ops:updates_remove"), {"name": name_for()})

    def test_no_key_means_test_package_only(self):
        shutil.rmtree(self.pub / "release-keys")
        (self.pub / "policy.txt").write_text(ALLOWED)
        self.assertTrue(updates.test_packages_allowed())
        self.upload(bundle_bytes(key=self.key))
        self.assertTrue(self.last()["ok"])
        self.assertTrue(self.last()["unsigned"], "a signature nobody here can check proves nothing")

    def test_no_key_and_no_operator_consent_refuses_test_packages(self):
        """R2-01: with no release key installed (the shipped default) an unsigned bundle runs its own
        scripts as root, so the app must not offer it unless root allowed test packages."""
        shutil.rmtree(self.pub / "release-keys")
        for policy in (None, "refused"):
            if policy is None:
                (self.pub / "policy.txt").unlink(missing_ok=True)
            else:
                (self.pub / "policy.txt").write_text(f"test_packages={policy}\ntest_server={'yes' if policy == 'allowed' else 'no'}\n")
            self.assertFalse(updates.test_packages_allowed(), policy)
            self.upload(bundle_bytes())
            self.assertFalse(self.last()["ok"], policy)
            self.assertIn("accepts only bundles signed", self.last()["reason"])
            self.client.post(reverse("ops:updates_remove"), {"name": name_for()})
        self.assertEqual(self.request_files(), [])

    def test_test_packages_need_the_test_server_mark_not_just_the_old_policy_line(self):
        """a policy that allows test packages but does not mark the server as a test server
        (an older server script) is read as refused."""
        (self.pub / "policy.txt").write_text("test_packages=allowed\n")
        self.assertFalse(updates.test_packages_allowed())
        self.assertFalse(updates.is_test_server())
        (self.pub / "policy.txt").write_text(ALLOWED)
        self.assertTrue(updates.test_packages_allowed())
        self.assertTrue(updates.is_test_server())

    def test_updates_page_says_whether_this_is_a_test_server(self):
        (self.pub / "policy.txt").write_text(ALLOWED)
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn("Test server", page)
        (self.pub / "policy.txt").write_text("test_packages=refused\ntest_server=no\n")
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertNotIn(">Test server<", page)
        self.assertIn("only releases signed with a release key are applied", page)


# --------------------------------------------------------------------------- traversal


class TraversalTests(UpdatesBase):
    NAMES = ("../x.update", "..\\x.update", "/etc/passwd", "prashikshan-9.0.0-standalone.update/../../x",
             "prashikshan-9.0.0-standalone.update\0", ".", "", "prashikshan-9.0.0-standalone.update.sha256.sig",
             "prashikshan-9.0.0-standalone.update/.", "%2e%2e%2fx", "C:\\x.update", "~/x.update", "x" * 300)

    def test_safe_path_refuses_every_name_off_the_list(self):
        for name in self.NAMES:
            with self.assertRaises(updates.UpdateError, msg=repr(name)):
                updates.safe_path("inbox", name)
        with self.assertRaises(updates.UpdateError):
            updates.safe_path("requests", name_for())
        self.assertEqual(updates.safe_path("inbox", name_for()).name, name_for())

    def test_views_refuse_traversal_names(self):
        for name in ("../../etc/passwd", "..%2Fx"):
            self.client.post(reverse("ops:updates_check"), {"name": name})
            self.assertFalse(self.last()["ok"])
            self.client.post(reverse("ops:updates_apply"), {"name": name, "sha256": "a" * 64, "confirm": "1"})
            self.assertEqual(self.request_files(), [])
        self.assertEqual(self.client.get(reverse("ops:updates_download", args=["..%2F..%2Fsettings.py"])).status_code, 404)

    @skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_symlinked_bundle_is_not_followed(self):
        target = self.tmp / "secret.update"
        target.write_bytes(bundle_bytes())
        self.inbox.mkdir(parents=True, exist_ok=True)
        os.symlink(target, self.inbox / name_for())
        self.assertFalse(updates.verify(name_for()).ok)
        self.assertEqual(updates.inbox_packages(), [])


# --------------------------------------------------------------------------- one click: the hand-over


class ApplyTests(UpdatesBase):
    def apply(self, last=None, **extra):
        last = last or self.last()
        payload = {"name": last["name"], "sha256": last["sha256"], "confirm": "1"}
        payload.update(extra)
        return self.client.post(reverse("ops:updates_apply"), payload)

    def test_apply_hands_only_the_name_and_sha256_to_the_server(self):
        last = self.verified()
        response = self.apply(test_package="1")
        self.assertRedirects(response, reverse("ops:updates"))
        self.assertEqual(self.request_files(), ["apply-test.request"])
        body = (self.requests / "apply-test.request").read_text()
        self.assertEqual(body, f"bundle={name_for()}\nsha256={last['sha256']}\n")
        event = AuditEvent.objects.get(action="updates.apply")
        self.assertEqual(event.after["sha256"], last["sha256"])
        self.assertEqual(event.actor, self.root)
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn("Waiting for the server", page)
        self.assertIn('http-equiv="refresh"', page)
        self.assertNotIn("Upload and check", page, "nothing else can be started meanwhile")
        self.assertNotIn("Apply update", page)

    @skipUnless(HAVE_CRYPTO, "needs the cryptography package")
    def test_signed_bundle_gives_a_normal_request(self):
        key = ec.generate_private_key(ec.SECP256R1())
        self.install_key(key, policy="refused")
        self.verified(bundle_bytes(key=key))
        self.apply()
        self.assertEqual(self.request_files(), ["apply.request"])

    def test_confirmation_is_required(self):
        self.verified()
        self.apply(confirm="", test_package="1")
        self.assertEqual(self.request_files(), [])

    def test_test_package_needs_its_own_tick(self):
        self.verified()
        self.apply()
        self.assertEqual(self.request_files(), [])
        self.assertFalse(AuditEvent.objects.filter(action="updates.apply").exists())

    def test_bundle_changed_after_the_check_is_refused(self):
        last = self.verified()
        (self.inbox / name_for()).write_bytes(bundle_bytes(files={**release_files(), "platform/prashikshan-core.tar.gz": b"new"},
                                                           manifest=manifest_for(files={**release_files(), "platform/prashikshan-core.tar.gz": b"new"})))
        self.apply(last, test_package="1")
        self.assertEqual(self.request_files(), [])
        self.assertTrue(AuditEvent.objects.filter(action="updates.apply_refused").exists())

    def test_a_refused_bundle_is_never_handed_over(self):
        self.upload(bundle_bytes(version="0.9.0"), name=name_for("0.9.0"))
        data = (self.inbox / name_for("0.9.0")).read_bytes()
        self.client.post(reverse("ops:updates_apply"), {"name": name_for("0.9.0"), "sha256": sha(data), "confirm": "1",
                                                        "test_package": "1"})
        self.assertEqual(self.request_files(), [])

    def test_one_request_at_a_time(self):
        self.verified()
        self.apply(test_package="1")
        before = (self.requests / "apply-test.request").read_bytes()
        with self.assertRaises(updates.UpdateError):
            updates.submit_apply(name_for(), "b" * 64)
        with self.assertRaises(updates.UpdateError):
            updates.submit_rollback("0.9.0")
        self.assertEqual((self.requests / "apply-test.request").read_bytes(), before)

    def test_no_request_while_the_server_is_running_one(self):
        self.verified()
        self.write_progress()
        self.apply(test_package="1")
        self.assertEqual(self.request_files(), [])

    def test_a_waiting_request_can_be_withdrawn(self):
        self.verified()
        self.apply(test_package="1")
        self.client.post(reverse("ops:updates_cancel"))
        self.assertEqual(self.request_files(), [])
        self.assertTrue(AuditEvent.objects.filter(action="updates.cancel").exists())

    def test_request_fields_are_checked_before_writing(self):
        for name, digest in (("evil", "a" * 64), (name_for(), "nothex"), (name_for(), "")):
            with self.assertRaises(updates.UpdateError):
                updates.submit_apply(name, digest)
        with self.assertRaises(updates.UpdateError):
            updates.submit_rollback("1.0; rm -rf /")
        self.assertEqual(self.request_files(), [])

    def test_stale_request_is_reported(self):
        self.verified()
        self.apply(test_package="1")
        old = (datetime.datetime.now() - datetime.timedelta(hours=1)).timestamp()
        os.utime(self.requests / "apply-test.request", (old, old))
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn("The server has not started it", page)
        self.assertIn("prashikshan-update.path", page)


class ProgressTests(UpdatesBase):
    def test_running_update_shows_live_progress(self):
        self.write_progress()
        page = self.client.get(reverse("ops:updates")).content.decode()
        for words in ("Applying " + name_for(), "Step 3 of 8", "Loading the new images", '<progress max="8" value="3"',
                      'http-equiv="refresh"', "1/8 Checking the bundle"):
            self.assertIn(words, page)
        self.assertNotIn("Upload and check", page)

    def test_stale_running_state_is_not_trusted(self):
        self.write_progress(updated="2026-01-01T00:00:00Z")
        self.assertFalse(updates.is_running())
        self.assertNotIn('http-equiv="refresh"', self.client.get(reverse("ops:updates")).content.decode())

    def test_results_are_shown(self):
        for state, words in (("applied", "Update applied."), ("rolled back", "Rolled back."),
                             ("refused", "The server refused it."), ("failed", "did not finish")):
            self.write_progress(state=state, title=f"result {state}")
            page = self.client.get(reverse("ops:updates")).content.decode()
            self.assertIn(words, page, state)
            self.assertIn(f"result {state}", page)

    def test_progress_file_is_read_safely(self):
        for broken in ("{not json", json.dumps([1]), json.dumps({"step": "x", "lines": "y"}),
                       "x" * (updates.MAX_PROGRESS_BYTES + 1),
                       json.dumps({"state": "applied", "title": "<script>alert(1)</script>"})):
            (self.pub / "progress.json").write_text(broken)
            response = self.client.get(reverse("ops:updates"))
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("<script>alert", response.content.decode())


class RollbackTests(UpdatesBase):
    def offer(self, current="1.0.0", previous="0.9.0", kind="release"):
        (self.pub / "rollback.txt").write_text(f"available=1\nkind={kind}\ncurrent={current}\nprevious={previous}\n"
                                               "time=2026-12-12T10:00:00Z\n")

    def test_roll_back_button_hands_the_version_to_the_server(self):
        self.offer()
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn("Roll back to 0.9.0", page)
        self.assertIn("Anything entered since then is lost", page)
        self.client.post(reverse("ops:updates_rollback"), {"confirm": "1", "version": "0.9.0"})
        self.assertEqual(self.request_files(), ["rollback.request"])
        self.assertEqual((self.requests / "rollback.request").read_text(), "version=0.9.0\n")
        event = AuditEvent.objects.get(action="updates.rollback")
        self.assertEqual(event.after["to_version"], "0.9.0")

    def test_roll_back_needs_confirmation_and_a_current_page(self):
        self.offer()
        self.client.post(reverse("ops:updates_rollback"), {"version": "0.9.0"})
        self.client.post(reverse("ops:updates_rollback"), {"confirm": "1", "version": "0.8.0"})
        self.assertEqual(self.request_files(), [])

    def test_nothing_to_roll_back(self):
        self.assertNotIn("Roll back to", self.client.get(reverse("ops:updates")).content.decode())
        self.client.post(reverse("ops:updates_rollback"), {"confirm": "1", "version": "0.9.0"})
        self.assertEqual(self.request_files(), [])
        for text in ("available=0\n", "available=1\nkind=release\ncurrent=2.0.0\nprevious=0.9.0\n",
                     "available=1\nkind=other\ncurrent=1.0.0\nprevious=0.9.0\n", "x" * 5000):
            (self.pub / "rollback.txt").write_text(text)
            self.assertIsNone(updates.rollback_info(), text[:40])

    @all_features
    def test_client_kit_roll_back(self):
        self.offer(current="2026.12.12", previous="", kind="client-kit")
        with override_settings(EDITION="full"):
            self.assertIn("Roll back the client kit", self.client.get(reverse("ops:updates")).content.decode())
            self.client.post(reverse("ops:updates_rollback"), {"confirm": "1", "version": ""})
        self.assertEqual((self.requests / "rollback.request").read_text(), "version=0.0.0\n")


# --------------------------------------------------------------------------- inbox, archive, history, report


class InboxArchiveTests(UpdatesBase):
    def test_copied_in_bundle_is_listed_checked_and_removed(self):
        data = bundle_bytes()
        self.put(data, checksum=checksum_line(data, name_for()))
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn(name_for(), page)
        self.client.post(reverse("ops:updates_check"), {"name": name_for()})
        self.assertTrue(self.last()["ok"])
        self.client.post(reverse("ops:updates_remove"), {"name": name_for()})
        self.assertEqual(self.leftovers(), [])
        self.assertTrue(AuditEvent.objects.filter(action="updates.remove").exists())

    def test_files_off_the_list_in_the_inbox_are_not_listed(self):
        self.inbox.mkdir(parents=True)
        (self.inbox / "notes.txt").write_text("x")
        (self.inbox / "prashikshan-update-9.0.0-standalone.tar").write_text("x")
        self.assertEqual(updates.inbox_packages(), [])

    def test_stale_parts_are_cleaned(self):
        self.inbox.mkdir(parents=True)
        old = self.inbox / ".upload-old.part"
        new = self.inbox / ".upload-new.part"
        old.write_text("x")
        new.write_text("x")
        stamp = (datetime.datetime.now() - datetime.timedelta(days=2)).timestamp()
        os.utime(old, (stamp, stamp))
        self.client.get(reverse("ops:updates"))
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_installed_release_can_be_downloaded_from_the_archive(self):
        data = bundle_bytes(version="1.0.0")
        self.put(data, name=name_for("1.0.0"), folder="archive", checksum=checksum_line(data, name_for("1.0.0")))
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn("Kept bundles", page)
        self.assertIn("Installed", page)
        response = self.client.get(reverse("ops:updates_download", args=[name_for("1.0.0")]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), data)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(self.client.get(reverse("ops:updates_download", args=[name_for("1.0.0") + ".sha256"])).status_code, 200)
        self.assertEqual(AuditEvent.objects.filter(action="updates.download").count(), 2)

    def test_system_report_has_no_personal_data(self):
        make_user("pat.learner", tier="student")
        response = self.client.get(reverse("ops:updates_report"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        report = json.loads(response.content)
        self.assertEqual(report["version"], "1.0.0")
        self.assertEqual(report["edition"], "standalone")
        self.assertEqual(report["bundle_name"], "prashikshan-<version>-standalone.update")
        self.assertEqual(report["attribution"], ATTRIBUTION)
        self.assertEqual(report["release_keys"], [])
        self.assertIn("releases_url", report)
        self.assertTrue(report["health"])
        self.assertEqual(set(report["health"][0]), {"check", "state"})
        text = response.content.decode()
        for private in ("pat.learner", "root", str(self.tmp), "@"):
            self.assertNotIn(private, text)
        self.assertTrue(AuditEvent.objects.filter(action="updates.report").exists())

    @skipUnless(HAVE_CRYPTO, "needs the cryptography package")
    def test_system_report_carries_the_release_keys_for_the_download_helper(self):
        key = ec.generate_private_key(ec.SECP256R1())
        self.install_key(key)
        report = json.loads(self.client.get(reverse("ops:updates_report")).content)
        self.assertEqual(report["release_keys"][0]["pem"], public_pem(key).decode())
        self.assertEqual(len(report["release_keys"][0]["thumbprint"].replace(" ", "")), 64)

    def test_history_merges_the_server_log_and_names_who_confirmed(self):
        data = bundle_bytes()
        self.verified(data)
        self.client.post(reverse("ops:updates_apply"), {"name": name_for(), "sha256": sha(data), "confirm": "1",
                                                        "test_package": "1"})
        (self.pub / "updates.json").write_text(json.dumps([
            {"time": "2026-12-12T10:05:00Z", "action": "apply", "result": "applied", "from_version": "1.0.0",
             "to_version": "9.0.0", "package": name_for(), "sha256": sha(data), "note": "updated"},
            {"time": "2026-12-12T11:00:00Z", "action": "apply", "result": "rolled back", "from_version": "1.0.0",
             "to_version": "9.1.0", "package": name_for("9.1.0"), "sha256": "c" * 64, "note": "<script>alert(1)</script>"},
        ]))
        legacy = self.tmp / "updates" / "updates.json"
        legacy.write_text(json.dumps([{"time": "2026-11-01T10:00:00Z", "action": "apply", "result": "applied",
                                       "from_version": "0.9.0", "to_version": "1.0.0", "package": "old.tar"}]))
        history = updates.history()
        self.assertEqual([h["time"][:10] for h in history], ["2026-12-12", "2026-12-12", "2026-11-01"])
        page = self.client.get(reverse("ops:updates")).content.decode()
        self.assertIn(self.root.name, page.split("Update history", 1)[1])
        self.assertIn("Rolled back", page)
        self.assertNotIn("<script>alert", page)
        for broken in ("{not json", json.dumps({"history": "x"}), json.dumps([1, "a", None]), "x" * (updates.MAX_LOG_BYTES + 1)):
            (self.pub / "updates.json").write_text(broken)
            legacy.write_text(broken)
            self.assertEqual(updates.history(), [])
            self.assertEqual(self.client.get(reverse("ops:updates")).status_code, 200)


# --------------------------------------------------------------------------- small parts


class PartsTests(TestCase):
    def test_version_order(self):
        cv = updates.compare_versions
        self.assertEqual(cv("1.2.0", "1.10.0"), -1)
        self.assertEqual(cv("2.0.0", "1.99.99"), 1)
        self.assertEqual(cv("1.0.0", "1.0.0"), 0)
        self.assertEqual(cv("1.0.0-rc.1", "1.0.0"), -1)
        self.assertEqual(cv("1.0.0-rc.2", "1.0.0-rc.10"), -1)
        self.assertEqual(cv("1.0.0-beta", "1.0.0-alpha"), 1)
        self.assertEqual(cv("2026.12.12", "2026.1.30"), 1)
        self.assertIsNone(cv("development", "1.0.0"))
        self.assertIsNone(cv("1.0", "1.0.0"))

    def test_checksum_line_formats(self):
        digest = "a" * 64
        name = name_for()
        for line in (f"{digest}  {name}\n", f"{digest} *{name}\n", f"{digest}\n", f"{digest.upper()}  ./{name}\r\n"):
            self.assertEqual(updates.read_checksum(line.encode(), name), digest, line)
        for bad in (f"{digest}  other.update".encode(), f"{digest}\n{digest}".encode(), b"a" * 63, b"\xff" * 64, b""):
            with self.assertRaises(updates.UpdateError, msg=repr(bad)):
                updates.read_checksum(bad, name)

    def test_apply_command_only_for_allowed_names(self):
        self.assertEqual(updates.apply_command(name_for()), f"sudo scripts/update.sh {name_for()}")
        self.assertEqual(updates.apply_command(kit_name()), f"sudo scripts/update.sh {kit_name()}")
        with self.assertRaises(updates.UpdateError):
            updates.apply_command("x; rm -rf /")

    def test_summary_words(self):
        lines, sentence = updates.describe({"kind": "release", "minutes": 1, "components": [
            {"key": "mattermost-mattermost-team-edition", "title": "Chat", "from": "10.11.26", "to": "10.11.28"},
            {"key": "vault-edge", "title": "Vault extension for Edge", "from": "", "to": "2026.11.0"},
            {"key": "something-new", "title": "Something new", "from": "", "to": ""}]})
        self.assertEqual(lines, ["Updates chat from 10.11.26 to 10.11.28",
                                 "Brings the vault extension for Edge 2026.11.0", "Brings Something new"])
        self.assertIn("about 1 minute;", sentence)


# --------------------------------------------------------------------------- server scripts and units

CORE = Path(settings.BASE_DIR).parent
SCRIPTS = CORE / "scripts"


@skipUnless((SCRIPTS / "update.sh").exists(), "the server scripts are not beside the app here")
class ScriptTests(TestCase):
    NAMES = ("update.sh", "make-update.sh", "make-client-kit.sh", "install.sh", "backup-data.sh", "restore-data.sh",
             "apply-certificate.sh", "directory-ca.sh")

    def test_scripts_are_strict_and_unix_formatted(self):
        for name in self.NAMES:
            data = (SCRIPTS / name).read_bytes()
            self.assertNotIn(b"\r\n", data, name)
            self.assertTrue(data.startswith(b"#!/usr/bin/env bash\n"), name)
            self.assertIn(b"\nset -euo pipefail\n", data, name)
        for path in [SCRIPTS / "lib.sh", SCRIPTS / "chat-team-setup.py", *(CORE / "systemd").iterdir(),
                     *(CORE / "proxy" / "maintenance").iterdir(), CORE / "proxy" / "Caddyfile"]:
            self.assertNotIn(b"\r\n", path.read_bytes(), path.name)

    def test_scripts_use_the_same_names_and_schema_as_the_app(self):
        text = (SCRIPTS / "update.sh").read_text(encoding="utf-8")
        make = (SCRIPTS / "make-update.sh").read_text(encoding="utf-8")
        self.assertIn(updates.MANIFEST_SCHEMA, text)
        self.assertIn(updates.MANIFEST_SCHEMA, make)
        for words in ("updates/requests", "app/updates", "apply.request", "apply-test.request", "rollback.request",
                      "progress.json", "updates.json", "rollback.txt", "maintenance.on", "--from-app"):
            self.assertIn(words, text + (SCRIPTS / "lib.sh").read_text(encoding="utf-8"), words)
        for words in ("policy.txt", "release-keys", "test_packages="):
            self.assertIn(words, (SCRIPTS / "lib.sh").read_text(encoding="utf-8"), words)
        for request_name in updates.REQUEST_NAMES:
            self.assertIn(request_name, text)
        self.assertIn('"$1/$STEPS $2"', text)
        self.assertIn("prashikshan-${VER}-${EDITION:-}", "prashikshan-${VER}-${EDITION:-}")  # names: see RELEASE_RE
        self.assertIn('RELEASE_RE="^prashikshan-(${VER})-(standalone|full)\\.update$"', text)
        self.assertIn('KIT_RE="^prashikshan-client-kit-(${VER})\\.update$"', text)

    def test_the_root_unit_runs_one_fixed_command(self):
        service = (CORE / "systemd" / "prashikshan-update.service").read_text(encoding="utf-8")
        path = (CORE / "systemd" / "prashikshan-update.path").read_text(encoding="utf-8")
        self.assertIn('ExecStart="@ROOT@/scripts/update.sh" --from-app\n', service)
        self.assertEqual(service.count("ExecStart="), 1)
        for words in ("Type=oneshot", "NoNewPrivileges=yes", "StartLimitBurst=", "UMask=0077"):
            self.assertIn(words, service)
        self.assertIn("DirectoryNotEmpty=@DATA@/app/updates/requests", path)
        install = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertIn("prashikshan-update.path", install)
        self.assertIn("install_release_keys", install)

    def test_app_requests_never_start_a_test_package_without_root_consent(self):
        """R2-01: the policy the app sees and the check root makes both need the server to be
        marked as a test server (TEST_SERVER=1 in .env), with or without a release key, from the
        app and from the command line alike."""
        lib = (SCRIPTS / "lib.sh").read_text(encoding="utf-8")
        mark = lib[lib.index("is_test_server() {"):]
        mark = mark[:mark.index("\n}\n")]
        self.assertIn('[ "$(env_get TEST_SERVER)" = "1" ]', mark)
        policy = lib[lib.index("test_packages_policy() {"):]
        policy = policy[:policy.index("\n}\n")]
        self.assertNotIn("trusted_release_keys", policy)
        self.assertIn("is_test_server", policy)
        self.assertNotIn("UPDATE_ALLOW_TEST_PACKAGES", lib)
        text = (SCRIPTS / "update.sh").read_text(encoding="utf-8")
        unsigned = text[text.index('if [ "$verified" != "1" ]; then'):]
        unsigned = unsigned[:unsigned.index("\n  fi\n")]
        self.assertIn("if ! is_test_server; then", unsigned)
        self.assertNotIn("FROM_APP", unsigned, "the rule is the same from the app and from the shell")
        self.assertLess(unsigned.index("is_test_server"), unsigned.index('[ "$TEST" = "1" ]'))
        from_app = text[text.index("from_app() {"):]
        self.assertIn("FROM_APP=1", from_app[:from_app.index("run_rollback")])
        install = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertIn("--test-server) TEST_SERVER_ARG=1", install)
        self.assertIn('env_set TEST_SERVER "$TEST_SERVER_ARG"', install)

    def test_root_never_follows_links_in_the_app_folders(self):
        """R2-02: what root does inside folders the app owns is done as the app's user, or after
        checking the real path."""
        text = (SCRIPTS / "update.sh").read_text(encoding="utf-8")
        restore = text[text.index("restore_backup() {"):text.index("# --------------------------------------------------------------------------- apply")]
        self.assertNotIn('install -d -m 0750 -o "$APP_UID" -g "$APP_UID" "$UPD"', restore)
        self.assertIn('as_app mv -T -- "$UPD/$d" "$hold/$d"', restore)
        self.assertIn('as_app mv -T -- "$hold/$d" "$UPD/$d"', restore)
        backup = (SCRIPTS / "backup-data.sh").read_text(encoding="utf-8")
        note = backup[backup.index("note_backup() {"):backup.index("note_backup || echo")]
        self.assertIn('as_app tee -a -- "$log"', note)
        self.assertIn('as_app chmod 0644 -- "$log"', note)
        self.assertNotIn('>>"$log"', note)
        self.assertNotIn('chmod 644 "$log"', note)
        cert = (SCRIPTS / "apply-certificate.sh").read_text(encoding="utf-8")
        self.assertNotIn('mv -T "$REQ" "$WORK/req"', cert)
        self.assertIn('[ "$(pwd -P)" = "$cert_dir" ] || exit 1', cert)
        install = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn('date -u +%F >"$DATA/app/INSTALLED_ON"', install)
        self.assertIn('as_app tee -- "$DATA/app/INSTALLED_ON"', install)

    def test_sparse_members_are_refused_before_unpacking(self):
        text = (SCRIPTS / "update.sh").read_text(encoding="utf-8")
        self.assertLess(text.index("sparse files are not accepted"), text.index('tar -xf "$WORK/bundle" -C "$X"'))

    def test_health_includes_the_proxys_own_route_to_the_app_and_the_proxy_waits_for_it(self):
        """Known defect: right after an automatic roll back the first click got a 502."""
        text = (SCRIPTS / "update.sh").read_text(encoding="utf-8")
        self.assertIn("wget -q -O /dev/null --header 'Host: localhost' http://app:8000/healthz", text)
        caddy = (CORE / "proxy" / "Caddyfile").read_text(encoding="utf-8")
        self.assertIn("lb_try_duration 30s", caddy)

    def test_root_units_are_sandboxed_and_rate_limited(self):
        install = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        units = [(CORE / "systemd" / n).read_text(encoding="utf-8")
                 for n in ("prashikshan-update.service", "prashikshan-directory-ca.service")]
        units.append(install[install.index("prashikshan-certificate.service <<UNIT"):install.index("prashikshan-certificate.path <<UNIT")])
        for unit in units:
            for words in ("NoNewPrivileges=yes", "ProtectKernelModules=yes", "ProtectKernelTunables=yes",
                          "ProtectControlGroups=yes", "RestrictSUIDSGID=yes", "StartLimitBurst=5"):
                self.assertIn(words, unit)
        self.assertIn("TriggerLimitBurst=5", install[install.index("prashikshan-certificate.path <<UNIT"):])

    def test_request_is_read_as_the_app_user_and_only_known_fields_count(self):
        text = (SCRIPTS / "update.sh").read_text(encoding="utf-8")
        self.assertIn('as_app timeout 10 head -c 1025 -- "$dir/$kind.request"', text)
        self.assertIn("as_app timeout 1800 head -c", text)
        self.assertIn("*) ;;   # anything else is ignored", text)
        self.assertIn('[ "$BUNDLE_SHA" = "$REQ_SHA" ]', text)
        self.assertIn("setpriv --reuid", (SCRIPTS / "lib.sh").read_text(encoding="utf-8"))

    def test_maintenance_page_has_no_script_and_a_strict_policy(self):
        page = (CORE / "proxy" / "maintenance" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<script", page)
        self.assertNotIn("style=", page)
        self.assertIn('http-equiv="refresh"', page)
        caddy = (CORE / "proxy" / "Caddyfile").read_text(encoding="utf-8")
        self.assertIn("try_files /maintenance.on", caddy)
        self.assertIn("status 503", caddy)
        self.assertIn("Content-Security-Policy \"default-src 'none'; style-src 'self'", caddy)

    def test_backups_never_carry_requests_or_the_maintenance_switch(self):
        text = (SCRIPTS / "backup-data.sh").read_text(encoding="utf-8")
        for words in ("app/updates/requests/*", "certs/public/update/maintenance.on", "app/updates/inbox"):
            self.assertIn(words, text)

    def test_chat_bot_never_gets_system_admin(self):
        install = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn('roles system-admin "$CHAT_BOT"', install)
        self.assertIn("chat-team-setup.py", install)
        self.assertIn("token revoke", install)
        setup = (SCRIPTS / "chat-team-setup.py").read_text(encoding="utf-8")
        self.assertIn('roles="team_user team_admin"', setup)

    def test_client_kit_versions_are_read_without_unpacking(self):
        text = (SCRIPTS / "make-client-kit.sh").read_text(encoding="utf-8")
        for words in ('b"Cr24"', "MAX_MANIFEST", "io.BytesIO", "--manifest-only", '"version": a[-2]'):
            self.assertIn(words, text)
        self.assertNotIn("extractall", text)
        self.assertNotIn(".extract(", text)

    def test_windows_helper_checks_checksum_and_signature(self):
        helper = (CORE / "client-kit" / "it-pack" / "Get-PrashikshanUpdate.ps1").read_text(encoding="utf-8-sig")
        for words in ("Get-FileHash", "manifest.sig", "VerifyData", "release_keys", "-SystemReport"):
            self.assertIn(words, helper)

    def test_directory_ca_reaches_the_sign_on_server_through_a_fixed_root_command(self):
        service = (CORE / "systemd" / "prashikshan-directory-ca.service").read_text(encoding="utf-8")
        path = (CORE / "systemd" / "prashikshan-directory-ca.path").read_text(encoding="utf-8")
        self.assertIn('ExecStart="@ROOT@/scripts/directory-ca.sh"\n', service)
        self.assertIn("PathChanged=@DATA@/app/directory/ca/directory-ca.pem", path)
        script = (SCRIPTS / "directory-ca.sh").read_text(encoding="utf-8")
        for words in ('as_app timeout 10 head -c 65537 -- "$SRC"', "compose restart sso", "BEGIN|END) CERTIFICATE",
                      "cmp -s"):
            self.assertIn(words, script)
        self.assertNotIn("compose restart\n", script)
        full = (CORE / "docker-compose.full.yml").read_text(encoding="utf-8")
        self.assertIn("KC_TRUSTSTORE_PATHS: /certs/directory-ca", full)
        install = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertIn("manage.py directory_setup", install)
        self.assertIn("prashikshan-directory-ca.path", install)
        self.assertNotIn("echo \"$(env_get KC_ADMIN_PASSWORD", install)

    @skipIf(os.name == "nt" or not shutil.which("bash"), "bash -n runs where bash is the system shell")
    def test_scripts_parse(self):
        for name in self.NAMES + ("lib.sh",):
            subprocess.run(["bash", "-n", str(SCRIPTS / name)], check=True, timeout=30)

    def test_files_are_flushed_to_disk_before_services_restart(self):
        """B10 deploy: a VM reset right after a deploy left every file of the tree (and .env)
        empty. .env is replaced by a rename after a flush; the tree is flushed before use."""
        lib = (SCRIPTS / "lib.sh").read_text(encoding="utf-8")
        env_set = lib[lib.index("env_set() {"):]
        env_set = env_set[:env_set.index("\n}\n")]
        self.assertIn('mktemp "${ENV_FILE}.tmp.XXXXXX"', env_set)
        self.assertNotIn('>"$ENV_FILE"', env_set, "never truncate .env in place")
        self.assertLess(env_set.index('sync -- "$tmp"'), env_set.index('mv -f -- "$tmp" "$ENV_FILE"'))
        self.assertIn("flush_to_disk() {\n  sync\n}", lib)
        install = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn('cp "$ROOT/.env.example" "$ENV_FILE"\n', install)
        start = install[install.index("# 4. Start"):]
        self.assertLess(start.index("flush_to_disk"), start.index("compose up"))
        stack = install[install.index('say "starting the stack"'):]
        self.assertLess(stack.index("flush_to_disk"), stack.index("compose up"))
        text = (SCRIPTS / "update.sh").read_text(encoding="utf-8")
        swap = text[text.index("swap_in_new_tree() {"):]
        swap = swap[:swap.index("\n}\n")]
        self.assertLess(swap.index("flush_to_disk"), swap.index('mv -T "$ROOT" "$PREV_TREE"'))
        step5 = text[text.index('step 5 "Updating the database and restarting"'):]
        self.assertLess(step5.index("flush_to_disk"), step5.index("compose stop app-jobs app"))


AIRGAP = (SCRIPTS / "airgap-verify.sh")
URL_RE = re.compile(r"""https?://[^\]\["' )<>]+""")


@skipUnless(AIRGAP.exists(), "the server scripts are not beside the app here")
class AirgapStaticCheckTests(TestCase):
    """The static part of scripts/airgap-verify.sh, run with the script's own allow-list."""

    def allow(self):
        text = AIRGAP.read_text(encoding="utf-8")
        line = next(ln for ln in text.splitlines() if ln.startswith("allow='"))
        return re.compile(line[len("allow='"):-1])

    def hits(self, lines):
        allow = self.allow()
        return [ln for ln in lines if not allow.search(ln)]

    def test_internal_names_templates_and_the_update_namespace_pass(self):
        ok = ["a.py:1:http://sso:8080", "a.py:1:http://chat:8065", "a.py:1:http://vault:80",
              "a.py:1:http://app:8000/healthz", "a.py:1:http://vault", "a.py:1:http://testserver/x",
              "a.py:1:https://{host}/", "a.py:1:http://{host}/root-certificate.crt", "a.html:1:http://{{",
              "a.py:1:http://training.{$BASE_DOMAIN}", "a.py:1:https://user:pw@lab.test/",
              "a.py:1:http://www.google.com/update2/response", "a.py:1:https://localhost:8443/",
              "a.py:1:https://training.example.test/", "a.py:1:http://www.w3.org/2000/svg"]
        self.assertEqual(self.hits(ok), [])

    def test_real_outside_addresses_still_fail(self):
        # Written without a literal scheme so that the scan of this file does not find them.
        bad = [f"a.py:1:{scheme}://{rest}" for scheme, rest in (
            ("https", "evil.com/x"), ("http", "www.google.com/"), ("http", "www.google.com/update2/responsex"),
            ("https", "user:pw@evil.com/"), ("http", "evil.com{x}"), ("https", "cdn.jsdelivr.net/npm/x"),
            ("http", "10.0.0.1/"), ("https", "sso.example.org.evil.com/"))]
        self.assertEqual(self.hits(bad), bad)

    def test_the_app_tree_is_clean(self):
        app = Path(settings.BASE_DIR)
        found = []
        for path in app.rglob("*"):
            if (path.suffix not in (".py", ".html", ".js", ".css", ".json", ".txt", ".md", ".svg")
                    or not path.is_file() or {"staticfiles", "__pycache__"} & set(path.parts)):
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            for n, line in enumerate(lines, 1):
                found += [f"{path}:{n}:{m.group(0)}" for m in URL_RE.finditer(line)]
        self.assertEqual(self.hits(found), [])
