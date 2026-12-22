"""Settings forms for Identity, Appearance, and Home and menu. Every message says what is
wrong and what to do instead."""
from django import forms
from django.core.files.base import ContentFile

from org import colour
from org.appearance import TIERS, check_custom, home_table, nav_table, tier_label
from org.models import SiteSettings

from .logo import check_logo

LOGO_HELP = "A PNG or SVG file, up to 512 KB. Leave empty to keep the current one."


def _logo_field(label, help_text=LOGO_HELP):
    return forms.FileField(label=label, required=False, help_text=help_text,
                           widget=forms.FileInput(attrs={"accept": ".png,.svg"}))


class IdentityForm(forms.ModelForm):
    """The product's name and logo, and the organisation that runs this installation."""

    logo_file = _logo_field("Product logo")
    remove_logo = forms.BooleanField(label="Go back to the built-in product logo", required=False)
    org_logo_file = _logo_field("Organisation logo")
    remove_org_logo = forms.BooleanField(label="Remove the organisation logo", required=False)
    org_logo_dark_file = _logo_field(
        "Organisation logo for dark mode",
        "A version that reads on a dark background. Without it the logo above is used in both.")
    remove_org_logo_dark = forms.BooleanField(label="Remove the dark mode logo", required=False)

    # (form field, model field, file name stem)
    LOGOS = (("logo_file", "logo", "logo"), ("org_logo_file", "org_logo", "org-logo"),
             ("org_logo_dark_file", "org_logo_dark", "org-logo-dark"))

    class Meta:
        model = SiteSettings
        fields = ["org_name", "org_short_name", "org_unit", "product_name", "short_name", "tagline"]
        labels = {"org_name": "Organisation name", "org_short_name": "Organisation short name",
                  "org_unit": "Parent body or unit", "product_name": "Product name",
                  "short_name": "Product short name", "tagline": "Tagline"}
        help_texts = {
            "org_name": "Shown on the sign-in page, at the top of every screen, on sign-in slips and "
                        "printouts. For example Riverside Public School",
            "org_short_name": "Used where room is short, such as the browser tab. For example RTI",
            "org_unit": "One line under the organisation name on the sign-in page, slips and printouts. "
                        "For example Part of the Riverside Education Trust",
            "product_name": "What this system is called, shown large on the sign-in page.",
            "short_name": "Shown beside the product logo in the menu: one short word.",
            "tagline": "One short line under the name on the sign-in page.",
        }

    field_order = ["org_name", "org_short_name", "org_unit", "org_logo_file", "remove_org_logo",
                   "org_logo_dark_file", "remove_org_logo_dark", "product_name", "short_name", "tagline",
                   "logo_file", "remove_logo"]

    def _clean_logo(self, name):
        upload = self.cleaned_data.get(name)
        return check_logo(upload) if upload else None

    def clean_logo_file(self):
        return self._clean_logo("logo_file")

    def clean_org_logo_file(self):
        return self._clean_logo("org_logo_file")

    def clean_org_logo_dark_file(self):
        return self._clean_logo("org_logo_dark_file")

    def clean(self):
        data = super().clean()
        for name in ("org_name", "org_short_name", "org_unit", "tagline"):
            if name in data:
                data[name] = (data.get(name) or "").strip()
        return data

    def save(self, commit=True):
        site = super().save(commit=False)
        for form_name, field, stem in self.LOGOS:
            checked = self.cleaned_data.get(form_name)
            if checked:
                filename, data = checked
                getattr(site, field).save(filename.replace("logo", stem, 1), ContentFile(data), save=False)
            elif self.cleaned_data.get("remove_" + field):
                setattr(site, field, "")
        if commit:
            site.save()
        return site

    def logo_groups(self):
        """The three logos for the template: (title, upload field, remove field, current address)."""
        site = self.instance
        return [("Organisation logo", self["org_logo_file"], self["remove_org_logo"], site.org_logo_url),
                ("Dark mode logo", self["org_logo_dark_file"], self["remove_org_logo_dark"], site.org_logo_dark_url),
                ("Product logo", self["logo_file"], self["remove_logo"], site.logo_url)]


THEME_OWN = "Theme's own"


def accent_choices():
    return [("", THEME_OWN)] + [(row[0], row[1]) for row in colour.ACCENTS] + [("custom", "Custom colour")]


class AppearanceForm(forms.ModelForm):
    accent = forms.ChoiceField(label="Accent colour", required=False, widget=forms.RadioSelect,
                               help_text="Used for the main button on each screen, links and what is selected.")
    accent_custom = forms.CharField(
        label="Custom colour", required=False, max_length=7,
        widget=forms.TextInput(attrs={"type": "color"}),
        help_text="Accepted only when text and buttons in this colour can be read in light and dark mode.")
    accent_custom_dark = forms.CharField(
        label="Custom colour for dark mode", required=False, max_length=7,
        help_text="Leave empty and a lighter shade of the colour above is worked out for you. "
                  "For example #8DB3F2")

    class Meta:
        model = SiteSettings
        fields = ["theme", "accent", "accent_custom", "accent_custom_dark", "default_mode", "density",
                  "landing_scene", "landing_headline", "landing_subline"]
        labels = {"theme": "Look", "default_mode": "Light or dark", "density": "Spacing",
                  "landing_scene": "Show the moving scene on the sign-in page",
                  "landing_headline": "Sign-in page headline", "landing_subline": "Line under the headline"}
        help_texts = {
            "theme": "The overall style of every screen.",
            "default_mode": "Everyone starts with this; each person can choose their own in My account.",
            "density": "Compact fits more on the screen. Touch screens keep large controls either way.",
            "landing_scene": "Without it the sign-in page shows a still background.",
            "landing_headline": "Leave empty to show the product name.",
            "landing_subline": "Leave empty to show the tagline.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["accent"].choices = accent_choices()
        self.fields["default_mode"].choices = list(SiteSettings.Mode.choices)
        self.fields["density"].choices = list(SiteSettings.Density.choices)
        if not self.instance.accent_custom:
            self.initial["accent_custom"] = "#1F55B8"
        self.measured = None

    def clean_accent_custom(self):
        value = (self.cleaned_data.get("accent_custom") or "").strip().upper()
        if value and not colour.HEX.match(value):
            raise forms.ValidationError("Write the colour as # and six letters or digits, for example #1F55B8.")
        return value

    def clean_accent_custom_dark(self):
        value = (self.cleaned_data.get("accent_custom_dark") or "").strip().upper()
        if value and not colour.HEX.match(value):
            raise forms.ValidationError("Write the colour as # and six letters or digits, for example #8DB3F2.")
        return value

    def clean(self):
        data = super().clean()
        if data.get("accent") == "custom" and "accent_custom" not in self.errors:
            light = data.get("accent_custom")
            if not light:
                self.add_error("accent_custom", "Choose the custom colour, or pick one of the colours above.")
                return data
            self.measured = check_custom(light, data.get("accent_custom_dark") or "")
            if not self.measured["ok"]:
                report = self.measured["report"]
                problems = []
                for mode in ("light", "dark"):
                    got = report[mode]
                    if got["failures"]:
                        problems.append(f"in {mode} mode accent text reaches {got['text']}:1 and button text "
                                        f"{got['button']}:1")
                field = "accent_custom" if report["light"]["failures"] or self.measured["derived"] else "accent_custom_dark"
                self.add_error(field, "This colour cannot be read well enough: " + "; ".join(problems)
                               + f". Both need at least {colour.TEXT_MIN}:1. Try a darker colour for light mode"
                               + (" or a lighter one for dark mode." if not self.measured["derived"] else "."))
        return data

    def save(self, commit=True):
        site = super().save(commit=False)
        if site.accent == "custom" and self.measured:
            site.accent_custom = self.measured["light"]
            # Keep only a dark colour the person chose; a worked-out one is worked out again each time.
            site.accent_custom_dark = "" if self.measured["derived"] else self.measured["dark"]
        site.landing_headline = (site.landing_headline or "").strip()
        site.landing_subline = (site.landing_subline or "").strip()
        if commit:
            site.save()
        return site

    def accent_rows(self):
        """Radio rows with their swatch key: [(choice widget, key)]."""
        return [(widget, widget.data["value"]) for widget in self["accent"]]


class LayoutForm(forms.Form):
    """Which Home sections and menu items each tier sees, and the menu's order. Visibility only:
    a hidden item's pages stay exactly as open or as shut as before."""

    def __init__(self, *args, site, **kwargs):
        super().__init__(*args, **kwargs)
        self.site = site
        self.tiers = [(t, tier_label(t)) for t in TIERS]
        self.home_rows = home_table(site)
        self.nav_rows = nav_table(site)
        for row in self.home_rows:
            for cell in row["cells"]:
                self.fields[cell["name"]] = forms.BooleanField(required=False, initial=cell["shown"],
                                                               label=f"{row['label']}: {tier_label(cell['tier'])}")
        for row in self.nav_rows:
            self.fields[f"pos__{row['key']}"] = forms.IntegerField(
                label=f"Position of {row['label']}", min_value=1, max_value=99, initial=row["position"])
            for cell in row["cells"]:
                if not row["locked"]:
                    self.fields[cell["name"]] = forms.BooleanField(
                        required=False, initial=cell["shown"], label=f"{row['label']}: {tier_label(cell['tier'])}")
        for rows in (self.home_rows, self.nav_rows):
            for row in rows:
                for cell in row["cells"]:
                    cell["field"] = self[cell["name"]] if cell["name"] in self.fields else None
                    cell["tier_name"] = tier_label(cell["tier"])
        for row in self.nav_rows:
            row["position_field"] = self[f"pos__{row['key']}"]

    def values(self):
        """{"home_hidden", "nav_hidden", "nav_order"} to save."""
        data = self.cleaned_data
        home_hidden, nav_hidden = {}, {}
        for row in self.home_rows:
            for cell in row["cells"]:
                if not data.get(cell["name"]):
                    home_hidden.setdefault(cell["tier"], []).append(row["key"])
        for row in self.nav_rows:
            for cell in row["cells"]:
                if not row["locked"] and not data.get(cell["name"]):
                    nav_hidden.setdefault(cell["tier"], []).append(row["key"])
        ranked = sorted(self.nav_rows, key=lambda r: (data.get(f"pos__{r['key']}") or 99, r["position"]))
        tidy = lambda found: {tier: sorted(keys) for tier, keys in found.items()}  # noqa: E731
        return {"home_hidden": tidy(home_hidden), "nav_hidden": tidy(nav_hidden),
                "nav_order": [r["key"] for r in ranked]}
