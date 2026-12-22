"""People import: supervisor, coordinator and sign-in way per person, and the slips that follow."""

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from accounts.testing import all_features, make_user, no_features
from ingest.models import ImportJob

FILE = (
    "username,display_name,supervisor,coordinator,sign_in\n"
    "demo.t.local,Demo T Local,yes,no,local\n"
    "demo.t.dir,Demo T Directory,no,yes,directory\n"
    "demo.t.plain,Demo T Plain,,,\n"
)


class PeopleSignInTests(TestCase):
    def setUp(self):
        self.admin = make_user("root", tier="super_admin")
        self.client.force_login(self.admin)

    def run_import(self, text):
        self.client.post(reverse("ingest:kind", args=["roster"]), {"text": text})
        job = ImportJob.objects.latest("pk")
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        return ImportJob.objects.get(pk=job.pk)

    @all_features
    def test_columns_flags_and_sign_in_way(self):
        job = self.client.post(reverse("ingest:kind", args=["roster"]), {"text": FILE})
        job = ImportJob.objects.get()
        page = self.client.get(reverse("ingest:job", args=[job.pk]))
        self.assertContains(page, "Signs in with a local account (temporary password on a slip)")
        self.assertContains(page, "Signs in with their organisation account (no password)")
        self.assertEqual(User.objects.filter(username__startswith="demo.t.").count(), 0, "a preview saves nothing")
        self.client.post(reverse("ingest:job_apply", args=[job.pk]))
        local = User.objects.get(username="demo.t.local")
        directory = User.objects.get(username="demo.t.dir")
        self.assertEqual((local.source, local.is_supervisor, local.is_coordinator, local.tier),
                         ("local", True, False, "instructor"))
        self.assertEqual((directory.source, directory.is_supervisor, directory.is_coordinator), ("sso", False, True))
        self.assertFalse(local.has_usable_password() or directory.has_usable_password())

    @all_features
    def test_empty_sign_in_follows_directory_sign_on(self):
        self.run_import(FILE)
        self.assertEqual(User.objects.get(username="demo.t.plain").source, "sso")
        from directory.models import DirectorySignOn

        row = DirectorySignOn.get()
        row.state = DirectorySignOn.State.OFF
        row.save()
        self.run_import("username,display_name\ndemo.t.two,Demo T Two\n")
        self.assertEqual(User.objects.get(username="demo.t.two").source, "local")

    @no_features
    def test_standalone_is_local_and_refuses_directory(self):
        self.run_import("username,display_name\ndemo.t.one,Demo T One\n")
        self.assertEqual(User.objects.get(username="demo.t.one").source, "local")
        self.client.post(reverse("ingest:kind", args=["roster"]),
                         {"text": "username,display_name,sign_in\ndemo.t.x,X,directory\n"})
        job = ImportJob.objects.latest("pk")
        self.assertContains(self.client.get(reverse("ingest:job", args=[job.pk])), "no directory sign-on")
        page = self.client.get(reverse("ingest:kind", args=["roster"]))
        self.assertNotContains(page, "sign_in")

    def test_bad_words_are_refused(self):
        self.client.post(reverse("ingest:kind", args=["roster"]),
                         {"text": "username,display_name,supervisor,sign_in\na.b,A B,maybe,sometimes\n"})
        job = ImportJob.objects.get()
        page = self.client.get(reverse("ingest:job", args=[job.pk]))
        self.assertContains(page, "yes or no")
        self.assertContains(page, "local or directory")

    @all_features
    def test_slips_for_the_import_local_gets_password_directory_does_not(self):
        job = self.run_import(FILE)
        page = self.client.get(reverse("ingest:job", args=[job.pk]))
        self.assertContains(page, f"{reverse('ops:slips')}?job={job.pk}")
        confirm = self.client.get(reverse("ops:slips"), {"job": job.pk})
        self.assertEqual(confirm.context["count"], 3)
        response = self.client.post(reverse("ops:slips"), {"job": job.pk})
        slips = {s.username: s for s in response.context["slips"]}
        self.assertEqual(set(slips), {"demo.t.local", "demo.t.dir", "demo.t.plain"})
        self.assertTrue(slips["demo.t.local"].password)
        self.assertTrue(slips["demo.t.dir"].directory)
        self.assertEqual(slips["demo.t.dir"].password, "")
        html = response.content.decode()
        self.assertEqual(html.count("Sign in with your organisation account"), 2)
        # Local: the local sign-in address. Directory: the main address.
        self.assertIn("http://testserver" + reverse("login_local"), html)
        self.assertIn(">http://testserver/<", html)
        local = User.objects.get(username="demo.t.local")
        self.assertTrue(local.check_password(slips["demo.t.local"].password) and local.must_change_password)
        directory = User.objects.get(username="demo.t.dir")
        self.assertFalse(directory.has_usable_password())
        # The local person's password is made once; only the two password-free slips can be made again.
        self.assertEqual(self.client.get(reverse("ops:slips"), {"job": job.pk}).context["count"], 2)

    @all_features
    def test_flags_only_change_for_local_people_already_there(self):
        make_user("demo.t.old", is_supervisor=False)
        self.run_import("username,display_name,supervisor\ndemo.t.old,Demo T Old,yes\n")
        self.assertTrue(User.objects.get(username="demo.t.old").is_supervisor)

    def test_template_and_sample_carry_the_new_columns(self):
        for which in ("template", "sample"):
            body = b"".join(self.client.get(reverse("ingest:download", args=["roster", which])).streaming_content).decode()
            self.assertIn("supervisor,coordinator,sign_in", body)
