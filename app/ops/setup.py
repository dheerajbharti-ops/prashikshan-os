"""First-run setup: a few steps, each one screen. Skippable and resumable.

Only the steps that apply to this installation are shown (config.features):
- without single sign-on:  name and logo → starting data → add people → practice lab link
- with single sign-on:     name and logo → starting data → check sign-in → map groups → add people → links

Progress is read from the audit trail (action "setup.step", record = the step's key), so it
survives sign-outs and needs no extra table, and from what is really there (`state_keys`): a
step whose work has been done another way, for example by a data pack loaded from Admin,
counts as done. Setup is over when every step is done or skipped, or when the Super Admin
hides it (`SiteSettings.setup_done`).
"""
from accounts.audit import client_ip
from accounts.models import AuditEvent
from config.features import enabled, shown
from org.terms import resolve_terms

ALL_STEPS = [
    {"key": "name", "title": "Name and logo", "short": "Name and logo", "feature": ""},
    {"key": "data", "title": "Load starting data", "short": "Starting data", "feature": ""},
    {"key": "signin", "title": "Check sign-in", "short": "Sign-in", "feature": "sso"},
    {"key": "groups", "title": "Map groups to roles", "short": "Groups", "feature": "sso"},
    {"key": "people", "title": "Add people", "short": "People", "feature": ""},
    {"key": "links", "title": "Link the {term:lab:lower}", "short": "{term:lab} link", "feature": ""},
]
ACTION = "setup.step"
# Before steps were recorded by key they were recorded by number, in this order.
LEGACY_NUMBERS = {"1": "name", "2": "data", "3": "signin", "4": "groups", "5": "people"}


def steps():
    """The steps of this installation, numbered from 1."""
    found = [dict(s) for s in ALL_STEPS if shown(s["feature"])]
    for n, step in enumerate(found, start=1):
        step["n"] = n
        if step["key"] == "links" and (enabled("chat") or enabled("vault") or enabled("sso")):
            step["title"], step["short"] = "Link the other systems", "Links"
        step["title"], step["short"] = resolve_terms(step["title"]), resolve_terms(step["short"])
    return found


def get_step(n):
    return next((s for s in steps() if s["n"] == n), None)


def number_of(key):
    """The number this step has here, or None when it does not apply."""
    return next((s["n"] for s in steps() if s["key"] == key), None)


def finished_keys():
    """{step key: "done" | "skipped"} from the audit trail (the latest word wins)."""
    found = {}
    rows = AuditEvent.objects.filter(action=ACTION, entity_type="setup").order_by("created_at", "id")
    for entity_id, after in rows.values_list("entity_id", "after"):
        key = LEGACY_NUMBERS.get(entity_id, entity_id)
        found[key] = (after or {}).get("result", "done")
    return found


def _pack_sections():
    """Names of the data pack sections that have been loaded here, from the audit trail."""
    found = set()
    for after in AuditEvent.objects.filter(action="datapack.apply").values_list("after", flat=True):
        if isinstance(after, dict):
            for key in ("sections", "in_file"):
                if isinstance(after.get(key), (dict, list)):
                    found |= set(after[key])
    return found


def state_keys(site=None):
    """Step keys whose work is already done, judged by what is stored:
    name    the name, logo or look was saved by a person or came with a data pack
    data    there are courses, or a data pack was loaded (help alone does not count)
    groups  at least one group is mapped to a role
    people  there is an active person besides the first administrator
    links   an address is saved for the practice lab or another linked system"""
    from accounts.models import GroupMapping, User
    from courses.models import Course
    from ingest.datapack import BRANDING_FIELDS, saved_by_a_person
    from org.models import SiteSettings

    site = site or SiteSettings.get()
    packs = _pack_sections()
    found = set()
    if "branding" in packs or saved_by_a_person() & set(BRANDING_FIELDS + ["logo"]):
        found.add("name")
    if packs - {"help"} or Course.objects.exists():
        found.add("data")
    if GroupMapping.objects.exists():
        found.add("groups")
    if User.objects.filter(is_active=True).exclude(tier="").count() > 1:
        found.add("people")
    from config.links import effective_links

    links = effective_links(site)  # the installer's chat and vault addresses count
    if any(str(v or "").strip() for v in links.values()):
        found.add("links")
    return found


def finished_steps(site=None):
    """{step number here: "done" | "skipped"} for the steps that apply. What the person
    recorded in the wizard comes first; a step nobody recorded is done when its work is."""
    done = finished_keys()
    for key in state_keys(site):
        if done.get(key) != "done":
            done[key] = "done"
    return {s["n"]: done[s["key"]] for s in steps() if s["key"] in done}


def mark_step(step, result, actor, request=None):
    """Record a step as done or skipped. `step` is its number here or its key."""
    found = get_step(step) if isinstance(step, int) else next((s for s in steps() if s["key"] == step), None)
    if found is None:
        return
    AuditEvent.objects.create(
        actor=actor, action=ACTION, entity_type="setup", entity_id=found["key"],
        summary=f"Setup step {found['n']} ({found['title']}): {result}", after={"result": result},
        ip=client_ip(request),
    )


def progress(site):
    """Steps with their state, the step to resume at, and whether setup is over."""
    finished = finished_steps(site)
    listed = steps()
    current = next((s["n"] for s in listed if s["n"] not in finished), None)
    listed = [{**s, "state": finished.get(s["n"], ""), "current": s["n"] == current} for s in listed]
    # Over: hidden by the Super Admin, or nothing is left to do.
    return {"steps": listed, "current": current, "done": site.setup_done or current is None,
            "count": len(finished), "total": len(listed)}


def is_over(site):
    return progress(site)["done"]
