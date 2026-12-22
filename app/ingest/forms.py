from django import forms
from django.conf import settings

from .parsers import decode_bytes

MAX_BYTES = getattr(settings, "UPLOAD_MAX_BYTES", 2 * 1024 * 1024)


class UploadForm(forms.Form):
    """A file or pasted text. Exactly one is needed."""

    file = forms.FileField(label="Choose a file", required=False)
    text = forms.CharField(
        label="Or paste the rows here", required=False,
        widget=forms.Textarea(attrs={"rows": 6, "spellcheck": "false"}),
        help_text="Copy the rows from your spreadsheet, including the header row, and paste them.",
    )

    def __init__(self, *args, extensions=(".csv", ".tsv", ".txt"), **kwargs):
        self.extensions = extensions
        super().__init__(*args, **kwargs)
        self.fields["file"].help_text = "A " + " or ".join(e.lstrip(".").upper() for e in extensions) + " file, up to 2 MB."
        self.fields["file"].widget.attrs["accept"] = ",".join(extensions)

    def clean(self):
        data = super().clean()
        upload, text = data.get("file"), (data.get("text") or "").strip()
        if upload and text:
            raise forms.ValidationError("Choose a file or paste rows, not both.")
        if not upload and not text:
            raise forms.ValidationError("Choose a file, or paste the rows into the box.")
        if upload:
            name = upload.name or ""
            if not name.lower().endswith(self.extensions):
                self.add_error("file", f"“{name}” is not a {' or '.join(e.lstrip('.').upper() for e in self.extensions)} file. "
                                       "In your spreadsheet use Save as, then choose CSV.")
                return data
            if upload.size > MAX_BYTES:
                self.add_error("file", "This file is larger than 2 MB. Split it into smaller files.")
                return data
            if name.lower().endswith(".xlsx"):
                from .xlsx import XlsxError, xlsx_to_csv

                try:
                    data["content"] = xlsx_to_csv(upload.read())
                except XlsxError as exc:
                    self.add_error("file", f"{exc} In your spreadsheet use Save as, then choose CSV, and upload that.")
                    return data
            else:
                data["content"] = decode_bytes(upload.read())
            data["filename"] = name[:200]
        else:
            if len(text.encode("utf-8")) > MAX_BYTES:
                self.add_error("text", "This is more than 2 MB of text. Import it in parts.")
                return data
            data["content"] = text
            data["filename"] = "pasted text"
        return data
