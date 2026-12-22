"""Help content: block shapes, the editor form and loading the standard help.

A topic's `blocks` is a list of:
    {"type": "heading",   "text": "..."}
    {"type": "paragraph", "text": "..."}
    {"type": "note",      "text": "..."}
    {"type": "steps",     "items": ["...", "..."]}     numbered, in order
    {"type": "list",      "items": ["...", "..."]}     bullet points
Any block may carry "feature": "chat" (shown only where chat is switched on) or "!sso" (only
where single sign-on is off); see config.features. A block for another edition is kept in the
data and left out of the page.
Text is always shown as plain text: nothing in a block is treated as HTML.
Words an organisation may rename are written as placeholders, for example {term:batch},
{term:batch:plural} or {term:tier.instructor:a}; they are filled in when the page is shown.
"""
import json
from pathlib import Path

from django import forms
from django.conf import settings

from config.features import FEATURES, TAGS, enabled, shown

from .models import Audience, HelpTopic
from .pagemap import RESERVED_SLUGS

BLOCK_TYPES = [("heading", "Heading"), ("paragraph", "Paragraph"), ("steps", "Numbered steps"),
               ("list", "Bullet points"), ("note", "Note")]
LIST_TYPES = {"steps", "list"}
SPARE_BLOCKS = 3
MAX_BLOCKS = 40


def clean_blocks(blocks):
    """Keep only well-formed blocks, as plain strings."""
    known = dict(BLOCK_TYPES)
    out = []
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict) or block.get("type") not in known:
            continue
        tag = str(block.get("feature") or "").strip()
        extra = {"feature": tag} if tag in TAGS and tag else {}
        if block["type"] in LIST_TYPES:
            items = [str(i).strip() for i in block.get("items") or [] if str(i).strip()]
            if items:
                out.append({"type": block["type"], "items": items, **extra})
        else:
            text = str(block.get("text") or "").strip()
            if text:
                out.append({"type": block["type"], "text": text, **extra})
    return out[:MAX_BLOCKS]


def feature_words(tag):
    """"Shown only with chat" for a tag, or "" for always."""
    names = {"sso": "single sign-on", "chat": "chat", "vault": "the password vault"}
    tag = (tag or "").strip()
    if not tag or tag.lstrip("!") not in names:
        return ""
    return f"Shown only {'without' if tag.startswith('!') else 'with'} {names[tag.lstrip('!')]}"


def feature_choices():
    """Choices for "who sees this" where at least one feature is switched on."""
    return [("", "Always shown")] + [(tag, feature_words(tag)) for tag in TAGS if tag]


LOCAL_STUDENT_NOTE = ("{services} {verb} only with a directory (organisation) account. You sign in with an "
                      "account kept on this system, so ask your {{term:tier.instructor:lower}} for anything you would find there.")


def shown_for(tag, local_student=False):
    """`shown(tag)`, for a reader who may be a student with an account kept here. The vault and
    chat open only with a directory account, so text for them is not for that student; text for
    where they are off ("!vault", "!chat") is what that student needs, whatever the installation has."""
    tag = (tag or "").strip()
    if local_student and tag.lstrip("!") in ("vault", "chat"):
        return tag.startswith("!")
    return shown(tag)


def local_student_reader(user, audience):
    """True for a student with an account kept here reading student help (the vault and chat parts
    are not for them). Anyone else, including a Super Admin reading student help, sees it all."""
    from capacity.lab import directory_student

    return audience == "student" and bool(getattr(user, "is_student", False)) and not directory_student(user)


def resolved_blocks(blocks, terms=None, local_student=False):
    """Blocks ready to show: well-formed, for this edition, with {term:batch} placeholders filled in.
    For a `local_student` the blocks about the vault or chat (those that are on here) become one plain
    sentence saying they open only with a directory account."""
    from org.terms import all_terms, resolve_terms

    terms = all_terms() if terms is None else terms
    out, dropped, where = [], [], None
    for block in clean_blocks(blocks):
        tag = block.get("feature", "")
        if not shown_for(tag, local_student):
            if local_student and shown(tag):  # a vault or chat part that is on here but not for this student
                name = {"vault": "Password vault", "chat": "Chat"}[tag]
                dropped += [name] if name not in dropped else []
                where = len(out) if where is None else where
            continue
        if block["type"] in LIST_TYPES:
            out.append({"type": block["type"], "items": [resolve_terms(i, terms=terms) for i in block["items"]]})
        else:
            out.append({"type": block["type"], "text": resolve_terms(block["text"], terms=terms)})
    if dropped:
        text = LOCAL_STUDENT_NOTE.format(services=" and ".join(dropped), verb="opens" if len(dropped) == 1 else "open")
        out.insert(where, {"type": "paragraph", "text": resolve_terms(text, terms=terms)})
    return out


def blocks_from_post(types, texts, features=()):
    features = list(features) + [""] * len(types)
    blocks = []
    for kind, text, tag in zip(types, texts, features):
        if kind in LIST_TYPES:
            blocks.append({"type": kind, "items": text.splitlines(), "feature": tag})
        else:
            blocks.append({"type": kind, "text": text, "feature": tag})
    return clean_blocks(blocks)


def editor_rows(blocks):
    """Blocks as rows for the editor, with a few empty rows to add more. A block written for a
    feature that is switched off here is `hidden`: it travels through the form unseen and
    unchanged, so saving a topic in one edition never loses the other edition's words."""
    rows = []
    for block in clean_blocks(blocks):
        text = "\n".join(block["items"]) if block["type"] in LIST_TYPES else block["text"]
        tag = block.get("feature", "")
        rows.append({"type": block["type"], "text": text, "feature": tag, "hidden": not shown(tag),
                     # "Only without X" is said only where X exists; elsewhere X is never mentioned.
                     "note": "" if tag.startswith("!") else feature_words(tag)})
    rows += [{"type": "paragraph", "text": "", "feature": "", "hidden": False, "note": ""} for _ in range(SPARE_BLOCKS)]
    return rows


class TopicForm(forms.ModelForm):
    class Meta:
        model = HelpTopic
        fields = ["title", "audience", "slug", "order", "feature"]
        labels = {"title": "Title", "audience": "Written for", "slug": "Short name in the address",
                  "order": "Position in the list", "feature": "Who sees it"}
        help_texts = {
            "title": "For example: Record leave",
            "slug": "Lowercase letters, digits and hyphens, for example record-leave. "
                    "The ? on a page opens the topic whose short name matches that page.",
            "order": "Lower numbers come first. 0 is kept for “What you can and cannot do here”.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .tours import ALL_AUDIENCES, audience_label

        # Role names in the site's own words.
        self.fields["audience"].choices = [("", "Choose a role")] + [(a, audience_label(a)) for a in ALL_AUDIENCES]
        if any(enabled(name) for name in FEATURES):
            self.fields["feature"] = forms.ChoiceField(
                label="Who sees it", required=False, choices=feature_choices(), initial=self.instance.feature,
                help_text="Most topics are always shown. Choose a feature for a topic that only makes sense with it.")
        else:
            del self.fields["feature"]  # nothing to choose here; the stored value is kept

    def clean_slug(self):
        slug = self.cleaned_data["slug"].lower()
        if slug in RESERVED_SLUGS:
            raise forms.ValidationError(f"“{slug}” is used by the system. Choose another short name.")
        return slug

    def clean(self):
        data = super().clean()
        audience, slug = data.get("audience"), data.get("slug")
        if audience and slug and HelpTopic.objects.filter(audience=audience, slug=slug).exclude(pk=self.instance.pk).exists():
            self.add_error("slug", "There is already a topic with this short name for this role.")
        return data


def standard_help():
    """The `help` section of the built-in sample pack: the product's own help text."""
    path = Path(settings.BASE_DIR) / "sample_data" / "sample-pack.json"
    pack = json.loads(path.read_text(encoding="utf-8-sig"))
    return pack.get("help") or {}


def seed_standard_help(actor=None):
    """Load (or refresh) the standard help and tours. Topics edited here are overwritten
    only where they share an audience and short name with a standard one."""
    from ingest.datapack import SCHEMA, apply_data_pack

    return apply_data_pack({"schema": SCHEMA, "help": standard_help()}, actor=actor)


def missing_standard_help():
    """The parts of the standard help for which nothing at all is stored here: help pages,
    tour steps, questions. A kind that has even one record is left out whole."""
    from .models import Faq, WalkthroughStep

    standard, missing = None, {}
    for key, model in (("topics", HelpTopic), ("walkthrough", WalkthroughStep), ("faq", Faq)):
        if not model.objects.exists():
            standard = standard_help() if standard is None else standard
            if standard.get(key):
                missing[key] = standard[key]
    return missing


def ensure_standard_help(actor=None):
    """Help pages and tours are part of the product, so every installation has them: at start
    (`manage.py ensure_help`) and after a data pack that brought none. Only a kind with nothing
    stored is filled, so help from a data pack or written here is never touched.
    Returns {"new": n, ...} counts; all zero when nothing was needed."""
    from accounts.audit import audit
    from ingest.datapack import Tally, load_help

    counts = {"new": 0, "changed": 0, "unchanged": 0}
    missing = missing_standard_help()
    if not missing:
        return counts
    tally = Tally()
    load_help({"help": missing}, tally)
    counts.update(tally.sections.get("help", {}))
    if counts["new"]:
        audit(actor, "help.standard", after={"added": counts["new"], "kinds": sorted(missing)},
              summary=f"Standard help loaded: {counts['new']} items")
    return counts
