"""Editions: help, tours and questions follow the feature switches, and the standalone
edition never mentions what it does not have."""
import io
import json
import re
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import GroupMapping, User
from accounts.testing import all_features, enrol_live, make_user, no_features, with_features
from config.features import TAGS
from guide import tours
from guide.content import clean_blocks, resolved_blocks
from guide.models import Faq, HelpTopic, WalkthroughStep
from ingest.datapack import apply_data_pack, check_pack, export_data_pack
from org.tests.test_terms_everywhere import TermsEverywhereCrawl, visible_text

# Words that belong to features the standalone edition does not have.
ABSENT = re.compile(r"sign-on|single sign|\bsso\b|directory|vault|\bchat\b|chat channel|group mapping|"
                    r"organisation account|sign-in service", re.I)


def load_sample():
    call_command("load_sample", verbosity=0, stdout=io.StringIO())


class SamplePackTests(TestCase):
    def test_feature_tags_in_the_sample_pack_are_known(self):
        pack = json.loads((Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json").read_text(encoding="utf-8"))
        help_ = pack["help"]
        tagged = 0
        for item in help_["topics"] + help_["walkthrough"] + help_["faq"]:
            self.assertIn(item.get("feature", ""), TAGS, item)
            tagged += bool(item.get("feature"))
            for block in item.get("blocks", []):
                self.assertIn(block.get("feature", ""), TAGS, block)
                tagged += bool(block.get("feature"))
        self.assertGreater(tagged, 30)

    def test_untagged_sample_text_never_mentions_a_feature(self):
        """Whatever is shown in every edition must make sense with everything switched off."""
        pack = json.loads((Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json").read_text(encoding="utf-8"))
        problems = []
        for topic in pack["help"]["topics"]:
            if topic.get("feature"):
                continue
            texts = [topic["title"]]
            for block in topic["blocks"]:
                if not block.get("feature"):
                    texts += [block.get("text", "")] + list(block.get("items", []))
            problems += [f"{topic['audience']}/{topic['slug']}: {t[:90]}" for t in texts if ABSENT.search(t)]
        for item in pack["help"]["walkthrough"]:
            if not item.get("feature") and ABSENT.search(item["title"] + " " + item["body"]):
                problems.append(f"tour {item['audience']} {item['order']}")
        for item in pack["help"]["faq"]:
            if not item.get("feature") and ABSENT.search(item["question"] + " " + item["answer"]):
                problems.append(f"faq {item['audience']} {item['order']}")
        self.assertEqual(problems, [])


class HelpFollowsFeaturesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with with_features(sso=True, chat=True, vault=True):
            load_sample()
        cls.root = make_user("root", tier="super_admin")
        cls.student = make_user("meera", tier="student", source="sso")

    def test_blocks_keep_their_tag_and_are_filtered_when_shown(self):
        blocks = clean_blocks([{"type": "paragraph", "text": "always"},
                               {"type": "note", "text": "vault only", "feature": "vault"},
                               {"type": "list", "items": ["no sso"], "feature": "!sso"},
                               {"type": "paragraph", "text": "bad tag is dropped to always", "feature": "nonsense"}])
        self.assertEqual([b.get("feature", "") for b in blocks], ["", "vault", "!sso", ""])
        with with_features(sso=False, chat=False, vault=False):
            self.assertEqual(len(resolved_blocks(blocks)), 3)
        with with_features(sso=True, chat=True, vault=True):
            self.assertEqual(len(resolved_blocks(blocks)), 3)
            self.assertIn("vault only", json.dumps(resolved_blocks(blocks)))

    @no_features
    def test_topic_for_a_feature_is_hidden_and_gives_404(self):
        self.client.force_login(self.root)
        self.assertEqual(self.client.get(reverse("guide:topic", args=["groups"])).status_code, 404)
        index = self.client.get(reverse("guide:index")).content.decode()
        self.assertNotIn("Group mapping", index)
        self.assertNotIn(reverse("guide:topic", args=["groups"]), self.client.get(reverse("guide:edit")).content.decode())
        topic = HelpTopic.objects.get(audience="super_admin", slug="groups")
        self.assertEqual(self.client.get(reverse("guide:edit_topic", args=[topic.pk])).status_code, 404)

    @all_features
    def test_topic_is_there_with_the_feature(self):
        self.client.force_login(self.root)
        self.assertEqual(self.client.get(reverse("guide:topic", args=["groups"])).status_code, 200)

    def test_questions_follow_features(self):
        self.client.force_login(self.student)
        with with_features(sso=False, chat=False, vault=False):
            page = visible_text(self.client.get(reverse("guide:index")).content.decode())
            self.assertIn("Where do I get my lab sign-in details?", page)
            self.assertNotRegex(page, ABSENT)
        with with_features(sso=True, chat=True, vault=True):
            page = visible_text(self.client.get(reverse("guide:index")).content.decode())
            self.assertIn("password vault", page)
            self.assertNotIn("Where do I get my lab sign-in details?", page)

    def test_tours_skip_steps_of_absent_features(self):
        from org.models import SiteSettings

        site = SiteSettings.get()  # a launch button is only on the page once its address is saved
        site.links = {"lab_url": "/lab/", "vault_url": "/vault/", "chat_url": "/chat/"}
        site.save()
        enrol_live(self.student)
        with with_features(sso=False, chat=False, vault=False):
            student = [s["target"] for s in tours.tour_steps(self.student, "student")]
            admin = [s["target"] for s in tours.tour_steps(self.root, "super_admin")]
            self.assertNotIn("student-vault", student)
            self.assertNotIn("student-chat", student)
            self.assertEqual(student[0], "student-lab")
            words = " ".join(s["title"] + " " + s["body"] for a in ("student", "super_admin")
                             for s in tours.tour_steps(self.root, a))
            self.assertNotRegex(words, ABSENT)
        with with_features(sso=True, chat=True, vault=True):
            self.assertEqual([s["target"] for s in tours.tour_steps(self.student, "student")][:3],
                             ["student-vault", "student-chat", "student-lab"])
            self.assertGreater(len(tours.tour_steps(self.root, "super_admin")), len(admin))

    @no_features
    def test_a_tour_whose_steps_are_all_for_absent_features_is_not_offered(self):
        WalkthroughStep.objects.filter(audience="student").update(feature="vault")
        self.assertIsNone(tours.offer_for(self.student))
        self.assertEqual(tours.tours_for(self.student), [])

    def test_editor_keeps_the_other_editions_blocks(self):
        """Saving a topic where a feature is off must not lose the blocks written for it."""
        topic = HelpTopic.objects.get(audience="student", slug="home")
        before = clean_blocks(topic.blocks)
        self.assertTrue(any(b.get("feature") == "vault" for b in before))
        self.client.force_login(self.root)
        with with_features(sso=False, chat=False, vault=False):
            page = self.client.get(reverse("guide:edit_topic", args=[topic.pk]))
            rows = page.context["rows"]
            self.assertTrue(any(r["hidden"] for r in rows))
            self.assertNotRegex(visible_text(page.content.decode()), ABSENT)
            data = {"title": topic.title, "audience": topic.audience, "slug": topic.slug, "order": topic.order,
                    "block_type": [r["type"] for r in rows], "block_text": [r["text"] for r in rows],
                    "block_feature": [r["feature"] for r in rows]}
            response = self.client.post(reverse("guide:edit_topic", args=[topic.pk]), data)
            self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        topic.refresh_from_db()
        self.assertEqual(clean_blocks(topic.blocks), before)


class DataPackEditionTests(TestCase):
    PACK = {
        "schema": "training-os-datapack/1",
        "help": {
            "topics": [{"audience": "student", "slug": "vault-tips", "title": "Vault tips", "feature": "vault",
                        "blocks": [{"type": "paragraph", "text": "Use it."}]}],
            "walkthrough": [{"audience": "student", "order": 1, "url_name": "home", "target": "student-chat",
                             "title": "Chat", "body": "Ask here.", "feature": "chat"}],
            "faq": [{"audience": "student", "question": "Where?", "answer": "There.", "feature": "!vault"}],
        },
        "group_mappings": [{"external_group": "trn-instructors", "tier": "instructor"}],
    }

    @no_features
    def test_without_sign_on_group_mappings_are_left_out_with_a_notice(self):
        notices = check_pack(self.PACK)
        self.assertEqual(len(notices), 1)
        self.assertIn("group_mappings", notices[0])
        summary = apply_data_pack(self.PACK)
        self.assertEqual(summary["errors"], [])
        self.assertFalse(GroupMapping.objects.exists())
        self.assertEqual(HelpTopic.objects.get(slug="vault-tips").feature, "vault")
        self.assertEqual(WalkthroughStep.objects.get().feature, "chat")
        self.assertEqual(Faq.objects.get().feature, "!vault")
        self.assertNotIn("group_mappings", export_data_pack())
        # The notice reaches the person on the preview page, and the pack still loads.
        self.client.force_login(make_user("root", tier="super_admin"))
        page = self.client.post(reverse("ingest:pack"), {"text": json.dumps(self.PACK)}, follow=True)
        self.assertContains(page, "does not use")
        self.assertNotContains(page, "trn-instructors")

    @all_features
    def test_with_sign_on_mappings_load_and_tags_round_trip(self):
        self.assertEqual(check_pack(self.PACK), [])
        apply_data_pack(self.PACK)
        self.assertTrue(GroupMapping.objects.filter(external_group="trn-instructors").exists())
        out = export_data_pack()
        self.assertEqual(len(out["group_mappings"]), 1)
        self.assertEqual(out["help"]["topics"][0]["feature"], "vault")
        self.assertEqual(out["help"]["faq"][0]["feature"], "!vault")
        again = apply_data_pack(out, dry_run=True)
        self.assertEqual((again["sections"]["help"]["new"], again["sections"]["help"]["changed"]), (0, 0))

    def test_unknown_feature_tag_is_refused_in_plain_words(self):
        pack = {"schema": "training-os-datapack/1", "help": {"faq": [
            {"audience": "student", "question": "Q", "answer": "A", "feature": "telepathy"}]}}
        summary = apply_data_pack(pack)
        self.assertIn("feature", json.dumps(summary["errors"]))
        self.assertFalse(Faq.objects.filter(question="Q").exists())


@no_features
class StandaloneNeverMentionsAbsentFeatures(TestCase):
    """Every main page, for every role, with everything switched off."""

    @classmethod
    def setUpTestData(cls):
        load_sample()
        call_command("load_demo", verbosity=0, stdout=io.StringIO())
        cls.admin = make_user("crawl.admin", tier="super_admin", display_name="Crawl Admin")
        cls.people = {
            "super_admin": cls.admin,
            "supervisor": User.objects.get(username="asha.verma"),
            "coordinator": User.objects.get(username="daniel.dsouza"),
            "instructor": User.objects.get(username="ravi.nair"),
        }
        from capacity.models import Enrollment

        student = make_user("meera.joshi", tier="student", display_name="Meera Joshi")
        Enrollment.objects.filter(username="meera.joshi").update(student=student, status="active")
        cls.people["student"] = student
        cls._write_audit_entries()

    @classmethod
    def _write_audit_entries(cls):
        """Audit entries whose stored before-and-after carry the fields of every feature, as
        the entries of a batch and of the settings always do."""
        from accounts.audit import audit, snapshot
        from capacity.models import Batch
        from org.models import SiteSettings

        batch = Batch.objects.order_by("code").first()
        before = snapshot(batch)
        batch.strength += 1
        batch.save()
        audit(cls.admin, "batch.update", batch, before, snapshot(batch))
        site = SiteSettings.get()
        before = snapshot(site)
        site.links = {"lab_url": "/lab/", "vault_url": "/safe/", "chat_url": "/talk/", "sso_account_url": "/me/"}
        site.save()
        audit(cls.admin, "settings.update", site, before, snapshot(site), summary="Settings changed: links")

    def _audit_detail_urls(self):
        """One audit entry of every kind of action, newest first."""
        from accounts.models import AuditEvent

        newest = {}
        for pk, action in AuditEvent.objects.order_by("-id").values_list("pk", "action"):
            newest.setdefault(action, pk)
        self.assertIn("batch.update", newest)
        self.assertIn("settings.update", newest)
        return [reverse("ops:audit_detail", args=[pk]) for pk in newest.values()]

    def test_audit_detail_leaves_out_the_fields_of_absent_features(self):
        from accounts.models import AuditEvent

        self.client.force_login(self.admin)
        for action in ("batch.update", "settings.update"):
            event = AuditEvent.objects.filter(action=action).latest("id")
            page = self.client.get(reverse("ops:audit_detail", args=[event.pk]))
            text = visible_text(page.content.decode())
            self.assertNotRegex(text, ABSENT, action)
            for word in ("External group", "/safe/", "/talk/", "/me/"):
                self.assertNotIn(word, text, action)
        self.assertContains(page, "/lab/")
        with self.settings(FEATURES={"sso": True, "chat": True, "vault": True}):
            event = AuditEvent.objects.filter(action="batch.update").latest("id")
            full = visible_text(self.client.get(reverse("ops:audit_detail", args=[event.pk])).content.decode())
            for word in ("External group", "Vault collection", "Chat channel"):
                self.assertIn(word, full)

    def test_sample_loaded_here_has_no_group_mappings(self):
        self.assertFalse(GroupMapping.objects.exists())

    def test_no_page_mentions_them(self):
        problems = []
        for role, user in self.people.items():
            self.client.force_login(user)
            session = self.client.session
            session["tour_offer"] = True
            session.save()
            read = 0
            urls = TermsEverywhereCrawl._urls(self, user) + [reverse("guide:index")] + self._audit_detail_urls()
            for url in dict.fromkeys(urls):
                response = self.client.get(url)
                if response.status_code != 200:
                    continue
                read += 1
                text = visible_text(response.content.decode())
                if "-----" in text:  # a choice list still showing the framework's blank placeholder
                    where = text.find("-----")
                    problems.append(f"{role} {url}: placeholder dashes in “…{text[max(0, where - 60):where + 20]}…”")
                for found in sorted({m.group(0).lower() for m in ABSENT.finditer(text)}):
                    where = ABSENT.search(text).start()
                    problems.append(f"{role} {url}: “{found}” in “…{text[max(0, where - 60):where + 70]}…”")
            self.assertGreaterEqual(read, {"student": 6}.get(role, 30), f"{role} could read only {read} pages")
            # Every tour this person can replay.
            for tour in tours.tours_for(user):
                for step in tours.tour_steps(user, tour["audience"]):
                    if ABSENT.search(step["title"] + " " + step["body"]):
                        problems.append(f"{role} tour {tour['audience']}: {step['title']}")
            self.client.logout()
        # Signed out: the sign-in pages.
        for name in ("login", "login_local", "password_forgotten"):
            text = visible_text(self.client.get(reverse(name)).content.decode())
            if ABSENT.search(text):
                problems.append(f"signed out {name}: {ABSENT.search(text).group(0)}")
        self.assertEqual(problems, [], "\n" + "\n".join(problems[:60]) + f"\n({len(problems)} in all)")

    def test_onboarding_and_student_home_in_standalone(self):
        from capacity.models import Batch
        from org.models import SiteSettings

        site = SiteSettings.get()
        site.links = {"lab_url": "/lab/", "vault_url": "/vault/", "chat_url": "/chat/"}
        site.student_portal_enabled = True
        site.save()
        self.client.force_login(self.people["student"])
        home = self.client.get(reverse("home")).content.decode()
        self.assertIn('href="/lab/"', home)
        self.assertNotIn('href="/vault/"', home)
        self.assertNotIn('href="/chat/"', home)
        self.assertNotRegex(visible_text(home), ABSENT)
        self.client.force_login(self.admin)
        batch = Batch.objects.order_by("code").first()
        page = self.client.get(reverse("batches:onboarding", args=[batch.code]))
        self.assertNotRegex(visible_text(page.content.decode()), ABSENT)
        self.assertContains(page, "Make first sign-in slips")
        for kind in ("group", "vault", "chat"):
            try:
                url = reverse("batches:onboarding_export", args=[batch.code, kind])
            except Exception:
                continue
            self.assertEqual(self.client.get(url).status_code, 404, kind)
        form = self.client.get(reverse("batches:edit", args=[batch.code])).content.decode()
        for name in ("external_group", "vault_collection", "chat_channel"):
            self.assertNotIn(f'name="{name}"', form)
