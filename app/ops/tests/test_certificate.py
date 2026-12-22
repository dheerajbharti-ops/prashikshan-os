"""Admin -> Certificate: the three choices, the checks of an upload, the hand-over to the server,
the Health reminders and the public pages. Certificates are made here with throwaway keys."""
import datetime
import os
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import AuditEvent
from accounts.testing import make_user
from ops import certificate as cert

CORE = Path(__file__).resolve().parents[3]
NOW = datetime.datetime.now(datetime.timezone.utc)


def _key():
    return ec.generate_private_key(ec.SECP256R1())


def make_ca(name="Test Root CA", days=3650):
    key = _key()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    c = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
         .serial_number(x509.random_serial_number())
         .not_valid_before(NOW - datetime.timedelta(days=1)).not_valid_after(NOW + datetime.timedelta(days=days))
         .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
         .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
         .add_extension(ski, critical=False)
         .sign(key, hashes.SHA256()))
    return c, key


def make_leaf(ca, ca_key, names, days=200, start_days=-1, key=None, eku=(ExtendedKeyUsageOID.SERVER_AUTH,), is_ca=False):
    key = key or _key()
    builder = (x509.CertificateBuilder()
               .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0] if names else "x")]))
               .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(NOW + datetime.timedelta(days=start_days))
               .not_valid_after(NOW + datetime.timedelta(days=days))
               .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False))
    if names:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False)
    if eku:
        builder = builder.add_extension(x509.ExtendedKeyUsage(list(eku)), critical=False)
    builder = builder.add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
    return builder.sign(ca_key, hashes.SHA256()), key


def pem(c):
    return c.public_bytes(serialization.Encoding.PEM)


def key_pem(k, password=None):
    enc = serialization.BestAvailableEncryption(password) if password else serialization.NoEncryption()
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc)


def up(name, data):
    return SimpleUploadedFile(name, data)


STANDALONE_NAMES = ["training.example.test"]
FULL_NAMES = ["training.example.test", "sso.example.test", "chat.example.test", "vault.example.test"]


class CertTestBase(TestCase):
    edition = "standalone"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.public = self.tmp / "certs-public"
        self.public.mkdir()
        env = mock.patch.dict(os.environ, {"BASE_DOMAIN": "example.test", "CERTIFICATE_PUBLIC_DIR": str(self.public)})
        env.start()
        self.addCleanup(env.stop)
        over = override_settings(DATA_DIR=self.tmp, EDITION=self.edition)
        over.enable()
        self.addCleanup(over.disable)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ca, self.ca_key = make_ca()

    def write_status(self, **values):
        (self.public / "status.txt").write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


class PrepareStandaloneTests(CertTestBase):
    def test_good_pem_pair_with_ca(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        p = cert.prepare(cert_file=up("c.pem", pem(leaf)), key_file=up("k.pem", key_pem(key)), ca_file=up("ca.pem", pem(self.ca)))
        self.assertEqual(p.leaf, leaf)
        self.assertEqual(p.cas, [self.ca])
        self.assertIn(b"BEGIN PRIVATE KEY", p.key_pem())
        self.assertTrue(any(c[0] == "Chain" and c[1] == "ok" for c in p.checks))

    def test_chain_order_fixed_and_root_split_off(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        p = cert.prepare(cert_file=up("c.pem", pem(self.ca) + pem(leaf)), key_file=up("k.pem", key_pem(key)))
        self.assertEqual(p.chain, [leaf])
        self.assertEqual(p.cas, [self.ca])

    def test_without_ca_is_allowed_in_standalone_with_a_note(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        p = cert.prepare(cert_file=up("c.pem", pem(leaf)), key_file=up("k.pem", key_pem(key)))
        self.assertTrue(any(c[0] == "Chain" and c[1] == "warn" for c in p.checks))

    def test_wildcard_covers(self):
        leaf, key = make_leaf(self.ca, self.ca_key, ["*.example.test"])
        cert.prepare(cert_file=up("c.pem", pem(leaf)), key_file=up("k.pem", key_pem(key)))
        self.assertFalse(cert.covers(["*.example.test"], "a.b.example.test"))
        self.assertFalse(cert.covers(["*.example.test"], "example.test"))

    def assertRefused(self, words, **files):
        with self.assertRaises(cert.CertificateError) as ctx:
            cert.prepare(**files)
        self.assertIn(words, str(ctx.exception))

    def test_missing_name(self):
        leaf, key = make_leaf(self.ca, self.ca_key, ["other.example.test"])
        self.assertRefused("does not cover training.example.test", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))

    def test_no_san(self):
        leaf, key = make_leaf(self.ca, self.ca_key, [])
        self.assertRefused("no DNS names", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))

    def test_key_mismatch(self):
        leaf, _ = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        self.assertRefused("does not belong", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(_key())))

    def test_expired_and_not_yet_valid(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES, days=-1, start_days=-10)
        self.assertRefused("expired", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES, days=100, start_days=2)
        self.assertRefused("not valid yet", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))

    def test_expiring_soon_is_accepted_with_warning(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES, days=20)
        p = cert.prepare(cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))
        self.assertTrue(p.warnings)

    def test_client_only_and_ca_certificates_refused(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES, eku=(ExtendedKeyUsageOID.CLIENT_AUTH,))
        self.assertRefused("not made for web servers", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES, is_ca=True)
        self.assertRefused("CA certificate", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))

    def test_weak_rsa_refused(self):
        weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES, key=weak)
        self.assertRefused("2048", cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))

    def test_protected_key(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        protected = key_pem(key, b"s3cret-pass")
        self.assertRefused("type it", cert_file=up("c", pem(leaf)), key_file=up("k", protected))
        self.assertRefused("password is wrong", cert_file=up("c", pem(leaf)), key_file=up("k", protected), password="nope")
        cert.prepare(cert_file=up("c", pem(leaf)), key_file=up("k", protected), password="s3cret-pass")

    def test_pfx(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        blob = pkcs12.serialize_key_and_certificates(b"x", key, leaf, [self.ca],
                                                     serialization.BestAvailableEncryption(b"pfx-pass"))
        p = cert.prepare(pfx_file=up("a.pfx", blob), password="pfx-pass")
        self.assertEqual(p.leaf, leaf)
        self.assertEqual(p.cas, [self.ca])
        self.assertRefused(".pfx file could not be opened", pfx_file=up("a.pfx", blob), password="wrong")
        self.assertRefused("either a .pfx", pfx_file=up("a.pfx", blob), cert_file=up("c", pem(leaf)))

    def test_size_and_garbage(self):
        self.assertRefused("larger than", cert_file=up("c", b"x" * (cert.MAX_FILE_BYTES + 1)), key_file=up("k", b"y"))
        self.assertRefused("holds no certificate", cert_file=up("c", b"hello"), key_file=up("k", b"y"))
        leaf, _ = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        self.assertRefused("not a PEM private key", cert_file=up("c", pem(leaf)), key_file=up("k", b"nothing"))


class PrepareFullTests(CertTestBase):
    edition = "full"

    def test_full_needs_all_four_names(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        with self.assertRaises(cert.CertificateError) as ctx:
            cert.prepare(cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)), ca_file=up("ca", pem(self.ca)))
        self.assertIn("sso.example.test", str(ctx.exception))

    def test_full_needs_the_root_ca(self):
        leaf, key = make_leaf(self.ca, self.ca_key, FULL_NAMES)
        with self.assertRaises(cert.CertificateError) as ctx:
            cert.prepare(cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)))
        self.assertIn("root CA", str(ctx.exception))
        p = cert.prepare(cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)), ca_file=up("ca", pem(self.ca)))
        self.assertEqual(len(p.chain), 1)

    def test_wrong_ca_refused(self):
        leaf, key = make_leaf(self.ca, self.ca_key, FULL_NAMES)
        other, _ = make_ca("Another CA")
        with self.assertRaises(cert.CertificateError) as ctx:
            cert.prepare(cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)), ca_file=up("ca", pem(other)))
        self.assertIn("does not verify", str(ctx.exception))

    def test_plain_http_refused(self):
        user = make_user("root-admin", tier="super_admin")
        with self.assertRaises(cert.CertificateError) as ctx:
            cert.submit("http", user, confirm_plain_http=True)
        self.assertIn("full edition", str(ctx.exception))
        self.assertFalse(cert.request_dir().exists())


class HandOverTests(CertTestBase):
    def setUp(self):
        super().setUp()
        self.user = make_user("cert-admin", tier="super_admin")

    def test_organisation_request_files(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        p = cert.prepare(cert_file=up("c", pem(leaf)), key_file=up("k", key_pem(key)), ca_file=up("ca", pem(self.ca)))
        rid = cert.submit("organisation", self.user, prepared=p)
        folder = cert.request_dir()
        self.assertEqual(sorted(x.name for x in folder.iterdir()), ["ca.pem", "fullchain.pem", "privkey.pem", "request.txt"])
        text = (folder / "request.txt").read_text()
        self.assertIn(f"id={rid}", text)
        self.assertIn("mode=organisation", text)
        self.assertIn("by=cert-admin", text)
        if os.name == "posix":
            self.assertEqual((folder / "privkey.pem").stat().st_mode & 0o777, 0o600)
        self.assertEqual(cert.pending()["id"], rid)
        with self.assertRaises(cert.CertificateError):
            cert.submit("builtin", self.user)
        self.assertTrue(cert.cancel())
        self.assertFalse(folder.exists())
        self.assertIsNone(cert.pending())

    def test_plain_http_needs_the_tick(self):
        with self.assertRaises(cert.CertificateError):
            cert.submit("http", self.user)
        cert.submit("http", self.user, confirm_plain_http=True)
        self.assertIn("confirm_plain_http=1", (cert.request_dir() / "request.txt").read_text())

    def test_stale_parts_cleaned(self):
        part = cert.work_dir() / "request.abc"
        part.mkdir(parents=True)
        (part / "privkey.pem").write_bytes(b"secret")
        cert.clean_stale_parts()
        self.assertFalse(part.exists())


class StatusAndHealthTests(CertTestBase):
    def put_in_use(self, days):
        leaf, _ = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES, days=days)
        (self.public / "in-use.pem").write_bytes(pem(leaf))

    def test_reminders_at_30_and_7_days(self):
        self.write_status(mode="organisation")
        for days, state in ((100, "ok"), (25, "warn"), (5, "problem")):
            self.put_in_use(days)
            card = cert.health()
            self.assertEqual(card["state"], state, days)
        self.assertIn("upload it", cert.health()["detail"])

    def test_builtin_reports_the_root(self):
        self.write_status(mode="builtin")
        (self.public / "in-use.pem").write_bytes(pem(self.ca))
        (self.public / "root.crt").write_bytes(pem(self.ca))
        card = cert.health()
        self.assertEqual(card["state"], "ok")
        self.assertIn("renew by themselves", card["detail"])
        root = cert.root_info()
        self.assertEqual(len(root.sha1), 40)

    def test_unknown_and_plain_http_and_failed(self):
        self.assertEqual(cert.health()["state"], "off")
        self.write_status(mode="http")
        self.assertIn("plain HTTP", cert.health()["title"])
        self.write_status(mode="builtin", last_id="a" * 32, last_result="failed", last_message="the proxy did not serve it",
                          last_time="2026-12-12T10:00:00Z")
        at = datetime.datetime(2026, 12, 12, 12, 0, tzinfo=datetime.timezone.utc)
        self.assertIn("not applied", cert.health(now=at)["title"])
        # a day later the card goes back to the certificate in use (the page still shows the refusal)
        self.assertNotIn("not applied", cert.health(now=at + datetime.timedelta(days=1))["title"])

    def test_stale_pending_request(self):
        user = make_user("cert-admin2", tier="super_admin")
        cert.submit("builtin", user)
        later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=30)
        card = cert.health(now=later)
        self.assertIn("waiting", card["title"])
        self.assertIn("apply-certificate.sh --from-app", card["detail"])


class ViewTests(CertTestBase):
    def setUp(self):
        super().setUp()
        self.admin = make_user("cert-boss", tier="super_admin")
        self.staff = make_user("cert-teacher", tier="instructor")
        self.client.force_login(self.admin)

    def test_access(self):
        url = reverse("ops:certificate")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(reverse("ops:certificate_builtin")).status_code, 403)
        self.assertEqual(self.client.get(reverse("ops:certificate_it_note")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_upload_hands_over_and_audits_without_key(self):
        leaf, key = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        response = self.client.post(reverse("ops:certificate_organisation"), {
            "certificate": up("c.pem", pem(leaf)), "key": up("k.pem", key_pem(key)), "ca": up("ca.pem", pem(self.ca))})
        self.assertRedirects(response, reverse("ops:certificate"))
        self.assertTrue((cert.request_dir() / "privkey.pem").exists())
        event = AuditEvent.objects.get(action="certificate.request")
        self.assertEqual(event.after["mode"], "organisation")
        self.assertNotIn("PRIVATE", str(event.after))
        page = self.client.get(reverse("ops:certificate")).content.decode()
        self.assertIn("A change is waiting for the server", page)
        self.client.post(reverse("ops:certificate_cancel"))
        self.assertFalse(cert.request_dir().exists())
        self.assertTrue(AuditEvent.objects.filter(action="certificate.cancel").exists())

    def test_bad_upload_refused_with_reason(self):
        leaf, _ = make_leaf(self.ca, self.ca_key, STANDALONE_NAMES)
        response = self.client.post(reverse("ops:certificate_organisation"), {
            "certificate": up("c.pem", pem(leaf)), "key": up("k.pem", key_pem(_key()))}, follow=True)
        self.assertContains(response, "does not belong")
        self.assertFalse(cert.request_dir().exists())
        self.assertTrue(AuditEvent.objects.filter(action="certificate.refused").exists())

    def test_secret_form_fields_are_hidden_from_error_reports(self):
        """R2-10: the .pfx password (and the directory and lab passwords) never reach an error report."""
        response = self.client.post(reverse("ops:certificate_organisation"), {"password": "pfx-secret"})
        self.assertEqual(response.wsgi_request.sensitive_post_parameters, ("password",))
        import inspect

        from capacity import batch_views
        from directory import views as directory_views

        for module, name, marker in ((batch_views, "onboarding_lab", "@sensitive_post_parameters()"),
                                     (directory_views, "step", '@sensitive_post_parameters("password")')):
            source = inspect.getsource(module)
            head = source[:source.index(f"def {name}(")].rsplit("\n\n", 1)[-1]
            self.assertIn(marker, head, name)

    def test_builtin_and_result_audited_once(self):
        self.client.post(reverse("ops:certificate_builtin"))
        rid = cert.pending()["id"]
        shutil.rmtree(cert.request_dir())  # the server took it
        self.write_status(mode="builtin", last_id=rid, last_result="ok", last_mode="builtin", last_by="cert-boss",
                          last_message="built-in certificate in use", last_time="2026-12-12T10:00:00Z")
        page = self.client.get(reverse("ops:certificate")).content.decode()
        self.assertIn("built-in certificate in use", page)
        self.client.get(reverse("ops:certificate"))
        self.assertEqual(AuditEvent.objects.filter(action="certificate.result").count(), 1)

    def test_plain_http_choice(self):
        page = self.client.get(reverse("ops:certificate")).content.decode()
        self.assertIn("Turn off HTTPS", page)
        self.client.post(reverse("ops:certificate_plain_http"))  # no tick
        self.assertFalse(cert.request_dir().exists())
        self.client.post(reverse("ops:certificate_plain_http"), {"confirm": "1"})
        self.assertEqual(cert.pending()["mode"], "http")

    def test_plain_http_refused_in_full(self):
        with override_settings(EDITION="full"):
            page = self.client.get(reverse("ops:certificate")).content.decode()
            self.assertNotIn("Turn off HTTPS", page)
            self.assertIn("need HTTPS", page)
            self.client.post(reverse("ops:certificate_plain_http"), {"confirm": "1"})
        self.assertFalse(cert.request_dir().exists())
        self.assertTrue(AuditEvent.objects.filter(action="certificate.refused").exists())

    def cli_refusal(self, hours_ago=2, **extra):
        at = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago))
        values = dict(mode="builtin", edition="full", last_id="cli", last_result="refused", last_mode="http",
                      last_by="root", last_message="plain HTTP is not offered in the full edition",
                      last_time=at.strftime("%Y-%m-%dT%H:%M:%SZ"))
        values.update(extra)
        self.write_status(**values)
        (self.public / "in-use.pem").write_bytes(pem(self.ca))
        return values

    def test_a_refused_command_line_test_is_named_and_can_be_marked_seen(self):
        """Run-through R2: a refused plain-HTTP test run on the server's command line kept Health on
        "last change not applied" with nothing to do about it. It now says where it came from, and a
        Super Admin marks it as seen; the page keeps showing it, nothing on the server changes."""
        values = self.cli_refusal()
        card = cert.health()
        self.assertEqual((card["state"], card["title"]), ("warn", "Certificate: last change not applied"))
        self.assertIn("asked on the server's command line by root", card["detail"])
        self.assertIn("did not change", card["detail"])
        self.assertIn("Mark as seen", card["detail"])
        page = self.client.get(reverse("ops:certificate")).content.decode()
        self.assertIn("This came from the server's command line, not from this page.", page)
        self.assertIn("Mark as seen", page)
        key = f"cli {values['last_time']}"
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(reverse("ops:certificate_seen"), {"key": key}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("ops:certificate_seen")).status_code, 405)
        self.client.post(reverse("ops:certificate_seen"), {"key": "cli 2000-01-01T00:00:00Z"})
        self.assertFalse(AuditEvent.objects.filter(action="certificate.seen").exists(), "a stale page marks nothing")
        response = self.client.post(reverse("ops:certificate_seen"), {"key": key}, follow=True)
        self.assertContains(response, "Marked as seen")
        event = AuditEvent.objects.get(action="certificate.seen")
        self.assertEqual((event.actor, event.after["result"], event.after["request_id"]), (self.admin, "refused", "cli"))
        card = cert.health()
        self.assertEqual(card["title"], "Certificate: built-in")
        page = self.client.get(reverse("ops:certificate")).content.decode()
        self.assertIn("refused by the server", page, "the outcome stays on the page")
        self.assertIn("Marked as seen by", page)
        self.assertNotIn('action="' + reverse("ops:certificate_seen"), page)
        self.client.post(reverse("ops:certificate_seen"), {"key": key})
        self.assertEqual(AuditEvent.objects.filter(action="certificate.seen").count(), 1)
        self.assertIn("built-in", self.client.get(reverse("ops:health")).content.decode())
        # A later refusal is a new outcome: it shows again.
        self.cli_refusal(hours_ago=1)
        self.assertEqual(cert.health()["title"], "Certificate: last change not applied")

    def test_a_refusal_of_a_change_made_here_names_who_asked_and_nothing_to_mark_when_ok(self):
        self.cli_refusal(last_id="b" * 32, last_by="cert-boss")
        self.assertIn("asked in Admin -> Certificate by cert-boss", cert.health()["detail"])
        self.write_status(mode="builtin", last_id="c" * 32, last_result="ok", last_mode="builtin",
                          last_message="built-in certificate in use", last_time="2026-12-12T10:00:00Z")
        response = self.client.post(reverse("ops:certificate_seen"), {"key": "x"}, follow=True)
        self.assertContains(response, "There is no refused or failed change to mark.")
        self.assertFalse(AuditEvent.objects.filter(action="certificate.seen").exists())

    def test_root_download_trust_guide_and_it_note(self):
        self.assertEqual(self.client.get(reverse("ops:certificate_root")).status_code, 404)
        (self.public / "root.crt").write_bytes(pem(self.ca))
        self.client.force_login(self.staff)
        response = self.client.get(reverse("ops:certificate_root"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"BEGIN CERTIFICATE", response.content)
        self.assertIn("attachment", response["Content-Disposition"])
        guide = self.client.get(reverse("ops:certificate_trust"))
        self.assertContains(guide, cert.root_info().sha1)
        self.assertContains(guide, "security.enterprise_roots.enabled")
        self.client.force_login(self.admin)
        note = self.client.get(reverse("ops:certificate_it_note")).content.decode()
        self.assertIn("Trusted Root Certification Authorities", note)
        self.assertIn("ImportEnterpriseRoots", note)
        self.assertIn(cert.root_info().sha1, note)

    def test_health_shows_certificate_card(self):
        self.write_status(mode="builtin")
        (self.public / "in-use.pem").write_bytes(pem(self.ca))
        page = self.client.get(reverse("ops:health")).content.decode()
        self.assertIn("Certificate: built-in", page)

    def test_admin_index_row(self):
        self.assertContains(self.client.get(reverse("ops:index")), reverse("ops:certificate"))


class ScriptAndProxyTests(TestCase):
    """The server side, read as text (the scripts run on the appliance, not here)."""

    def read(self, rel):
        return (CORE / rel).read_text(encoding="utf-8")

    def test_proxy_front_doors(self):
        caddy = self.read("proxy/Caddyfile")
        self.assertIn("import /etc/caddy/front/{$TLS_MODE:builtin}.caddy", caddy)
        self.assertIn("admin off", caddy)
        builtin = self.read("proxy/front/builtin.caddy")
        self.assertIn("http://training.{$BASE_DOMAIN}", builtin)
        self.assertIn("redir https://{host}{uri} permanent", builtin)
        self.assertIn("default-src 'none'", builtin)
        self.assertNotIn("sites.d", self.read("proxy/front/http.caddy").split("\n\n", 1)[1])
        for name in ("index.html", "helper.css", "helper.js"):
            self.assertTrue((CORE / "proxy/helper" / name).is_file())
        page = self.read("proxy/helper/index.html")
        self.assertNotIn("style=", page)
        self.assertNotIn("<script>", page)
        self.assertIn("Compare the thumbprint", page)

    def test_scripts(self):
        install = self.read("scripts/install.sh")
        self.assertIn('! as_app test -s "$DATA/app/INSTALLED_ON"; then', install)
        self.assertIn("prashikshan-certificate.path", install)
        self.assertIn("plain-http is for the standalone edition only", install)
        self.assertIn('cp "$ROOT/LICENSE" "$ROOT/app/LICENSE"', self.read("scripts/airgap-package.sh"))
        self.assertIn('cp -R "$ROOT/LICENSES" "$OUT/LICENSES"', self.read("scripts/airgap-package.sh"))
        apply = self.read("scripts/apply-certificate.sh")
        self.assertIn('mv -T -- request "$WORK/req"', apply)
        self.assertIn("rollback", apply)
        lib = self.read("scripts/lib.sh")
        self.assertIn("-days 3653", lib)
        self.assertIn("--exclude='app/certificate/request'", self.read("scripts/backup-data.sh"))
        compose = self.read("docker-compose.yml")
        self.assertIn("certs_public:/srv/certs-public:ro", compose)
        self.assertIn("INSECURE_COOKIES: ${PLAIN_HTTP:-0}", compose)
