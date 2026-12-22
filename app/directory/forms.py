from urllib.parse import urlsplit

from django import forms

from .service import bind_name, suggested_base

CA_MAX_BYTES = 64 * 1024


class ConnectForm(forms.Form):
    connection_url = forms.CharField(
        label="Directory address", max_length=500,
        help_text="For example ldaps://dc1.example.org:636. Several servers for fail-over: separate them with a space.")
    domain = forms.CharField(
        label="Domain", max_length=200, required=False,
        help_text="For example example.org. Used to complete the service account name and the folders below.")
    bind_account = forms.CharField(
        label="Service account", max_length=300,
        help_text="A read-only account, for example svc-training (the domain is added) or its full name.")
    password = forms.CharField(
        label="Service account password", max_length=500, required=False, strip=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}))
    users_dn = forms.CharField(
        label="Where people are (users base)", max_length=500, required=False,
        help_text="The folder (OU) that holds the people who may sign in, for example OU=Staff,DC=example,DC=org. "
                  "Blank: the whole domain.")
    groups_dn = forms.CharField(
        label="Where groups are (groups base)", max_length=500, required=False,
        help_text="A folder that holds only the groups this system uses, and that only directory administrators can "
                  "change: group names there decide roles. Blank: the whole domain.")
    allow_plain = forms.BooleanField(
        label="I understand: with ldap:// the service account's password travels unencrypted on the network",
        required=False)
    apply_now = forms.BooleanField(
        label="Use these settings for sign-on now (people already signed in are not affected)", required=False)

    def __init__(self, *args, password_known=False, needs_apply_tick=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.needs_apply_tick = needs_apply_tick
        if password_known:
            self.fields["password"].help_text = "Set. Leave blank to keep it; type a new one to change it."
        else:
            self.fields["password"].help_text = "Kept on the server only; it is never shown again."
        if not needs_apply_tick:
            del self.fields["apply_now"]

    def clean_connection_url(self):
        value = " ".join(self.cleaned_data["connection_url"].split())
        for part in value.split(" "):
            parts = urlsplit(part)
            if parts.scheme not in ("ldaps", "ldap") or not parts.hostname:
                raise forms.ValidationError("Start with ldaps:// (or ldap://) followed by the server name, for "
                                            "example ldaps://dc1.example.org:636.")
            try:
                parts.port
            except ValueError as exc:
                raise forms.ValidationError("The port after the colon must be a number, for example 636.") from exc
        return value

    def clean(self):
        data = super().clean()
        url = data.get("connection_url") or ""
        if any(p.startswith("ldap://") for p in url.split(" ")) and not data.get("allow_plain"):
            self.add_error("allow_plain", "Plain ldap:// sends the password unencrypted. Use ldaps://, or tick this "
                                          "box to accept the risk.")
        domain = (data.get("domain") or "").strip().strip(".")
        data["domain"] = domain
        data["bind_dn"] = bind_name(data.get("bind_account"), domain)
        base = suggested_base(domain)
        for key in ("users_dn", "groups_dn"):
            data[key] = (data.get(key) or "").strip() or base
            if not data[key]:
                self.add_error(key, "Give the folder, or the domain above so the whole domain is used.")
        return data


class CertificateForm(forms.Form):
    certificate = forms.FileField(
        label="Directory's CA certificate",
        help_text="The certificate of the authority that signed the directory servers' certificates (.cer, .crt or "
                  ".pem). The directory administrator has it.")

    def clean_certificate(self):
        upload = self.cleaned_data["certificate"]
        if upload.size > CA_MAX_BYTES:
            raise forms.ValidationError("That file is too large for a certificate (64 KB at most).")
        return upload.read()


class TryForm(forms.Form):
    username = forms.CharField(label="Directory user name", max_length=150,
                               help_text="What the person types to sign in, for example first.last")
