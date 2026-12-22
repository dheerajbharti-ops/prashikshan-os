"""Topic catalogue pages: the plain table, the "Show coverage" switch, and editing.

Staff read it; students do not. A Super Admin or a supervisor edits groups and topics; the lead
instructor or a course lead of a batch whose syllabus teaches a topic may change that topic's
planned hours and instructor."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Max
from django.http import HttpResponse
from django.utils import timezone
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.audit import audit, snapshot
from accounts.permissions import tier_required
from org.models import SiteSettings
from org.terms import all_terms, term, term_form

from . import catalogue as cat
from .forms import CatalogueGroupForm, CatalogueTopicForm, TopicPlanForm
from .models import CatalogueGroup, CatalogueTopic, TopicRow

staff_required = tier_required("instructor")


def _editor_or_403(user):
    if not cat.can_edit_catalogue(user):
        raise PermissionDenied


def coverage_switch(request):
    """`?coverage=1` / `=0`, kept in the person's session like the syllabus switches."""
    value = request.GET.get("coverage")
    if value in ("0", "1"):
        request.session["catalogue_coverage"] = value == "1"
    return bool(request.session.get("catalogue_coverage", False))


@staff_required
def index(request):
    site = SiteSettings.get()
    groups = cat.table(site.period_minutes)
    can_edit = cat.can_edit_catalogue(request.user)
    plan_ids = set() if can_edit else cat.lead_topic_ids(request.user)
    topics = sum(len(g["topics"]) for g in groups)
    planned = sum((g["planned"] for g in groups), 0)
    rows = {}
    if can_edit and topics:
        rows = {"total": TopicRow.objects.count(),
                "linked": TopicRow.objects.filter(catalogue_topic__isnull=False).count()}
    return render(request, "courses/catalogue.html", {
        "groups": groups, "topics_count": topics, "planned": planned, "show_coverage": coverage_switch(request),
        "can_edit": can_edit, "plan_ids": plan_ids, "can_import": request.user.is_super_admin, "rows": rows,
        "section": "catalogue",
    })


def _back():
    return reverse("courses:catalogue")


def _page(request, form, title, submit, extra=None):
    return render(request, "courses/catalogue_form.html", {
        "form": form, "title": title, "submit": submit, "back": _back(), "section": "catalogue", **(extra or {})})


@staff_required
def topic_new(request):
    _editor_or_403(request.user)
    group = CatalogueGroup.objects.filter(pk=request.GET.get("group") or 0).first() if \
        str(request.GET.get("group", "")).isdigit() else None
    if not CatalogueGroup.objects.exists():
        messages.info(request, f"Add {term_form('catalogue.group', 'a')} first: every topic belongs to one.")
        return redirect("courses:catalogue_group_new")
    initial = {"group": group or CatalogueGroup.objects.first()}
    form = CatalogueTopicForm(request.POST if request.method == "POST" else None, terms=all_terms(), initial=initial)
    if request.method == "POST" and form.is_valid():
        topic = form.save(commit=False)
        if not topic.order:
            topic.order = (topic.group.topics.aggregate(m=Max("order"))["m"] or 0) + 1
        topic.save()
        audit(request.user, "catalogue_topic.create", topic, after=snapshot(topic), request=request)
        messages.success(request, f"Topic “{topic.title}” added.")
        return redirect(_back())
    return _page(request, form, "Add a topic", "Save topic")


@staff_required
def topic_edit(request, pk):
    topic = get_object_or_404(CatalogueTopic.objects.select_related("group"), pk=pk)
    full = cat.can_edit_catalogue(request.user)
    if not full and not cat.can_edit_topic_plan(request.user, topic):
        raise PermissionDenied
    form_class = CatalogueTopicForm if full else TopicPlanForm
    before = snapshot(topic)
    form = form_class(request.POST if request.method == "POST" else None, instance=topic, terms=all_terms())
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request.user, "catalogue_topic.update", topic, before, snapshot(topic), request)
        messages.success(request, "Topic saved.")
        return redirect(_back())
    linked = topic.rows.count()
    return _page(request, form, f"Edit “{topic.title}”", "Save topic", {
        "topic": topic, "full": full,
        "delete_url": reverse("courses:catalogue_topic_delete", args=[topic.pk]) if full else "",
        "delete_note": (f"{linked} course topic{'s' if linked != 1 else ''} linked to it will no longer be linked."
                        if linked else ""),
    })


@staff_required
@require_POST
def topic_delete(request, pk):
    _editor_or_403(request.user)
    topic = get_object_or_404(CatalogueTopic, pk=pk)
    audit(request.user, "catalogue_topic.delete", topic, snapshot(topic), None, request)
    topic.delete()
    messages.success(request, "Topic removed from the catalogue.")
    return redirect(_back())


@staff_required
def group_new(request):
    _editor_or_403(request.user)
    last = CatalogueGroup.objects.aggregate(m=Max("order"))["m"] or 0
    form = CatalogueGroupForm(request.POST if request.method == "POST" else None, initial={"order": last + 1})
    if request.method == "POST" and form.is_valid():
        group = form.save()
        audit(request.user, "catalogue_group.create", group, after=snapshot(group), request=request)
        messages.success(request, f"“{group.name}” added. Now add its topics.")
        return redirect(f"{reverse('courses:catalogue_topic_new')}?group={group.pk}")
    return _page(request, form, f"Add {term_form('catalogue.group', 'a')}", "Save")


@staff_required
def group_edit(request, pk):
    _editor_or_403(request.user)
    group = get_object_or_404(CatalogueGroup, pk=pk)
    before = snapshot(group)
    form = CatalogueGroupForm(request.POST if request.method == "POST" else None, instance=group)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request.user, "catalogue_group.update", group, before, snapshot(group), request)
        messages.success(request, "Saved.")
        return redirect(_back())
    empty = not group.topics.exists()
    return _page(request, form, f"Edit “{group.name}”", "Save", {
        "group": group,
        "delete_url": reverse("courses:catalogue_group_delete", args=[group.pk]) if empty else "",
    })


@staff_required
@require_POST
def group_delete(request, pk):
    _editor_or_403(request.user)
    group = get_object_or_404(CatalogueGroup, pk=pk)
    if group.topics.exists():
        messages.error(request, "Move or remove its topics first.")
        return redirect("courses:catalogue_group_edit", pk=group.pk)
    audit(request.user, "catalogue_group.delete", group, snapshot(group), None, request)
    group.delete()
    messages.success(request, "Removed.")
    return redirect(_back())


@staff_required
@require_POST
def relink(request):
    """Link course topics that are not linked yet, by their titles. Links already made stay."""
    _editor_or_403(request.user)
    counts = cat.auto_link()
    audit(request.user, "catalogue.link", summary=cat.link_words(counts), after=counts, request=request)
    messages.success(request, cat.link_words(counts))
    return redirect(_back())


def _csv_response(text, name):
    response = HttpResponse(text, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}-{timezone.localdate().isoformat()}.csv"'
    return response


@staff_required
def mapping_sheet(request):
    """The mapping sheet: one row per course topic (`?rows=all`) or per topic not linked yet (default),
    with a suggested catalogue topic. Filled in, it is imported as "topic_links"."""
    _editor_or_403(request.user)
    all_rows = request.GET.get("rows") == "all"
    text, _counts = cat.mapping_csv(all_rows=all_rows)
    return _csv_response(text, "topic-mapping-all" if all_rows else "topic-mapping")


@staff_required
def topic_list(request):
    """Every catalogue topic with the name to write for it in the mapping sheet."""
    _editor_or_403(request.user)
    return _csv_response(cat.topic_list_csv(), "catalogue-topics")
