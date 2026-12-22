"""Admin -> Updates: check an offline update bundle, apply it with one click, roll back.

Every view is for the Super Admin only; every POST is CSRF-protected and audited. Uploads stream
into the inbox (see `updates.InboxUploadHandler`); nothing is unpacked or run here. Apply and
Roll back write one request file that the server's update unit picks up (see `ops/updates.py`)."""
import json

from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_POST

from accounts.audit import audit
from accounts.models import AuditEvent
from accounts.permissions import super_admin_required
from org.models import SiteSettings

from . import health as health_checks
from . import updates

SESSION_KEY = "ops.updates.last"
FORM_OVERHEAD = 64 * 1024


def _remember(request, result):
    request.session[SESSION_KEY] = result.as_dict()


def _audit_result(request, result, how):
    words = "ready to apply" if result.ok else f"refused: {result.reason}"
    audit(request.user, "updates.verify", request=request,
          after={"package": result.name, "ok": result.ok, "how": how, "sha256": result.sha256,
                 "to_version": result.manifest.get("to_version", ""), "unsigned": result.unsigned},
          summary=f"Update bundle checked ({how}): {result.name}, {words}"[:255])


def _who_applied(history, events):
    """Attach "by" (the Super Admin who confirmed it in the app) to history entries."""
    by_sha = {}
    for event in events:
        after = event.after if isinstance(event.after, dict) else {}
        sha = after.get("sha256") or ""
        if event.action == "updates.apply" and sha and sha not in by_sha:
            by_sha[sha] = event.actor.name if event.actor else ""
    rollback_by = [e.actor.name if e.actor else "" for e in events if e.action == "updates.rollback"]
    for entry in history:
        if entry["action"] == "rollback":
            entry["by"] = rollback_by.pop(0) if rollback_by else ""
        else:
            entry["by"] = by_sha.get(entry.get("sha256") or "", "")
    return history


def kit_state():
    """What the Updates page says about the client kit when the kit manifest records no version:
    {"files": the files the manifest names that are really there (title, file, version, SHA-256),
    "loose": True when the kit folder holds files but no usable manifest}."""
    from guide.downloads import MANIFEST, kit_dir, read_kit

    files = [i for i in read_kit() if i["present"]]
    loose = False
    if not files:
        try:
            loose = any(p.is_file() and p.name != MANIFEST for p in kit_dir().iterdir())
        except OSError:
            loose = False
    return {"files": files, "loose": loose}


@super_admin_required
@require_GET
@never_cache
def page(request):
    updates.clean_stale_parts()
    last = request.session.get(SESSION_KEY)
    if not isinstance(last, dict):
        last = None
    progress = updates.progress()
    pending = updates.pending_request()
    if last and last.get("ok") and progress and progress.get("sha256") == last.get("sha256") and not progress["running"]:
        last = None  # the server has taken it (applied, rolled back or refused): show that result instead
    events = list(AuditEvent.objects.filter(action__startswith="updates.").select_related("actor").order_by("-created_at")[:50])
    history = _who_applied(updates.history(), events)
    keys = updates.release_keys()
    return render(request, "ops/updates.html", {
        "version": updates.installed_version(),
        "build_date": updates.build_date(),
        "edition": updates.edition(),
        "kit_version": (kit_version := updates.installed_kit_version() if updates.edition() == "full" else ""),
        "kit": kit_state() if updates.edition() == "full" and not kit_version else None,
        "attribution": updates.attribution(),
        "releases_url": updates.releases_url(SiteSettings.get()),
        "bundle_name": updates.bundle_file_name(),
        "keys": keys,
        "test_allowed": updates.test_packages_allowed(),
        "test_server": updates.is_test_server(),
        "inbox": updates.inbox_packages(),
        "archive": updates.archive_packages(),
        "history": history,
        "events": events[:20],
        "last": last,
        "command": updates.apply_command(last["name"]) if last and last.get("ok") else "",
        "progress": progress,
        "pending": pending,
        "busy": bool(pending or (progress and progress["running"])),
        "rollback": updates.rollback_info(),
        "max_bytes": updates.max_package_bytes(),
    })


@csrf_exempt  # only so the upload handlers can be set before the body is read; CSRF is checked below
@super_admin_required
@require_POST
def upload(request):
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    if length > updates.max_package_bytes() + updates.MAX_CHECKSUM_BYTES + FORM_OVERHEAD:
        audit(request.user, "updates.upload_refused", request=request, summary="Update upload refused: too large")
        messages.error(request, "That upload is larger than this server accepts. Copy the bundle into the "
                                "updates folder on the server instead.")
        return redirect("ops:updates")
    handler = updates.InboxUploadHandler(request)
    request.upload_handlers = [handler]
    try:
        return _upload_checked(request, handler)
    finally:
        handler.discard_all()  # whatever was not moved to its final name


@csrf_protect
def _upload_checked(request, handler):
    files = request.FILES  # reads the body through the inbox handler
    parts = {key: files[key] for key in ("bundle", "checksum") if key in files}
    if handler.too_big:
        which = ", ".join(sorted(handler.too_big))
        audit(request.user, "updates.upload_refused", request=request, summary=f"Update upload refused: too large ({which})")
        messages.error(request, f"Too large: {which}. The bundle may be at most {updates.max_package_bytes()} bytes "
                                "and a checksum file 1 KB.")
        return redirect("ops:updates")
    try:
        name = updates.store_upload(parts)
    except updates.UpdateError as exc:
        audit(request.user, "updates.upload_refused", request=request, summary=f"Update upload refused: {exc}"[:255])
        messages.error(request, str(exc))
        return redirect("ops:updates")
    except OSError:
        messages.error(request, "The bundle could not be saved. Check free disk space on the Health page.")
        return redirect("ops:updates")
    audit(request.user, "updates.upload", request=request, after={"package": name},
          summary=f"Update bundle uploaded: {name}")
    result = updates.verify(name)
    _audit_result(request, result, "upload")
    _remember(request, result)
    return redirect("ops:updates")


@super_admin_required
@require_POST
def check(request):
    name = request.POST.get("name", "")
    result = updates.verify(name)
    _audit_result(request, result, "inbox")
    _remember(request, result)
    return redirect("ops:updates")


@super_admin_required
@require_POST
def apply(request):
    """One click: check the bundle again, then hand "apply it" to the server."""
    name = request.POST.get("name", "")
    sha = request.POST.get("sha256", "").strip().lower()
    test_package = request.POST.get("test_package") == "1"
    if request.POST.get("confirm") != "1":
        messages.error(request, "Tick the box to confirm: the site is unavailable while the update is applied.")
        return redirect("ops:updates")
    result = updates.verify(name)
    _remember(request, result)
    if not result.ok:
        audit(request.user, "updates.apply_refused", request=request, after={"package": result.name},
              summary=f"Update not applied: {result.reason}"[:255])
        messages.error(request, result.reason)
        return redirect("ops:updates")
    if not sha or sha != result.sha256:
        audit(request.user, "updates.apply_refused", request=request, after={"package": result.name},
              summary="Update not applied: the bundle changed after it was checked")
        messages.error(request, "The bundle changed after it was checked. Check it again.")
        return redirect("ops:updates")
    if result.unsigned and not test_package:
        messages.error(request, "This bundle's origin cannot be checked. Tick “Apply it as a test package” "
                                "only if you know where it comes from.")
        return redirect("ops:updates")
    try:
        updates.submit_apply(result.name, result.sha256, test_package=result.unsigned)
    except (updates.UpdateError, OSError) as exc:
        messages.error(request, str(exc) if isinstance(exc, updates.UpdateError) else
                       "The request could not be written. Check free disk space on the Health page.")
        return redirect("ops:updates")
    kind = "test package" if result.unsigned else "update"
    audit(request.user, "updates.apply", request=request,
          after={"package": result.name, "sha256": result.sha256, "to_version": result.manifest.get("to_version", ""),
                 "test_package": result.unsigned},
          summary=f"Update confirmed ({kind}): {result.name}"[:255])
    messages.success(request, "Update confirmed. The server is applying it; this page shows the progress.")
    return redirect("ops:updates")


@super_admin_required
@require_POST
def rollback(request):
    info = updates.rollback_info()
    if info is None:
        messages.error(request, "There is nothing to roll back.")
        return redirect("ops:updates")
    if request.POST.get("confirm") != "1":
        messages.error(request, "Tick the box to confirm the roll back.")
        return redirect("ops:updates")
    if request.POST.get("version", "") != info["previous"]:
        messages.error(request, "The page was out of date. Look at the roll back again.")
        return redirect("ops:updates")
    try:
        updates.submit_rollback(info["previous"] or "0.0.0")  # 0.0.0: a kit that recorded no version
    except (updates.UpdateError, OSError) as exc:
        messages.error(request, str(exc) if isinstance(exc, updates.UpdateError) else "The request could not be written.")
        return redirect("ops:updates")
    audit(request.user, "updates.rollback", request=request,
          after={"kind": info["kind"], "from_version": info["current"], "to_version": info["previous"]},
          summary=f"Roll back confirmed: {info['current']} to {info['previous'] or 'the previous kit'}"[:255])
    request.session.pop(SESSION_KEY, None)
    messages.success(request, "Roll back confirmed. The server is putting the previous version back.")
    return redirect("ops:updates")


@super_admin_required
@require_POST
def cancel(request):
    if updates.cancel_request():
        audit(request.user, "updates.cancel", request=request, summary="Waiting update request withdrawn")
        messages.success(request, "The waiting request was withdrawn.")
    else:
        messages.error(request, "No request is waiting (the server may have started it already).")
    return redirect("ops:updates")


@super_admin_required
@require_POST
def remove(request):
    name = request.POST.get("name", "")
    try:
        removed = updates.remove_from_inbox(name)
    except updates.UpdateError as exc:
        messages.error(request, str(exc))
        return redirect("ops:updates")
    audit(request.user, "updates.remove", request=request, before={"files": removed},
          summary=f"Update bundle removed from the inbox: {name}")
    last = request.session.get(SESSION_KEY)
    if isinstance(last, dict) and last.get("name") == name:
        del request.session[SESSION_KEY]
    messages.success(request, f"Removed from the inbox: {name}")
    return redirect("ops:updates")


@super_admin_required
@require_GET
def download(request, name):
    """A bundle (or its checksum) kept in the archive."""
    try:
        path = updates.safe_path("archive", name)
    except updates.UpdateError:
        raise Http404 from None
    if not path.is_file() or path.is_symlink():
        raise Http404
    audit(request.user, "updates.download", request=request, after={"file": name},
          summary=f"Update bundle downloaded: {name}")
    return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name,
                        content_type="application/octet-stream")


@super_admin_required
@require_GET
def report(request):
    """A small system report for the maintainer and the Windows download helper (no personal data)."""
    data = updates.system_report(health_checks.run_checks())
    audit(request.user, "updates.report", request=request, summary="System report downloaded")
    response = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                            content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = content_disposition_header(True, "prashikshan-system-report.json")
    response["Cache-Control"] = "no-store"
    return response
