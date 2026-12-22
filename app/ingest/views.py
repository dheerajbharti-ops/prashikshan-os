"""Imports: get the template, fill it, upload or paste, check the preview, apply. Super Admin only,
except the syllabus import: an instructor may import weeks and topics into a training-plan draft
they may edit (courses.plan_changes), and sees only their own imports."""
import csv
import io
import json
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import audit
from django.core.exceptions import PermissionDenied

from accounts.permissions import super_admin_required, tier_required
from capacity.services import safe_cell
from org.terms import resolve_terms, term

from .apply import ALL_OR_NOTHING, run_import
from .datapack import (
    PackSummary, apply_data_pack, blocking_problems, check_pack, export_data_pack, kept_notes, section_label,
)
from .forms import UploadForm
from .kinds import CATALOGUE_KINDS, KINDS, ORDER
from .models import ImportJob
from .parsers import parse

SAMPLE_DIR = Path(settings.BASE_DIR) / "sample_data"
DRAFT_KINDS = ("syllabus",)  # kinds an instructor may import, into their own training-plan draft
staff_required = tier_required("instructor")


def _catalogue_editor(user):
    from courses.catalogue import can_edit_catalogue

    return can_edit_catalogue(user)


def _kind_allowed(user, kind):
    if kind in CATALOGUE_KINDS:
        # Linking course topics to the catalogue: whoever may edit the catalogue, no one else.
        if _catalogue_editor(user):
            return True
        raise PermissionDenied
    if user.is_super_admin:
        return True
    if kind not in DRAFT_KINDS:
        raise PermissionDenied
    return True


def _job_for(request, job_id):
    job = get_object_or_404(ImportJob, pk=job_id)
    if job.kind in CATALOGUE_KINDS:
        _kind_allowed(request.user, job.kind)
        return job
    if not request.user.is_super_admin and (job.kind not in DRAFT_KINDS or job.uploaded_by_id != request.user.pk):
        raise PermissionDenied
    return job


@super_admin_required
def index(request):
    jobs = ImportJob.objects.select_related("uploaded_by")[:12]
    return render(request, "ingest/index.html", {
        "kinds": [KINDS[k] for k in ORDER],
        "jobs": [_job_row(j) for j in jobs],
    })


def _job_row(job):
    result = job.result or {}
    if job.kind == ImportJob.Kind.DATA_PACK:
        totals = PackSummary(result.get("applied") or result.get("preview") or {}).totals()
        summary = f"{totals['new']} new, {totals['changed']} changed"
    else:
        counts = (result.get("applied") or result.get("preview") or {}).get("counts", {})
        errors = len(_error_lines(result))
        summary = f"{counts.get('new', 0)} new, {counts.get('changed', 0)} changed"
        if errors:
            summary += f", {errors} with problems"
    kind_label = KINDS[job.kind].label if job.kind in KINDS else job.get_kind_display()
    return {"job": job, "summary": summary, "kind_label": kind_label}


@staff_required
def kind_page(request, kind):
    spec = KINDS.get(kind)
    if spec is None:
        raise Http404
    _kind_allowed(request.user, kind)
    extensions = {"syllabus": (".csv", ".tsv", ".txt", ".md"),
                  "catalogue": (".csv", ".tsv", ".txt", ".xlsx"),
                  "topic_links": (".csv", ".tsv", ".txt", ".xlsx")}.get(kind, (".csv", ".tsv", ".txt"))
    form = UploadForm(request.POST if request.method == "POST" else None, request.FILES or None, extensions=extensions)
    if request.method == "POST" and form.is_valid():
        parsed = parse(kind, form.cleaned_data["content"], leave_words=_leave_words())
        preview = run_import(kind, parsed.rows, request.user, commit=False)
        job = ImportJob.objects.create(
            kind=kind, filename=form.cleaned_data["filename"], uploaded_by=request.user,
            result={"rows": parsed.rows, "parse_errors": parsed.errors, "columns": parsed.columns,
                    "raw": parsed.raw, "preview": preview, "unknown": parsed.unknown,
                    "example_rows": parsed.example_rows},
        )
        return redirect("ingest:job", job_id=job.pk)
    return render(request, "ingest/kind.html", {"spec": spec, "form": form})


@staff_required
def download(request, kind, which):
    spec = KINDS.get(kind)
    if spec is None or which not in ("template", "sample"):
        raise Http404
    _kind_allowed(request.user, kind)
    name = spec.template_file if which == "template" else spec.sample_file
    path = SAMPLE_DIR / name
    if not path.exists():
        raise Http404
    return FileResponse(path.open("rb"), as_attachment=True, filename=name, content_type="text/csv")


# --------------------------------------------------------------------------- jobs


def _error_lines(result):
    """{line: [problem, ...]} from parsing and from the latest check or apply."""
    lines = {}
    for e in result.get("parse_errors", []):
        lines.setdefault(e["line"], []).append(e)
    latest = result.get("applied") or result.get("preview") or {}
    for o in latest.get("outcomes", []):
        for e in o.get("errors", []):
            lines.setdefault(e["line"], []).append(e)
    return lines


def _leave_words():
    """The site's own labels for the leave kinds, so a file may use the words people see."""
    return {term(f"leave.{code}"): code for code in ("leave", "duty_away", "course_away", "lab_duty", "available")}


def _problem_text(e):
    column = f"“{e['column']}”: " if e.get("column") else ""
    found = e.get("found") or "nothing"
    return f"{column}found {found}; expected {resolve_terms(e['expected'])}."


def _unknown_columns(result):
    """Headings the file has that no column takes, each with a plain hint."""
    rows = []
    for u in result.get("unknown", []):
        if u.get("repeats"):
            hint = f"A second column for “{u['repeats']}”. Only the first one is read."
        elif u.get("suggestion"):
            hint = f"Did you mean “{u['suggestion']}”? Correct the heading and upload the file again to use it."
        else:
            hint = "No column has this name. See the column list on the import page."
        rows.append({"heading": u.get("heading", ""), "hint": hint})
    return rows


def _preview_rows(result):
    latest = result.get("applied") or result.get("preview") or {}
    rows = []
    for o in latest.get("outcomes", []):
        rows.append({"line": o["line"], "status": o["status"], "key": o["key"], "changes": o["changes"],
                     "action": o.get("action", ""),
                     "detail": o.get("detail", ""),
                     "problems": [_problem_text(e) for e in o.get("errors", [])]})
    by_line = {}
    for e in result.get("parse_errors", []):
        by_line.setdefault(e["line"], []).append(_problem_text(e))
    for line, problems in by_line.items():
        rows.append({"line": line, "status": "error", "key": "", "changes": [], "problems": problems, "action": ""})
    order = {"error": 0, "changed": 1, "new": 2, "unchanged": 3}
    rows.sort(key=lambda r: (order[r["status"]], r["line"]))
    return rows


@staff_required
def job_detail(request, job_id):
    job = _job_for(request, job_id)
    result = job.result or {}
    if job.kind == ImportJob.Kind.DATA_PACK:
        return _pack_job(request, job, result)
    spec = KINDS[job.kind]
    latest = result.get("applied") or result.get("preview") or {}
    counts = dict(latest.get("counts", {}))
    errors = len(_error_lines(result))
    rows = _preview_rows(result)
    waiting = _slips_waiting(job, result)
    notes = latest.get("notes", [])
    if waiting:  # the button below says it better than the advice written before applying
        notes = [n for n in notes if "first sign-in slips" not in n]
    return render(request, "ingest/job.html", {
        "job": job, "spec": spec, "rows": rows, "notes": notes,
        "counts": counts, "errors": errors, "to_apply": counts.get("new", 0) + counts.get("changed", 0),
        "applied": bool(result.get("applied")), "unknown": _unknown_columns(result),
        "example_rows": result.get("example_rows", []),
        "slips_waiting": waiting, "all_or_nothing": job.kind in ALL_OR_NOTHING,
    })


def people_made_by(job):
    """The accounts a finished people import added (its "new" rows), by user name."""
    from django.contrib.auth import get_user_model

    if job.kind not in ("roster", "students"):
        return []
    outcomes = ((job.result or {}).get("applied") or {}).get("outcomes", [])
    names = [o.get("key", "").split(" · ")[-1] for o in outcomes if o.get("status") == "new"]
    found = {u.username.lower(): u for u in get_user_model().objects.filter(username__in=names)}
    return [found[n.lower()] for n in names if n.lower() in found]


def _slips_waiting(job, result):
    """After a people import: how many people it added who need a slip, and whether any of them sign in
    with a password kept here or through the directory."""
    if not result.get("applied") or job.kind not in ("roster", "students"):
        return {}
    from accounts.models import User

    people = [p for p in people_made_by(job) if p.is_active]
    local = [p for p in people if p.source == User.Source.LOCAL and not p.has_usable_password()]
    directory = [p for p in people if p.source != User.Source.LOCAL]
    return {"local": len(local), "directory": len(directory), "total": len(local) + len(directory)} if local or directory else {}


def _role_text(values):
    """"Instructor + Supervisor" for a group-mapping row, in the site's own words."""
    if not values:
        return ""
    parts = [term(f"tier.{values.get('tier')}")]
    parts += [term(f"flag.{flag}") for flag in ("supervisor", "coordinator") if values.get(f"is_{flag}")]
    return " + ".join(parts)


def _pack_job(request, job, result):
    latest = result.get("applied") or result.get("preview") or {}
    sections = [{"name": section_label(k), **v} for k, v in (latest.get("sections") or {}).items()]
    totals = PackSummary(latest).totals()
    mappings = [dict(r, role_before=_role_text(r.get("before")), role_after=_role_text(r.get("after")))
                for r in latest.get("group_mappings", []) if r.get("status") != "error"]
    applied = bool(result.get("applied"))
    # Rows that give Super Admin or a flag were held back in the preview: they need their own
    # tick and are not part of "to_apply".
    privileged = [r for r in mappings if r.get("privileged")]
    return render(request, "ingest/pack_job.html", {
        "job": job, "sections": sections, "totals": totals, "errors": latest.get("errors", []),
        "warnings": result.get("warnings", []), "applied": applied,
        "to_apply": totals["new"] + totals["changed"], "mappings": mappings, "privileged": privileged,
        "kept": kept_notes(latest),
    })


@staff_required
@require_POST
def job_apply(request, job_id):
    job = _job_for(request, job_id)
    if job.status != ImportJob.Status.PREVIEW:
        messages.info(request, "This import was already finished.")
        return redirect("ingest:job", job_id=job.pk)
    result = dict(job.result or {})
    if job.kind != ImportJob.Kind.DATA_PACK and result.get("unknown") and not request.POST.get("ignore_columns"):
        messages.error(request, "This file has column headings that were not recognised. Tick “Ignore these "
                                "columns” to import without them, or correct the headings and upload again.")
        return redirect("ingest:job", job_id=job.pk)
    if job.kind == ImportJob.Kind.DATA_PACK:
        grant = {int(i) for i in request.POST.getlist("grant") if str(i).isdigit()}
        in_setup = _in_setup()
        applied = apply_data_pack(result.get("pack") or {}, actor=request.user, grant=grant, keep_saved=in_setup)
        totals = applied.totals()
        text = f"Data pack loaded: {totals['new']} added, {totals['changed']} changed."
        held = sum(1 for r in applied.get("group_mappings", []) if r.get("outcome") == "held")
        if held:
            text += (f" {held} group mapping{'s' if held != 1 else ''} giving {term('tier.super_admin')} or an added "
                     "role left out (not ticked).")
    else:
        if job.kind in ALL_OR_NOTHING and _error_lines(result):
            messages.error(request, "Nothing was changed: some rows have problems. Download the rows with problems, "
                                    "fix them in your sheet and upload it again.")
            return redirect("ingest:job", job_id=job.pk)
        applied = run_import(job.kind, result.get("rows", []), request.user, commit=True)
        if applied.get("refused"):
            # Something changed since the check (a row or topic removed): keep the job open, save nothing.
            result["preview"] = applied
            job.result = result
            job.save(update_fields=["result", "updated_at"])
            messages.error(request, "Nothing was changed: some rows can no longer be used. See the problems below.")
            return redirect("ingest:job", job_id=job.pk)
        c = applied["counts"]
        text = f"{KINDS[job.kind].label} imported: {c['new']} added, {c['changed']} changed."
        if job.kind in ALL_OR_NOTHING:
            text = (f"{KINDS[job.kind].label} imported: {c['link']} linked, {c['change']} changed, "
                    f"{c['clear']} cleared.")
        if job.kind == ImportJob.Kind.CATALOGUE:
            from courses.catalogue import auto_link, link_words

            applied["links"] = auto_link()
            applied["notes"] = list(applied.get("notes", [])) + [link_words(applied["links"])]
        ignored = [u.get("heading", "") for u in result.get("unknown", [])]
        audit(request.user, "import.apply", job,
              after={"kind": job.kind, "file": job.filename, **c, **({"columns_ignored": ignored} if ignored else {})},
              request=request, summary=text)
    result["applied"] = applied
    result["applied_at"] = timezone.now().isoformat()
    job.result = result
    job.status = ImportJob.Status.APPLIED
    job.save(update_fields=["result", "status", "updated_at"])
    messages.success(request, text)
    if job.kind == ImportJob.Kind.DATA_PACK and in_setup:
        for note in kept_notes(applied):
            messages.info(request, note)
        # Loaded from setup step 2: tick that step and carry on with the wizard.
        from ops import setup as setup_flow

        if "data" not in setup_flow.finished_keys():
            setup_flow.mark_step("data", "done", request.user, request)
            from guide.content import seed_standard_help
            from guide.models import HelpTopic

            if not HelpTopic.objects.exists():
                seed_standard_help(request.user)
            return redirect("ops:setup_step", n=setup_flow.number_of("data") + 1)
    return redirect("ingest:job", job_id=job.pk)


def _in_setup():
    """During first-run setup a pack never replaces settings a person has already saved."""
    from org.models import SiteSettings

    return not SiteSettings.get().setup_done


@staff_required
@require_POST
def job_discard(request, job_id):
    job = _job_for(request, job_id)
    if job.status == ImportJob.Status.PREVIEW:
        job.status = ImportJob.Status.DISCARDED
        job.save(update_fields=["status", "updated_at"])
        audit(request.user, "import.discard", job, request=request, summary=f"Import discarded: {job.filename}")
        messages.info(request, "Import discarded. Nothing was changed.")
    if job.kind in CATALOGUE_KINDS:
        return redirect("courses:catalogue")
    return redirect("ingest:index" if request.user.is_super_admin else "courses:index")


@staff_required
def job_errors(request, job_id):
    """The rows that could not be used, as a CSV with a 'problem' column, ready to fix and upload again."""
    job = _job_for(request, job_id)
    if job.kind == ImportJob.Kind.DATA_PACK:
        raise Http404
    result = job.result or {}
    spec = KINDS[job.kind]
    raw = result.get("raw", {})
    columns = [c for c in spec.column_names if any(c in cells for cells in raw.values())] or spec.column_names
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns + ["problem"])
    for line, problems in sorted(_error_lines(result).items()):
        cells = raw.get(str(line), {})
        writer.writerow([safe_cell(cells.get(c, "")) for c in columns]
                        + [safe_cell(f"Row {line}: " + " ".join(_problem_text(e) for e in problems))])
    response = HttpResponse("﻿" + out.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{job.kind}-problems-{job.pk}.csv"'
    return response


# --------------------------------------------------------------------------- data pack


@super_admin_required
def pack_page(request):
    form = UploadForm(request.POST if request.method == "POST" else None, request.FILES or None, extensions=(".json",))
    form.fields["text"].label = "Or paste the data pack here"
    form.fields["text"].help_text = "The whole file, starting with { and ending with }."
    if request.method == "POST" and form.is_valid():
        try:
            pack = json.loads(form.cleaned_data["content"])
        except json.JSONDecodeError as exc:
            form.add_error(None, f"This is not a readable data pack: line {exc.lineno}, position {exc.colno} "
                                 "has a mistake (often a missing comma or quote).")
        else:
            problems = blocking_problems(pack)
            if problems:
                for p in problems:
                    form.add_error(None, p)
            else:
                warnings = [p for p in check_pack(pack) if p not in problems]
                preview = apply_data_pack(pack, actor=request.user, dry_run=True, keep_saved=_in_setup())
                job = ImportJob.objects.create(
                    kind=ImportJob.Kind.DATA_PACK, filename=form.cleaned_data["filename"], uploaded_by=request.user,
                    result={"pack": pack, "preview": preview, "warnings": warnings},
                )
                return redirect("ingest:job", job_id=job.pk)
    return render(request, "ingest/pack.html", {"form": form})


@super_admin_required
def pack_export(request):
    pack = export_data_pack()
    audit(request.user, "datapack.export", request=request, summary="Data pack exported")
    body = json.dumps(pack, indent=2, ensure_ascii=False)
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    stamp = timezone.localdate().isoformat()
    response["Content-Disposition"] = f'attachment; filename="data-pack-{stamp}.json"'
    return response
