"""Levels of access in words and marks: the role marker, the zone a screen belongs to,
and the one-line scope of each role. Labels come from the terminology (`org.terms`).

    marker(person)            -> what the role marker shows for a person (or a first sign-in slip)
    needs_words(("supervisor", "coordinator"))  -> "Supervisor or Coordinator"
    zone_of(request)          -> ("admin" | "restricted" | "", words for the zone note)
    scope_line(user)          -> "plan activities, work on tasks and see your teaching load"
"""
from .terms import all_terms, form_of, named_with_article

# tier -> (CSS class of the tone, glyph)
TIER_MARKS = {
    "student": ("is-student", "glyph-student"),
    "instructor": ("is-instructor", "glyph-instructor"),
    "super_admin": ("is-admin", "glyph-admin"),
}

# The names a view may ask for, and the term that labels each.
NEED_TERMS = {
    "student": "tier.student",
    "instructor": "tier.instructor",
    "super_admin": "tier.super_admin",
    "supervisor": "flag.supervisor",
    "coordinator": "flag.coordinator",
}


# Everything under these URL namespaces is the administration area for a Super Admin.
ADMIN_NAMESPACES = ("ops", "ingest")


def marker(person, terms=None):
    """`person` is anything with `tier`, `is_supervisor` and `is_coordinator`."""
    terms = all_terms() if terms is None else terms
    tier = getattr(person, "tier", "") or ""
    tone, glyph = TIER_MARKS.get(tier, ("is-none", ""))
    flags = []
    if tier == "instructor":
        if getattr(person, "is_supervisor", False):
            flags.append(terms["flag.supervisor"])
        if getattr(person, "is_coordinator", False):
            flags.append(terms["flag.coordinator"])
    return {
        "tone": tone,
        "glyph": glyph,
        "label": terms.get(f"tier.{tier}", "") if tier else "No role yet",
        "flags": " · ".join(flags),
    }


def needs_words(needs, terms=None, article=False):
    """("supervisor", "coordinator") -> "Supervisor or Coordinator", in the site's own words;
    with `article`, "a Supervisor or a Coordinator"."""
    terms = all_terms() if terms is None else terms
    labels = [form_of(terms, NEED_TERMS[n]) for n in needs if n in NEED_TERMS]
    if article:
        labels = [named_with_article(label) for label in labels]
    if len(labels) > 1:
        return ", ".join(labels[:-1]) + " or " + labels[-1]
    return labels[0] if labels else ""


def zone_of(request, terms=None):
    """Which zone the screen being shown belongs to, from the role its view asks for
    (`accounts.permissions` records that on the view as `needs_role`).
    Returns ("admin", words) for a Super Admin screen, ("restricted", words) for a screen
    kept for supervisors or coordinators, and ("", "") for everything else."""
    match = getattr(request, "resolver_match", None)
    needs = tuple(getattr(getattr(match, "func", None), "needs_role", ()) or ())
    user = getattr(request, "user", None)
    in_console = bool(match and match.namespaces and match.namespaces[0] in ADMIN_NAMESPACES)
    if needs == ("super_admin",) or (in_console and getattr(user, "is_super_admin", False)):
        return "admin", needs_words(("super_admin",), terms)
    if needs and set(needs) <= {"supervisor", "coordinator"}:
        return "restricted", needs_words(needs, terms)
    return "", ""


def scope_line(user, terms=None):
    """What this person can do here, as the end of the sentence "you can ...". Empty for no role."""
    terms = all_terms() if terms is None else terms
    if user.tier == "student":
        return f"open your {form_of(terms, 'lab', 'lower')} and read your timetable"
    if user.tier == "super_admin":
        return "use every screen, and set the site up in the administration area"
    if user.tier != "instructor":
        return ""
    line = "plan activities, work on tasks and see your teaching load"
    extra = []

    if user.is_supervisor:
        extra.append(f"as {form_of(terms, 'flag.supervisor', 'a')}, assign tasks, approve work, settle capacity "
                     f"warnings and name each {form_of(terms, 'batch', 'lower')}'s "
                     f"{form_of(terms, 'course_lead', 'lower')}")
    if user.is_coordinator:
        extra.append(f"as {form_of(terms, 'flag.coordinator', 'a')}, manage leave and "
                     f"{form_of(terms, 'tier.student', 'plural_lower')} for everyone")
    return line + "".join("; " + e for e in extra)
