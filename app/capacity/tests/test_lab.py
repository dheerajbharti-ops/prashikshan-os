"""Practice-lab access: the address per batch, lab user names, the student's button, the
coordinator's checklist and the lab sign-ins going to the vault (full edition). The vault is a
stand-in; no passwords are ever stored by the app."""
import datetime
import json
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from accounts.testing import all_features, make_user, no_features
from capacity import lab
from capacity.forms import BatchForm, StudentForm, clean_lab_address
from capacity.integrations import bwcrypto as bw
from capacity.integrations.vault import VaultClient, VaultError
from capacity.models import Batch, Enrollment, ServiceSync
from capacity.tests.test_integrations import FAST, FakeVaultServer, Response
from courses.models import Course, CourseVersion
from ingest.apply import run_import
from ingest.parsers import parse
from org.models import SiteSettings

SECRET = "Lab-Secret-Pw-91x"


class LabBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        course = Course.objects.create(code="SCI07", title="Cooking")
        cls.version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        today = timezone.localdate()
        cls.batch = Batch.objects.create(code="DEMO-01", course_version=cls.version, status="live",
                                         start_date=today, end_date=today + datetime.timedelta(days=20))
        cls.coord = make_user("coord", is_coordinator=True)
        cls.plain = make_user("plain")
        cls.admin = make_user("boss", tier="super_admin")
        cls.ann = make_user("demo.ann", tier="student", email="ann@dir.test")
        cls.bob = make_user("demo.bob", tier="student", email="bob@dir.test")
        cls.e_ann = Enrollment.objects.create(batch=cls.batch, student=cls.ann, username="demo.ann",
                                              display_name="Ann", status="active", lab_username="lab.ann")
        cls.e_bob = Enrollment.objects.create(batch=cls.batch, student=cls.bob, username="demo.bob",
                                              display_name="Bob", status="active")

    def url(self, name, *args):
        return reverse(name, args=[self.batch.code, *args])


class AddressAndNameTests(LabBase):
    def test_address_must_be_a_web_address(self):
        self.assertEqual(clean_lab_address(" https://lab.example.test/ "), "https://lab.example.test/")
        self.assertEqual(clean_lab_address(""), "")
        for bad in ("javascript:alert(1)", "ftp://lab.test/", "lab.test", "https://user:pw@lab.test/", "http://"):
            with self.assertRaises(Exception, msg=bad):
                clean_lab_address(bad)

    def test_batch_form_has_the_field_in_the_labs_own_word(self):
        form = BatchForm()
        self.assertEqual(form.fields["lab_url"].label, "Practice lab address")
        self.assertFalse(form.fields["lab_url"].required)
        self.assertFalse(StudentForm(batch=self.batch).fields["lab_username"].required)

    def test_supervisor_sets_it_on_the_batch_form(self):
        sup = make_user("sup", is_supervisor=True)
        self.client.force_login(sup)
        data = {"code": "DEMO-01", "course_version": self.version.pk, "start_date": self.batch.start_date,
                "end_date": self.batch.end_date, "strength": 2, "lab_url": "https://lab.prashikshan.test/"}
        self.client.post(reverse("batches:edit", args=["DEMO-01"]), data)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.lab_url, "https://lab.prashikshan.test/")
        bad = self.client.post(reverse("batches:edit", args=["DEMO-01"]), {**data, "lab_url": "javascript:x"})
        self.assertEqual(bad.status_code, 200)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.lab_url, "https://lab.prashikshan.test/")

    def test_student_row_name_is_set_and_clashes_are_refused(self):
        self.client.force_login(self.coord)
        self.client.post(self.url("batches:student_lab_name", self.e_bob.pk), {"lab_username": " lab.bob "})
        self.e_bob.refresh_from_db()
        self.assertEqual(self.e_bob.lab_username, "lab.bob")
        self.client.post(self.url("batches:student_lab_name", self.e_bob.pk), {"lab_username": "LAB.ANN"})
        self.e_bob.refresh_from_db()
        self.assertEqual(self.e_bob.lab_username, "lab.bob")
        self.client.force_login(self.plain)
        self.assertEqual(self.client.post(self.url("batches:student_lab_name", self.e_bob.pk),
                                          {"lab_username": "x"}).status_code, 403)

    def test_students_import_takes_lab_username_and_keeps_it_when_blank(self):
        text = "batch_code,username,display_name,lab_username\nDEMO-01,demo.cat,Cat,lab.cat\n"
        out = run_import("students", parse("students", text).rows, self.admin, True)
        self.assertEqual(out["counts"]["error"], 0, out)
        self.assertEqual(Enrollment.objects.get(username="demo.cat").lab_username, "lab.cat")
        run_import("students", parse("students", "batch_code,username,display_name\nDEMO-01,demo.cat,Cat\n").rows,
                   self.admin, True)
        self.assertEqual(Enrollment.objects.get(username="demo.cat").lab_username, "lab.cat")
        clash = "batch_code,username,display_name,lab_username\nDEMO-01,demo.dan,Dan,lab.cat\n"
        out = run_import("students", parse("students", clash).rows, self.admin, True)
        self.assertEqual(out["counts"]["error"], 1)

    def test_template_and_sample_carry_the_column(self):
        from django.conf import settings

        folder = settings.BASE_DIR / "sample_data"
        for name in ("students-template.csv", "students-sample.csv"):
            self.assertIn("lab_username", (folder / name).read_text(encoding="utf-8").splitlines()[0])


class StudentHomeTests(LabBase):
    def home(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("home"))

    def test_button_opens_the_batchs_own_address_in_a_new_tab(self):
        self.batch.lab_url = "https://lab.prashikshan.test/"
        self.batch.save()
        page = self.home(self.ann)
        self.assertContains(page, 'href="https://lab.prashikshan.test/" target="_blank" rel="noopener"')
        self.assertContains(page, "data-home-lab")
        self.assertContains(page, "lab.ann")

    def test_falls_back_to_the_settings_address_and_hides_when_none(self):
        self.assertNotContains(self.home(self.ann), "data-home-lab")
        site = SiteSettings.get()
        site.links = {"lab_url": "https://shared.lab.test/"}
        site.save()
        page = self.home(self.ann)
        self.assertContains(page, 'href="https://shared.lab.test/"')
        self.batch.lab_url = "https://own.lab.test/"
        self.batch.save()
        page = self.home(self.ann)
        self.assertContains(page, 'href="https://own.lab.test/"')
        self.assertNotContains(page, "shared.lab.test")

    def test_left_students_and_closed_batches_get_no_batch_address(self):
        self.batch.lab_url = "https://own.lab.test/"
        self.batch.save()
        self.e_ann.status = "left"
        self.e_ann.save()
        self.assertNotContains(self.home(self.ann), "own.lab.test")

    @no_features
    def test_standalone_card_works_without_vault_words(self):
        self.batch.lab_url = "https://lab.prashikshan.test/"
        self.batch.save()
        page = self.home(self.ann)
        self.assertContains(page, "data-home-lab")
        self.assertContains(page, "two steps")
        for word in ("vault", "add-on", "Vault"):
            self.assertNotContains(page, word)

    @all_features
    def test_full_card_has_the_three_vault_steps(self):
        self.batch.lab_url = "https://lab.prashikshan.test/"
        self.batch.save()
        site = SiteSettings.get()
        site.links = {"vault_url": "https://vault.prashikshan.test"}
        site.save()
        self.ann.source = "sso"  # the vault opens only with a directory account
        self.ann.save()
        page = self.home(self.ann)
        self.assertContains(page, "three steps")
        self.assertContains(page, "add-on")


class OnboardingLabTests(LabBase):
    def page(self, user=None):
        self.client.force_login(user or self.coord)
        return self.client.get(self.url("batches:onboarding"))

    @no_features
    def test_standalone_checklist_has_no_vault_parts(self):
        page = self.page()
        self.assertContains(page, "Practice lab access")
        self.assertContains(page, "The practice lab address is set")
        self.assertNotContains(page, "vault collection is made")
        self.assertNotContains(page, "Practice lab password")
        self.assertNotContains(page, "Make a vault import file")

    @all_features
    def test_full_checklist_and_pending_students(self):
        ServiceSync.objects.create(batch=self.batch, system="vault", ok=True, target_id="c-1", ran_at=timezone.now(),
                                   message="Collection Batch DEMO-01: 1 of 2 can see it.",
                                   pending=[{"username": "demo.bob", "name": "Bob", "reason": "x"}])
        page = self.page()
        self.assertContains(page, "The vault collection is made")
        self.assertContains(page, "has not opened the vault yet")
        self.assertContains(page, "Put the typed sign-ins in the vault")
        info = lab.checklist(self.batch, {"vault": ServiceSync.objects.get(batch=self.batch)})
        self.assertEqual([(s["key"], s["done"]) for s in info["steps"]],
                         [("address", False), ("accounts", False), ("collection", True), ("credentials", False)])

    def test_address_saved_by_a_coordinator_only(self):
        self.client.force_login(self.coord)
        self.client.post(self.url("batches:onboarding_lab"), {"action": "address", "lab_url": "https://l.test/x"})
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.lab_url, "https://l.test/x")
        self.client.post(self.url("batches:onboarding_lab"), {"action": "address", "lab_url": "javascript:1"})
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.lab_url, "https://l.test/x")
        self.assertTrue(AuditEvent.objects.filter(action="batch.lab_address").exists())
        self.client.force_login(self.plain)
        self.assertEqual(self.client.post(self.url("batches:onboarding_lab"),
                                          {"action": "address", "lab_url": "https://z.test/"}).status_code, 403)
        self.client.force_login(self.ann)
        self.assertEqual(self.client.post(self.url("batches:onboarding_lab"), {"action": "names"}).status_code, 403)

    def test_names_saved_together_or_not_at_all(self):
        self.client.force_login(self.coord)
        pk_a, pk_b = self.e_ann.pk, self.e_bob.pk
        self.client.post(self.url("batches:onboarding_lab"), {"action": "names", f"lab-{pk_a}": "lab.ann",
                                                              f"lab-{pk_b}": "lab.ann"})
        self.e_bob.refresh_from_db()
        self.assertEqual(self.e_bob.lab_username, "")
        self.client.post(self.url("batches:onboarding_lab"), {"action": "names", f"lab-{pk_a}": "lab.ann",
                                                              f"lab-{pk_b}": "lab.bob"})
        self.e_bob.refresh_from_db()
        self.assertEqual(self.e_bob.lab_username, "lab.bob")
        self.assertEqual(self.client.post(self.url("batches:onboarding_lab"), {"action": "bogus"}).status_code, 404)

    @no_features
    def test_standalone_refuses_the_vault_actions(self):
        self.client.force_login(self.coord)
        for action in ("vault", "file"):
            self.assertEqual(self.client.post(self.url("batches:onboarding_lab"),
                                              {"action": action, f"pw-{self.e_ann.pk}": SECRET}).status_code, 404)


def stand_in_session(known=()):
    client = mock.Mock()
    client.cipher_names.return_value = set(known)
    session = mock.Mock(client=client, org_id="org-1", org_key=bw.SymmetricKey.generate())
    return session


@all_features
class LabCredentialsTests(LabBase):
    def setUp(self):
        ServiceSync.objects.create(batch=self.batch, system="vault", ok=True, target_id="c-1", ran_at=timezone.now())
        self.batch.lab_url = "https://lab.prashikshan.test/"
        self.batch.save()
        self.e_bob.lab_username = "lab.bob"
        self.e_bob.save()
        self.client.force_login(self.coord)

    def post(self, action, **extra):
        data = {"action": action, f"lab-{self.e_ann.pk}": "lab.ann", f"lab-{self.e_bob.pk}": "lab.bob",
                f"pw-{self.e_ann.pk}": SECRET, f"pw-{self.e_bob.pk}": "", **extra}
        return self.client.post(self.url("batches:onboarding_lab"), data)

    def test_entries_go_to_the_vault_and_the_password_is_not_kept(self):
        session = stand_in_session()
        with mock.patch("capacity.integrations.sync.VaultSession", return_value=session):
            response = self.post("vault")
        self.assertEqual(response.status_code, 302)
        add = session.client.add_login
        add.assert_called_once()
        args = add.call_args.args
        self.assertEqual(args[2:], ("c-1", "lab.ann (DEMO-01)", "https://lab.prashikshan.test/", "lab.ann", SECRET,
                                    "Practice lab sign-in for Ann."))
        self.e_ann.refresh_from_db()
        self.e_bob.refresh_from_db()
        self.assertIsNotNone(self.e_ann.lab_vault_at)
        self.assertIsNone(self.e_bob.lab_vault_at)
        # Nowhere the app keeps data holds the password.
        dump = json.dumps(list(Enrollment.objects.values()), default=str) + json.dumps(
            list(AuditEvent.objects.values()), default=str) + json.dumps(list(Batch.objects.values()), default=str)
        self.assertNotIn(SECRET, dump)
        self.assertTrue(AuditEvent.objects.filter(action="batch.lab_vault").exists())
        follow = self.client.get(self.url("batches:onboarding"))
        self.assertNotContains(follow, SECRET)

    def test_existing_entries_are_left_alone(self):
        session = stand_in_session(known={"lab.ann (DEMO-01)"})
        with mock.patch("capacity.integrations.sync.VaultSession", return_value=session):
            self.post("vault")
        session.client.add_login.assert_not_called()

    def test_vault_problem_is_plain_and_nothing_is_marked(self):
        session = stand_in_session()
        session.client.add_login.side_effect = VaultError("The password vault answered 400: no access")
        with mock.patch("capacity.integrations.sync.VaultSession", return_value=session):
            self.post("vault")
        self.e_ann.refresh_from_db()
        self.assertIsNone(self.e_ann.lab_vault_at)
        page = self.client.get(self.url("batches:onboarding"))
        self.assertContains(page, "Not put in the vault")

    def test_no_collection_yet_says_so(self):
        ServiceSync.objects.all().delete()
        self.post("vault")
        self.assertContains(self.client.get(self.url("batches:onboarding")), "Press Set up now")

    def test_nothing_typed_sends_nothing(self):
        with mock.patch("capacity.integrations.sync.VaultSession") as made:
            self.client.post(self.url("batches:onboarding_lab"), {"action": "vault", f"lab-{self.e_ann.pk}": "lab.ann"})
        made.assert_not_called()

    def test_import_file_is_a_download_and_is_not_stored(self):
        response = self.post("file")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "no-store")
        text = response.content.decode("utf-8-sig")
        lines = text.strip().splitlines()
        self.assertTrue(lines[0].startswith("collections,type,name"))
        self.assertEqual(len(lines), 2)
        self.assertIn("lab.ann (DEMO-01)", lines[1])
        self.assertIn(SECRET, lines[1])
        self.assertIn("Batch DEMO-01", lines[1])
        audit = AuditEvent.objects.get(action="batch.lab_file")
        self.assertNotIn(SECRET, json.dumps([audit.summary, audit.before, audit.after], default=str))
        self.e_ann.refresh_from_db()
        self.assertIsNone(self.e_ann.lab_vault_at)

    def test_import_instructions_name_the_clicks(self):
        page = self.client.get(self.url("batches:onboarding"))
        self.assertContains(page, "Bitwarden (csv)")
        self.assertContains(page, "Import data")


class VaultItemClientTests(TestCase):
    """The client's two item calls against a stand-in server."""

    class Server(FakeVaultServer):
        def __init__(self):
            super().__init__()
            self.items = []

        def request(self, method, url, json=None, data=None, headers=None, timeout=None, allow_redirects=None):
            path = "/" + url.split("://", 1)[1].split("/", 1)[1]
            if path == "/api/ciphers/create":
                self.items.append(json)
                return Response(200, {"id": f"i-{len(self.items)}"})
            if path == "/api/accounts/profile":
                return Response(200, {"id": "user-77"})
            if path.startswith("/api/ciphers/organization-details"):
                return Response(200, {"data": [{"name": i["cipher"]["name"]} for i in self.items]
                                      + [{"name": "2.not-ours|x|y"}]})
            return super().request(method, url, json=json, data=data, headers=headers, timeout=timeout,
                                   allow_redirects=allow_redirects)

    @FAST
    def test_login_item_is_sealed_with_the_organisation_key(self):
        server = self.Server()
        client = VaultClient("http://vault", "sync@appliance.invalid", "pw", session=server)
        client.register(FakeVaultServer.ADMIN_TOKEN)
        client.login()
        org_id, org_key = client.create_organisation("Institute")
        self.assertEqual(client.cipher_names(org_id, org_key), set())
        client.add_login(org_id, org_key, "c-1", "lab.ann (DEMO-01)", "https://lab.test/", "lab.ann", SECRET, "note")
        body = server.items[0]
        self.assertEqual(body["collectionIds"], ["c-1"])
        cipher = body["cipher"]
        self.assertEqual((cipher["type"], cipher["organizationId"]), (1, org_id))
        self.assertEqual(cipher["encryptedFor"], "user-77")
        self.assertNotIn(SECRET, json.dumps(body))
        self.assertEqual(bw.decrypt_text(org_key, cipher["login"]["password"]), SECRET)
        self.assertEqual(bw.decrypt_text(org_key, cipher["login"]["username"]), "lab.ann")
        self.assertEqual(bw.decrypt_text(org_key, cipher["login"]["uris"][0]["uri"]), "https://lab.test/")
        self.assertEqual(bw.decrypt_text(org_key, cipher["name"]), "lab.ann (DEMO-01)")
        self.assertEqual(client.cipher_names(org_id, org_key), {"lab.ann (DEMO-01)"})


class StudentInTwoBatchesTests(LabBase):
    """Playbook run-through: a student in two live batches, the newer one without a lab address,
    saw no lab button because Home showed only the newer batch."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        today = timezone.localdate()
        cls.batch.lab_url = "https://lab.one.test/"
        cls.batch.save()
        cls.newer = Batch.objects.create(code="NEW-02", course_version=cls.version, status="live",
                                         start_date=today + datetime.timedelta(days=1),
                                         end_date=today + datetime.timedelta(days=20))
        Enrollment.objects.create(batch=cls.newer, student=cls.ann, username="demo.ann", status="active",
                                  lab_username="lab.ann2")

    def home(self):
        self.client.force_login(self.ann)
        return self.client.get(reverse("home"))

    def test_each_live_batch_is_shown_and_the_one_with_a_lab_gets_its_button(self):
        page = self.home()
        self.assertContains(page, "data-home-batches")
        self.assertContains(page, 'data-home-batch="DEMO-01"')
        self.assertContains(page, 'data-home-batch="NEW-02"')
        self.assertContains(page, 'href="https://lab.one.test/" target="_blank" rel="noopener"')
        self.assertContains(page, "data-home-lab")
        self.assertContains(page, "Practice lab: DEMO-01")
        self.assertNotContains(page, "Practice lab: NEW-02")
        self.assertEqual(lab.student_lab(self.ann)["batch"], self.batch)

    def test_two_batches_with_labs_get_one_button_each(self):
        self.newer.lab_url = "https://lab.two.test/"
        self.newer.save()
        launch = lab.launch_with_lab(self.ann, SiteSettings.get())
        labs = [(i["label"], i["url"]) for i in launch if "lab." in i["url"]]
        self.assertEqual(sorted(labs), [("Practice lab: DEMO-01", "https://lab.one.test/"),
                                        ("Practice lab: NEW-02", "https://lab.two.test/")])
        page = self.home()
        self.assertContains(page, "lab.ann2")
        self.assertContains(page, "lab.ann")
        self.assertContains(page, 'href="https://lab.two.test/"')

    def test_batches_sharing_an_address_share_one_button(self):
        self.batch.lab_url = ""
        self.batch.save()
        site = SiteSettings.get()
        site.links = {"lab_url": "https://shared.lab.test/"}
        site.save()
        launch = lab.launch_with_lab(self.ann, site)
        labs = [i for i in launch if i["key"] == "lab_url"]
        self.assertEqual(len(labs), 1)
        self.assertEqual((labs[0]["label"], labs[0]["url"]), ("Practice lab", "https://shared.lab.test/"))

    @all_features
    def test_full_edition_lists_each_batches_channel_and_collection(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "https://vault.prashikshan.test", "chat_url": "https://chat.prashikshan.test"}
        site.save()
        self.ann.source = "sso"
        self.ann.save()
        page = self.home()
        for name in ("batch-demo-01", "batch-new-02", "Batch DEMO-01", "Batch NEW-02"):
            self.assertContains(page, name)

    def test_one_batch_keeps_the_single_card(self):
        Enrollment.objects.filter(batch=self.newer).update(status="left")
        page = self.home()
        self.assertNotContains(page, "data-home-batches")
        self.assertContains(page, 'href="https://lab.one.test/"')
        self.assertNotContains(page, "Practice lab: DEMO-01")


class FirstTimeGuideTests(LabBase):
    """Run-through R2: the "First time here?" steps follow how the student signs in and what this
    installation has switched on. The vault and chat open only with a directory account."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.batch.lab_url = "https://lab.one.test/"
        cls.batch.save()

    def guide(self, user):
        self.client.force_login(user)
        page = self.client.get(reverse("home")).content.decode()
        start = page.index("First time here?")
        return page, page[start:page.index("</section>", start)]

    def links(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "https://vault.prashikshan.test", "chat_url": "https://chat.prashikshan.test"}
        site.save()

    @all_features
    def test_directory_student_gets_the_vault_and_chat_steps(self):
        self.links()
        self.ann.source = "sso"
        self.ann.save()
        page, guide = self.guide(self.ann)
        self.assertIn("Use single sign-on", guide)
        self.assertIn("Sign in with your directory account", guide)
        self.assertIn("details from your vault", guide)
        self.assertNotIn("account kept on this system", guide)
        self.assertNotIn("change your password", guide)
        self.assertIn("change it there", guide)
        self.assertIn("three steps", page)

    @all_features
    def test_local_student_in_the_full_edition_is_not_sent_to_directory_sign_on(self):
        self.links()
        page, guide = self.guide(self.ann)  # a local account (make_user)
        for words in ("Use single sign-on", "directory e-mail", "Sign in with your directory account",
                      "details from your vault", "choose a master password"):
            self.assertNotIn(words, guide)
        self.assertIn("Password vault and Chat open only with a directory (organisation) account", guide)
        self.assertIn("lab details your teacher gives you", guide)
        self.assertIn("change your password", guide)
        self.assertIn("two steps", page)
        self.assertNotIn("add-on", page)
        self.assertNotIn("vault collection <strong>", page)

    @all_features
    def test_vault_and_chat_buttons_and_batch_parts_are_for_directory_students_only(self):
        self.links()
        newer = Batch.objects.create(code="NEW-02", course_version=self.version, status="live",
                                     start_date=timezone.localdate(), end_date=timezone.localdate() + datetime.timedelta(days=9))
        Enrollment.objects.create(batch=newer, student=self.ann, username="demo.ann", status="active", lab_username="lab.ann2")
        self.client.force_login(self.ann)  # a local account
        page = self.client.get(reverse("home")).content.decode()
        self.assertNotIn('data-tour="student-vault"', page)
        self.assertNotIn('data-tour="student-chat"', page)
        self.assertNotIn(">Password vault<", page)
        self.assertNotIn(">Chat<", page)
        self.assertIn('data-tour="student-lab"', page)
        batches = page[page.index("data-home-batches"):page.index("data-home-guide")]
        self.assertNotIn("Chat channel", batches)
        self.assertNotIn("vault collection", batches)
        self.assertIn("lab user name", batches)
        self.ann.source = "sso"
        self.ann.save()
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn('data-tour="student-vault"', page)
        self.assertIn('data-tour="student-chat"', page)
        batches = page[page.index("data-home-batches"):page.index("data-home-guide")]
        self.assertIn("Chat channel", batches)
        self.assertIn("vault collection", batches)

    @all_features
    def test_local_student_with_only_chat_on_gets_one_line_for_chat(self):
        site = SiteSettings.get()
        site.links = {"chat_url": "https://chat.prashikshan.test"}
        site.save()
        with mock.patch("config.views.shown", side_effect=lambda tag: tag != "vault"):
            _, guide = self.guide(self.ann)
        self.assertIn("Chat opens only with a directory (organisation) account", guide)
        self.assertNotIn("Password vault", guide)

    @no_features
    def test_standalone_guide_has_no_vault_chat_or_directory_words(self):
        self.links()  # addresses typed in Settings do not switch the features on
        page, guide = self.guide(self.ann)
        for word in ("vault", "Vault", "Chat", "chat", "directory", "single sign-on"):
            self.assertNotIn(word, guide)
        self.assertIn("change your password", guide)
        self.assertIn("lab details your teacher gives you", guide)
