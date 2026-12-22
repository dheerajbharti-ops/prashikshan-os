"""WP-S3: Home, Capacity and Assignments are plain by default; one "Show detail" switch per screen,
kept in the session, brings back the lists, numbers and every topic. Who sees what is unchanged."""
import datetime

from django.test import Client
from django.urls import reverse

from accounts.testing import make_user
from capacity.models import Assignment, Batch, InstructorProfile
from courses.models import TopicRow, Week
from guide import tours

from .test_views import Base

SWITCH_ON = 'name="detail" value="0" aria-pressed="true"'
SWITCH_OFF = 'name="detail" value="1" aria-pressed="false"'


class Screen(Base):
    def page(self, user, url, query=""):
        self.client.force_login(user)
        return self.client.get(url + query)

    def html(self, user, url, query=""):
        return self.page(user, url, query).content.decode()


class HomeTests(Screen):
    url = reverse("home")

    def setUp(self):
        # Asha teaches Knife skills this week; the other two topics have nobody (capacity warnings).
        Assignment.objects.create(batch=self.batch, topic_row=self.row1, main_instructor=self.asha,
                                  standby_instructor=self.ben)

    def test_plain_by_default_counts_and_one_link(self):
        html = self.html(self.sup, self.url)
        self.assertIn(SWITCH_OFF, html)
        self.assertIn('data-tour="home-detail"', html)
        self.assertIn("Capacity needs attention", html)
        self.assertIn("2 critical", html)
        self.assertIn(f'href="{reverse("capacity:index")}">Open Capacity', html)
        self.assertNotIn("No main teacher for", html)  # the list itself is detail

    def test_detail_lists_in_place_and_is_remembered(self):
        html = self.html(self.sup, self.url, "?detail=1")
        self.assertIn(SWITCH_ON, html)
        self.assertIn("No main teacher for", html)
        self.assertIn("No main teacher for", self.html(self.sup, self.url))  # kept in the session
        self.assertIn("No main teacher for", self.html(self.sup, self.url, "?detail=maybe"))  # ignored
        html = self.html(self.sup, self.url, "?detail=0")
        self.assertIn(SWITCH_OFF, html)
        self.assertNotIn("No main teacher for", html)

    def test_switch_is_per_person(self):
        self.html(self.sup, self.url, "?detail=1")
        other = Client()
        other.force_login(make_user("sup2", is_supervisor=True))
        self.assertIn(SWITCH_OFF, other.get(self.url).content.decode())

    def test_my_teaching_this_week(self):
        html = self.html(self.asha, self.url)
        self.assertIn("My teaching this week", html)
        self.assertIn("1 topic", html)
        self.assertIn("See my load", html)
        self.assertNotIn("Knife skills", html)
        self.assertIn("Knife skills", self.html(self.asha, self.url, "?detail=1"))

    def test_each_role_sees_the_same_sections_either_way(self):
        Batch.objects.create(code="SCI07-P", course_version=self.version, start_date=self.monday,
                             end_date=self.monday, status="pending_approval")
        for user in (self.asha, self.ben, self.sup, self.coord, self.root, self.student):
            plain = [s["key"] for s in self.page(user, self.url, "?detail=0").context["sections"]]
            detail = [s["key"] for s in self.page(user, self.url, "?detail=1").context["sections"]]
            self.assertEqual(plain, detail, user.username)
        keys = [s["key"] for s in self.page(self.sup, self.url).context["sections"]]
        self.assertIn("capacity.attention", keys)
        self.assertIn("batches.decisions", keys)
        self.assertNotIn("capacity.attention", [s["key"] for s in self.page(self.asha, self.url).context["sections"]])

    def test_one_decision_links_straight_to_it(self):
        Batch.objects.create(code="SCI07-P", course_version=self.version, start_date=self.monday,
                             end_date=self.monday, status="pending_approval")
        html = self.html(self.sup, self.url)
        self.assertIn(f'{reverse("batches:detail", args=["SCI07-P"])}#go-live', html)
        self.assertNotIn("Go-live: sent for approval", html)
        Batch.objects.create(code="SCI07-Q", course_version=self.version, start_date=self.monday,
                             end_date=self.monday, status="pending_approval")
        html = self.html(self.sup, self.url)
        self.assertIn("Show them", html)
        self.assertIn("Go-live: sent for approval", self.html(self.sup, self.url, "?detail=1"))

    def test_student_home_has_no_switch(self):
        response = self.page(self.student, self.url, "?detail=1")
        self.assertFalse(response.context["switchable"])
        self.assertNotContains(response, 'name="detail"')


class CapacityTests(Screen):
    url = reverse("capacity:index")

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        week = Week.objects.get(version=cls.version, number=1)
        for n in range(4):  # seven topics with nobody: more checks than the plain page lists
            TopicRow.objects.create(week=week, day=3 + n, order=1, domain=cls.net, topic=f"Extra topic {n}",
                                    t_periods=1)

    def test_supervisor_two_numbers_then_four(self):
        response = self.page(self.sup, self.url)
        self.assertEqual([s["label"] for s in response.context["stats"]], ["Critical", "To check"])
        self.assertContains(response, SWITCH_OFF)
        response = self.page(self.sup, self.url, "?detail=1")
        self.assertEqual(len(response.context["stats"]), 4)
        self.assertContains(response, SWITCH_ON)

    def test_worst_few_checks_then_all(self):
        response = self.page(self.sup, self.url)
        self.assertEqual(len(response.context["issues"]), 5)
        self.assertEqual(response.context["issues"][0].kind, "unassigned")
        self.assertContains(response, "2 more. Select Show detail to list them all.")
        response = self.page(self.sup, self.url, "?detail=1")
        self.assertEqual(len(response.context["issues"]), 7)
        self.assertEqual(response.context["more_issues"], 0)

    def test_other_pages_are_in_more_for_the_same_people(self):
        pages = ["assignments", "load", "coverage", "leave"]
        for user, extra in ((self.sup, ["instructors"]), (self.coord, ["instructors"]), (self.asha, [])):
            html = self.html(user, self.url)
            more = html[html.index('class="more-menu"'):html.index("</details>")]
            for name in pages + extra:
                self.assertIn(f'href="{reverse("capacity:" + name)}"', more, (user.username, name))
            if not extra:
                self.assertNotIn(reverse("capacity:instructors"), html)
            self.assertIn('data-tour="leave-new"', html)
            self.assertIn('data-tour="capacity-attention"', html)

    def test_instructor_sees_their_load_not_the_numbers(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.row1, main_instructor=self.ben)
        response = self.page(self.ben, self.url)
        self.assertEqual(response.context["stats"], [])
        self.assertContains(response, "My load this week: 6 of 30 periods")
        self.assertNotContains(response, 'class="bar ')
        self.assertContains(self.page(self.ben, self.url, "?detail=1"), 'class="bar ')
        # Ben sees only the checks about his own topics, as before.
        self.assertTrue(all(i.row_id == self.row1.pk or i.user_id == self.ben.pk
                            for i in self.page(self.ben, self.url).context["issues"]))

    def test_each_screen_keeps_its_own_switch(self):
        self.html(self.sup, self.url, "?detail=1")
        self.assertIn(SWITCH_OFF, self.html(self.sup, reverse("home")))
        self.assertIn(SWITCH_OFF, self.html(self.sup, reverse("capacity:matrix", args=["SCI07-A"])))

    def test_student_still_refused(self):
        self.assertEqual(self.page(self.student, self.url, "?detail=1").status_code, 403)


class AssignmentsTests(Screen):
    url = reverse("capacity:matrix", args=["SCI07-A"])

    def setUp(self):
        # Knife skills is fully covered; Basic sauces and Simple joints have nobody.
        Assignment.objects.create(batch=self.batch, topic_row=self.row1, main_instructor=self.asha,
                                  standby_instructor=self.ben)

    def test_plain_lists_only_topics_that_need_attention(self):
        html = self.html(self.sup, self.url)
        self.assertIn(SWITCH_OFF, html)
        self.assertIn("2 of 3 topics need attention", html)
        self.assertIn("Basic sauces", html)
        self.assertIn("Simple joints", html)
        self.assertNotIn("Knife skills", html)
        self.assertIn('data-tour="matrix-main"', html)
        self.assertIn('data-tour="matrix-save"', html)
        self.assertNotIn("<h2>Science</h2>", html)

    def test_detail_lists_every_topic_by_domain_and_is_remembered(self):
        html = self.html(self.sup, self.url, "?detail=1")
        self.assertIn(SWITCH_ON, html)
        self.assertIn("Knife skills", html)
        self.assertIn("<h2>Science</h2>", html)
        self.assertIn("Knife skills", self.html(self.sup, self.url))
        self.assertNotIn("Knife skills", self.html(self.sup, self.url, "?detail=0"))

    def test_a_domain_filter_shows_every_topic_of_that_domain(self):
        html = self.html(self.sup, self.url, f"?domain={self.net.pk}")
        self.assertIn("Knife skills", html)
        self.assertNotIn("Simple joints", html)
        self.assertIn(f'name="domain" value="{self.net.pk}"', html)  # the switch keeps the filter

    def test_all_clear(self):
        for profile in InstructorProfile.objects.all():
            profile.qualified_domains.add(self.web)
        for row in (self.row2, self.row3):
            Assignment.objects.create(batch=self.batch, topic_row=row, main_instructor=self.ben,
                                      standby_instructor=self.asha)
        html = self.html(self.sup, self.url)
        self.assertIn("0 of 3 topics need attention", html)
        self.assertIn("All clear", html)
        self.assertNotIn("Save assignments", html)
        self.assertIn('data-tour="matrix-main"', self.html(self.sup, self.url, "?detail=1"))

    def test_an_overloaded_main_flags_the_row(self):
        for profile in InstructorProfile.objects.all():
            profile.qualified_domains.add(self.web)
        InstructorProfile.objects.filter(user=self.asha).update(max_periods_per_week=2)
        html = self.html(self.sup, self.url)
        self.assertIn("Knife skills", html)
        self.assertIn("Over capacity", html)

    def test_saving_from_the_plain_view_leaves_hidden_topics_alone(self):
        self.client.force_login(self.sup)
        self.client.post(reverse("capacity:assign_all", args=["SCI07-A"]),
                         {f"main_{self.row2.pk}": self.ben.pk, f"standby_{self.row2.pk}": self.asha.pk})
        knife = Assignment.objects.get(topic_row=self.row1)
        self.assertEqual((knife.main_instructor, knife.standby_instructor), (self.asha, self.ben))
        self.assertEqual(Assignment.objects.get(topic_row=self.row2).main_instructor, self.ben)

    def test_who_may_edit_is_unchanged(self):
        other = Batch.objects.create(code="SCI07-Z", course_version=self.version, senior_instructor=self.ben,
                                     assistant_instructor=self.asha, start_date=self.monday,
                                     end_date=self.monday + datetime.timedelta(days=30))
        url = reverse("capacity:matrix", args=[other.code])
        for query in ("", "?detail=1"):
            html = self.html(self.asha, url, query)
            self.assertNotIn('form="matrix-form"', html)
            self.assertIn("Nobody yet", html)
        self.assertIn('form="matrix-form"', self.html(self.asha, self.url))
        self.assertEqual(self.page(self.student, self.url, "?detail=1").status_code, 403)

    def test_batch_page_and_other_views_are_in_more(self):
        html = self.html(self.sup, self.url)
        more = html[html.index('class="more-menu"'):html.index("</details>")]
        self.assertIn(reverse("batches:detail", args=["SCI07-A"]), more)
        self.assertIn(reverse("capacity:coverage") + "?batch=SCI07-A", more)

    def test_tour_opens_a_batch_with_a_topic_to_fix(self):
        for profile in InstructorProfile.objects.all():
            profile.qualified_domains.add(self.web)
        done = Batch.objects.create(code="SCI07-0", course_version=self.version, status="live",
                                    start_date=self.monday - datetime.timedelta(days=7),
                                    end_date=self.monday + datetime.timedelta(days=30))
        for row in (self.row1, self.row2, self.row3):
            Assignment.objects.create(batch=done, topic_row=row, main_instructor=self.ben, standby_instructor=self.asha)
        self.assertEqual(tours._matrix(self.sup), self.url)
