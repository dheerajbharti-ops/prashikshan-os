"""Organisation identity and the customisable interface: Settings, Identity / Appearance /
Home and menu, My account preferences, the generated stylesheet and the data pack."""
import base64
import re
import shutil
import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import AuditEvent
from accounts.testing import PASSWORD, make_user
from ingest.datapack import SCHEMA, apply_data_pack, export_data_pack
from org import colour
from org.appearance import check_custom, home_hidden_for, nav_hidden_for, stylesheet, stylesheet_version, themes
from org.models import SiteSettings
from org.nav import nav_for

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><circle cx="4" cy="4" r="3"/></svg>'
BAD_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
PLACEHOLDERS = ("None", "{{", "{%", "org_name", "org_unit", "{term:")


def data_uri(data, mime="image/png"):
    return f"data:{mime};base64," + base64.b64encode(data).decode()


class Base(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pos-test-"))
        override = override_settings(DATA_DIR=self.tmp, MEDIA_ROOT=self.tmp / "media")
        override.enable()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(override.disable)
        self.root = make_user("root", tier="super_admin")
        self.client.force_login(self.root)

    def settings_url(self, section):
        return reverse("ops:settings_section", args=[section])

    def identity(self, **values):
        base = {"product_name": "Prashikshan OS", "short_name": "Prashikshan", "tagline": "",
                "org_name": "", "org_short_name": "", "org_unit": ""}
        base.update(values)
        return self.client.post(self.settings_url("branding"), base)

    def appearance(self, **values):
        base = {"theme": "aurora", "accent": "", "accent_custom": "#1F55B8", "accent_custom_dark": "",
                "default_mode": "auto", "density": "comfortable", "landing_scene": "on",
                "landing_headline": "", "landing_subline": ""}
        base.update(values)
        return self.client.post(self.settings_url("appearance"), base)

    def landing(self):
        self.client.logout()
        page = self.client.get(reverse("login")).content.decode()
        self.client.force_login(self.root)
        return page


class AccentTests(TestCase):
    def test_every_offered_accent_passes_in_every_theme_and_mode(self):
        found = themes()
        self.assertEqual(len(found), 6)
        self.assertEqual(len(colour.ACCENTS), 8)
        for key, _name, light, light_ink, dark, dark_ink in colour.ACCENTS:
            report = colour.check_pair(found, light, light_ink, dark, dark_ink)
            self.assertTrue(report["ok"], f"{key}: {report}")
            for mode in ("light", "dark"):
                self.assertGreaterEqual(report[mode]["text"], 4.5, key)
                self.assertGreaterEqual(report[mode]["button"], 4.5, key)

    def test_custom_colour_is_measured_in_both_modes(self):
        good = check_custom("#1F55B8")
        self.assertTrue(good["ok"])
        self.assertTrue(good["derived"], "a dark partner is worked out when none is given")
        self.assertTrue(colour.HEX.match(good["dark"]))
        pale = check_custom("#F0E68C")  # pale yellow: unreadable as text on a light page
        self.assertFalse(pale["ok"])
        self.assertLess(pale["report"]["light"]["text"], 4.5)
        dark_too_dim = check_custom("#1F55B8", "#20306A")
        self.assertFalse(dark_too_dim["ok"])
        self.assertTrue(dark_too_dim["report"]["dark"]["failures"])


class StylesheetTests(TestCase):
    def test_served_to_anyone_as_css_and_cached_by_version(self):
        site = SiteSettings.get()
        version = stylesheet_version(site)
        response = self.client.get(reverse("appearance_css") + f"?v={version}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/css"))
        self.assertIn("immutable", response["Cache-Control"])
        self.assertEqual(response["ETag"], f'"{version}"')
        self.assertNotIn("<", response.content.decode())
        stale = self.client.get(reverse("appearance_css") + "?v=old")
        self.assertEqual(stale["Cache-Control"], "no-cache")
        again = self.client.get(reverse("appearance_css"), HTTP_IF_NONE_MATCH=f'"{version}"')
        self.assertEqual(again.status_code, 304)

    def test_site_accent_and_version_follow_the_setting(self):
        site = SiteSettings.get()
        before = stylesheet_version(site)
        self.assertNotIn(":root", stylesheet(site), "the theme's own accent needs no override")
        site.accent = "teal"
        site.save()
        css = stylesheet(site)
        teal = colour.accent("teal")
        self.assertIn(f":root {{ --brand-accent: {teal['light']};", css)
        self.assertIn(f"--brand-accent-dark: {teal['dark']};", css)
        self.assertNotEqual(stylesheet_version(site), before)
        self.assertIn(f"?v={stylesheet_version(site)}", self.client.get(reverse("login")).content.decode())

    def test_every_page_links_it_and_no_page_uses_inline_style(self):
        root = make_user("root", tier="super_admin")
        self.client.force_login(root)
        for url in (reverse("home"), reverse("account"), reverse("ops:settings_section", args=["appearance"]),
                    reverse("ops:settings_section", args=["branding"]), reverse("ops:settings_section", args=["layout"])):
            page = self.client.get(url).content.decode()
            self.assertIn("/appearance.css?v=", page, url)
            self.assertNotRegex(page, r"\sstyle=", url)
            self.assertNotRegex(page, r"<style", url)


class IdentityTests(Base):
    def test_empty_organisation_lines_are_simply_absent(self):
        landing = self.landing()
        home = self.client.get(reverse("home")).content.decode()
        for page in (landing, home):
            self.assertNotIn("topbar-org", page)
            self.assertNotIn("landing-org", page)
            self.assertNotIn("print-head", page)
            for word in PLACEHOLDERS:
                self.assertNotIn(word, page)
        self.assertIn("<title>Home · Prashikshan</title>", home)

    def test_name_unit_and_logos_reach_every_place(self):
        response = self.client.post(self.settings_url("branding"), {
            "product_name": "Prashikshan OS", "short_name": "Prashikshan", "tagline": "",
            "org_name": "Harbour Skills Centre", "org_short_name": "HSC", "org_unit": "Part of the Harbour Trust",
            "org_logo_file": SimpleUploadedFile("crest.png", PNG),
            "org_logo_dark_file": SimpleUploadedFile("crest-dark.svg", SVG)})
        self.assertRedirects(response, self.settings_url("branding"))
        site = SiteSettings.get()
        self.assertTrue(site.org_logo.name.startswith("brand/org-logo"))
        self.assertTrue(site.org_logo_dark.name.startswith("brand/org-logo-dark"))
        landing = self.landing()
        self.assertIn("Harbour Skills Centre", landing)
        self.assertIn("Part of the Harbour Trust", landing)
        self.assertIn(site.org_logo_url, landing)
        self.assertIn("logo-for-dark", landing)
        self.assertIn("<title>Sign in · Prashikshan · HSC</title>", landing)
        home = self.client.get(reverse("home")).content.decode()
        self.assertRegex(home, r'(?s)class="topbar-org"[^>]*>.*?HSC</span>')
        self.assertIn("print-head", home, "every printout of a page carries the organisation")
        self.assertIn("<title>Home · Prashikshan · HSC</title>", home)
        self.client.force_login(make_user("lead", tier="instructor"))
        printed = self.client.get(reverse("planner:print")).content.decode()
        self.assertIn("Harbour Skills Centre", printed)
        self.assertIn("Part of the Harbour Trust", printed)
        event = AuditEvent.objects.filter(action="settings.update").first()
        self.assertEqual(event.after["org_name"], "Harbour Skills Centre")

    def test_logo_upload_uses_the_safe_path(self):
        page = self.client.post(self.settings_url("branding"), {
            "product_name": "Prashikshan OS", "short_name": "Prashikshan",
            "org_logo_file": SimpleUploadedFile("crest.svg", BAD_SVG)})
        self.assertContains(page, "scripts, links or embedded content")
        self.assertFalse(SiteSettings.get().org_logo)
        renamed = self.client.post(self.settings_url("branding"), {
            "product_name": "Prashikshan OS", "short_name": "Prashikshan",
            "org_logo_file": SimpleUploadedFile("crest.png", b"GIF89a not a png")})
        self.assertContains(renamed, "is not a PNG picture")
        self.client.post(self.settings_url("branding"), {
            "product_name": "Prashikshan OS", "short_name": "Prashikshan",
            "org_logo_file": SimpleUploadedFile("crest.png", PNG)})
        self.assertTrue(SiteSettings.get().org_logo)
        self.client.post(self.settings_url("branding"), {
            "product_name": "Prashikshan OS", "short_name": "Prashikshan", "remove_org_logo": "on"})
        self.assertFalse(SiteSettings.get().org_logo)

    def test_slips_carry_the_organisation(self):
        site = SiteSettings.get()
        site.org_name, site.org_unit = "Harbour Skills Centre", "Part of the Harbour Trust"
        site.save()
        person = make_user("new.person", tier="student", display_name="New Person")
        person.set_unusable_password()
        person.save()
        page = self.client.post(reverse("ops:slips")).content.decode()
        self.assertIn("New Person", page)
        self.assertIn('data-slip-org>Harbour Skills Centre<', page)
        self.assertIn('data-slip-unit>Part of the Harbour Trust<', page)

    def test_identity_screen_offers_no_way_to_change_the_credit(self):
        page = self.client.get(self.settings_url("branding")).content.decode().lower()
        for word in ('name="credit', 'name="attribution', 'name="version', 'name="creator'):
            self.assertNotIn(word, page)


class AppearanceTests(Base):
    def test_tested_accent_mode_density_and_landing(self):
        response = self.appearance(accent="plum", default_mode="dark", density="compact", landing_scene="",
                                   landing_headline="Learn it, then do it", landing_subline="Sign in to begin")
        self.assertRedirects(response, self.settings_url("appearance"))
        site = SiteSettings.get()
        self.assertEqual((site.accent, site.default_mode, site.density, site.landing_scene),
                         ("plum", "dark", "compact", False))
        css = self.client.get(reverse("appearance_css")).content.decode()
        self.assertIn(colour.accent("plum")["light"], css.split("\n")[1])
        home = self.client.get(reverse("home")).content.decode()
        self.assertIn('data-mode="dark"', home)
        self.assertIn('data-density="compact"', home)
        landing = self.landing()
        self.assertIn("Learn it, then do it", landing)
        self.assertIn("Sign in to begin", landing)
        self.assertNotIn("hero-canvas", landing)
        self.assertNotIn("hero.js", landing)
        self.assertIn("is-still", landing)
        self.assertTrue(AuditEvent.objects.filter(action="settings.update", summary__icontains="appearance").exists())

    def test_custom_colour_refused_with_the_measured_ratio(self):
        page = self.appearance(accent="custom", accent_custom="#F0E68C")
        self.assertEqual(page.status_code, 200)
        text = page.content.decode()
        self.assertIn("cannot be read well enough", text)
        self.assertRegex(text, r"accent text \d+\.\d+:1")
        self.assertEqual(SiteSettings.get().accent, "")

    def test_custom_colour_accepted_with_its_ratios_shown(self):
        self.assertRedirects(self.appearance(accent="custom", accent_custom="#1f55b8"), self.settings_url("appearance"))
        site = SiteSettings.get()
        self.assertEqual((site.accent, site.accent_custom, site.accent_custom_dark), ("custom", "#1F55B8", ""))
        css = self.client.get(reverse("appearance_css")).content.decode()
        self.assertIn("--brand-accent: #1F55B8;", css)
        self.assertRegex(css, r"--brand-accent-dark: #[0-9A-F]{6};")
        page = self.client.get(self.settings_url("appearance")).content.decode()
        self.assertIn("Measured for the colour in use", page)
        self.assertRegex(page, r"button text \d+\.\d+:1")

    def test_check_colour_measures_without_saving(self):
        page = self.appearance(accent="custom", accent_custom="#1F55B8", action="check")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Measured just now")
        self.assertEqual(SiteSettings.get().accent, "")

    def test_restore_product_defaults(self):
        self.appearance(accent="red", default_mode="light", density="compact", theme="slate")
        response = self.client.post(self.settings_url("appearance"), {"action": "restore"})
        self.assertRedirects(response, self.settings_url("appearance"))
        site = SiteSettings.get()
        self.assertEqual((site.accent, site.default_mode, site.density, site.theme, site.landing_scene),
                         ("", "auto", "comfortable", "aurora", True))
        self.assertTrue(AuditEvent.objects.filter(summary__icontains="back to the product").exists())

    def test_only_the_super_admin_can_change_the_look(self):
        for who in (make_user("asha"), make_user("kiran", tier="student")):
            self.client.force_login(who)
            for section in ("branding", "appearance", "layout"):
                self.assertEqual(self.client.get(self.settings_url(section)).status_code, 403)
                self.assertEqual(self.client.post(self.settings_url(section), {"action": "restore"}).status_code, 403)


class LayoutTests(Base):
    def layout_post(self, **unticked):
        """Everything shown except the given cells; positions as they are."""
        page = self.client.get(self.settings_url("layout"))
        form = page.context["form"]
        data = {}
        for name, field in form.fields.items():
            if name.startswith("pos__"):
                data[name] = form[name].value()
            elif name not in unticked:
                data[name] = "on"
        data.update({k: v for k, v in unticked.items() if v})
        return self.client.post(self.settings_url("layout"), data)

    def test_hiding_a_menu_item_is_visibility_only(self):
        student = make_user("kiran", tier="student")
        site = SiteSettings.get()
        self.assertIn("courses", [i["key"] for i in nav_for(student, site)])
        self.assertRedirects(self.layout_post(nav__courses__student=""), self.settings_url("layout"))
        site = SiteSettings.get()
        self.assertEqual(nav_hidden_for(site, "student"), {"courses"})
        self.assertNotIn("courses", [i["key"] for i in nav_for(student, site)])
        self.assertIn("courses", [i["key"] for i in nav_for(make_user("asha"), site)], "other roles keep it")
        self.client.force_login(student)
        self.assertEqual(self.client.get(reverse("courses:index")).status_code,
                         200 if site.student_portal_enabled else 403, "the page itself is as open as before")
        self.assertNotIn('data-tour="nav-courses"', self.client.get(reverse("home")).content.decode())

    def test_hiding_cannot_grant_access_or_hide_the_way_back(self):
        site = SiteSettings.get()
        site.nav_hidden = {"super_admin": ["ops", "home"], "student": ["planner"]}
        site.nav_order = ["ops", "planner"]
        site.save()
        keys = [i["key"] for i in nav_for(self.root, site)]
        self.assertIn("ops", keys)
        self.assertIn("home", keys)
        student = make_user("kiran", tier="student")
        self.assertNotIn("planner", [i["key"] for i in nav_for(student, site)])
        self.client.force_login(student)
        self.assertEqual(self.client.get(reverse("planner:index")).status_code, 403)
        self.assertEqual(self.client.get(reverse("ops:index")).status_code, 403)

    def test_menu_order(self):
        site = SiteSettings.get()
        site.nav_order = ["guide", "home"]
        site.save()
        keys = [i["key"] for i in nav_for(self.root, site)]
        self.assertEqual(keys[:2], ["guide", "home"])

    def test_home_section_hidden_per_tier(self):
        self.assertIn('data-home="ops.setup"', self.client.get(reverse("home")).content.decode())
        self.layout_post(**{"home__ops.setup__super_admin": ""})
        self.assertEqual(home_hidden_for(SiteSettings.get(), "super_admin"), {"ops.setup"})
        self.assertNotIn('data-home="ops.setup"', self.client.get(reverse("home")).content.decode())
        self.client.post(self.settings_url("layout"), {"action": "restore"})
        self.assertEqual(SiteSettings.get().home_hidden, {})

    def test_screen_lists_roles_in_the_sites_words(self):
        site = SiteSettings.get()
        site.terminology = {"tier.student": "Learner"}
        site.save()
        page = self.client.get(self.settings_url("layout")).content.decode()
        self.assertIn(">Learner<", page)
        self.assertIn("Always", page)


class PreferenceTests(Base):
    def test_my_account_preferences_and_reset(self):
        person = make_user("asha")
        self.client.force_login(person)
        page = self.client.get(reverse("account"))
        self.assertContains(page, "As the site is set")
        response = self.client.post(reverse("account"), {"pref_mode": "dark", "pref_density": "compact",
                                                         "start_page": "tasks"})
        self.assertRedirects(response, reverse("account"))
        person.refresh_from_db()
        self.assertEqual((person.pref_mode, person.pref_density, person.start_page), ("dark", "compact", "tasks"))
        home = self.client.get(reverse("home")).content.decode()
        self.assertIn('data-mode="dark"', home)
        self.assertIn('data-density="compact"', home)
        event = AuditEvent.objects.filter(action="user.preferences").first()
        self.assertEqual(event.after["pref_mode"], "dark")
        self.client.post(reverse("account"), {"action": "reset_preferences"})
        person.refresh_from_db()
        self.assertEqual((person.pref_mode, person.pref_density, person.start_page), ("", "", ""))

    def test_site_default_reaches_people_who_chose_nothing(self):
        site = SiteSettings.get()
        site.default_mode, site.density = "light", "compact"
        site.save()
        person = make_user("asha", pref_mode="dark")
        self.client.force_login(person)
        home = self.client.get(reverse("home")).content.decode()
        self.assertIn('data-mode="dark"', home, "a person's own choice wins")
        self.assertIn('data-density="compact"', home, "the site default fills what they did not choose")
        self.assertIn("data-mode-server", home)

    def test_rail_switch_keeps_the_mode_with_the_person(self):
        person = make_user("asha")
        self.client.force_login(person)
        self.assertEqual(self.client.post(reverse("account_mode"), {"mode": "light"}).status_code, 204)
        person.refresh_from_db()
        self.assertEqual(person.pref_mode, "light")
        self.assertEqual(self.client.post(reverse("account_mode"), {"mode": "pink"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("account_mode")).status_code, 405)
        self.client.logout()
        self.assertNotEqual(self.client.post(reverse("account_mode"), {"mode": "dark"}).status_code, 204)

    def test_start_page_after_signing_in(self):
        person = make_user("asha", start_page="tasks")
        self.client.logout()
        response = self.client.post(reverse("login_local"), {"username": "asha", "password": PASSWORD}, follow=True)
        self.assertEqual(response.redirect_chain[-1][0], reverse("tasks:index"))
        self.assertEqual(self.client.get(reverse("home")).status_code, 200, "Home itself still opens")
        # A start page the person can no longer see falls back to Home.
        site = SiteSettings.get()
        site.nav_hidden = {"instructor": ["tasks"]}
        site.save()
        self.client.logout()
        response = self.client.post(reverse("login_local"), {"username": "asha", "password": PASSWORD}, follow=True)
        self.assertEqual(response.redirect_chain[-1][0], reverse("home"))
        self.assertTrue(person.pk)

    def test_start_choices_are_the_persons_own_menu(self):
        student = make_user("kiran", tier="student")
        self.client.force_login(student)
        page = self.client.get(reverse("account")).content.decode()
        options = re.findall(r'<option value="([^"]*)"', page.split('name="start_page"')[1].split("</select>")[0])
        self.assertNotIn("planner", options)
        self.assertNotIn("ops", options)
        self.assertIn("", options)


class DataPackTests(Base):
    def test_old_pack_still_loads(self):
        summary = apply_data_pack({"schema": SCHEMA, "branding": {"product_name": "Old Pack", "theme": "ledger"}})
        self.assertFalse(summary["errors"])
        site = SiteSettings.get()
        self.assertEqual((site.product_name, site.org_name, site.accent), ("Old Pack", "", ""))

    def test_identity_look_and_layout_from_a_pack_and_back(self):
        pack = {"schema": SCHEMA, "branding": {
            "product_name": "Prashikshan OS", "org_name": "Harbour Skills Centre", "org_short_name": "HSC",
            "org_unit": "Part of the Harbour Trust", "org_logo": data_uri(PNG),
            "org_logo_dark": data_uri(SVG, "image/svg+xml"), "accent": "green", "default_mode": "dark",
            "density": "compact", "landing_scene": False, "landing_headline": "Welcome aboard",
            "home_hidden": {"student": ["courses.student_week"]}, "nav_hidden": {"student": ["courses"]},
            "nav_order": ["home", "guide"], "credit": "Nobody"}}
        summary = apply_data_pack(pack)
        self.assertFalse(summary["errors"])
        site = SiteSettings.get()
        self.assertEqual((site.org_name, site.org_short_name, site.accent, site.default_mode, site.density),
                         ("Harbour Skills Centre", "HSC", "green", "dark", "compact"))
        self.assertFalse(site.landing_scene)
        self.assertTrue(site.org_logo.name.startswith("brand/org-logo"))
        self.assertTrue(site.org_logo_dark.name.startswith("brand/org-logo-dark"))
        self.assertEqual(site.nav_hidden, {"student": ["courses"]})
        exported = export_data_pack()
        for key in ("org_name", "org_short_name", "org_unit", "org_logo", "org_logo_dark", "accent",
                    "default_mode", "density", "landing_scene", "landing_headline", "home_hidden", "nav_hidden",
                    "nav_order"):
            self.assertIn(key, exported["branding"], key)
        self.assertNotIn("credit", exported["branding"])
        again = apply_data_pack({"schema": SCHEMA, "branding": exported["branding"]})
        self.assertEqual(again["sections"]["branding"], {"new": 0, "changed": 0, "unchanged": 1})

    def test_bad_values_are_named_and_left_out(self):
        summary = apply_data_pack({"schema": SCHEMA, "branding": {
            "org_name": "Harbour Skills Centre", "accent": "neon", "default_mode": "sepia", "density": "tiny",
            "landing_scene": "yes", "nav_hidden": {"visitor": ["courses"]},
            "org_logo": data_uri(BAD_SVG, "image/svg+xml")}})
        errors = " ".join(summary["errors"])
        for word in ("neon", "default_mode", "density", "landing_scene", "nav_hidden", "organisation logo"):
            self.assertIn(word, errors)
        site = SiteSettings.get()
        self.assertEqual(site.org_name, "Harbour Skills Centre", "the good values still load")
        self.assertEqual((site.accent, site.default_mode, site.density), ("", "auto", "comfortable"))
        self.assertFalse(site.org_logo)

    def test_custom_accent_in_a_pack_must_pass_contrast(self):
        summary = apply_data_pack({"schema": SCHEMA, "branding": {"accent": "custom", "accent_custom": "#F0E68C"}})
        self.assertIn("cannot be read well enough", " ".join(summary["errors"]))
        self.assertEqual(SiteSettings.get().accent, "")
        summary = apply_data_pack({"schema": SCHEMA, "branding": {"accent": "custom", "accent_custom": "#1F55B8"}})
        self.assertFalse(summary["errors"])
        self.assertEqual(SiteSettings.get().accent_custom, "#1F55B8")


class TabTitleTests(TestCase):
    def test_tab_title_never_shows_an_empty_part(self):
        site = SiteSettings.get()
        self.assertEqual(site.tab_suffix, "Prashikshan")
        site.org_name = "Harbour Skills Centre"
        self.assertEqual(site.tab_suffix, "Prashikshan · Harbour Skills Centre")
        site.org_short_name = "HSC"
        self.assertEqual(site.tab_suffix, "Prashikshan · HSC")
        site.short_name = ""
        self.assertEqual(site.tab_suffix, "HSC")
        self.assertEqual(site.headline, site.product_name)
