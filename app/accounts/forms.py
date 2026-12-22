from django import forms
from django.contrib.auth.forms import PasswordChangeForm


class LocalLoginForm(forms.Form):
    username = forms.CharField(
        label="User name", max_length=150, widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True})
    )
    password = forms.CharField(
        label="Password", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"})
    )


class OwnPasswordForm(PasswordChangeForm):
    """Change your own password. The new one may not be the one you have now, which also
    stops a temporary password from being kept."""

    error_messages = {
        **PasswordChangeForm.error_messages,
        "password_incorrect": "That is not your current password. Type it again.",
        "password_mismatch": "The two new passwords are not the same. Type them again.",
    }

    def clean(self):
        data = super().clean()
        new = data.get("new_password1")
        if new and self.user.check_password(new):
            self.add_error("new_password1", "Choose a new password: this is the one you have now.")
        return data


MODE_WORDS = {"auto": "Match this device", "light": "Light", "dark": "Dark"}
DENSITY_WORDS = {"comfortable": "Comfortable", "compact": "Compact"}


class PreferencesForm(forms.Form):
    """My account: how the screens look to me, and where I land after signing in.
    An empty choice means "as the site is set", so a later change of the site default reaches me."""

    pref_mode = forms.ChoiceField(label="Light or dark", required=False)
    pref_density = forms.ChoiceField(label="Spacing", required=False,
                                     help_text="Compact fits more on the screen. Touch screens keep large controls.")
    start_page = forms.ChoiceField(label="Page to open after signing in", required=False)

    def __init__(self, *args, user, site, **kwargs):
        super().__init__(*args, **kwargs)
        from org.appearance import start_choices

        site_mode = MODE_WORDS.get(site.default_mode, MODE_WORDS["auto"]).lower()
        site_density = DENSITY_WORDS.get(site.density, DENSITY_WORDS["comfortable"]).lower()
        self.fields["pref_mode"].choices = [("", f"As the site is set ({site_mode})")] + list(MODE_WORDS.items())
        self.fields["pref_density"].choices = ([("", f"As the site is set ({site_density})")]
                                               + list(DENSITY_WORDS.items()))
        self.fields["start_page"].choices = [("", "Home")] + [c for c in start_choices(user, site) if c[0] != "home"]
        for name in ("pref_mode", "pref_density", "start_page"):
            self.fields[name].initial = getattr(user, name, "")


class ForgottenForm(forms.Form):
    username = forms.CharField(
        label="Your user name", max_length=150,
        widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}),
        help_text="The name you were given to sign in with, for example first.last",
    )

    def clean_username(self):
        return self.cleaned_data["username"].strip()
