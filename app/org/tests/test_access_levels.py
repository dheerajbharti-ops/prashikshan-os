"""Levels of access are shown the same way everywhere: the role marker, the zone a screen
belongs to, shut controls that say who can use them, and a "not allowed" page that names
the role the screen needs."""
from django.test import TestCase
from django.urls import reverse

from accounts.passwords import Slip
from accounts.testing import make_user
from org import roles
from org.models import SiteSettings


class RoleMarkerTests(TestCase):
    def test_each_tier_has_its_own_tone_glyph_and_label(self):
        seen = set()
        for tier, tone, glyph, label in (
            ("student", "is-student", "glyph-student", "Student"),
            ("instructor", "is-instructor", "glyph-instructor", "Teacher"),
            ("super_admin", "is-admin", "glyph-admin", "Super Admin"),
        ):
            mark = roles.marker(make_user(f"u-{tier}", tier=tier))
            self.assertEqual((mark["tone"], mark["glyph"], mark["label"], mark["flags"]), (tone, glyph, label, ""))
            seen.add((mark["tone"], mark["glyph"]))
        self.assertEqual(len(seen), 3)

    def test_supervisor_and_coordinator_are_quiet_words_beside_it(self):
        mark = roles.marker(make_user("both", is_supervisor=True, is_coordinator=True))
        self.assertEqual(mark["flags"], "Supervisor · Coordinator")
        self.assertEqual(roles.marker(make_user("stu", tier="student", is_supervisor=True))["flags"], "")

    def test_a_person_with_no_role_and_a_slip(self):
        self.assertEqual(roles.marker(make_user("none", tier=""))["tone"], "is-none")
        slip = Slip(name="Pat", username="pat", password="x", tier="student")
        self.assertEqual(roles.marker(slip)["label"], "Student")

    def test_the_shell_shows_the_marker_beside_the_name_for_every_tier(self):
        for tier, tone, glyph in (("student", "is-student", "glyph-student"),
                                  ("instructor", "is-instructor", "glyph-instructor"),
                                  ("super_admin", "is-admin", "glyph-admin")):
            self.client.force_login(make_user(f"shell-{tier}", tier=tier))
            html = self.client.get(reverse("home")).content.decode()
            who = html[html.index('class="topbar-who"'):html.index('class="topbar-actions"')]
            self.assertIn(f'<span class="role {tone}"><span class="glyph {glyph}" aria-hidden="true"></span>', who)

    def test_the_label_follows_the_sites_wording(self):
        row = SiteSettings.get()
        row.terminology = {"tier.instructor": "Tutor", "flag.supervisor": "Head"}
        row.save()
        self.client.force_login(make_user("renamed", is_supervisor=True))
        response = self.client.get(reverse("account"))
        self.assertContains(response, "</span>Tutor</span>")
        self.assertContains(response, '<span class="role-flags">· Head</span>')
        self.assertContains(response, "You are signed in as")

    def test_the_users_list_uses_the_same_marker(self):
        make_user("listed", tier="student")
        self.client.force_login(make_user("root", tier="super_admin"))
        response = self.client.get(reverse("ops:users"))
        self.assertContains(response, '<span class="role is-student"><span class="glyph glyph-student"')
        self.assertContains(response, '<span class="role is-admin"><span class="glyph glyph-admin"')


class ZoneTests(TestCase):
    def test_every_admin_screen_is_marked_as_the_administration_zone(self):
        self.client.force_login(make_user("root", tier="super_admin"))
        for name in ("ops:index", "ops:users", "ops:settings", "ops:audit"):
            response = self.client.get(reverse(name))
            self.assertContains(response, '<div class="shell is-zone-admin">', msg_prefix=name)
            self.assertContains(response, "Administration</span>", msg_prefix=name)
        self.assertContains(self.client.get(reverse("home")), '<div class="shell">')

    def test_supervisor_screens_are_marked_more_quietly(self):
        self.client.force_login(make_user("sup", is_supervisor=True))
        response = self.client.get(reverse("tasks:stale"))
        self.assertContains(response, '<div class="shell is-zone-restricted">')
        self.assertContains(response, "Supervisor or Coordinator only")
        self.assertNotContains(self.client.get(reverse("tasks:projects")), "is-zone-")


class NotAllowedTests(TestCase):
    def test_the_page_names_the_role_the_screen_needs_and_offers_home(self):
        self.client.force_login(make_user("teacher"))
        response = self.client.get(reverse("ops:index"))
        self.assertEqual(response.status_code, 403)
        html = response.content.decode()
        self.assertIn("This screen needs the <strong>Super Admin</strong> role.", html)
        self.assertIn('<span class="role is-instructor">', html)
        self.assertIn(f'<a class="btn btn-primary" href="{reverse("home")}">Go to Home</a>', html)

    def test_it_lists_both_roles_when_either_will_do_in_the_sites_words(self):
        row = SiteSettings.get()
        row.terminology = {"flag.coordinator": "Registrar"}
        row.save()
        self.client.force_login(make_user("teacher"))
        response = self.client.get(reverse("tasks:stale"))
        self.assertContains(response, "This screen needs the <strong>Supervisor or Registrar</strong> role.",
                            status_code=403)

    def test_a_refusal_with_no_named_role_stays_plain(self):
        self.assertEqual(roles.needs_words(()), "")
        self.assertEqual(roles.needs_words(("supervisor", "coordinator"), article=True),
                         "a Supervisor or a Coordinator")


class LockedControlTests(TestCase):
    def test_a_control_that_needs_a_higher_level_is_shown_shut_with_the_reason(self):
        self.client.force_login(make_user("teacher"))
        html = self.client.get(reverse("tasks:projects")).content.decode()
        self.assertIn('class="btn is-locked" aria-disabled="true"', html)
        self.assertIn('<span class="glyph glyph-lock" aria-hidden="true"></span>New project</button>', html)
        self.assertIn('role="tooltip">Only a Supervisor can do this.</span>', html)
        self.assertNotIn(reverse("tasks:project_new"), html)

    def test_someone_who_may_use_it_sees_the_real_control(self):
        self.client.force_login(make_user("sup", is_supervisor=True))
        response = self.client.get(reverse("tasks:projects"))
        self.assertContains(response, reverse("tasks:project_new"))
        self.assertNotContains(response, "is-locked")
