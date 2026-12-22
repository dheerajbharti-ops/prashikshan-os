"""Downloads: the offline client kit (full edition).

PCs on a private network cannot download anything, so the appliance serves the few files they
need from one page. It never fetches anything itself: the kit is made on a connected machine
by `scripts/make-client-kit.sh`, carried across, and copied into `<data>/client-kit/`:

    manifest.json          what is in the kit: file, version, size, SHA-256, licence
    <files>                the vault browser extension (Firefox, Edge) and the chat desktop app
    it-pack/               templates for IT: Firefox policies, Edge policy, Group Policy notes

The page lists what the manifest names and only what is really there. Signed-in people may
download the kit's files; the IT pack is for the Super Admin and is filled in with this
server's own addresses when it is downloaded. The two extension files and the Edge update
list are also open without signing in, because a browser installing an extension by policy
has no session; they are public software and carry nothing private.
"""
import json
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts.permissions import super_admin_required
from config.features import enabled
from config.links import effective_links
from org.models import SiteSettings

MANIFEST = "manifest.json"
SCHEMA = "prashikshan-client-kit/1"
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_MANIFEST_BYTES = 64 * 1024
KEYS = ("vault-firefox", "vault-edge", "chat-windows")
OPEN_KEYS = ("vault-firefox", "vault-edge")  # fetched by the browser itself during a policy install
CONTENT_TYPES = {
    ".xpi": "application/x-xpinstall", ".crx": "application/x-chrome-extension",
    ".msi": "application/x-msi",
}
WORDS = {
    "vault-firefox": ("Vault browser extension for Firefox", "Fills in lab sign-ins from the password vault."),
    "vault-edge": ("Vault browser extension for Edge", "Fills in lab sign-ins from the password vault."),
    "chat-windows": ("Chat desktop app for Windows", "Optional: chat also works fully in the browser."),
}
# The IT pack: public name -> template file in <data>/client-kit/it-pack/.
IT_FILES = {
    "policies.json": "firefox-policies.json.template",
    "edge-extension-policy.reg": "edge-extension-policy.reg.template",
    "GROUP-POLICY-NOTES.txt": "group-policy-notes.txt.template",
}


def kit_dir():
    return Path(settings.DATA_DIR) / "client-kit"


def _is_inside(folder, path):
    try:
        return path.resolve().parent == folder.resolve() and not path.is_symlink()
    except OSError:
        return False


def read_kit():
    """[{"key", "title", "note", "file", "version", "size", "sha256", "licence", "extension_id",
    "present"}] for the files the manifest names, or [] when there is no valid manifest."""
    folder = kit_dir()
    path = folder / MANIFEST
    try:
        if not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("files"), list):
        return []
    found = []
    for raw in data["files"]:
        if not isinstance(raw, dict) or raw.get("key") not in KEYS:
            continue
        name = str(raw.get("file") or "")
        sha = str(raw.get("sha256") or "").lower()
        if not SAFE_NAME.match(name) or not SHA_RE.match(sha) or Path(name).suffix.lower() not in CONTENT_TYPES:
            continue
        target = folder / name
        size = raw.get("size") if isinstance(raw.get("size"), int) and raw.get("size") >= 0 else 0
        present = target.is_file() and _is_inside(folder, target)
        if present and size and target.stat().st_size != size:
            present = False  # not the file the manifest describes
        title, note = WORDS[raw["key"]]
        found.append({
            "key": raw["key"], "title": title, "note": note, "file": name, "size": size, "sha256": sha,
            "version": str(raw.get("version") or "")[:40], "licence": str(raw.get("licence") or "")[:40],
            "extension_id": str(raw.get("extension_id") or "")[:80], "present": present,
            "source": str(raw.get("source") or "")[:200],
        })
    order = {k: i for i, k in enumerate(KEYS)}
    return sorted(found, key=lambda i: order[i["key"]])


def _gate(request):
    """The page exists only where there is something to download for: vault or chat."""
    if not (enabled("vault") or enabled("chat")):
        raise Http404
    if not request.user.is_authenticated or not request.user.tier:
        raise PermissionDenied


def _item(key):
    return next((i for i in read_kit() if i["key"] == key), None)


def _by_file(name):
    return next((i for i in read_kit() if i["file"] == name and i["present"]), None)


def it_values(request):
    """What the IT pack templates are filled in with: this server's own addresses."""
    site = SiteSettings.get()
    links = effective_links(site)
    app = request.build_absolute_uri("/").rstrip("/") + "/"
    firefox, edge = _item("vault-firefox") or {}, _item("vault-edge") or {}
    base = request.build_absolute_uri(reverse("downloads:index")).rstrip("/")
    return {
        "APP_URL": app,
        "VAULT_URL": links.get("vault_url", "") if enabled("vault") else "",
        "FIREFOX_ID": firefox.get("extension_id", ""),
        "FIREFOX_XPI_URL": f"{base}/files/{firefox['file']}" if firefox.get("file") else "",
        "EDGE_ID": edge.get("extension_id", ""),
        "EDGE_UPDATE_URL": f"{base}/edge-update.xml",
        "EDGE_VERSION": edge.get("version", ""),
        "PRODUCT": site.product_name or "Training",
    }


def fill(text, values):
    return re.sub(r"@@([A-Z_]+)@@", lambda m: values.get(m.group(1), m.group(0)), text)


@require_GET
def index(request):
    _gate(request)
    items = read_kit()
    for item in items:
        item["url"] = reverse("downloads:file", args=[item["file"]]) if item["present"] else ""
    site = SiteSettings.get()
    links = effective_links(site)
    super_admin = request.user.is_super_admin
    it_ready = super_admin and any((kit_dir() / "it-pack" / t).is_file() for t in IT_FILES.values())
    return render(request, "guide/downloads.html", {
        "items": [i for i in items if enabled("chat" if i["key"] == "chat-windows" else "vault")],
        "has_kit": bool(items),
        "vault_url": links.get("vault_url", "") if enabled("vault") else "",
        "chat_url": (settings.CHAT_URL or "") if enabled("chat") else "",
        "is_super_admin": super_admin,
        "it_files": [{"name": n, "url": reverse("downloads:it_file", args=[n])} for n in IT_FILES] if it_ready else [],
        "kit_folder": "client-kit",
        "edge_update_ready": bool((_item("vault-edge") or {}).get("version")),
    })


def _send(item, as_attachment=True):
    path = kit_dir() / item["file"]
    response = FileResponse(open(path, "rb"), as_attachment=as_attachment, filename=item["file"],
                            content_type=CONTENT_TYPES[Path(item["file"]).suffix.lower()])
    response["Cache-Control"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_not_required
@require_GET
def download(request, name):
    """A kit file. The two browser extensions are open (a browser installing by policy has no
    session); the chat app needs a signed-in person who has a role here."""
    if not (enabled("vault") or enabled("chat")):
        raise Http404
    item = _by_file(name)
    if item is None:
        raise Http404
    if item["key"] not in OPEN_KEYS:
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        _gate(request)
    return _send(item)


@login_not_required
@require_GET
def edge_update(request):
    """The update list Edge reads for a force-installed extension from our own server."""
    if not enabled("vault"):
        raise Http404
    edge = _item("vault-edge")
    if edge is None or not edge["present"] or not edge["version"] or not edge["extension_id"]:
        raise Http404
    base = request.build_absolute_uri(reverse("downloads:index")).rstrip("/")
    version = re.sub(r"[^0-9.]", "", edge["version"]) or "0"
    ident = re.sub(r"[^a-p]", "", edge["extension_id"])
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gupdate xmlns="http://www.google.com/update2/response" protocol="2.0">\n'
            f'  <app appid="{ident}">\n'
            f'    <updatecheck codebase="{base}/files/{edge["file"]}" version="{version}"/>\n'
            '  </app>\n</gupdate>\n')
    return HttpResponse(body, content_type="text/xml; charset=utf-8")


@super_admin_required
@require_GET
def it_file(request, name):
    """One IT pack file, filled in with this server's addresses."""
    _gate(request)
    template = IT_FILES.get(name)
    path = kit_dir() / "it-pack" / (template or "x")
    if template is None or not path.is_file() or path.stat().st_size > 256 * 1024:
        raise Http404
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise Http404
    response = HttpResponse(fill(text, it_values(request)), content_type="text/plain; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "no-store"
    return response
