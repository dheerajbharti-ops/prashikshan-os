"""Terminology has one source of truth.

The crawl renames every term to a made-up word, loads the sample school and reads the
main pages as each role: no default label may remain in what a person can read.
"""
import json
import re
from html.parser import HTMLParser

from django.apps import apps
from django.core.management import call_command
from django.db import models
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from accounts.testing import make_user
from org.models import SiteSettings
from org.terms import (
    DEFAULT_TERMS, PLURAL_KEYS, lower_label, pluralise, resolve_terms, term, term_form, with_article,
)


class FormsTests(TestCase):
    def test_pluraliser(self):
        for single, many in [("Batch", "Batches"), ("Cohort", "Cohorts"), ("Class", "Classes"), ("Box", "Boxes"),
                             ("Faculty", "Faculties"), ("Day", "Days"), ("Student", "Students")]:
            self.assertEqual(pluralise(single), many)

    def test_lower_case_leaves_acronyms(self):
        self.assertEqual(lower_label("System Owner"), "system owner")
        self.assertEqual(lower_label("IT Trainer"), "IT trainer")
        self.assertEqual(with_article("Intake"), "an intake")
        self.assertEqual(with_article("Cohort"), "a cohort")

    def test_articles_follow_the_sound_and_keep_acronyms(self):
        """B10 deploy: acronym terms were lower-cased and took "a" before a vowel sound."""
        from org.terms import named_with_article

        for label, said in [("QA", "a QA"), ("SME course", "an SME course"), ("FTO course", "an FTO course"),
                            ("UX lead", "a UX lead"), ("PM / QA / TL", "a PM / QA / TL"), ("MCQ", "an MCQ"),
                            ("Unit lead", "a unit lead"), ("User group", "a user group"), ("Hour lead", "an hour lead"),
                            ("Intake", "an intake"), ("Head of Training", "a head of training")]:
            self.assertEqual(with_article(label), said, label)
        self.assertEqual(named_with_article("SME course"), "an SME course")
        self.assertEqual(named_with_article("Area Lead"), "an Area Lead")
        site = SiteSettings.get()
        site.terminology = {"course_lead": "SME course"}
        site.save()
        self.assertEqual(term_form("course_lead", "a_cap"), "An SME course")
        self.assertEqual(term_form("course_lead", "lower"), "SME course")

    def test_default_forms(self):
        self.assertEqual(term_form("batch", "plural"), "Batches")
        self.assertEqual(term_form("batch", "plural_lower"), "batches")
        self.assertEqual(term_form("batch", "lower"), "batch")
        self.assertEqual(term_form("tier.instructor", "a"), "a teacher")
        self.assertEqual(term_form("batch"), "Batch")

    def test_renamed_term_and_its_plural(self):
        site = SiteSettings.get()
        site.terminology = {"batch": "Cohort", "flag.supervisor": "Head of Training",
                            "flag.supervisor.plural": "Heads of Training"}
        site.save()
        self.assertEqual(term("batch"), "Cohort")
        self.assertEqual(term_form("batch", "plural"), "Cohorts")  # not "Cohortes"
        self.assertEqual(term_form("flag.supervisor", "plural"), "Heads of Training")
        self.assertEqual(term_form("flag.supervisor", "plural_lower"), "heads of training")

    def test_placeholders_in_stored_text(self):
        site = SiteSettings.get()
        site.terminology = {"batch": "Cohort"}
        site.save()
        text = "Open {term:batch:plural}, choose {term:batch:a}. The {term:batch} page. {term:nope} {term:batch:odd}"
        self.assertEqual(resolve_terms(text),
                         "Open Cohorts, choose a cohort. The Cohort page. {term:nope} {term:batch:odd}")
        self.assertEqual(resolve_terms(None), "")
        self.assertEqual(resolve_terms("No placeholders"), "No placeholders")

    def test_template_tag_takes_a_form(self):
        from django.template import Context, Template

        site = SiteSettings.get()
        site.terminology = {"batch": "Cohort"}
        site.save()
        out = Template('{% load org_tags %}{% term "batch" %}|{% term "batch" "plural" %}|{% term "batch" "a" %}|'
                       '{{ text|resolve_terms }}').render(Context({"text": "{term:batch:plural_lower}"}))
        self.assertEqual(out, "Cohort|Cohorts|a cohort|cohorts")

    def test_terminology_form_saves_plurals(self):
        from ops.forms import TerminologyForm

        site = SiteSettings.get()
        data = {"t_batch": "Cohort", "p_flag__supervisor": "Heads of Training", "t_flag__supervisor": "Head of Training"}
        form = TerminologyForm(data, site=site)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.overrides(), {"batch": "Cohort", "flag.supervisor": "Head of Training",
                                            "flag.supervisor.plural": "Heads of Training"})

    def test_terminology_page_saves_a_plural_and_help_follows(self):
        from guide.models import HelpTopic

        admin = make_user("terms.admin", tier="super_admin")
        HelpTopic.objects.create(audience="super_admin", slug="plurals", title="{term:batch:plural} you plan",
                                 blocks=[{"type": "paragraph", "text": "Open {term:batch:a}."}])
        self.client.force_login(admin)
        url = reverse("ops:settings_section", args=["terminology"])
        page = self.client.get(url)
        self.assertContains(page, 'name="p_batch"')
        self.assertContains(page, 'placeholder="Batches"')
        self.assertNotContains(page, 'name="p_period__t"')  # only words that are used in the plural
        response = self.client.post(url, {"t_batch": "Class", "p_batch": "Classes (all)"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SiteSettings.get().terminology, {"batch": "Class", "batch.plural": "Classes (all)"})
        topic = self.client.get(reverse("guide:topic", args=["plurals"]))
        self.assertContains(topic, "Classes (all) you plan")
        self.assertContains(topic, "Open a class.")
        self.assertNotContains(topic, "{term:")
        # The editor keeps the placeholder, so a later rename still reaches the page.
        editor = self.client.get(reverse("guide:edit_topic", args=[HelpTopic.objects.get(slug="plurals").pk]))
        self.assertContains(editor, "Open {term:batch:a}.")

    def test_sample_help_has_no_fixed_role_words(self):
        """The standard help and tours are data: every renamable word in them is a placeholder."""
        import json as _json
        from pathlib import Path

        from django.conf import settings

        pack = _json.loads((Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json").read_text(encoding="utf-8-sig"))
        texts = []

        def walk(node, key=""):
            if isinstance(node, str):
                if key not in ("audience", "slug", "url_name", "target", "flow", "type"):
                    texts.append(node)
            elif isinstance(node, list):
                for item in node:
                    walk(item, key)
            elif isinstance(node, dict):
                for name, value in node.items():
                    walk(value, name)

        walk(pack["help"])
        self.assertGreater(len(texts), 300)
        left = [t for t in texts if NOUN_RE.search(re.sub(r"\{term:[a-z_.]+(:[a-z_]+)?\}", " ", t)) or LABEL_RE.search(t)]
        self.assertEqual(left, [])
        unknown = [t for t in texts if "{term:" in resolve_terms(t)]
        self.assertEqual(unknown, [], "placeholders that name an unknown term or form")


# --------------------------------------------------------------------------- crawl

# Words a person reads. Role and noun terms: any capitals, with plurals.
NOUNS = ["batch", "batches", "student", "students", "instructor", "instructors", "supervisor", "supervisors",
         "coordinator", "coordinators", "super admin", "super admins", "department", "departments",
         "lead instructor", "assistant instructor", "teacher", "teachers", "lead teacher", "assistant teacher",
         "syllabus plan", "syllabus plans", "target date", "target dates"]
NOUN_RE = re.compile(r"(?<![\w-])(" + "|".join(re.escape(w) for w in sorted(NOUNS, key=len, reverse=True)) + r")(?![\w-])",
                     re.IGNORECASE)
# Period and leave labels: only as the label itself (written with its capital), because the
# same words are ordinary English in lower case ("is available", "a practical example").
LABELS = ["Lesson", "Demonstration", "Practical", "Assessment", "On leave", "Away on other work", "On training",
          "Lab supervision", "Available", "Practice lab"]
LABEL_RE = re.compile(r"(?<![\w-])(" + "|".join(re.escape(w) for w in LABELS) + r")(?![\w-])")
READ_ATTRS = ("placeholder", "aria-label", "title", "alt", "data-confirm", "data-confirm-title", "data-confirm-yes")


class _Visible(HTMLParser):
    """Collects what a person can read: text, button words, hints in attributes, and the tour
    steps (JSON in a script tag). Left out: other scripts and styles, and <code>, which holds
    machine names such as the spreadsheet column `batch_code` that must stay as they are."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip, self.tour = [], 0, False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.tour = attrs.get("type") == "application/json" and "tour" in (attrs.get("id") or "")
            self.skip += 0 if self.tour else 1
        elif tag in ("style", "code"):
            self.skip += 1
        for name in READ_ATTRS:
            if attrs.get(name):
                self.parts.append(attrs[name])
        if tag == "input" and attrs.get("type") in ("submit", "button") and attrs.get("value"):
            self.parts.append(attrs["value"])

    def handle_endtag(self, tag):
        if tag == "script":
            if not self.tour:
                self.skip -= 1
            self.tour = False
        elif tag in ("style", "code"):
            self.skip -= 1

    def handle_data(self, data):
        if self.tour:
            # Tour steps: the words a person reads, not the page addresses beside them.
            for step in json.loads(data):
                self.parts += [step.get("title", ""), step.get("body", "")]
        elif not self.skip:
            self.parts.append(data)


def visible_text(html):
    parser = _Visible()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())


def record_names():
    """Names of sample records (people, courses, topics, activities, tasks, venues ...). They
    are the organisation's own data, not labels of the product, so the crawl takes them out
    before looking for default words."""
    found = set()
    wanted = [m for m in apps.get_models() if m._meta.app_label in ("planner", "courses", "capacity")]
    wanted += [apps.get_model("org", n) for n in ("Department", "Venue", "Holiday", "LeaveEntry")]
    wanted += [User, apps.get_model("ingest", "ImportJob")]
    for model in wanted:
        names = [f.name for f in model._meta.fields if isinstance(f, (models.CharField, models.TextField))
                 and not f.choices and f.name != "password"]
        for row in model.objects.values_list(*names) if names else []:
            found.update(" ".join(str(v).split()) for v in row if v and len(str(v)) >= 6)
    return sorted(found, key=len, reverse=True)


class TermsEverywhereCrawl(TestCase):
    @classmethod
    def setUpTestData(cls):
        # The sample pack carries its own (default) terminology, so rename after loading it.
        call_command("load_sample", verbosity=0)
        site = SiteSettings.get()
        words = {}
        for n, key in enumerate(DEFAULT_TERMS):
            words[key] = f"Zq{n:02d}word"
        for key in PLURAL_KEYS:
            words[key + ".plural"] = words[key] + "many"
        site.terminology = words
        site.save()
        cls.words = words
        # Audit lines written before the rename are history and keep the words of their day.
        from accounts.models import AuditEvent

        cls.old_audit = [" ".join(t.split()) for t in AuditEvent.objects.values_list("summary", flat=True) if t]
        call_command("load_demo", verbosity=0)
        cls.admin = make_user("crawl.admin", tier="super_admin", display_name="Crawl Admin")
        cls.people = {
            "super_admin": cls.admin,
            "supervisor": User.objects.get(username="asha.verma"),
            "coordinator": User.objects.get(username="daniel.dsouza"),
            "instructor": User.objects.get(username="ravi.nair"),
        }
        # Demo students are names on a list; give one an account so the student pages can be read.
        from capacity.models import Enrollment

        student = make_user("meera.joshi", tier="student", display_name="Meera Joshi")
        Enrollment.objects.filter(username="meera.joshi").update(student=student, status="active")
        cls.people["student"] = student

    def _urls(self, user):
        from capacity.models import Batch
        from courses.models import Course
        from guide.models import HelpTopic
        from guide.tours import visible_audiences
        from planner.models import Activity, Task

        names = ["home", "notifications", "planner:index", "planner:month", "planner:overview", "planner:activity_new",
                 "tasks:index", "tasks:stale", "tasks:approvals", "tasks:new", "tasks:projects",
                 "courses:index", "courses:pathway", "courses:frameworks", "courses:timetable",
                 "courses:catalogue", "courses:catalogue_topic_new", "courses:catalogue_group_new",
                 "capacity:index", "capacity:assignments", "capacity:load", "capacity:coverage", "capacity:leave",
                 "capacity:leave_new", "capacity:instructors", "batches:index", "batches:new",
                 "guide:index", "guide:licence", "guide:edit", "guide:edit_new",
                 "ops:index", "ops:users", "ops:user_new", "ops:audit", "ops:health", "ops:backup", "ops:updates", "ops:groups",
                 "ops:slips", "account", "password_change",
                 "ingest:index", "ingest:pack"]
        urls = [reverse(n) for n in names]
        # The terminology section itself lists the default words on purpose.
        urls += [reverse("ops:settings_section", args=[s]) for s in ("branding", "appearance", "layout", "calendar",
                                                                          "thresholds", "links")]
        urls += [reverse("ops:setup_step", args=[n]) for n in (1, 2, 3, 4, 5, 6)]
        urls += [reverse("ingest:kind", args=[k]) for k in ("roster", "training_plan", "students", "leave", "syllabus",
                                                           "activities", "catalogue", "topic_links")]
        urls += [reverse("ops:user", args=[self.people["instructor"].pk]),
                 reverse("capacity:load_person", args=[self.people["instructor"].pk]),
                 reverse("capacity:instructor_edit", args=[self.people["instructor"].pk])]
        for batch in Batch.objects.all():
            urls += [reverse("batches:detail", args=[batch.code]), reverse("batches:onboarding", args=[batch.code]),
                     reverse("batches:edit", args=[batch.code]), reverse("capacity:matrix", args=[batch.code]),
                     reverse("courses:timetable") + f"?batch={batch.code}"]
        course = Course.objects.order_by("code").first()
        multi = next((c for c in Course.objects.order_by("code") if c.versions.count() > 1), course)
        urls += [reverse("courses:detail", args=[course.code]),
                 reverse("courses:detail", args=[multi.code]) + "?changes=1&map=1",  # both switches on
                 reverse("courses:detail", args=[course.code]) + "?changes=0&map=0",
                 reverse("courses:domains", args=[course.code]),
                 reverse("courses:compare", args=[course.code])]
        from courses.models import CatalogueTopic

        urls += [reverse("courses:catalogue") + "?coverage=1"]
        urls += [reverse("courses:catalogue_topic_edit", args=[t.pk]) for t in CatalogueTopic.objects.order_by("pk")[:1]]
        task = Task.objects.filter(assignee=self.people["instructor"]).first() or Task.objects.first()
        urls += [reverse("tasks:detail", args=[task.code]), reverse("tasks:edit", args=[task.code])]
        activity = Activity.objects.filter(checklist_items__isnull=False).first() or Activity.objects.first()
        urls += [reverse("planner:activity", args=[activity.pk]), reverse("planner:activity_edit", args=[activity.pk])]
        slugs = HelpTopic.objects.filter(audience__in=visible_audiences(user)).values_list("slug", flat=True)
        urls += [reverse("guide:topic", args=[s]) for s in sorted(set(slugs))]
        # Home, Capacity and Assignments with "Show detail" on, then off again (the switch is kept per session).
        urls += [reverse("home") + "?detail=1", reverse("capacity:index") + "?detail=1"]
        urls += [reverse("capacity:matrix", args=[b.code]) + "?detail=1" for b in Batch.objects.all()]
        urls += [reverse("home") + "?detail=0", reverse("capacity:index") + "?detail=0"]
        # The dashboard and the development pages, plain and with detail.
        urls += [reverse("capacity:dashboard"), reverse("capacity:dashboard") + "?detail=1&scope=all",
                 reverse("capacity:dashboard") + "?detail=0"]
        urls += [reverse("capacity:development") + "?detail=1", reverse("capacity:development") + "?detail=0",
                 reverse("capacity:development_person", args=[self.people["instructor"].pk])]
        return urls

    def test_no_default_label_remains_for_any_role(self):
        names = sorted(set(record_names()) | set(self.old_audit), key=len, reverse=True)
        problems = []
        from guide.models import HelpTopic

        slugs = set(HelpTopic.objects.values_list("slug", flat=True))
        for role, user in self.people.items():
            self.client.force_login(user)
            session = self.client.session
            session["tour_offer"] = True  # the "Show me around" dialog and its steps are on the first page
            session.save()
            read = 0
            for url in self._urls(user):
                response = self.client.get(url)
                if response.status_code != 200:
                    continue
                read += 1
                text = visible_text(response.content.decode())
                for name in names:
                    text = text.replace(name, " ")
                if url == reverse("guide:edit"):
                    # The help editor lists each topic's short name from its address (a machine name).
                    for slug in slugs:
                        text = re.sub(rf"(?<![\w-]){re.escape(slug)}(?![\w-])", " ", text)
                for found in sorted({m.group(0) for m in NOUN_RE.finditer(text)} | {m.group(0) for m in LABEL_RE.finditer(text)}):
                    where = text.find(found)
                    problems.append(f"{role} {url}: “{found}” in “…{text[max(0, where - 50):where + 60]}…”")
            self.assertGreaterEqual(read, {"student": 6}.get(role, 30), f"{role} could read only {read} pages")
            self.client.logout()
        self.assertEqual(problems, [], "\n" + "\n".join(problems[:80]) + f"\n({len(problems)} in all)")

    def test_rail_and_sign_in_page_use_the_plural(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse("home")).content.decode()
        many = self.words["batch.plural"]
        self.assertIn(f'data-tour="nav-batches">{many}<', html.replace("\n", ""))
        self.client.logout()
        html = self.client.get(reverse("login_local")).content.decode()
        self.assertIn(f"<span>{many}</span>", html)

    def test_role_pickers_use_the_site_words(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse("ops:user_new")).content.decode()
        for key in ("tier.student", "tier.instructor", "tier.super_admin"):
            self.assertIn(f">{self.words[key]}</option>", html)
        self.assertIn(self.words["flag.supervisor"].lower(), html.lower())
