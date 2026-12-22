"""Topic catalogue: subject groups and topics taught across courses, and how course rows link to them.

    norm_title("Routing & switching ")      -> "routing and switching"
    auto_link()                             -> {"rows", "exact", "contained", "ambiguous", ...}
    table(site, coverage=False)             -> the catalogue page's groups and rows
    can_edit_catalogue(user)                -> Super Admin and supervisors
    can_edit_topic_plan(user, topic)        -> also the course lead / lead instructor of a batch
                                               whose syllabus teaches the topic (hours and instructor only)
"""
import re
from decimal import Decimal

from django.db.models import Q

from .models import CatalogueGroup, CatalogueTopic, TopicRow

# A catalogue title shorter than this is never looked for inside a longer course-row title.
MIN_CONTAINED = 4


def norm_title(text):
    """Lower case, "&" as "and", punctuation as spaces, single spaces."""
    text = str(text or "").lower().replace("&", " and ")
    text = re.sub(r"[^0-9a-z]+", " ", text)
    return " ".join(text.split())


def split_sub_topics(value):
    """"a; b;; c" or a list -> ["a", "b", "c"] (spaces squeezed, empties dropped)."""
    items = value if isinstance(value, (list, tuple)) else re.split(r"[;\n]", str(value or ""))
    return [" ".join(str(i).split()) for i in items if str(i).strip()]


# --------------------------------------------------------------------------- linking


def _matcher():
    by_title = {}
    for topic in CatalogueTopic.objects.only("id", "title"):
        by_title.setdefault(norm_title(topic.title), []).append(topic.pk)
    return by_title


def match_topic(title, by_title):
    """("exact" | "contained" | "ambiguous" | "", topic id or None) for one course-row title.
    Exact: the same words. Contained: the row's title holds a catalogue title as whole words
    (the longest such title, when only one topic has it). A title two topics share is ambiguous."""
    wanted = norm_title(title)
    if not wanted:
        return "", None
    exact = by_title.get(wanted)
    if exact:
        return ("exact", exact[0]) if len(exact) == 1 else ("ambiguous", None)
    padded = f" {wanted} "
    found = [t for t in by_title if len(t) >= MIN_CONTAINED and f" {t} " in padded]
    if not found:
        return "", None
    longest = max(len(t) for t in found)
    best = [t for t in found if len(t) == longest]
    if len(best) == 1 and len(by_title[best[0]]) == 1:
        return "contained", by_title[best[0]][0]
    return "ambiguous", None


def auto_link(rows=None):
    """Link course rows that have no catalogue topic yet to the topic their title matches.
    Rows already linked are never changed. Returns counts:
    {"rows": all rows looked at, "already": linked before, "exact", "contained", "ambiguous", "unmatched",
     "linked": exact + contained}."""
    rows = TopicRow.objects.all() if rows is None else rows
    by_title = _matcher()
    out = {"rows": 0, "already": 0, "exact": 0, "contained": 0, "ambiguous": 0, "unmatched": 0}
    for row in rows.only("id", "topic", "catalogue_topic_id"):
        out["rows"] += 1
        if row.catalogue_topic_id:
            out["already"] += 1
            continue
        how, topic_id = match_topic(row.topic, by_title)
        if topic_id:
            TopicRow.objects.filter(pk=row.pk).update(catalogue_topic_id=topic_id)
            out[how] += 1
        else:
            out["ambiguous" if how == "ambiguous" else "unmatched"] += 1
    out["linked"] = out["exact"] + out["contained"]
    return out


def link_words(counts):
    """One plain sentence for the result of `auto_link`."""
    if not counts or not counts.get("rows"):
        return "There are no course topics to link yet."
    total = counts["rows"]
    linked = counts["linked"] + counts["already"]
    text = (f"{linked} of {total} course topic{'s' if total != 1 else ''} linked to the catalogue "
            f"({counts['linked']} new: {counts['exact']} same title, {counts['contained']} title found inside).")
    if counts["ambiguous"]:
        text += f" {counts['ambiguous']} match more than one catalogue topic and were left for you to choose."
    return text


# --------------------------------------------------------------------------- who may change it


def can_edit_catalogue(user):
    """Groups, topics, sub-topics and notes: a Super Admin or a supervisor."""
    return bool(getattr(user, "is_authenticated", False) and user.can_supervise)


def lead_topic_ids(user):
    """Catalogue topics taught by the syllabus of a batch this person leads (as its lead instructor
    or one of its course leads)."""
    from capacity.models import Batch

    if not getattr(user, "is_authenticated", False) or not user.is_instructor or not user.is_active:
        return set()
    versions = Batch.objects.filter(Q(senior_instructor=user) | Q(course_leads__user=user)) \
        .values_list("course_version_id", flat=True)
    return set(TopicRow.objects.filter(week__version_id__in=versions, catalogue_topic__isnull=False)
               .values_list("catalogue_topic_id", flat=True))


def can_edit_topic_plan(user, topic):
    """Planned hours and instructor of one topic: whoever edits the catalogue, and the leads of a
    batch whose syllabus teaches it."""
    return can_edit_catalogue(user) or topic.pk in lead_topic_ids(user)


# --------------------------------------------------------------------------- the page


def _hours(periods, period_minutes):
    return (Decimal(periods) * Decimal(period_minutes) / Decimal(60)).quantize(Decimal("0.1"))


def taught(period_minutes):
    """{topic id: {"courses": [{"code", "version", "periods"}], "periods", "hours"}} from each course's
    current version (rows marked removed are not taught and are left out)."""
    rows = (TopicRow.objects.filter(catalogue_topic__isnull=False, week__version__is_current=True,
                                    week__version__is_draft=False)
            .exclude(change_status=TopicRow.Change.REMOVED)
            .select_related("week__version__course"))
    found = {}
    for row in rows:
        entry = found.setdefault(row.catalogue_topic_id, {"by_course": {}, "periods": 0})
        version = row.week.version
        course = entry["by_course"].setdefault(version.course.code, {"code": version.course.code,
                                                                      "version": version.label, "periods": 0})
        course["periods"] += row.total_periods
        entry["periods"] += row.total_periods
    out = {}
    for topic_id, entry in found.items():
        out[topic_id] = {"courses": [entry["by_course"][c] for c in sorted(entry["by_course"])],
                         "periods": entry["periods"], "hours": _hours(entry["periods"], period_minutes)}
    return out


def table(period_minutes):
    """[{"group", "topics": [{"topic", "courses", "periods", "hours", "gap"}], "planned", "hours"}]."""
    use = taught(period_minutes)
    groups = []
    for group in CatalogueGroup.objects.prefetch_related("topics__lead_instructor").order_by("order", "name"):
        lines = []
        planned_sum = Decimal(0)
        hours_sum = Decimal(0)
        for topic in group.topics.all():
            t = use.get(topic.pk, {"courses": [], "periods": 0, "hours": Decimal("0.0")})
            gap = None
            if topic.planned_hours is not None:
                gap = t["hours"] - topic.planned_hours
                planned_sum += topic.planned_hours
            hours_sum += t["hours"]
            lines.append({"topic": topic, **t, "gap": gap, "gap_abs": abs(gap) if gap is not None else None})
        groups.append({"group": group, "topics": lines, "planned": planned_sum, "hours": hours_sum})
    return groups


# --------------------------------------------------------------------------- the mapping sheet
#
# One CSV row per course topic, with a suggested catalogue topic, for linking many rows at once:
# download, fill in the "catalogue topic" column, import it (ingest kind "topic_links").

CONFIDENCE = ("high", "check", "none")
# Words that say nothing about a subject. Dropped before topics are compared.
STOP_WORDS = frozenset("a an and the of to in on for with its it by as at or from into via vs".split())
# A suggestion is shown ("check") when at least this share of the topic's weighted words is in the row's title.
CHECK_SHARE = 0.375
# "high" needs every word of the topic's title in the row's title, and the two titles to fit at least this well.
HIGH_FIT = 0.5
CLEAR_MARKS = ("-", "–", "—")


def name_key(text):
    """How a topic name written in the sheet is compared: capitals, extra spaces and the spacing
    around "/" do not matter."""
    text = re.sub(r"\s*/\s*", " / ", str(text or ""))
    return " ".join(text.casefold().split())


def _word(word):
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def title_words(text):
    """The words of a title that carry meaning: normalised, without stop words, plural "s" dropped."""
    return {_word(w) for w in norm_title(text).split() if w not in STOP_WORDS}


class TopicIndex:
    """Every catalogue topic once, in catalogue order, with the name to write for it in the sheet
    and what the suggestions and the import compare against."""

    def __init__(self):
        import math

        self.topics = list(CatalogueTopic.objects.select_related("group")
                           .order_by("group__order", "group__name", "order", "id"))
        self.by_title = {}
        for topic in self.topics:
            self.by_title.setdefault(norm_title(topic.title), []).append(topic.pk)
        self.names = self._names()
        self.lookup = self._lookup()
        self.words = {t.pk: title_words(t.title) for t in self.topics}
        # Rarer words count for more: "security" in many titles says less than "firewall" in one.
        count = len(self.topics) or 1
        seen = {}
        for words in self.words.values():
            for w in words:
                seen[w] = seen.get(w, 0) + 1
        self.weight = {w: math.log(1 + count / n) for w, n in seen.items()}
        self.unseen = math.log(1 + count)

    def _names(self):
        """{topic id: name}: the title, or "Group / Title" when another group has the same title, or
        "Group / Title (2)" for the second topic of that title in one group."""
        titles, in_group = {}, {}
        for t in self.topics:
            titles.setdefault(name_key(t.title), []).append(t)
            in_group.setdefault((t.group_id, name_key(t.title)), []).append(t)
        names = {}
        for t in self.topics:
            if len(titles[name_key(t.title)]) == 1:
                names[t.pk] = t.title
                continue
            same = in_group[(t.group_id, name_key(t.title))]
            names[t.pk] = f"{t.group.name} / {t.title}"
            if len(same) > 1:
                names[t.pk] += f" ({same.index(t) + 1})"
        return names

    def _lookup(self):
        """{name_key: {topic ids}} for every way a topic may be written: its title, "Group / Title"
        and the name the sheet uses."""
        found = {}
        for t in self.topics:
            for written in (t.title, f"{t.group.name} / {t.title}", self.names[t.pk]):
                found.setdefault(name_key(written), set()).add(t.pk)
        return found

    def name(self, topic_id):
        return self.names.get(topic_id, "") if topic_id else ""

    def find(self, written):
        """(topic id, "") or (None, what was expected) for a name written in the sheet."""
        ids = self.lookup.get(name_key(written), set())
        if len(ids) == 1:
            return next(iter(ids)), ""
        if ids:
            options = "; ".join(sorted(self.names[i] for i in ids))
            return None, f"one topic: this name fits {len(ids)} ({options}). Write it as in the topic list"
        import difflib

        near = difflib.get_close_matches(name_key(written), list(self.lookup), n=1, cutoff=0.8)
        hint = ""
        if near and len(self.lookup[near[0]]) == 1:
            hint = f" (did you mean “{self.names[next(iter(self.lookup[near[0]]))]}”?)"
        return None, "the title of a topic in the catalogue, as in the topic list" + hint

    def _weight(self, words):
        return sum(self.weight.get(w, self.unseen) for w in words)

    def _score(self, row_words, topic_id):
        """(score, cover, fit). cover: the share of the topic's own words found in the row's title.
        Weighted, rare words count for more ("security" in many titles says less than "firewall" in
        one): score is the weight the two titles share times the share of the topic's weight found, so
        one rare shared word beats one common one and two shared words beat one; fit is how much of
        both titles the shared words make up (0 to 1)."""
        topic_words = self.words[topic_id]
        shared = row_words & topic_words
        if not shared:
            return 0.0, 0.0, 0.0
        common, topic = self._weight(shared), self._weight(topic_words)
        return (common * common / topic, len(shared) / len(topic_words),
                2 * common / (self._weight(row_words) + topic))

    def _scored(self, title):
        row_words = title_words(title)
        out = []
        for place, t in enumerate(self.topics):
            score, cover, fit = self._score(row_words, t.pk)
            if score > 0:
                out.append((round(score, 9), round(fit, 9), cover, place, t.pk))
        out.sort(key=lambda s: (-s[0], -s[1], s[3]))
        return out

    def _share(self, title, topic_id):
        """The share of the topic's weighted words found in the title (0 to 1)."""
        words = self.words[topic_id]
        return self._weight(title_words(title) & words) / (self._weight(words) or 1)

    def ranked(self, title):
        """[(score, cover, topic id)] best first; equal scores go to the topic that fits more of the
        row's title, then to the first in catalogue order."""
        return [(score, cover, pk) for score, _fit, cover, _place, pk in self._scored(title)]

    def suggest(self, title):
        """(topic id or None, "high" | "check" | "none") for one course-row title.
        High: the title auto-link would use, or the only topic whose every word is in the row's title
        when the two titles mostly say the same thing. Check: the best of the rest, when at least
        CHECK_SHARE of the topic's (weighted) words are in the row's title. None: nothing that close."""
        how, topic_id = match_topic(title, self.by_title)
        if topic_id:
            return topic_id, "high"
        scored = self._scored(title)
        if not scored:
            return None, "none"
        score, fit, cover, _place, best = scored[0]
        if self._share(title, best) < CHECK_SHARE:
            return None, "none"
        alone = not any(c == 1 for _s, _f, c, _p, _pk in scored[1:]) and \
            all((s, f) < (score, fit) for s, f, _c, _p, _pk in scored[1:])
        if how != "ambiguous" and alone and cover == 1 and fit >= HIGH_FIT:
            return best, "high"
        return best, "check"


def mapping_columns():
    from ingest.kinds import KINDS

    return KINDS["topic_links"].column_names


def mapping_rows(all_rows=False, index=None):
    """The sheet's rows as lists (in `mapping_columns()` order) plus counts
    {"rows", "high", "check", "none"}. Without all_rows only rows not linked yet."""
    index = index or TopicIndex()
    rows = (TopicRow.objects.select_related("week__version__course")
            .order_by("week__version__course__code", "week__version__id", "week__number", "day", "order", "id"))
    out, counts = [], {"rows": 0, "high": 0, "check": 0, "none": 0}
    place, week = 0, None
    for row in rows:
        if row.week_id != week:
            place, week = 0, row.week_id
        place += 1  # the row's place in its week, counted over every row of the week
        if row.catalogue_topic_id and not all_rows:
            continue
        topic_id, sure = index.suggest(row.topic)
        fill = ""
        # A row that is already linked is filled in only when the suggestion is its own link, so an
        # untouched sheet never moves a link.
        if sure == "high" and (row.catalogue_topic_id is None or row.catalogue_topic_id == topic_id):
            fill = index.name(topic_id)
        version = row.week.version
        out.append([row.pk, version.course.code, version.label, row.week.number, place, row.topic,
                    index.name(row.catalogue_topic_id), index.name(topic_id), sure, fill])
        counts["rows"] += 1
        counts[sure] += 1
    return out, counts


def _csv(header, rows):
    import csv
    import io

    from capacity.services import safe_cell

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(header)
    for r in rows:
        writer.writerow([v if isinstance(v, int) else safe_cell(v) for v in r])
    # A byte-order mark first, so spreadsheet programs read the file as UTF-8.
    return "\ufeff" + buffer.getvalue()


def mapping_csv(all_rows=False):
    """(CSV text with BOM, counts) for the mapping sheet."""
    rows, counts = mapping_rows(all_rows)
    return _csv(mapping_columns(), rows), counts


def topic_list_csv():
    """The catalogue's topics and the name to write for each in the mapping sheet."""
    from org.terms import term_form

    index = TopicIndex()
    rows = [[t.group.name, t.title, index.name(t.pk)] for t in index.topics]
    return _csv([term_form("catalogue.group", "lower"), "topic", "write in the sheet as"], rows)
