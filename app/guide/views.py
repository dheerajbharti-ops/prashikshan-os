"""Help pages, the walkthrough acknowledgement and the help editor."""
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from accounts.audit import audit, snapshot
from accounts.permissions import can_view_audit, super_admin_required

from config.features import shown
from org.terms import all_terms, resolve_terms

from . import tours
from .content import (
    BLOCK_TYPES, TopicForm, blocks_from_post, editor_rows, local_student_reader, resolved_blocks, seed_standard_help,
    shown_for,
)
from .models import Faq, HelpTopic
from .pagemap import slugs_for


def _topics_by_audience(user):
    """[{"audience", "label", "topics", "faqs"}] in the order this user should read them."""
    wanted = tours.visible_audiences(user)
    local = {a: local_student_reader(user, a) for a in wanted}  # a local-account student: no vault or chat parts
    topics = [t for t in HelpTopic.objects.filter(audience__in=wanted).order_by("order", "title")
              if shown_for(t.feature, local[t.audience])]
    faqs = [f for f in Faq.objects.filter(audience__in=wanted).order_by("order", "id")
            if shown_for(f.feature, local[f.audience])]
    terms = all_terms()  # help text is data: {term:batch} becomes the site's word when shown
    for item in topics:
        item.title = resolve_terms(item.title, terms=terms)
    for item in faqs:
        item.question = resolve_terms(item.question, terms=terms)
        item.answer = resolve_terms(item.answer, terms=terms)
    groups = []
    for audience in wanted:
        mine = [t for t in topics if t.audience == audience]
        asked = [f for f in faqs if f.audience == audience]
        if mine or asked:
            groups.append({"audience": audience, "label": tours.audience_label(audience),
                           "plural": tours.audience_plural(audience), "topics": mine, "faqs": asked})
    return groups


def find_topic_slug(user, page_key):
    """The slug of the help topic for a page, among topics this user may read, or ""."""
    wanted = tours.visible_audiences(user)
    candidates = slugs_for(page_key)
    have = {slug for slug, audience, tag in HelpTopic.objects.filter(audience__in=wanted, slug__in=candidates)
            .values_list("slug", "audience", "feature") if shown_for(tag, local_student_reader(user, audience))}
    return next((slug for slug in candidates if slug in have), "")


def index(request):
    page_key = request.GET.get("page", "")
    missing = False
    if page_key and not page_key.startswith("guide:"):
        slug = find_topic_slug(request.user, page_key)
        if slug:
            return redirect("guide:topic", slug=slug)
        missing = True
    groups = _topics_by_audience(request.user)
    return render(request, "guide/index.html", {
        "groups": groups, "missing": missing, # Only the reader's own tours: another role's tour points at controls this person's pages lack.
        "tours": tours.tours_for(request.user, audiences=list(request.user.audiences)),
        "show_audit": can_view_audit(request.user) and not request.user.is_super_admin,
        "ack_url": reverse("guide:tour_ack"),
    })


def topic(request, slug):
    wanted = tours.visible_audiences(request.user)
    found = [t for a in wanted for t in HelpTopic.objects.filter(audience=a, slug=slug) if shown_for(t.feature, local_student_reader(request.user, a))]
    if not found:
        raise Http404
    terms = all_terms()
    for item in found:
        item.label = tours.audience_label(item.audience)
        item.plural = tours.audience_plural(item.audience)
        # A Super Admin reads every role's help: say whose it is when it is not their own.
        item.for_others = item.audience not in request.user.audiences
        item.title = resolve_terms(item.title, terms=terms)
        item.shown = resolved_blocks(item.blocks, terms, local_student_reader(request.user, item.audience))
    return render(request, "guide/topic.html", {"topics": found, "title": found[0].title, "many": len(found) > 1})


@require_POST
def tour_ack(request):
    """Called by the tour engine ("I've understood") and by the offer dialog's tick box."""
    flow = request.POST.get("flow") or request.GET.get("flow") or ""
    everything = (request.POST.get("all") or request.GET.get("all")) == "1"
    tours.acknowledge(request.user, flow=flow, everything=everything)
    return HttpResponse(status=204)


# --------------------------------------------------------------------------- editor


@super_admin_required
def edit(request):
    groups = []
    for audience in tours.ALL_AUDIENCES:
        topics = [t for t in HelpTopic.objects.filter(audience=audience).order_by("order", "title") if shown(t.feature)]
        groups.append({"audience": audience, "label": tours.audience_label(audience),
                       "plural": tours.audience_plural(audience), "topics": topics})
    return render(request, "guide/edit_index.html", {"groups": groups, "any": HelpTopic.objects.exists()})


@super_admin_required
@require_http_methods(["GET", "POST"])
def edit_topic(request, pk=None):
    item = get_object_or_404(HelpTopic, pk=pk) if pk else None
    if item is not None and not shown(item.feature):
        raise Http404
    form = TopicForm(request.POST or None, instance=item)
    if request.method == "POST":
        blocks = blocks_from_post(request.POST.getlist("block_type"), request.POST.getlist("block_text"),
                                  request.POST.getlist("block_feature"))
        if form.is_valid():
            before = snapshot(item) if item else None
            saved = form.save(commit=False)
            saved.blocks = blocks
            saved.save()
            audit(request.user, "helptopic.update" if item else "helptopic.create", saved, before, snapshot(saved), request)
            messages.success(request, f"“{saved.title}” saved.")
            return redirect("guide:edit")
        rows = editor_rows(blocks)
    else:
        rows = editor_rows(item.blocks if item else [])
    return render(request, "guide/edit_topic.html", {"form": form, "topic": item, "rows": rows, "block_types": BLOCK_TYPES})


@super_admin_required
@require_POST
def edit_delete(request, pk):
    item = get_object_or_404(HelpTopic, pk=pk)
    audit(request.user, "helptopic.delete", item, snapshot(item), None, request)
    item.delete()
    messages.success(request, "Topic removed.")
    return redirect("guide:edit")


@super_admin_required
@require_POST
def seed(request):
    try:
        summary = seed_standard_help(request.user)
    except (OSError, ValueError):
        messages.error(request, "The standard help file is missing or damaged.")
    else:
        messages.success(request, f"Standard help loaded: {summary}")
    return redirect("guide:edit")
