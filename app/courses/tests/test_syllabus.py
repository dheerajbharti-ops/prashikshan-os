"""The course page as a plain syllabus, with the "Show changes" and "Show mapping" switches."""
import re

from django.urls import reverse

from accounts.testing import make_user
from courses import plan_changes, services
from courses.models import Course, CourseVersion, TopicRow

from .test_views import Base


def detail(code="SCI07", query=""):
    return reverse("courses:detail", args=[code]) + query


class SyllabusTests(Base):
    def setUp(self):
        self.client.force_login(self.teacher)

    def test_default_is_plain(self):
        page = self.get_ok(detail())
        html = page.content.decode()
        self.assertIn("<th>Day</th><th>Topic</th><th class=\"num\">Periods</th>", html)
        self.assertNotIn("<th>Domain</th>", html)
        self.assertNotIn("By type", html)
        self.assertNotIn('class="pill', html)  # no change pills
        self.assertNotIn('class="domain-strip"', html)
        self.assertNotIn('class="stats"', html)
        self.assertContains(page, "Course total")
        # Every other action is in the one More menu, not in a row of buttons.
        self.assertContains(page, '<details class="more-menu">', count=1)
        self.assertNotIn('btn btn-quiet btn-sm" href="' + reverse("courses:domains", args=["SCI07"]), html)
        more = html[html.index('<details class="more-menu">'):html.index("</details>")]
        for url in (reverse("courses:compare", args=["SCI07"]), reverse("courses:domains", args=["SCI07"]),
                    reverse("courses:frameworks"), reverse("courses:timetable")):
            self.assertIn(url, more)
        # Both switches, both off.
        self.assertContains(page, 'name="changes" value="1" aria-pressed="false"')
        self.assertContains(page, 'name="map" value="1" aria-pressed="false"')
        # Goals, certifications and job roles sit in a closed "About this course" block.
        self.assertRegex(html, r'<details class="card">\s*<summary>About this course</summary>')
        self.assertContains(page, "Class science monitor")

    def test_show_changes_marks_rows_and_counts_match(self):
        course = Course.objects.get(code="SCI07")
        old, new = course.versions.get(label="2025"), course.versions.get(label="2026")
        items = services.compare_versions(old, new)
        counts = services.compare_counts(items)
        self.assertTrue(counts["added"] and counts["changed"] and counts["removed"], counts)
        page = self.get_ok(detail(query="?changes=1"))
        html = page.content.decode()
        self.assertEqual(page.context["base"], old)
        self.assertContains(page, f"{counts['added']} added · {counts['changed']} changed · {counts['removed']} removed"
                                  f" · periods {sum(i['old'].total_periods for i in items if i['old'])} → "
                                  f"{sum(i['new'].total_periods for i in items if i['new'])}")
        self.assertEqual(html.count('class="chg is-added"'), counts["added"])
        self.assertEqual(html.count('class="chg is-removed"'), counts["removed"])
        self.assertEqual(html.count('class="chg is-changed"') + html.count('class="chg is-moved"'), counts["changed"])
        self.assertEqual(html.count('<tr class="chg'), counts["added"] + counts["changed"] + counts["removed"])
        removed = next(i["old"] for i in items if i["status"] == "removed")
        self.assertContains(page, f'<span class="diff-old">{removed.topic}</span>')
        self.assertContains(page, '<span class="pill is-danger">Removed</span>')
        self.assertContains(page, '<span class="pill is-ok">Added</span>')
        changed = next(i for i in items if i["status"] == "changed")
        self.assertContains(page, "; ".join(changed["what"]))
        self.assertContains(page, 'name="changes" value="0" aria-pressed="true"')
        self.assertContains(page, 'id="base-pick"')

    def test_removed_row_sits_in_its_old_week(self):
        course = Course.objects.get(code="SCI07")
        old, new = course.versions.get(label="2025"), course.versions.get(label="2026")
        removed = next(i["old"] for i in services.compare_versions(old, new) if i["status"] == "removed")
        page = self.get_ok(detail(query="?changes=1"))
        week = next(w for w in page.context["weeks"] if w["week"].number == removed.week.number)
        self.assertIn(removed, [line["row"] for line in week["lines"] if line["removed"]])
        # Totals are of the version on screen only.
        self.assertEqual(page.context["summary"]["totals"]["total"], sum(r.total_periods for r in services.version_rows(new)))

    def test_default_baseline_both_ways(self):
        course = Course.objects.get(code="SCI07")
        old, current = course.versions.get(label="2025"), course.versions.get(label="2026")
        # A newer version that is not current does not count as "the version before" the current one.
        newer = CourseVersion.objects.create(course=course, label="2099")
        self.assertEqual(self.get_ok(detail(query="?changes=1")).context["base"], old)
        self.assertEqual(self.get_ok(detail(query="?v=2025&changes=1")).context["base"], current)
        self.assertEqual(self.get_ok(detail(query="?v=2099&changes=1")).context["base"], current)
        # A draft is compared with the current version, and its edits show.
        change = plan_changes.start(self.batch, self.teacher, "Swap a topic")
        draft = change.version
        row = TopicRow.objects.filter(week__version=draft).order_by("week__number", "day", "order").last()
        row.delete()
        page = self.get_ok(detail(query=f"?v={draft.label}&changes=1"))
        self.assertEqual(page.context["base"], current)
        self.assertContains(page, "0 added · 0 changed · 1 removed")
        self.assertContains(page, 'data-tour="course-draft"')
        # The picker chooses another baseline.
        page = self.get_ok(detail(query=f"?v={draft.label}&changes=1&base=2025"))
        self.assertEqual(page.context["base"], old)
        self.assertEqual(self.get_ok(detail(query=f"?v={draft.label}&base=nope")).context["base"], current)
        newer.delete()

    def test_a_topic_that_only_moved_is_tagged_moved(self):
        change = plan_changes.start(self.batch, self.teacher, "Move a topic")
        row = TopicRow.objects.filter(week__version=change.version).order_by("week__number", "day", "order").first()
        row.day, row.order = 7, 99
        row.save()
        overlay = services.change_overlay(self.version, change.version)
        self.assertEqual(overlay["tags"][row.pk]["kind"], "moved")
        self.assertEqual(overlay["counts"]["changed"], 1)  # counted as changed, as compare_counts does
        page = self.get_ok(detail(query=f"?v={change.version.label}&changes=1"))
        self.assertContains(page, '<span class="pill is-muted">Moved</span>')
        self.assertContains(page, "0 added · 1 changed · 0 removed")

    def test_show_mapping(self):
        page = self.get_ok(detail(query="?map=1"))
        html = page.content.decode()
        self.assertIn("<th>Domain</th><th>By type</th>", html)
        self.assertContains(page, 'class="domain-strip"')
        self.assertContains(page, 'name="map" value="0" aria-pressed="true"')
        self.assertContains(page, reverse("courses:frameworks") + "?course=SCI07")
        self.assertContains(page, ">Framework mapping</a>")
        version = Course.objects.get(code="SCI07").current_version
        items = services.domain_breakdown(version)
        for e in items:
            self.assertIn(e["domain"].name, html)
        strip = page.context["strip"]
        self.assertEqual(sum(s["periods"] for s in strip), sum(e["periods"] for e in items))
        self.assertEqual(len(re.findall(r'<span class="cat-\d" data-pct="[\d.]+"></span>', html)), len(items))
        self.assertNotIn('class="pill', html)  # mapping alone shows no changes
        both = self.get_ok(detail(query="?changes=1"))
        self.assertIn("<th>Domain</th>", both.content.decode())
        self.assertContains(both, 'class="chg is-added"')

    def test_single_version_course_has_no_changes_switch(self):
        self.get_ok(detail(query="?changes=1"))  # on, and remembered
        page = self.get_ok(detail("MAT08"))
        self.assertNotContains(page, "Show changes")
        self.assertContains(page, "Show mapping")
        self.assertIsNone(page.context["overlay"])
        self.assertNotContains(page, 'class="chg')
        self.assertNotContains(page, "Compare versions side by side")

    def test_switches_are_remembered_in_the_session(self):
        self.get_ok(detail(query="?map=1"))
        page = self.get_ok(detail("SST06"))
        self.assertIn("<th>Domain</th>", page.content.decode())
        self.assertTrue(self.client.session["syllabus_map"])
        page = self.get_ok(detail("SST06", "?map=0"))
        self.assertNotIn("<th>Domain</th>", page.content.decode())
        self.assertNotIn("<th>Domain</th>", self.get_ok(detail()).content.decode())
        # Another person starts with both off.
        self.get_ok(detail(query="?map=1&changes=1"))
        self.client.force_login(make_user("other"))
        page = self.get_ok(detail())
        self.assertNotIn("<th>Domain</th>", page.content.decode())
        self.assertIsNone(page.context["overlay"])
        # Anything else than 0 or 1 leaves the switch as it was.
        self.get_ok(detail(query="?map=yes"))
        self.assertNotIn("syllabus_map", self.client.session)

    def test_student_is_still_kept_out(self):
        self.client.force_login(self.student)
        self.assertRedirects(self.client.get(reverse("courses:index")), reverse("courses:timetable") + "?batch=SCI-A")
        self.assertEqual(self.client.get(detail(query="?changes=1&map=1")).status_code, 403)

    def test_tour_targets_are_on_the_page(self):
        page = self.get_ok(detail(query="?changes=1&map=1"))
        for key in ("course-version", "course-weeks", "course-switches"):
            self.assertContains(page, f'data-tour="{key}"', count=1)
        self.assertContains(self.get_ok(detail("MAT08")), 'data-tour="course-switches"', count=1)
        self.assertContains(self.get_ok(reverse("courses:index")), 'data-tour="course-first"', count=1)

    def test_mapping_group_in_the_tabs(self):
        html = self.get_ok(detail()).content.decode()
        nav = html[html.index('aria-label="Courses sections"'):]
        nav = nav[:nav.index("</nav>")]
        order = [nav.index(word) for word in (">Courses<", ">Timetable<", ">Mapping<", ">Pathway<", ">Frameworks<")]
        self.assertEqual(order, sorted(order))

    def test_admin_actions_are_in_more(self):
        self.client.force_login(self.admin)
        html = self.get_ok(detail(query="?v=2025")).content.decode()
        more = html[html.index('<details class="more-menu">'):html.index("</details>")]
        for url in (reverse("courses:version_new", args=["SCI07"]), reverse("courses:course_edit", args=["SCI07"]),
                    reverse("courses:version_make_current", args=["SCI07", "2025"]),
                    reverse("courses:week_new", args=["SCI07", "2025"])):
            self.assertIn(url, more)
        self.assertContains(self.get_ok(detail()), "Edit week")  # edit links stay beside each week


class TourStepTests(Base):
    def test_supervisor_tour_points_at_the_switches(self):
        from guide import tours
        from guide.content import seed_standard_help

        seed_standard_help()
        lee = make_user("lee", is_supervisor=True)
        step = next(s for s in tours.tour_steps(lee, "supervisor") if s["target"] == "course-switches")
        self.assertEqual(step["url"], reverse("courses:detail", args=["SCI07"]))  # a course with two versions
        self.assertFalse(step["free"])
