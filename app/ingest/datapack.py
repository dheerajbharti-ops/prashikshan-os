"""Data pack: one JSON file holding an organisation's setup (schema "training-os-datapack/1").

    problems = check_pack(pack)                       # structure problems in plain words
    summary  = apply_data_pack(pack, actor=None)      # load it; idempotent by key
    preview  = apply_data_pack(pack, dry_run=True)    # same counts, nothing kept
    pack     = export_data_pack()                     # the same format, from the database

Every section is optional. Records are matched on their keys; nothing is ever deleted.
The summary is {"sections": {name: {"new", "changed", "unchanged"}}, "errors": [...]}.
"""
import base64
import binascii
import datetime
from decimal import Decimal, InvalidOperation
import mimetypes
import re

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction

from accounts.models import GroupMapping, Tier
from accounts.services import _norm_group
from config.features import enabled
from ops.logo import svg_problem
from courses.models import (
    CatalogueGroup, CatalogueTopic, Course, CourseVersion, Domain, EndGoal, Framework, FrameworkItem, PathwayLink,
    PathwayNode, TopicRow, Week,
)
from courses.spread import reslot_week
from guide.models import Audience, Faq, HelpTopic, WalkthroughStep
from org.models import WEEKDAYS, Department, Holiday, SiteSettings, Venue
from org.terms import term
from planner.models import Category, ChecklistTemplate, ChecklistTemplateItem, Phase

SCHEMA = "training-os-datapack/1"
LOGO_MAX_BYTES = 512 * 1024

SECTIONS = [
    "branding", "terminology", "calendar", "thresholds", "departments", "venues", "categories", "phases",
    "checklist_templates", "frameworks", "domains", "catalogue", "courses", "pathway", "help", "group_mappings",
]
SECTION_LABELS = {
    "branding": "Name and logo", "terminology": "Terminology", "calendar": "Calendar", "thresholds": "Limits",
    "departments": "Departments", "venues": "Venues", "categories": "Activity categories",
    "phases": "Checklist phases", "checklist_templates": "Checklist templates", "frameworks": "Frameworks",
    "domains": "Domains", "courses": "Courses", "pathway": "Pathway", "help": "Help",
    "group_mappings": "Group mappings", "holidays": "Holidays", "pathway_links": "Pathway links",
}


def section_label(section):
    """A pack section's name on screen; the one renamable word goes through the term lookup."""
    if section == "departments":
        from org.terms import term_form

        return term_form("department", "plural")
    if section == "catalogue":
        return term("catalogue")
    return SECTION_LABELS.get(section, section)


BRANDING_FIELDS = ["product_name", "short_name", "tagline", "theme"]
# Added to `branding` later; a pack without them loads exactly as before. Text values:
IDENTITY_FIELDS = ["org_name", "org_short_name", "org_unit"]
APPEARANCE_FIELDS = ["accent", "accent_custom", "accent_custom_dark", "default_mode", "density",
                     "landing_headline", "landing_subline"]
# Pictures, as data addresses: (pack key, settings field).
BRANDING_LOGOS = [("logo", "logo"), ("org_logo", "org_logo"), ("org_logo_dark", "org_logo_dark")]
# Visibility per tier and the menu order.
LAYOUT_FIELDS = ["home_hidden", "nav_hidden", "nav_order"]
ALL_BRANDING_FIELDS = (BRANDING_FIELDS + IDENTITY_FIELDS + APPEARANCE_FIELDS + ["landing_scene"]
                       + [field for _, field in BRANDING_LOGOS] + LAYOUT_FIELDS)
THRESHOLD_FIELDS = ["overload_amber_pct", "overload_red_pct", "stale_days", "stale_escalate_hours",
                    "default_prep_pct", "default_admin_periods", "default_dev_periods"]


class PackProblem(Exception):
    pass


class _Rollback(Exception):
    pass


class PackSummary(dict):
    """{"sections": {...}, "errors": [...]} that prints as one plain sentence."""

    def totals(self):
        out = {"new": 0, "changed": 0, "unchanged": 0}
        for counts in self.get("sections", {}).values():
            for k in out:
                out[k] += counts.get(k, 0)
        return out

    def __str__(self):
        t = self.totals()
        problems = len(self.get("errors", []))
        return (f"{t['new']} added, {t['changed']} changed, {t['unchanged']} already up to date"
                f"{f', {problems} problems' if problems else ''}.")


# --------------------------------------------------------------------------- checks


def check_pack(pack):
    """Structure problems that stop a pack from loading at all, in plain words."""
    if not isinstance(pack, dict):
        return ["The file is not a data pack: it should be one JSON object, starting with {."]
    problems = []
    if pack.get("schema") != SCHEMA:
        problems.append(f"The file does not say it is a data pack. Its first line should include \"schema\": \"{SCHEMA}\".")
    shapes = {"branding": dict, "terminology": dict, "calendar": dict, "thresholds": dict, "pathway": dict,
              "help": dict}
    for name in SECTIONS:
        if name not in pack:
            continue
        want = shapes.get(name, list)
        if not isinstance(pack[name], want):
            kind = "a group of named values ({ … })" if want is dict else "a list ([ … ])"
            problems.append(f"The section “{name}” should be {kind}.")
    unknown = [k for k in pack if k not in SECTIONS and k != "schema"]
    if unknown:
        problems.append("Unknown sections (they will be ignored): " + ", ".join(sorted(unknown)) + ".")
    if pack.get("group_mappings") and not enabled("sso"):
        problems.append(UNUSED_NOTICE)
    return problems


# A pack made for an installation with more switched on still loads: what does not apply is left out.
UNUSED_NOTICE = ("Sections left out: this pack has a section that this installation does not use (group_mappings). "
                 "Everything else in the pack loads as usual.")


def blocking_problems(pack):
    return [p for p in check_pack(pack) if not p.startswith(("Unknown sections", "Sections left out"))]


# --------------------------------------------------------------------------- helpers


class Tally:
    def __init__(self):
        self.sections = {}
        self.errors = []
        self.kept = []  # settings sections left alone because a person had already saved them

    def count(self, section, status):
        bucket = self.sections.setdefault(section, {"new": 0, "changed": 0, "unchanged": 0})
        bucket[status] += 1

    def error(self, section, index, message):
        where = section_label(section)
        self.errors.append(f"{where}, item {index + 1}: {message}" if index is not None else f"{where}: {message}")


def _need(item, name, label=None):
    value = item.get(name) if isinstance(item, dict) else None
    if value is None or (isinstance(value, str) and not value.strip()):
        raise PackProblem(f"“{label or name}” is missing.")
    return value.strip() if isinstance(value, str) else value


def _int(item, name, default=0, low=0, high=10000):
    value = item.get(name, default)
    if value is None or value == "":
        if default is None:
            raise PackProblem(f"“{name}” is missing.")
        return default
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise PackProblem(f"“{name}” should be a whole number, not {value!r}.") from None
    if not low <= value <= high:
        raise PackProblem(f"“{name}” should be from {low} to {high}.")
    return value


def _upsert(model, lookup, values):
    """Return (obj, status). Only the given values are compared and written."""
    obj = model.objects.filter(**lookup).first()
    if obj is None:
        obj = model(**lookup, **values)
        obj.full_clean(validate_unique=False, validate_constraints=False)
        obj.save()
        return obj, "new"
    dirty = False
    for name, value in values.items():
        current = getattr(obj, name)
        same = current.pk == value.pk if hasattr(current, "pk") and hasattr(value, "pk") else current == value
        if not same:
            setattr(obj, name, value)
            dirty = True
    if dirty:
        obj.full_clean(validate_unique=False, validate_constraints=False)
        obj.save()
        return obj, "changed"
    return obj, "unchanged"


def _items(tally, section, items, fn):
    for index, item in enumerate(items):
        try:
            with transaction.atomic():
                if not isinstance(item, dict):
                    raise PackProblem("each item should be a group of named values ({ … }).")
                status = fn(item)
            if status:
                tally.count(section, status)
        except PackProblem as exc:
            tally.error(section, index, str(exc))
        except IntegrityError:
            tally.error(section, index, "it clashes with another record with the same key.")
        except Exception as exc:  # validation errors from model checks
            messages = getattr(exc, "messages", None)
            tally.error(section, index, " ".join(messages) if messages else "it could not be saved; check its values.")


def _settings_section(tally, section, site, values):
    changed = False
    for name, value in values.items():
        if getattr(site, name) != value:
            setattr(site, name, value)
            changed = True
    tally.count(section, "changed" if changed else "unchanged")
    return changed


# --------------------------------------------------------------------------- logo

_DATA_URI = re.compile(r"^data:(image/png|image/svg\+xml);base64,(.+)$", re.S)


def decode_logo(uri):
    """(filename, bytes) from a data URI, or raise PackProblem."""
    match = _DATA_URI.match((uri or "").strip())
    if not match:
        raise PackProblem("the logo should be a PNG or SVG picture written as a data address (data:image/png;base64,…).")
    try:
        data = base64.b64decode(match.group(2), validate=False)
    except (binascii.Error, ValueError):
        raise PackProblem("the logo picture data is damaged.") from None
    if len(data) > LOGO_MAX_BYTES:
        raise PackProblem("the logo is larger than 512 KB.")
    if match.group(1) == "image/png":
        if not data.startswith(b"\x89PNG"):
            raise PackProblem("the logo says it is a PNG picture but is not one.")
        return "logo.png", data
    problem = svg_problem(data)  # the same allow-list as the logo upload
    if problem:
        raise PackProblem(f"the SVG logo is refused. {problem}")
    return "logo.svg", data


def encode_logo(site, field="logo"):
    stored = getattr(site, field)
    if not stored:
        return ""
    try:
        with stored.open("rb") as fh:
            data = fh.read()
    except (OSError, ValueError):
        return ""
    mime = mimetypes.guess_type(stored.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


# --------------------------------------------------------------------------- sections


_LOGO_WORDS = {"logo": "", "org_logo": "organisation logo: ", "org_logo_dark": "organisation logo for dark mode: "}


def _check_appearance(values, branding):
    """Plain-words problems with the look in a pack's branding; a bad value is dropped, the rest loads.
    A custom accent must pass the same contrast check as on the Appearance screen."""
    from org import colour
    from org.appearance import DENSITIES, MODES, check_custom

    problems = []
    if "accent" in values and values["accent"] not in ("", "custom") + colour.ACCENT_KEYS:
        problems.append(f"the accent “{values.pop('accent')}” is not one of "
                        + ", ".join(colour.ACCENT_KEYS) + ", custom (or empty for the theme's own).")
    for name in ("accent_custom", "accent_custom_dark"):
        if values.get(name):
            values[name] = values[name].upper()
            if not colour.HEX.match(values[name]):
                problems.append(f"“{name}” should be # and six letters or digits, for example #1F55B8.")
                values.pop(name)
    if values.get("accent") == "custom":
        light = values.get("accent_custom")
        if not light:
            problems.append("the accent is “custom” but “accent_custom” has no colour.")
            values.pop("accent")
        else:
            measured = check_custom(light, values.get("accent_custom_dark", ""))
            if not measured["ok"]:
                report = measured["report"]
                problems.append(f"the custom accent {light} cannot be read well enough (light mode text "
                                f"{report['light']['text']}:1, dark mode text {report['dark']['text']}:1; "
                                f"both need {colour.TEXT_MIN}:1). The accent was left as it was.")
                for name in ("accent", "accent_custom", "accent_custom_dark"):
                    values.pop(name, None)
    if "default_mode" in values and values["default_mode"] not in MODES:
        problems.append(f"“default_mode” should be one of {', '.join(MODES)}.")
        values.pop("default_mode")
    if "density" in values and values["density"] not in DENSITIES:
        problems.append(f"“density” should be one of {', '.join(DENSITIES)}.")
        values.pop("density")
    limits = {"org_name": 120, "org_short_name": 40, "org_unit": 120, "landing_headline": 80, "landing_subline": 160}
    for name, limit in limits.items():
        if len(values.get(name, "")) > limit:
            problems.append(f"“{name}” is longer than {limit} characters.")
            values.pop(name)
    return problems


def _layout_value(name, value):
    """(clean value, problem) for home_hidden / nav_hidden ({tier: [keys]}) and nav_order ([keys])."""
    from org.appearance import TIERS

    if name == "nav_order":
        if not isinstance(value, list) or not all(isinstance(k, str) for k in value):
            return None, "“nav_order” should be a list of menu keys, for example [\"home\", \"tasks\"]."
        return [k.strip() for k in value if k.strip()], None
    if not isinstance(value, dict) or any(t not in TIERS for t in value) or not all(
            isinstance(keys, list) and all(isinstance(k, str) for k in keys) for keys in value.values()):
        return None, (f"“{name}” should name roles ({', '.join(TIERS)}) and, for each, a list of keys, "
                      f"for example {{\"student\": [\"courses\"]}}.")
    return {tier: sorted({k.strip() for k in keys if k.strip()}) for tier, keys in value.items() if keys}, None


CALENDAR_FIELDS = ["period_minutes", "week_pattern", "closed_day_rules", "time_zone"]
KEPT_NOTES = {
    "branding": "Name, logo and look were left as you saved them; the ones in this file were not used.",
    "terminology": "The words you renamed in Terminology were left as you saved them.",
    "calendar": "The calendar settings you saved were left as they are; holidays in this file were still added.",
    "thresholds": "The limits you saved were left as they are.",
}


def saved_by_a_person():
    """Names of the site-settings fields that somebody has saved through the screens (setup
    step 1 or Settings), read from the audit trail. A pack loaded during setup leaves those
    alone: the wizard's second step must not undo its first."""
    from accounts.models import AuditEvent

    found = set()
    rows = AuditEvent.objects.filter(action="settings.update", actor__isnull=False).values_list("before", "after")
    for before, after in rows:
        if isinstance(before, dict) and isinstance(after, dict):
            found |= {k for k in after if before.get(k) != after.get(k)}
    return found


def _site_sections(pack, tally, dry_run, keep_saved=False):
    site = SiteSettings.get()
    dirty = False
    saved = saved_by_a_person() if keep_saved else set()

    def keep(section, fields):
        """True when a person saved this section and the pack would change it."""
        if not saved & set(fields) or section not in pack:
            return False
        tally.kept.append(section)
        return True

    if "branding" in pack and keep("branding", ALL_BRANDING_FIELDS):
        tally.count("branding", "unchanged")
    elif "branding" in pack:
        b = pack["branding"]
        values = {k: str(b[k]).strip() for k in BRANDING_FIELDS + IDENTITY_FIELDS + APPEARANCE_FIELDS
                  if k in b and b[k] is not None}
        if "theme" in values and values["theme"] not in SiteSettings.Theme.values:
            tally.error("branding", None, f"the theme “{values.pop('theme')}” is not one of aurora, ledger, slate.")
        for problem in _check_appearance(values, b):
            tally.error("branding", None, problem)
        if "landing_scene" in b:
            if isinstance(b["landing_scene"], bool):
                values["landing_scene"] = b["landing_scene"]
            else:
                tally.error("branding", None, "“landing_scene” should be true or false.")
        for name in LAYOUT_FIELDS:
            if name in b:
                found, problem = _layout_value(name, b[name])
                if problem:
                    tally.error("branding", None, problem)
                else:
                    values[name] = found
        changed = False
        for name, value in values.items():
            if getattr(site, name) != value:
                setattr(site, name, value)
                changed = True
        for key, field in BRANDING_LOGOS:
            if not b.get(key):
                continue
            try:
                name, data = decode_logo(b[key])
                if encode_logo(site, field) != str(b[key]).strip():
                    if not dry_run:
                        stem = field.replace("_", "-")
                        getattr(site, field).save(name.replace("logo", stem, 1), ContentFile(data), save=False)
                    changed = True
            except PackProblem as exc:
                tally.error("branding", None, f"{_LOGO_WORDS[key]}{exc}")
        tally.count("branding", "changed" if changed else "unchanged")
        dirty |= changed
    if "terminology" in pack:
        merged = dict(site.terminology or {})
        incoming = {str(k): str(v) for k, v in pack["terminology"].items() if v is not None}
        if keep("terminology", ["terminology"]):
            incoming = {k: v for k, v in incoming.items() if k not in merged}  # only words not renamed here
        merged.update(incoming)
        dirty |= _settings_section(tally, "terminology", site, {"terminology": merged})
    if "calendar" in pack:
        c = pack["calendar"]
        values = {}
        try:
            if "period_minutes" in c:
                values["period_minutes"] = _int(c, "period_minutes", 40, 5, 240)
            if c.get("time_zone"):
                from org.timezones import is_zone

                if not is_zone(c["time_zone"]):
                    raise PackProblem(f"“{c['time_zone']}” is not a time zone name such as Europe/London.")
                values["time_zone"] = str(c["time_zone"])
            if "week_pattern" in c:
                wp = c["week_pattern"]
                if not isinstance(wp, dict) or any(k not in WEEKDAYS for k in wp):
                    raise PackProblem("“week_pattern” should name weekdays as mon, tue, wed, thu, fri, sat, sun.")
                values["week_pattern"] = {d: _int(wp, d, 0, 0, 24) for d in WEEKDAYS}
            if "closed_day_rules" in c:
                rules = c["closed_day_rules"] or []
                for rule in rules:
                    if not isinstance(rule, dict) or rule.get("weekday") not in WEEKDAYS:
                        raise PackProblem("each closed-day rule needs a “weekday” such as sat.")
                values["closed_day_rules"] = [
                    {"weekday": r["weekday"], "weeks": sorted(int(w) for w in r.get("weeks") or [])} for r in rules
                ]
            if keep("calendar", CALENDAR_FIELDS):
                values = {}
            dirty |= _settings_section(tally, "calendar", site, values)
        except PackProblem as exc:
            tally.error("calendar", None, str(exc))
        holidays = c.get("holidays") or []
        if not isinstance(holidays, list):
            tally.error("calendar", None, "“holidays” should be a list.")
            holidays = []

        def holiday(item):
            day = datetime.date.fromisoformat(str(_need(item, "date")))
            return _upsert(Holiday, {"date": day}, {"name": _need(item, "name")})[1]

        _items(tally, "holidays", holidays, holiday)
    if "thresholds" in pack:
        t = pack["thresholds"]
        try:
            values = {k: _int(t, k, getattr(site, k), 0, 1000) for k in THRESHOLD_FIELDS if k in t}
            if keep("thresholds", THRESHOLD_FIELDS):
                values = {}
            dirty |= _settings_section(tally, "thresholds", site, values)
        except PackProblem as exc:
            tally.error("thresholds", None, str(exc))
    if dirty:
        site.save()


def _reference_sections(pack, tally):
    _items(tally, "departments", pack.get("departments", []),
           lambda i: _upsert(Department, {"code": str(_need(i, "code")).upper()}, {"name": _need(i, "name")})[1])

    def venue(item):
        return _upsert(Venue, {"name": _need(item, "name")}, {})[1]

    venues = [v if isinstance(v, dict) else {"name": v} for v in pack.get("venues", [])]
    _items(tally, "venues", venues, venue)
    _items(tally, "categories", pack.get("categories", []),
           lambda i: _upsert(Category, {"key": _need(i, "key")},
                             {"label": _need(i, "label"), "colour_token": i.get("colour_token") or "cat-1"})[1])
    _items(tally, "phases", pack.get("phases", []),
           lambda i: _upsert(Phase, {"key": _need(i, "key")},
                             {"label": _need(i, "label"), "order": _int(i, "order")})[1])

    def template(item):
        category = None
        if item.get("category"):
            category = Category.objects.filter(key=item["category"]).first()
            if category is None:
                raise PackProblem(f"the category “{item['category']}” is not in the pack or the system.")
        tpl, status = _upsert(ChecklistTemplate, {"name": _need(item, "name")}, {"category": category})
        for n, entry in enumerate(item.get("items") or []):
            phase = Phase.objects.filter(key=_need(entry, "phase")).first()
            if phase is None:
                raise PackProblem(f"checklist line {n + 1} names a phase “{entry['phase']}” that does not exist.")
            _, line_status = _upsert(ChecklistTemplateItem, {"template": tpl, "phase": phase, "text": _need(entry, "text")},
                                     {"order": _int(entry, "order", n + 1)})
            if status == "unchanged" and line_status != "unchanged":
                status = "changed"
        return status

    _items(tally, "checklist_templates", pack.get("checklist_templates", []), template)

    def framework(item):
        fw, status = _upsert(Framework, {"key": _need(item, "key")}, {"name": _need(item, "name")})
        for entry in item.get("items") or []:
            _, s = _upsert(FrameworkItem, {"framework": fw, "code": str(_need(entry, "code"))},
                           {"title": _need(entry, "title")})
            if status == "unchanged" and s != "unchanged":
                status = "changed"
        return status

    _items(tally, "frameworks", pack.get("frameworks", []), framework)

    # Domains: parents first, so a child can refer to a parent later in the list.
    domains = [d for d in pack.get("domains", []) if isinstance(d, dict)]
    ordered = [d for d in domains if not d.get("parent")] + [d for d in domains if d.get("parent")]

    def domain(item):
        parent = None
        if item.get("parent"):
            parent = Domain.objects.filter(code=item["parent"]).first()
            if parent is None:
                raise PackProblem(f"the parent domain “{item['parent']}” does not exist.")
        return _upsert(Domain, {"code": str(_need(item, "code"))}, {"name": _need(item, "name"), "parent": parent})[1]

    _items(tally, "domains", ordered, domain)


def _framework_item(ref):
    """ "framework_key:item_code" -> FrameworkItem."""
    key, _, code = str(ref).partition(":")
    found = FrameworkItem.objects.filter(framework__key=key, code=code).first()
    if found is None:
        raise PackProblem(f"the framework item “{ref}” does not exist (write it as framework_key:item_code).")
    return found


def _course(item):
    course, status = _upsert(Course, {"code": str(_need(item, "code"))}, {
        "title": _need(item, "title"), "subtitle": item.get("subtitle") or "", "track": item.get("track") or ""})
    touched = []

    def mark(s):
        if s != "unchanged":
            touched.append(s)

    for n, text in enumerate(item.get("end_goals") or []):
        mark(_upsert(EndGoal, {"course": course, "text": str(text).strip()}, {"order": n + 1})[1])
    current = None
    for v in item.get("versions") or []:
        version, s = _upsert(CourseVersion, {"course": course, "label": str(_need(v, "label"))}, {})
        mark(s)
        if v.get("is_current"):
            current = version
        for w in v.get("weeks") or []:
            week, s = _upsert(Week, {"version": version, "number": _int(w, "number", None, 1, 60)},
                              {"title": w.get("title") or ""})
            mark(s)
            # Rows whose day or order changed in the pack (a week's topics given their days) are
            # moved first, matched on their topic, so they keep their ids, links and assignments
            # instead of a new row being made beside the old one.
            wanted = [(_int(r, "day", None, 1, 7), _int(r, "order", 1, 1, 99), str(r.get("topic") or ""))
                      for r in w.get("rows") or [] if isinstance(r, dict) and r.get("topic")]
            if s != "new" and reslot_week(week, wanted):
                mark("changed")
            for r in w.get("rows") or []:
                periods = r.get("periods") or [0, 0, 0, 0]
                if not isinstance(periods, list) or len(periods) != 4:
                    raise PackProblem("“periods” should be four numbers: theory, demonstration, practical, evaluation.")
                domain = Domain.objects.filter(code=_need(r, "domain")).first()
                if domain is None:
                    raise PackProblem(f"the domain “{r['domain']}” does not exist.")
                sub = Domain.objects.filter(code=r["sub_domain"]).first() if r.get("sub_domain") else None
                if r.get("sub_domain") and sub is None:
                    raise PackProblem(f"the sub-domain “{r['sub_domain']}” does not exist.")
                status_value = r.get("change_status") or "same"
                if status_value not in TopicRow.Change.values:
                    raise PackProblem("“change_status” should be same, changed, added or removed.")
                row, s = _upsert(TopicRow, {"week": week, "day": _int(r, "day", None, 1, 7),
                                            "order": _int(r, "order", 1, 1, 99)}, {
                    "domain": domain, "sub_domain": sub, "topic": _need(r, "topic"), "detail": r.get("detail") or "",
                    "t_periods": int(periods[0] or 0), "d_periods": int(periods[1] or 0),
                    "p_periods": int(periods[2] or 0), "e_periods": int(periods[3] or 0),
                    "change_status": status_value, "certifications": r.get("certifications") or "",
                    "job_roles": r.get("job_roles") or "",
                    **_row_catalogue(r),
                })
                mark(s)
                wanted = {_framework_item(ref).pk for ref in r.get("framework_items") or []}
                have = set(row.framework_items.values_list("pk", flat=True))
                if wanted - have:
                    row.framework_items.add(*(wanted - have))
                    mark("changed")
    if current is not None and not current.is_current:
        current.make_current()
        mark("changed")
    elif current is None and not course.versions.filter(is_current=True).exists():
        first = course.versions.order_by("label").first()
        if first:
            first.make_current()
    if status == "unchanged" and touched:
        status = "changed"
    return status


def _row_catalogue(r):
    """{"catalogue_topic": topic} when the row names one by key ("" unlinks); {} when it says nothing,
    so links made on this system (by hand or by title) survive loading a pack again."""
    if "catalogue_topic" not in r:
        return {}
    key = str(r.get("catalogue_topic") or "").strip()
    if not key:
        return {"catalogue_topic": None}
    topic = CatalogueTopic.objects.filter(key=key).first()
    if topic is None:
        raise PackProblem(f"the catalogue topic “{key}” does not exist.")
    return {"catalogue_topic": topic}


def _hours_value(item, name):
    value = item.get(name)
    if value is None or value == "":
        return None
    try:
        hours = Decimal(str(value)).quantize(Decimal("0.1"))
    except InvalidOperation:
        raise PackProblem(f"“{name}” should be a number of hours, not {value!r}.") from None
    if not Decimal(0) <= hours < Decimal(10000):
        raise PackProblem(f"“{name}” should be from 0 to 9999.")
    return hours


def _catalogue(pack, tally):
    """Subject groups with their topics, in order. A topic is matched on its key when it has one,
    else on its group, title and place among the topics of that title in the group. Values the
    pack leaves empty (planned hours, instructor, notes) never clear what is saved here."""
    from django.contrib.auth import get_user_model

    User = get_user_model()

    def group(item):
        name = " ".join(str(_need(item, "group", "group")).split())
        values = {"order": _int(item, "order")} if item.get("order") not in (None, "") else {}
        grp = CatalogueGroup.objects.filter(name__iexact=name).first()
        if grp is None:
            grp, status = _upsert(CatalogueGroup, {"name": name}, values)
        else:
            grp, status = _upsert(CatalogueGroup, {"pk": grp.pk}, values)
        seen = {}
        for n, t in enumerate(item.get("topics") or []):
            if not isinstance(t, dict):
                raise PackProblem(f"topic {n + 1} should be a group of named values ({{ … }}).")
            title = " ".join(str(_need(t, "title", f"title of topic {n + 1}")).split())[:255]
            subs = t.get("sub_topics") or []
            if not isinstance(subs, list):
                raise PackProblem(f"“sub_topics” of “{title}” should be a list.")
            values = {"group": grp, "title": title, "order": n + 1,
                      "sub_topics": [" ".join(str(x).split())[:255] for x in subs if str(x).strip()],
                      "reference": str(t.get("reference") or "")[:255],
                      "reference_hours": _hours_value(t, "reference_hours")}
            planned = _hours_value(t, "planned_hours")
            if planned is not None:
                values["planned_hours"] = planned
            if str(t.get("notes") or "").strip():
                values["notes"] = str(t["notes"]).strip()
            who = str(t.get("instructor") or "").strip()
            if who:
                person = User.objects.filter(username__iexact=who, tier="instructor").first()
                if person is None:
                    tally.error("catalogue", None, f"“{title}”: {who} is not {term('tier.instructor').lower()} "
                                                   "here yet, so no one is named. Load the people first, then the pack again.")
                else:
                    values["lead_instructor"] = person
            key = str(t.get("key") or "").strip()
            if key and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", key):
                raise PackProblem(f"the key “{key}” should be lower-case letters, digits and - only.")
            if key:
                topic = CatalogueTopic.objects.filter(key=key).first()
            else:
                seen[title.lower()] = seen.get(title.lower(), 0) + 1
                same = list(grp.topics.filter(title__iexact=title).order_by("order", "id")) if grp.pk else []
                index = seen[title.lower()] - 1
                topic = same[index] if index < len(same) else None
            if topic is None:
                topic = CatalogueTopic(key=key, **values)
                topic.full_clean(validate_unique=False, validate_constraints=False, exclude=["key"])
                topic.save()
                tally.count("catalogue", "new")
            else:
                _, s = _upsert(CatalogueTopic, {"pk": topic.pk}, values)
                tally.count("catalogue", s)
        return status

    _items(tally, "catalogue", pack.get("catalogue") or [], group)


def _link_rows(pack):
    """After a pack with a catalogue or courses: link course rows that are not linked yet to the
    catalogue topic their title matches (courses.catalogue.auto_link). None when nothing to do."""
    if not ("catalogue" in pack or "courses" in pack) or not CatalogueTopic.objects.exists():
        return None
    from courses.catalogue import auto_link

    return auto_link()


def _pathway(pack, tally):
    p = pack.get("pathway") or {}

    def node(item):
        course = None
        if item.get("course"):
            course = Course.objects.filter(code=item["course"]).first()
            if course is None:
                raise PackProblem(f"the course “{item['course']}” does not exist.")
        kind = item.get("kind") or "spine"
        if kind not in PathwayNode.Kind.values:
            raise PackProblem("“kind” should be spine, gate, branch or capsule.")
        return _upsert(PathwayNode, {"key": _need(item, "key")},
                       {"title": _need(item, "title"), "kind": kind, "order": _int(item, "order"), "course": course})[1]

    _items(tally, "pathway", p.get("nodes") or [], node)

    def link(item):
        a = PathwayNode.objects.filter(key=_need(item, "source")).first()
        b = PathwayNode.objects.filter(key=_need(item, "target")).first()
        if a is None or b is None:
            raise PackProblem("a link names a step that is not in the pathway.")
        if a.pk == b.pk:
            raise PackProblem("a link cannot point a step at itself.")
        return _upsert(PathwayLink, {"source": a, "target": b}, {})[1]

    links = [{"source": x[0], "target": x[1]} if isinstance(x, list) and len(x) == 2 else x for x in p.get("links") or []]
    _items(tally, "pathway_links", links, link)


def _audience(item):
    value = _need(item, "audience")
    if value not in Audience.values:
        raise PackProblem("“audience” should be student, instructor, super_admin, supervisor or coordinator.")
    return value


def _feature(item):
    """The optional "feature" tag on a help item: "", a feature name, or "!name" for "only without"."""
    from config.features import TAGS

    value = str(item.get("feature") or "").strip()
    if value not in TAGS:
        raise PackProblem("“feature” should be empty or one of: " + ", ".join(t for t in TAGS if t) + ".")
    return value


def _help(pack, tally):
    """Help is loaded whole, whatever is switched on here: an item or block tagged for a
    feature that is off is stored and simply not shown (config.features.shown)."""
    h = pack.get("help") or {}
    _items(tally, "help", h.get("topics") or [], lambda i: _upsert(
        HelpTopic, {"audience": _audience(i), "slug": _need(i, "slug")},
        {"title": _need(i, "title"), "order": _int(i, "order"), "blocks": i.get("blocks") or [],
         "feature": _feature(i)})[1])
    _items(tally, "help", h.get("walkthrough") or [], lambda i: _upsert(
        WalkthroughStep, {"audience": _audience(i), "flow": i.get("flow") or "basics", "order": _int(i, "order")},
        {"url_name": _need(i, "url_name"), "target": _need(i, "target"), "title": _need(i, "title"),
         "body": _need(i, "body"), "feature": _feature(i)})[1])
    _items(tally, "help", h.get("faq") or [], lambda i: _upsert(
        Faq, {"audience": _audience(i), "question": _need(i, "question")},
        {"answer": _need(i, "answer"), "order": _int(i, "order"), "feature": _feature(i)})[1])


load_help = _help  # used on its own for the standard help (guide.content.ensure_standard_help)


def _standard_help_if_none(actor):
    """After a pack is loaded: if the installation still has no help pages or no tours (the
    pack carried none), the standard ones are loaded. Never changes help that exists."""
    from guide.content import ensure_standard_help

    try:
        return ensure_standard_help(actor)["new"]
    except (OSError, ValueError):  # the standard help file is missing: the pack itself still loads
        return 0


def _mapping_values(m):
    return {"external_group": m.external_group, "tier": m.tier, "is_supervisor": m.is_supervisor,
            "is_coordinator": m.is_coordinator}


def plan_group_mappings(pack):
    """What each group mapping in the pack would do, row by row.

    Group names are matched as at sign-on (capitals, spaces and a leading "/" ignored), so a
    row "TRN-X" changes the existing "trn-x" mapping instead of sitting beside it and
    out-ranking it. A row that adds or changes a mapping giving Super Admin or a flag is
    `privileged`: it is applied only when the Super Admin ticks that row on its own.
    Each row: index, group, status (new/changed/unchanged/error), before, after, privileged, problem."""
    existing = {_norm_group(m.external_group): m for m in GroupMapping.objects.all()}
    seen = set()
    rows = []
    for index, item in enumerate(pack.get("group_mappings") or []):
        row = {"index": index, "group": "", "status": "error", "before": None, "after": None,
               "privileged": False, "problem": "", "id": None}
        rows.append(row)
        try:
            if not isinstance(item, dict):
                raise PackProblem("each item should be a group of named values ({ ... }).")
            group = str(_need(item, "external_group")).strip()
            row["group"] = group
            key = _norm_group(group)
            if not key:
                raise PackProblem("the group name is empty.")
            tier = _need(item, "tier")
            if tier not in Tier.values:
                raise PackProblem('"tier" should be student, instructor or super_admin.')
            if key in seen:
                raise PackProblem(f"the group {group} appears more than once (capitals are ignored).")
            seen.add(key)
        except PackProblem as exc:
            row["problem"] = str(exc)
            continue
        current = existing.get(key)
        after = {"external_group": current.external_group if current else group, "tier": tier,
                 "is_supervisor": bool(item.get("is_supervisor")), "is_coordinator": bool(item.get("is_coordinator"))}
        before = _mapping_values(current) if current else None
        status = "new" if current is None else ("unchanged" if before == after else "changed")
        row.update(before=before, after=after, status=status, id=current.pk if current else None,
                   privileged=status != "unchanged" and (
                       tier == Tier.SUPER_ADMIN or after["is_supervisor"] or after["is_coordinator"]))
    return rows


def _group_mappings(pack, tally, grant):
    """Apply the mapping rows; privileged rows only when their index is in `grant`.
    Returns the plan rows, each with "outcome": applied / held / unchanged / error."""
    if not enabled("sso"):
        return []  # no single sign-on here: mappings in a pack are left out (the preview says so)
    rows = plan_group_mappings(pack)
    for row in rows:
        if row["status"] == "error":
            row["outcome"] = "error"
            tally.error("group_mappings", row["index"], row["problem"])
            continue
        if row["status"] == "unchanged":
            row["outcome"] = "unchanged"
            tally.count("group_mappings", "unchanged")
            continue
        if row["privileged"] and row["index"] not in grant:
            row["outcome"] = "held"
            continue
        try:
            with transaction.atomic():
                obj = GroupMapping.objects.get(pk=row["id"]) if row["id"] else GroupMapping()
                for name, value in row["after"].items():
                    setattr(obj, name, value)
                obj.full_clean(validate_unique=False, validate_constraints=False)
                obj.save()
        except IntegrityError:
            row["outcome"] = "error"
            tally.error("group_mappings", row["index"], "it clashes with another record with the same key.")
            continue
        except Exception as exc:  # validation errors from model checks
            row["outcome"] = "error"
            messages = getattr(exc, "messages", None)
            tally.error("group_mappings", row["index"], " ".join(messages) if messages else "it could not be saved.")
            continue
        row["id"], row["outcome"] = obj.pk, "applied"
        tally.count("group_mappings", row["status"])
    return rows


def apply_data_pack(pack, actor=None, dry_run=False, grant=(), keep_saved=False):
    """Load a pack. Returns {"sections": {...counts}, "errors": [...], "group_mappings": [rows],
    "kept": [section, ...], "standard_help": n}.
    With dry_run nothing is kept. When the installation still has no help pages or tours after
    the pack (it carried none), the standard ones are loaded: "standard_help" is how many. `grant` holds the indexes of group-mapping rows that give
    Super Admin or a flag and that the Super Admin ticked; other such rows are held back.
    With keep_saved (first-run setup and `load_sample`) the name, logo, look, wording, calendar
    and limits that a person has already saved are left alone and named in "kept"."""
    problems = blocking_problems(pack)
    if problems:
        return PackSummary(sections={}, errors=problems, group_mappings=[])
    tally = Tally()
    grant = {int(i) for i in grant}
    mapping_rows = []
    links = None
    try:
        with transaction.atomic():
            _site_sections(pack, tally, dry_run, keep_saved)
            _reference_sections(pack, tally)
            _catalogue(pack, tally)
            _items(tally, "courses", pack.get("courses", []), _course)
            links = _link_rows(pack)
            _pathway(pack, tally)
            _help(pack, tally)
            mapping_rows = _group_mappings(pack, tally, grant)
            if dry_run:
                raise _Rollback
            from accounts.audit import audit

            written = [r for r in mapping_rows if r["outcome"] == "applied"]
            for r in written:
                obj = GroupMapping(pk=r["id"], **r["after"])
                verb = "create" if r["status"] == "new" else "update"
                audit(actor, f"groupmapping.{verb}", obj, r["before"], r["after"],
                      summary=f"From a data pack: {r['after']['external_group']} -> {term('tier.' + r['after']['tier'])}")
            counts = {k: v for k, v in tally.sections.items() if v["new"] or v["changed"]}
            audit(actor, "datapack.apply", after={
                "sections": counts, "errors": len(tally.errors),
                "group_mappings": [{"group": r["group"], "status": r["status"], "before": r["before"],
                                    "after": r["after"]} for r in written],
                "group_mappings_held_back": [r["group"] for r in mapping_rows if r["outcome"] == "held"],
                "settings_kept": list(tally.kept),
                "in_file": [name for name in SECTIONS if name in pack],
            }, summary=f"Data pack loaded: {sum(v['new'] + v['changed'] for v in counts.values())} records added or changed")
    except _Rollback:
        pass
    summary = PackSummary(sections=tally.sections, errors=tally.errors, group_mappings=mapping_rows,
                          kept=list(tally.kept))
    if links is not None:
        summary["catalogue_links"] = links
    if not dry_run:
        summary["standard_help"] = _standard_help_if_none(actor)
    return summary


def kept_notes(summary):
    """Plain sentences for the settings a pack left alone."""
    return [KEPT_NOTES[s] for s in (summary or {}).get("kept", []) if s in KEPT_NOTES]


# --------------------------------------------------------------------------- export


def export_data_pack():
    site = SiteSettings.get()
    branding = {k: getattr(site, k) for k in BRANDING_FIELDS + IDENTITY_FIELDS + APPEARANCE_FIELDS}
    branding["landing_scene"] = site.landing_scene
    for key, field in BRANDING_LOGOS:
        logo = encode_logo(site, field)
        if logo:
            branding[key] = logo
    for name in LAYOUT_FIELDS:
        branding[name] = getattr(site, name)
    pack = {
        "schema": SCHEMA,
        "branding": branding,
        "terminology": dict(sorted((site.terminology or {}).items())),
        "calendar": {
            "period_minutes": site.period_minutes,
            **({"time_zone": site.time_zone} if site.time_zone else {}),
            "week_pattern": {d: int((site.week_pattern or {}).get(d, 0)) for d in WEEKDAYS},
            "closed_day_rules": list(site.closed_day_rules or []),
            "holidays": [{"date": h.date.isoformat(), "name": h.name} for h in Holiday.objects.order_by("date")],
        },
        "thresholds": {k: getattr(site, k) for k in THRESHOLD_FIELDS},
        "departments": [{"code": d.code, "name": d.name} for d in Department.objects.order_by("code")],
        "venues": [{"name": v.name} for v in Venue.objects.order_by("name")],
        "categories": [{"key": c.key, "label": c.label, "colour_token": c.colour_token}
                       for c in Category.objects.order_by("key")],
        "phases": [{"key": p.key, "label": p.label, "order": p.order} for p in Phase.objects.order_by("order", "key")],
        "checklist_templates": [
            {"name": t.name, "category": t.category.key if t.category else "",
             "items": [{"phase": i.phase.key, "text": i.text, "order": i.order}
                       for i in t.items.select_related("phase").order_by("phase__order", "order", "text")]}
            for t in ChecklistTemplate.objects.select_related("category").order_by("name")
        ],
        "frameworks": [
            {"key": f.key, "name": f.name,
             "items": [{"code": i.code, "title": i.title} for i in f.items.order_by("code")]}
            for f in Framework.objects.order_by("key")
        ],
        "domains": [{"code": d.code, "name": d.name, "parent": d.parent.code if d.parent else ""}
                    for d in sorted(Domain.objects.select_related("parent"),
                                    key=lambda d: (d.parent is not None, d.parent.code if d.parent else "", d.code))],
        "catalogue": _export_catalogue(),
        "courses": [_export_course(c) for c in Course.objects.order_by("code")],
        "pathway": {
            "nodes": [{"key": n.key, "title": n.title, "kind": n.kind, "order": n.order,
                       "course": n.course.code if n.course else ""}
                      for n in PathwayNode.objects.select_related("course").order_by("order", "key")],
            "links": [{"source": link.source.key, "target": link.target.key}
                      for link in PathwayLink.objects.select_related("source", "target")
                      .order_by("source__order", "source__key", "target__order", "target__key")],
        },
        "help": {
            "topics": [{"audience": t.audience, "slug": t.slug, "title": t.title, "order": t.order, "blocks": t.blocks,
                        **_tag(t)} for t in HelpTopic.objects.order_by("audience", "order", "slug")],
            "walkthrough": [{"audience": s.audience, "flow": s.flow, "order": s.order, "url_name": s.url_name,
                             "target": s.target, "title": s.title, "body": s.body, **_tag(s)}
                            for s in WalkthroughStep.objects.order_by("audience", "flow", "order")],
            "faq": [{"audience": f.audience, "question": f.question, "answer": f.answer, "order": f.order, **_tag(f)}
                    for f in Faq.objects.order_by("audience", "order", "question")],
        },
    }
    if enabled("sso"):  # group mappings belong to single sign-on; without it a pack has none
        pack["group_mappings"] = [
            {"external_group": g.external_group, "tier": g.tier, "is_supervisor": g.is_supervisor,
             "is_coordinator": g.is_coordinator} for g in GroupMapping.objects.order_by("external_group")]
    return pack


def _number(value):
    return float(value) if value is not None else None


def _export_catalogue():
    groups = []
    for g in CatalogueGroup.objects.prefetch_related("topics__lead_instructor").order_by("order", "name"):
        groups.append({"group": g.name, "order": g.order, "topics": [
            {"key": t.key, "title": t.title, "sub_topics": list(t.sub_topics or []),
             "planned_hours": _number(t.planned_hours),
             "instructor": t.lead_instructor.username if t.lead_instructor else "", "notes": t.notes,
             "reference": t.reference, "reference_hours": _number(t.reference_hours)}
            for t in g.topics.all()]})
    return groups


def _tag(item):
    return {"feature": item.feature} if item.feature else {}


def _export_course(course):
    versions = []
    for v in course.versions.order_by("label"):
        weeks = []
        for w in v.weeks.order_by("number"):
            rows = []
            for r in w.rows.select_related("domain", "sub_domain", "catalogue_topic").prefetch_related("framework_items__framework") \
                    .order_by("day", "order"):
                rows.append({
                    "day": r.day, "order": r.order, "domain": r.domain.code,
                    "sub_domain": r.sub_domain.code if r.sub_domain else "", "topic": r.topic, "detail": r.detail,
                    "periods": [r.t_periods, r.d_periods, r.p_periods, r.e_periods],
                    "change_status": r.change_status, "certifications": r.certifications, "job_roles": r.job_roles,
                    "framework_items": sorted(f"{i.framework.key}:{i.code}" for i in r.framework_items.all()),
                    **({"catalogue_topic": r.catalogue_topic.key} if r.catalogue_topic_id else {}),
                })
            weeks.append({"number": w.number, "title": w.title, "rows": rows})
        versions.append({"label": v.label, "is_current": v.is_current, "weeks": weeks})
    return {
        "code": course.code, "title": course.title, "subtitle": course.subtitle, "track": course.track,
        "end_goals": [g.text for g in course.end_goals.order_by("order", "id")],
        "versions": versions,
    }
