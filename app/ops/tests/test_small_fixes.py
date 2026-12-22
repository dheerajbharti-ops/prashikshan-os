"""Small rules of the screens, one test each."""
from django import forms
from django.test import TestCase
from django.urls import reverse

from accounts.testing import make_user, all_features, enrol_live
from ops.forms import parse_closed_rules
from org.models import SiteSettings


class ClosedDayRuleTests(TestCase):
    """A line that cannot be read is refused, never saved as something else."""

    def test_plain_and_spoken_forms_are_read(self):
        self.assertEqual(parse_closed_rules("sat: 1, 3"), [{"weekday": "sat", "weeks": [1, 3]}])
        self.assertEqual(parse_closed_rules("Saturday 1st and 3rd"), [{"weekday": "sat", "weeks": [1, 3]}])
        self.assertEqual(parse_closed_rules("sun"), [{"weekday": "sun", "weeks": []}])

    def test_unreadable_lines_are_errors(self):
        for line in ("saturday first and third", "satellite: 2", "sat: 9", "2, 4", "sat 2-4"):
            with self.assertRaises(forms.ValidationError, msg=line):
                parse_closed_rules(line)

    def test_calendar_page_shows_the_error(self):
        self.client.force_login(make_user("root", tier="super_admin"))
        data = {"period_minutes": 40, "mon": 8, "tue": 8, "wed": 8, "thu": 8, "fri": 8, "sat": 4, "sun": 0,
                "closed_day_rules": "saturday first and third"}
        page = self.client.post(reverse("ops:settings_section", args=["calendar"]), data)
        self.assertContains(page, "should be a week of the month from 1 to 5")
        self.assertEqual(SiteSettings.get().closed_day_rules, [])


class SmallPolishTests(TestCase):
    def setUp(self):
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    @all_features
    def test_each_link_has_its_own_example(self):
        page = self.client.get(reverse("ops:settings_section", args=["links"])).content.decode()
        for example in ("https://vault.training.example", "https://chat.training.example",
                        "https://lab.training.example", "https://sso.training.example/account"):
            self.assertEqual(page.count(example), 1, example)

    def test_tab_icon_is_the_uploaded_logo(self):
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn('rel="icon" href="/static/brand/favicon.svg"', page)
        site = SiteSettings.get()
        site.logo.name = "brand/logo.png"
        site.save()
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn('<link rel="icon" href="/media/brand/logo.png">', page)
        self.assertNotIn("favicon.svg", page)

    def test_light_dark_switch_is_on_every_page(self):
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn("data-mode-select", page)
        for word in ("Match this device", "Light", "Dark"):
            self.assertIn(f">{word}</option>", page)

    @all_features
    def test_launch_buttons_open_beside_the_app(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "https://vault.training.example", "chat_url": "/chat/"}
        site.save()
        stu = make_user("stu", tier="student", source="sso")
        enrol_live(stu)
        self.client.force_login(stu)
        page = self.client.get(reverse("home")).content.decode()
        self.assertEqual(page.count('target="_blank" rel="noopener"'), 2)
        self.assertIn("opens in a new tab", page)

    def test_date_pickers_do_not_carry_a_typed_format_hint(self):
        from capacity.forms import BatchForm, LeaveForm

        for form_class in (BatchForm, LeaveForm):
            for name, text in form_class._meta.help_texts.items():
                self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}", f"{form_class.__name__}.{name}")

    def test_tour_engine_lets_the_spotlit_control_be_pressed_and_parks_elsewhere(self):
        """The behaviour is checked in a browser; this guards the parts it rests on."""
        from pathlib import Path

        from django.conf import settings

        js = (Path(settings.BASE_DIR) / "static" / "js" / "ui.js").read_text(encoding="utf-8")
        self.assertIn("polygon(evenodd", js, "the click-blocking backdrop has a hole over the spotlit control")
        self.assertIn("function tourArrive", js)
        self.assertIn("function tourPark", js)
        self.assertIn("resumeTour", js)
        css = (Path(settings.BASE_DIR) / "static" / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn(".tour-resume", css)
        self.assertNotIn("style=", (Path(settings.BASE_DIR) / "templates" / "base.html").read_text(encoding="utf-8"))


class PhoneWidthTests(TestCase):
    """Measured in a browser at 375 px; this guards the rule that fixes it."""

    def test_top_bar_actions_wrap_at_phone_width(self):
        from pathlib import Path

        from django.conf import settings

        css = (Path(settings.BASE_DIR) / "static" / "css" / "app.css").read_text(encoding="utf-8")
        phone = css.split("@media (max-width: 799.98px)")[1].split("@media")[0]
        block = phone.split(".topbar-actions {")[1].split("}")[0]
        self.assertIn("flex-wrap: wrap", block)


class RefusedPageAndHomeTests(TestCase):
    def test_not_allowed_page_has_a_sign_out_button(self):
        self.client.force_login(make_user("stu", tier="student"))
        page = self.client.get(reverse("ops:users"))
        self.assertEqual(page.status_code, 403)
        html = page.content.decode()
        self.assertIn(f'<form method="post" action="{reverse("logout")}">', html)
        self.assertIn(">Sign out</button>", html)
        self.assertEqual(self.client.post(reverse("logout")).status_code, 302)

    def test_updates_page_build_date_matches_the_licence_page(self):
        from config.version import build_info

        self.client.force_login(make_user("root", tier="super_admin"))
        page = self.client.get(reverse("ops:updates"))
        self.assertContains(page, build_info()["build_date"])
        self.assertNotContains(page, "Not recorded")
