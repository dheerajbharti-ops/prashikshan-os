import json
import re
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone

from accounts.models import AuditEvent, User
from accounts.testing import make_user, all_features, enrol_live, no_features, with_features
from guide import tours
from guide.content import clean_blocks, seed_standard_help, standard_help
from guide.models import Faq, HelpTopic, WalkthroughStep
from guide.pagemap import slugs_for
from guide.views import find_topic_slug
from org.models import SiteSettings

OFFER = 'id="tour-offer"'


def url_names(resolver=None, namespace=""):
    """Every named URL in the project, as "namespace:name"."""
    found = []
    for entry in (resolver or get_resolver()).url_patterns:
        if isinstance(entry, URLResolver):
            inner = f"{namespace}{entry.namespace}:" if entry.namespace else namespace
            found += url_names(entry, inner)
        elif isinstance(entry, URLPattern) and entry.name:
            found.append(namespace + entry.name)
    return found


def tour_keys_in_templates():
    """Every data-tour value a template can render."""
    keys = set()
    roots = [Path(settings.BASE_DIR) / "templates"]
    for root in roots:
        for path in root.rglob("*.html"):
            keys.update(re.findall(r'data-tour="([^"{]+)"', path.read_text(encoding="utf-8")))
    for py in ("config/views.py", "ops/views.py"):
        keys.update(re.findall(r'"((?:student|admin)-[a-z]+)"', (Path(settings.BASE_DIR) / py).read_text(encoding="utf-8")))
    keys.update(f"nav-{k}" for k in ("home", "planner", "tasks", "courses", "capacity", "batches", "guide", "ops"))
    keys.update({"matrix-main", "matrix-standby", "capacity-attention"})
    return keys


class HelpData(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_standard_help()


class StandardHelpTests(HelpData):
    def test_every_audience_starts_with_its_scope(self):
        for audience in tours.ALL_AUDIENCES:
            first = HelpTopic.objects.filter(audience=audience).order_by("order", "title").first()
            self.assertEqual((first.slug, first.title), ("scope", "What you can and cannot do here"), audience)
            words = json.dumps(first.blocks)
            self.assertIn("cannot", words)
            self.assertTrue(clean_blocks(first.blocks))

    def test_blocks_are_well_formed_and_generic(self):
        for item in standard_help()["topics"]:
            self.assertEqual(clean_blocks(item["blocks"]), item["blocks"], item["slug"])
        text = json.dumps(standard_help())
        self.assertNotRegex(text, r"https?://")
        self.assertNotIn("<", text)

    def test_tours_have_five_to_eight_steps_on_real_controls(self):
        keys = tour_keys_in_templates()
        for audience in tours.ALL_AUDIENCES:
            steps = list(WalkthroughStep.objects.filter(audience=audience, flow="basics"))
            self.assertTrue(5 <= len(steps) <= 8, f"{audience}: {len(steps)} steps")
            for step in steps:
                self.assertIn(step.target, keys, f"{audience} step {step.order} points at a control that does not exist")
                if step.url_name in tours.EXAMPLES:
                    _, fallback, fallback_target, words = tours.EXAMPLES[step.url_name]
                    reverse(fallback)
                    self.assertIn(fallback_target, keys)
                    self.assertLessEqual(words.count(". "), 1, f"one sentence per step: {words}")
                else:
                    reverse(step.url_name)
                self.assertLessEqual(step.body.count(". "), 1, f"one sentence per step: {step.body}")

    def test_seeding_twice_changes_nothing(self):
        again = seed_standard_help()
        self.assertEqual(again.totals()["new"], 0)
        self.assertEqual(again.totals()["changed"], 0)

    def test_every_page_has_a_help_topic(self):
        root = make_user("root", tier="super_admin")
        missing = [name for name in url_names() if not find_topic_slug(root, name)]
        self.assertEqual(missing, [])

    def test_pages_each_role_uses_have_their_own_topic(self):
        asha = make_user("asha")
        for name in url_names():
            if name.split(":")[0] in ("planner", "tasks", "courses", "capacity", "batches") or name in ("home", "notifications"):
                self.assertTrue(find_topic_slug(asha, name), name)
        kiran = make_user("kiran", tier="student")
        for name in ("home", "courses:index", "courses:timetable", "notifications", "password_change"):
            self.assertTrue(find_topic_slug(kiran, name), name)
        self.assertEqual(find_topic_slug(kiran, "ops:backup"), "")
        self.assertEqual(slugs_for("no:such"), [])


class HelpPagesTests(HelpData):
    def test_reader_sees_only_their_role(self):
        self.client.force_login(make_user("asha"))
        page = self.client.get(reverse("guide:index")).content.decode()
        self.assertIn("Record leave and arrange cover", page)
        self.assertNotIn("Backup and restore", page)
        self.assertNotIn("The stale queue", page)
        self.assertNotIn("Edit help", page)
        self.assertEqual(self.client.get(reverse("guide:topic", args=["backup"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("guide:topic", args=["stale"])).status_code, 404)

    def test_flags_add_their_sections(self):
        self.client.force_login(make_user("meera", is_supervisor=True))
        page = self.client.get(reverse("guide:index")).content.decode()
        self.assertIn("Fix capacity warnings", page)
        self.assertIn("Open the audit trail", page)
        self.assertNotIn("The stale queue", page)
        both = self.client.get(reverse("guide:topic", args=["scope"])).content.decode()
        self.assertIn("You are signed in as a teacher.", both)
        self.assertIn("supervisor role", both)

    def test_student_scope_matches_what_a_student_can_reach(self):
        kiran = make_user("kiran", tier="student")
        self.client.force_login(kiran)
        scope = self.client.get(reverse("guide:topic", args=["scope"])).content.decode()
        self.assertIn("You cannot", scope)
        self.assertIn("planner, tasks, capacity", scope)
        for name in ("planner:index", "tasks:index", "capacity:index", "ops:index", "guide:edit"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

    def test_super_admin_reads_everything(self):
        self.client.force_login(make_user("root", tier="super_admin"))
        page = self.client.get(reverse("guide:index")).content.decode()
        for words in ("Backup and restore", "The stale queue", "Your Home page", "Edit help"):
            self.assertIn(words, page)

    def test_question_mark_opens_the_topic_for_the_page(self):
        self.client.force_login(make_user("asha"))
        response = self.client.get(reverse("guide:index"), {"page": "capacity:leave_new"})
        self.assertRedirects(response, reverse("guide:topic", args=["leave"]))
        response = self.client.get(reverse("guide:index"), {"page": "ops:backup"})
        self.assertContains(response, "no separate guide for that page")
        self.assertEqual(self.client.get(reverse("guide:index"), {"page": "x" * 500}).status_code, 200)

    def test_every_page_links_to_help_with_its_own_key(self):
        self.client.force_login(make_user("asha"))
        page = self.client.get(reverse("planner:index")).content.decode()
        self.assertIn(f'{reverse("guide:index")}?page=planner%3Aindex', page)

    def test_licence_page_shows_name_version_licence_and_credit(self):
        self.client.force_login(make_user("kiran", tier="student"))
        page = self.client.get(reverse("guide:licence")).content.decode()
        for words in ("Prashikshan OS", settings.APP_VERSION, "Apache License, Version 2.0",
                      "Prashikshan OS — created by Dheeraj Bharti"):
            self.assertIn(words, page)

    def test_no_inline_code_on_help_pages(self):
        self.client.force_login(make_user("root", tier="super_admin"))
        for url in (reverse("guide:index"), reverse("guide:topic", args=["scope"]), reverse("guide:edit")):
            page = self.client.get(url).content.decode()
            self.assertNotRegex(page, r"\sstyle=|\son[a-z]+=\"")
            for tag in re.findall(r"<script[^>]*>", page):
                self.assertTrue("src=" in tag or 'type="application/json"' in tag, tag)

    def test_empty_help_explains_itself(self):
        HelpTopic.objects.all().delete()
        Faq.objects.all().delete()
        self.client.force_login(make_user("asha"))
        self.assertContains(self.client.get(reverse("guide:index")), "Ask your administrator")
        self.client.force_login(make_user("root", tier="super_admin"))
        self.assertContains(self.client.get(reverse("guide:index")), "Load the standard help")
        self.client.post(reverse("guide:seed"))
        self.assertTrue(HelpTopic.objects.filter(audience="student", slug="scope").exists())


class WalkthroughTests(HelpData):
    def sign_in(self, user):
        self.client.logout()
        self.client.force_login(user)

    def test_offered_on_every_sign_in_until_acknowledged_and_never_after(self):
        asha = make_user("asha")
        self.sign_in(asha)
        first = self.client.get(reverse("home")).content.decode()
        self.assertIn(OFFER, first)
        self.assertIn("Show me around (about 2 minutes)", first)
        self.assertIn("I've understood, don't show this again", first)
        self.assertIn(">Start</button>", first)
        self.assertIn(">Later</button>", first)
        # Once per sign-in, not on every page.
        self.assertNotIn(OFFER, self.client.get(reverse("planner:index")).content.decode())
        # Next sign-in: offered again.
        self.sign_in(asha)
        self.assertIn(OFFER, self.client.get(reverse("home")).content.decode())
        # Tick the box: never again.
        self.assertEqual(self.client.post(reverse("guide:tour_ack") + "?all=1").status_code, 204)
        asha.refresh_from_db()
        self.assertTrue(asha.walkthrough_ack)
        for _ in range(2):
            self.sign_in(asha)
            self.assertNotIn(OFFER, self.client.get(reverse("home")).content.decode())

    def test_finishing_the_tour_counts_as_understood(self):
        kiran = make_user("kiran", tier="student")
        self.sign_in(kiran)
        self.client.post(reverse("guide:tour_ack") + "?flow=student")
        kiran.refresh_from_db()
        self.assertTrue(kiran.walkthrough_ack)
        self.assertIn("student", kiran.walkthrough_seen)

    def test_two_roles_are_offered_one_tour_at_a_time(self):
        meera = make_user("meera", is_supervisor=True)
        self.assertEqual(tours.offer_for(meera)["audience"], "instructor")
        self.sign_in(meera)
        self.client.post(reverse("guide:tour_ack") + "?flow=instructor")
        meera.refresh_from_db()
        self.assertFalse(meera.walkthrough_ack)
        self.assertEqual(tours.offer_for(meera)["audience"], "supervisor")
        self.client.post(reverse("guide:tour_ack") + "?flow=supervisor")
        meera.refresh_from_db()
        self.assertTrue(meera.walkthrough_ack)
        self.assertIsNone(tours.offer_for(meera))

    def test_someone_elses_flow_cannot_be_acknowledged(self):
        asha = make_user("asha")
        self.sign_in(asha)
        self.client.post(reverse("guide:tour_ack") + "?flow=super_admin")
        asha.refresh_from_db()
        self.assertEqual(asha.walkthrough_seen, {})
        self.assertFalse(asha.walkthrough_ack)
        self.assertEqual(self.client.get(reverse("guide:tour_ack")).status_code, 405)

    @all_features
    def test_tour_is_only_for_the_users_audience(self):
        site = SiteSettings.get()  # a launch button is only on the page once its address is saved
        site.links = {"lab_url": "/lab/", "vault_url": "/vault/", "chat_url": "/chat/"}
        site.save()
        kiran = make_user("kiran", tier="student", source="sso")
        enrol_live(kiran)
        self.sign_in(kiran)
        page = self.client.get(reverse("home")).content.decode()
        steps = json.loads(re.search(r'<script id="tour-offer-steps" type="application/json">(.*?)</script>', page, re.S).group(1))
        self.assertEqual([s["target"] for s in steps][:3], ["student-vault", "student-chat", "student-lab"])
        self.assertNotIn("planner-new", page)
        self.assertNotIn("backup-now", page)
        self.assertEqual([t["audience"] for t in tours.tours_for(kiran)], ["student"])
        asha = make_user("asha", is_coordinator=True)
        self.assertEqual([t["audience"] for t in tours.tours_for(asha)], ["instructor", "coordinator"])
        self.sign_in(asha)
        help_page = self.client.get(reverse("guide:index")).content.decode()
        self.assertIn('id="tour-steps-coordinator"', help_page)
        self.assertNotIn('id="tour-steps-supervisor"', help_page)
        self.assertNotIn('id="tour-steps-super_admin"', help_page)

    def test_steps_fall_back_to_a_list_page_without_an_example(self):
        asha = make_user("asha")
        steps = {s["title"]: s for s in tours.tour_steps(asha, "instructor")}
        self.assertEqual(steps["Tick a checklist item"]["url"], reverse("planner:index"))
        self.assertEqual(steps["Add an activity"]["url"], reverse("planner:index"))

    def test_a_step_without_an_example_points_at_the_list_and_says_so(self):
        """On the list page the step points at the first record (or at nothing), with words
        about that page: never at a tab or button that has nothing to do with the step."""
        from planner.models import Activity, Category, ChecklistItem, Phase, Task
        from org.models import Department

        asha = make_user("asha")
        steps = {s["title"]: s for s in tours.tour_steps(asha, "instructor")}
        tick, update = steps["Tick a checklist item"], steps["Update a task"]
        self.assertEqual((tick["url"], tick["target"]), (reverse("planner:index"), "activity-first"))
        self.assertIn("None of your activities has a checklist yet", tick["body"])
        self.assertEqual((update["url"], update["target"]), (reverse("tasks:index"), "task-first"))
        self.assertIn("You have no open task yet", update["body"])
        # An empty list has nothing to point at: the unrelated controls are not marked instead.
        self.sign_in(asha)
        for url, wrong in ((tick["url"], tick["target"]), (update["url"], update["target"])):
            self.assertNotContains(self.client.get(url), f'data-tour="{wrong}"')
        # With a record in the list, its first row carries the mark.
        today = timezone.localdate()
        category = Category.objects.first() or Category.objects.create(key="talk", label="Talk")
        other = Activity.objects.create(title="Someone else's day", category=category, start_date=today,
                                        end_date=today, owner=make_user("ben"))
        ChecklistItem.objects.create(activity=other, phase=Phase.objects.first() or Phase.objects.create(
            key="before", label="Before", order=1), text="Book the hall")
        self.assertContains(self.client.get(reverse("planner:index")), 'data-tour="activity-first"', count=1)
        again = {s["title"]: s for s in tours.tour_steps(asha, "instructor")}
        self.assertEqual(again["Tick a checklist item"]["target"], "activity-first",
                         "an activity she cannot tick is not an example")
        # Once she has her own, the step opens it and uses its own words.
        mine = Activity.objects.create(title="My day", category=category, start_date=today, end_date=today, owner=asha)
        ChecklistItem.objects.create(activity=mine, phase=Phase.objects.first(), text="Print the list")
        dept = Department.objects.first() or Department.objects.create(code="ACAD", name="Academic")
        task = Task.objects.create(title="Order aprons", department=dept, originator=asha, assignee=asha,
                                   start_date=today, target_date=today)
        self.assertContains(self.client.get(reverse("tasks:index")), 'data-tour="task-first"', count=1)
        real = {s["title"]: s for s in tours.tour_steps(asha, "instructor")}
        self.assertEqual((real["Tick a checklist item"]["url"], real["Tick a checklist item"]["target"]),
                         (reverse("planner:activity", args=[mine.pk]), "checklist-item"))
        self.assertEqual((real["Update a task"]["url"], real["Update a task"]["target"]),
                         (reverse("tasks:detail", args=[task.code]), "task-update"))
        self.assertNotIn("yet", real["Update a task"]["body"])
        page = self.client.get(real["Tick a checklist item"]["url"])
        self.assertContains(page, 'data-tour="checklist-item"')

    def test_no_offer_without_steps_or_role(self):
        WalkthroughStep.objects.all().delete()
        self.sign_in(make_user("asha"))
        self.assertNotIn(OFFER, self.client.get(reverse("home")).content.decode())

    @all_features
    def test_student_launch_buttons_carry_tour_keys(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "/vault/", "chat_url": "/chat/", "lab_url": "/lab/"}
        site.save()
        kiran = make_user("kiran", tier="student", source="sso")  # the vault and chat are for directory students
        enrol_live(kiran)
        self.sign_in(kiran)
        page = self.client.get(reverse("home")).content.decode()
        for key in ("student-vault", "student-chat", "student-lab"):
            self.assertRegex(page, rf'class="launch-btn"[^>]*data-tour="{key}"')


class DirectoryOnlyServicesTests(HelpData):
    """Round 3: the vault and chat open only with a directory account, so a local-account student
    gets no vault/chat buttons, tour steps or help parts (the practice lab stays for everyone)."""

    def setUp(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "/vault/", "chat_url": "/chat/", "lab_url": "/lab/"}
        site.save()
        self.local = make_user("lena", tier="student")
        self.sso = make_user("sam", tier="student", source="sso")
        enrol_live(self.local, "LIVE-01")
        enrol_live(self.sso, "LIVE-01")

    def titles(self, user):
        return [s["title"] for s in tours.tour_steps(user, "student")]

    @all_features
    def test_launch_buttons_and_tour_steps_follow_the_sign_in_way(self):
        self.client.force_login(self.local)
        page = self.client.get(reverse("home")).content.decode()
        self.assertNotIn("student-vault", page)
        self.assertNotIn("student-chat", page)
        self.assertIn('data-tour="student-lab"', page)
        self.assertEqual(self.titles(self.local), ["Practice lab", "Your timetable", "Help"])
        self.assertEqual(self.titles(self.sso), ["Password vault", "Chat", "Practice lab", "Your timetable", "Help"])
        self.assertNotIn("single sign-on", json.dumps(tours.tour_steps(self.local, "student")))
        self.client.force_login(self.sso)
        page = self.client.get(reverse("home")).content.decode()
        for key in ("student-vault", "student-chat", "student-lab"):
            self.assertIn(f'data-tour="{key}"', page)

    @all_features
    def test_lab_step_follows_the_batches_lab_address(self):
        from capacity.models import Batch

        site = SiteSettings.get()
        site.links = {"vault_url": "/vault/", "chat_url": "/chat/"}  # no site-wide lab address
        site.save()
        self.assertNotIn("Practice lab", self.titles(self.local))  # the batch has no lab address either
        Batch.objects.filter(code="LIVE-01").update(lab_url="https://lab.one.test/")
        self.assertEqual(self.titles(self.local), ["Practice lab", "Your timetable", "Help"])
        self.assertEqual(self.titles(self.sso)[:3], ["Password vault", "Chat", "Practice lab"])
        # the site-wide address still counts (batches without their own use it)
        Batch.objects.filter(code="LIVE-01").update(lab_url="")
        site.links["lab_url"] = "/lab/"
        site.save()
        self.assertIn("Practice lab", self.titles(self.local))

    @all_features
    def test_the_tour_the_page_offers_has_no_gaps(self):
        self.client.force_login(self.local)
        page = self.client.get(reverse("guide:index")).content.decode()
        start = page.index('id="tour-steps-student"')
        data = json.loads(page[page.index(">", start) + 1:page.index("</script>", start)])
        self.assertEqual(len(data), 3)  # every step in the data can be shown: "Step 3 of 3" at the end
        self.assertNotIn("vault", json.dumps(data).lower())

    @all_features
    def test_help_topic_shows_the_vault_and_chat_parts_to_directory_students_only(self):
        url = reverse("guide:topic", args=["home"])
        self.client.force_login(self.sso)
        page = self.client.get(url).content.decode()
        self.assertIn("Use single sign-on", page)
        self.assertIn("Sign in with your directory account", page)
        self.assertNotIn("open only with a directory (organisation) account", page)
        self.client.force_login(self.local)
        page = self.client.get(url).content.decode()
        self.assertNotIn("Use single sign-on", page)
        self.assertNotIn("Sign in with your directory account", page)
        self.assertNotIn("details from your vault", page)
        self.assertIn("Password vault and Chat open only with a directory (organisation) account", page)
        self.assertIn("lab details your teacher gives you", page)
        # a Super Admin reading student help still sees it all
        self.client.force_login(make_user("root", tier="super_admin"))
        self.assertIn("Use single sign-on", self.client.get(url).content.decode())

    @with_features(chat=True, vault=False)
    def test_only_features_that_are_on_are_named(self):
        self.client.force_login(self.local)
        page = self.client.get(reverse("guide:topic", args=["home"])).content.decode()
        self.assertIn("Chat opens only with a directory (organisation) account", page)
        self.assertNotIn("Password vault and", page)

    @no_features
    def test_standalone_help_and_tour_are_unchanged(self):
        self.client.force_login(self.local)
        page = self.client.get(reverse("guide:topic", args=["home"])).content.decode()
        self.assertNotIn("directory", page)
        self.assertEqual(self.titles(self.local), ["Practice lab", "Your timetable", "Help"])


class EditorTests(HelpData):
    def setUp(self):
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def test_only_super_admin_edits(self):
        self.client.force_login(make_user("meera", is_supervisor=True))
        topic = HelpTopic.objects.get(audience="instructor", slug="leave")
        for url in (reverse("guide:edit"), reverse("guide:edit_new"), reverse("guide:edit_topic", args=[topic.pk])):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(reverse("guide:edit_delete", args=[topic.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("guide:seed")).status_code, 403)

    def test_edit_blocks_and_audit(self):
        topic = HelpTopic.objects.get(audience="instructor", slug="leave")
        response = self.client.post(reverse("guide:edit_topic", args=[topic.pk]), {
            "title": "Time away", "audience": "instructor", "slug": "leave", "order": 40,
            "block_type": ["paragraph", "steps", "note", "paragraph"],
            "block_text": ["Tell us before you go.", "Open Capacity\n\nSelect Record leave", "<b>Plain</b> text only", ""],
        })
        self.assertRedirects(response, reverse("guide:edit"))
        topic.refresh_from_db()
        self.assertEqual(topic.blocks, [
            {"type": "paragraph", "text": "Tell us before you go."},
            {"type": "steps", "items": ["Open Capacity", "Select Record leave"]},
            {"type": "note", "text": "<b>Plain</b> text only"},
        ])
        self.assertTrue(AuditEvent.objects.filter(action="helptopic.update", actor=self.root).exists())
        page = self.client.get(reverse("guide:topic", args=["leave"])).content.decode()
        self.assertIn("&lt;b&gt;Plain&lt;/b&gt; text only", page)
        self.assertIn("<li>Select Record leave</li>", page)

    def test_new_topic_rules(self):
        data = {"title": "House rules", "audience": "student", "slug": "edit", "order": 90,
                "block_type": ["paragraph"], "block_text": ["Be kind."]}
        self.assertContains(self.client.post(reverse("guide:edit_new"), data), "used by the system")
        data["slug"] = "scope"
        self.assertContains(self.client.post(reverse("guide:edit_new"), data), "already a topic")
        data["slug"] = "house-rules"
        self.assertRedirects(self.client.post(reverse("guide:edit_new"), data), reverse("guide:edit"))
        topic = HelpTopic.objects.get(slug="house-rules")
        self.client.post(reverse("guide:edit_delete", args=[topic.pk]))
        self.assertFalse(HelpTopic.objects.filter(slug="house-rules").exists())
        self.assertEqual(User.objects.count(), 1)


class SecondRoleTourTests(HelpData):
    """Whose tours a person is offered, and whose help they are reading."""

    def test_ticking_the_box_on_the_first_offer_keeps_the_second_roles_tour(self):
        meera = make_user("meera2", is_supervisor=True)
        self.client.force_login(meera)
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn('data-ack-url="/help/tour/ack/?flow=instructor"', page)
        self.assertNotIn("all=1", page)
        self.client.post(reverse("guide:tour_ack") + "?flow=instructor")  # what the tick box sends
        meera.refresh_from_db()
        self.assertFalse(meera.walkthrough_ack)
        self.assertEqual(tours.offer_for(meera)["audience"], "supervisor")
        self.client.post(reverse("guide:tour_ack") + "?flow=supervisor")
        meera.refresh_from_db()
        self.assertTrue(meera.walkthrough_ack)

    def test_one_role_is_finished_by_one_tick(self):
        kiran = make_user("kiran2", tier="student")
        self.client.force_login(kiran)
        self.client.post(reverse("guide:tour_ack") + "?flow=student")
        kiran.refresh_from_db()
        self.assertTrue(kiran.walkthrough_ack)

    def test_super_admin_is_offered_only_their_own_tour_and_told_whose_help_they_read(self):
        root = make_user("root2", tier="super_admin")
        self.client.force_login(root)
        page = self.client.get(reverse("guide:index")).content.decode()
        self.assertIn('id="tour-steps-super_admin"', page)
        self.assertNotIn('id="tour-steps-student"', page)
        topic = self.client.get(reverse("guide:index"), {"page": "batches:index"}, follow=True)
        self.assertContains(topic, "Written for")
        self.assertContains(topic, "You are reading it as")
