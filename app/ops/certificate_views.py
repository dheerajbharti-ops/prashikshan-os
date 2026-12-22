"""Admin -> Certificate. Choosing the certificate is for the Super Admin only; the root
certificate download and the "Trust this server" guide are for every signed-in person (the
root certificate is public: the port-80 helper page serves it too). See ops/certificate.py."""
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from accounts.audit import audit
from accounts.models import AuditEvent
from accounts.permissions import super_admin_required
from org.models import SiteSettings

from . import certificate as cert


def _product():
    try:
        return SiteSettings.get().product_name or "the training server"
    except Exception:
        return "the training server"


def _record_result(request, data):
    """Audit the server's outcome of a request made here, once, when a Super Admin first sees it."""
    last = data.get("last")
    if not last or not last.get("id") or last.get("id") == "cli":
        return
    rid = last["id"]
    if AuditEvent.objects.filter(action="certificate.result", summary__contains=rid).exists():
        return
    if not AuditEvent.objects.filter(action="certificate.request", summary__contains=rid).exists():
        return
    audit(request.user, "certificate.result", request=request,
          after={"request_id": rid, "result": last.get("result", ""), "mode": last.get("mode", ""),
                 "message": last.get("message", ""), "time": last.get("time", "")},
          summary=f"Certificate change {rid} {last.get('result', '')} by the server: {last.get('message', '')}"[:255])


@super_admin_required
@require_GET
@never_cache
def page(request):
    cert.clean_stale_parts()
    data = cert.overview()
    _record_result(request, data)
    events = (AuditEvent.objects.filter(action__startswith="certificate.")
              .select_related("actor").order_by("-created_at")[:10])
    return render(request, "ops/certificate.html", {
        **data,
        "events": events,
        "max_kb": cert.MAX_FILE_BYTES // 1024,
        "last_checks": request.session.pop("ops.certificate.checks", None),
    })


def _summary_after(prepared):
    li = cert.info(prepared.leaf)
    return {"names": li.names[:20], "subject": li.subject, "issuer": li.issuer,
            "not_after": li.not_after.date().isoformat(), "sha256": li.sha256,
            "with_ca": bool(prepared.cas)}


def _hand_over(request, mode, prepared=None, confirm=False):
    try:
        rid = cert.submit(mode, request.user, prepared=prepared, confirm_plain_http=confirm)
    except cert.CertificateError as exc:
        messages.error(request, str(exc))
        return None
    except OSError:
        messages.error(request, "The request could not be written to the data folder. Check free disk space on the Health page.")
        return None
    after = {"request_id": rid, "mode": mode}
    if prepared is not None:
        after.update(_summary_after(prepared))
    audit(request.user, "certificate.request", request=request, after=after,
          summary=f"Certificate change requested ({cert.MODE_NAMES[mode]}): {rid}")
    messages.success(request, "Sent to the server. It checks the change, restarts the front door and reports back "
                              "here within a minute; this page shows the result when you reload it.")
    return rid


@sensitive_post_parameters("password")
@super_admin_required
@require_POST
def organisation(request):
    files = request.FILES
    pfx = files.get("pfx")
    try:
        prepared = cert.prepare(
            cert_file=files.get("certificate") if not pfx else None,
            key_file=files.get("key") if not pfx else None,
            pfx_file=pfx,
            password=request.POST.get("password", ""),
            ca_file=files.get("ca"),
        )
    except cert.CertificateError as exc:
        messages.error(request, f"Not used: {exc}")
        audit(request.user, "certificate.refused", request=request, after={"reason": str(exc)[:200]},
              summary="Certificate upload refused: " + str(exc)[:200])
        return redirect("ops:certificate")
    request.session["ops.certificate.checks"] = [list(c) for c in prepared.checks]
    for warning in prepared.warnings:
        messages.warning(request, warning)
    _hand_over(request, "organisation", prepared=prepared)
    return redirect("ops:certificate")


@super_admin_required
@require_POST
def builtin(request):
    _hand_over(request, "builtin")
    return redirect("ops:certificate")


@super_admin_required
@require_POST
def plain_http(request):
    if not cert.plain_http_offered():
        messages.error(request, "Plain HTTP is not offered in the full edition: the vault and sign-on need HTTPS.")
        audit(request.user, "certificate.refused", request=request, after={"mode": "http", "reason": "full edition"},
              summary="Plain HTTP refused: full edition")
        return redirect("ops:certificate")
    _hand_over(request, "http", confirm=request.POST.get("confirm") == "1")
    return redirect("ops:certificate")


@super_admin_required
@require_POST
def cancel(request):
    wait = cert.pending()
    if cert.cancel():
        audit(request.user, "certificate.cancel", request=request,
              after={"request_id": (wait or {}).get("id", "")},
              summary=f"Certificate change withdrawn: {(wait or {}).get('id', '')}")
        messages.success(request, "The waiting change was withdrawn; nothing was changed.")
    else:
        messages.info(request, "No change was waiting.")
    return redirect("ops:certificate")


@super_admin_required
@require_POST
def mark_seen(request):
    """A refused or failed outcome (for example a test run on the server's command line) stays on
    Health for a day; the Super Admin who has read it marks it as seen. Nothing on the server
    changes: the outcome stays on this page, and the mark is an audit record."""
    last = cert.overview().get("last")
    if not last or last.get("result") not in ("refused", "failed"):
        messages.info(request, "There is no refused or failed change to mark.")
        return redirect("ops:certificate")
    if last.get("seen"):
        messages.info(request, "Already marked as seen.")
        return redirect("ops:certificate")
    key = cert.result_key(last)
    if request.POST.get("key", "") != key:
        messages.error(request, "The server has reported something newer since this page was opened. Read it first.")
        return redirect("ops:certificate")
    audit(request.user, "certificate.seen", request=request,
          after={"request_id": last.get("id", ""), "result": last.get("result", ""), "mode": last.get("mode", ""),
                 "time": last.get("time", ""), "message": last.get("message", "")},
          summary=f"Certificate outcome marked as seen: {key} ({last.get('result', '')})"[:255])
    messages.success(request, "Marked as seen. Health no longer lists it; this page still shows it.")
    return redirect("ops:certificate")


@require_GET
@never_cache
def root_download(request):
    pem = cert.root_pem()
    if not pem:
        raise Http404("The built-in root certificate is not there yet.")
    response = HttpResponse(pem, content_type="application/x-x509-ca-cert")
    response["Content-Disposition"] = 'attachment; filename="training-server-root.crt"'
    return response


@require_GET
def trust_guide(request):
    return render(request, "ops/certificate_trust.html", {
        "root": cert.root_info(),
        "app_host": cert.app_host(),
        "mode": cert.current_mode(),
        "is_super_admin": request.user.is_super_admin,
    })


@super_admin_required
@require_GET
def it_note(request):
    response = HttpResponse(cert.it_note(_product()), content_type="text/plain; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="trust-the-training-server-for-it.txt"'
    return response
