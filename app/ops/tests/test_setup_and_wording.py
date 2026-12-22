"""Setup asks the time zone and ends with a next step; wording that must follow renamed terms."""
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.testing import make_user, no_features
from org.models import Department, SiteSettings
from org.terms import pluralise, term_form

from .test_ops import TempData


class SetupTimeZoneTests(TempData):
    NAME = {"action": "save", "product_name": "Northfield Institute", "short_name": "Northfield", "theme": "slate"}

    def test_first_step_asks_the_time_zone_and_defaults_to_the_servers(self):
        with override_settings(TIME_ZONE="Europe/Paris"):
            page = self.client.get(reverse("ops:setup_step", args=[1]))
        self.assertContains(page, 'name="time_zone"')
        self.assertContains(page, '<option value="" selected>The server&#x27;s zone (Europe/Paris)</option>', html=True)
        self.assertContains(page, "For example Europe/London")

    def test_the_chosen_zone_is_saved_and_shown(self):
        self.client.post(reverse("ops:setup_step", args=[1]), {**self.NAME, "time_zone": "Europe/London"})
        site = SiteSettings.get()
        self.assertEqual((site.product_name, site.time_zone), ("Northfield Institute", "Europe/London"))
        page = self.client.get(reverse("ops:setup_step", args=[1]))
        self.assertContains(page, '<option value="Europe/London" selected>Europe/London</option>', html=True)

    def test_leaving_it_alone_keeps_the_servers_zone_and_an_unknown_zone_is_refused(self):
        self.client.post(reverse("ops:setup_step", args=[1]), self.NAME)
        self.assertEqual(SiteSettings.get().time_zone, "")
        page = self.client.post(reverse("ops:setup_step", args=[1]), {**self.NAME, "time_zone": "Mars/Base"})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(SiteSettings.get().time_zone, "")

    def test_no_default_or_example_names_one_countrys_zone(self):
        from django.conf import settings

        from ops.forms import TIME_ZONE_HELP

        self.assertEqual(SiteSettings._meta.get_field("time_zone").default, "")
        with override_settings():
            self.assertIn(settings.TIME_ZONE, ("UTC",), "the server default is UTC unless the installer sets TIME_ZONE")
        self.assertIn("Europe/London", TIME_ZONE_HELP)


@no_features
class AfterSetupTests(TempData):
    def finish(self):
        return self.client.post(reverse("ops:setup_step", args=[4]), {"action": "save", "lab_url": ""}, follow=True)

    def test_finishing_setup_lands_on_one_clear_next_step(self):
        home = self.finish()
        self.assertTrue(SiteSettings.get().setup_done)
        self.assertContains(home, 'data-tour="home-next-step"', count=1)
        self.assertContains(home, "Setup is finished. Your next step")
        self.assertContains(home, "Load starting data")
        self.assertContains(home, "Next: load starting data.")
        self.assertEqual(home.content.decode().count("btn-primary"), 1, "one primary button")

    def test_the_next_step_moves_on_as_things_get_done_and_then_goes_away(self):
        from capacity.models import Batch
        from courses.models import Course, CourseVersion
        from ops.home import next_steps_for
        from ops.models import BackupRecord
        from planner.models import Category

        self.finish()
        site = SiteSettings.get()
        titles = lambda: [s["title"] for s in next_steps_for(site)]  # noqa: E731
        self.assertEqual(titles()[0], "Load starting data")
        Category.objects.create(key="talk", label="Talk")
        self.assertEqual(titles()[0], "Add your teachers")
        person = make_user("asha")
        person.set_unusable_password()
        person.save()
        self.assertEqual(titles()[0], "Make first sign-in slips for 1 person")
        self.assertContains(self.client.get(reverse("home")), reverse("ops:slips"))
        person.set_password("a-long-test-phrase-9")
        person.save()
        self.assertEqual(titles()[0], "Add your first batch")
        course = Course.objects.create(code="SCI07", title="Kitchen foundations")
        version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        today = timezone.localdate()
        Batch.objects.create(code="SCI07-A", course_version=version, start_date=today, end_date=today)
        self.assertEqual(titles(), ["Make a first backup"])
        BackupRecord.objects.create(path="backup-20261211-023600-abcdef.zip", size=1)
        self.assertEqual(titles(), [])
        self.assertNotContains(self.client.get(reverse("home")), "home-next-step")

    def test_nothing_is_offered_before_setup_is_over(self):
        self.assertNotContains(self.client.get(reverse("home")), "home-next-step")


class WordingTests(TempData):
    def rename(self, **words):
        site = SiteSettings.get()
        site.terminology = {key.replace("__", "."): value for key, value in words.items()}
        site.save()

    def test_a_role_named_x_of_y_takes_its_plural_on_the_first_part(self):
        self.assertEqual(pluralise("Head of Training"), "Heads of Training")
        self.assertEqual(pluralise("Mentor in Residence"), "Mentors in Residence")
        self.assertEqual(pluralise("Batch"), "Batches")
        self.assertEqual(pluralise("Faculty"), "Faculties")
        self.rename(flag__supervisor="Head of Training")
        self.assertEqual(term_form("flag.supervisor", "plural"), "Heads of Training")

    def test_role_ticks_keep_the_roles_name_as_written(self):
        self.rename(flag__supervisor="Head of Training", flag__coordinator="Area Lead")
        page = self.client.get(reverse("ops:user_new"))
        self.assertContains(page, "Also a Head of Training")
        self.assertContains(page, "Also an Area Lead")
        self.assertNotContains(page, "head of training")

    def test_renamed_words_are_not_capitalised_in_the_middle_of_a_phrase(self):
        self.rename(batch="Cohort", department="Faculty")
        Department.objects.create(code="ACAD", name="Academic")
        self.assertContains(self.client.get(reverse("batches:index")), "New cohort")
        self.assertContains(self.client.get(reverse("batches:new")), "<h1>New cohort</h1>", html=True)
        self.assertContains(self.client.get(reverse("tasks:index")), "Every faculty")

    @no_features
    def test_onboarding_uses_the_sites_word_for_the_practice_lab(self):
        from capacity.models import Batch
        from courses.models import Course, CourseVersion

        self.rename(lab="Workshop floor")
        course = Course.objects.create(code="SCI07", title="Kitchen foundations")
        version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        today = timezone.localdate()
        Batch.objects.create(code="SCI07-A", course_version=version, start_date=today, end_date=today, status="live")
        page = self.client.get(reverse("batches:onboarding", args=["SCI07-A"]))
        self.assertContains(page, "Sign-in details for the workshop floor are not kept in this app")
        self.assertNotContains(page, "Lab sign-in details")

    def test_a_slip_for_a_reset_is_not_headed_first_sign_in(self):
        asha = make_user("asha")
        page = self.client.post(reverse("ops:user_reset_password", args=[asha.pk]))
        self.assertContains(page, "· new temporary password</span>")
        self.assertNotContains(page, "first sign-in</span>")
        self.assertContains(page, 'data-slips-download="new-password-slip.txt"')
        fresh = make_user("ben")
        fresh.set_unusable_password()
        fresh.save()
        page = self.client.post(reverse("ops:user_reset_password", args=[fresh.pk]))
        self.assertContains(page, "· first sign-in</span>")

    def test_a_new_task_is_given_to_instructors_not_to_the_super_admin(self):
        from planner.forms import TaskForm

        asha = make_user("asha", is_supervisor=True)
        names = list(TaskForm(user=asha).fields["assignee"].queryset.values_list("username", flat=True))
        self.assertEqual(names, ["asha"])
        self.client.force_login(asha)
        page = self.client.get(reverse("tasks:new"))
        self.assertNotContains(page, f'<option value="{self.root.pk}">')

    def test_choice_lists_say_what_to_choose_instead_of_dashes(self):
        make_user("asha", is_supervisor=True)
        for name in ("capacity:leave_new", "batches:new", "guide:edit_new"):
            self.assertNotContains(self.client.get(reverse(name)), "---------", msg_prefix=name)
