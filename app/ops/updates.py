"""Updates for the Super Admin: one offline bundle per release, checked here, applied by the server.

The appliance has no internet. A Super Admin downloads one file on a connected computer
(`prashikshan-<version>-<edition>.update`, or `prashikshan-client-kit-<version>.update` for the
client kit alone), carries it across, and uploads it on the Updates page (or copies it into
`<data>/updates/inbox/`). This module only *reads* bundles:

- names come from a strict allow-list, so a name can never leave its folder;
- the bundle is a plain tar read by a minimal, bounded header reader: no tar library, nothing
  extracted, loaded or run. Every member is hashed while it is read; links and special files
  are refused;
- `manifest.json` (first) lists every other file with its size and SHA-256, the version of each
  component before and after, the notes and the creator attribution; `manifest.sig` (second) is
  its signature. With a release key installed the signature must verify; an unsigned bundle is
  only ever a "test package", accepted with an explicit tick when the server allows it.

Applying: the app cannot run root commands. "Apply update" writes one small request file into
`<data>/updates/requests/` (the bundle's name and its SHA-256; nothing else is read from it). The
root-run systemd path unit `prashikshan-update.path` starts `scripts/update.sh --from-app`, which
reads the bundle again as the app's user, checks everything itself, backs up, shows a maintenance
page, applies, checks health and rolls back on failure. "Roll back" works the same way.

The server writes its progress, results and history into `<certs-public>/update/`, mounted
read-only here: progress.json, updates.json, rollback.txt, policy.txt (test_server=, test_packages=)
and release-keys/*.pem.
"""
import datetime
import hashlib
import hmac
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.core.files.uploadhandler import FileUploadHandler

MANIFEST_SCHEMA = "prashikshan-update/2"
KIT_SCHEMA = "prashikshan-client-kit/1"
MANIFEST_NAME = "manifest.json"
SIGNATURE_NAME = "manifest.sig"

VERSION_PATTERN = r"\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[0-9A-Za-z]{1,20}(?:\.[0-9A-Za-z]{1,20}){0,3})?"
VERSION_RE = re.compile(rf"^{VERSION_PATTERN}$")
RELEASE_RE = re.compile(rf"^prashikshan-(?P<version>{VERSION_PATTERN})-(?P<edition>standalone|full)\.update$")
KIT_RE = re.compile(rf"^prashikshan-client-kit-(?P<version>{VERSION_PATTERN})\.update$")
CHECKSUM_SUFFIX = ".sha256"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
CHECKSUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})(?:[ \t]+\*?(?:\./)?(\S+))?$")
MEMBER_FILE_RE = re.compile(r"^(?:images/[A-Za-z0-9._-]{1,120}\.tar|platform/prashikshan-core\.tar\.gz"
                            r"|client-kit/(?:it-pack/)?[A-Za-z0-9][A-Za-z0-9._-]{0,119})$")
MEMBER_DIRS = {"images/", "platform/", "client-kit/", "client-kit/it-pack/"}
IMAGE_REF_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,200}:[A-Za-z0-9._-]{1,128}$")
COMPONENT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")

MAX_NAME = 100
MAX_CHECKSUM_BYTES = 1024
MAX_SIGNATURE_BYTES = 8 * 1024
MAX_KEY_BYTES = 16 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MAX_MEMBERS = 512
MAX_LOG_BYTES = 1024 * 1024
MAX_LOG_ENTRIES = 200
MAX_PROGRESS_BYTES = 64 * 1024
PART_PREFIX = ".upload-"
PART_MAX_AGE = 24 * 3600
REQUEST_NAMES = ("apply.request", "apply-test.request", "rollback.request")
RUNNING_STALE_AFTER = 2 * 3600       # a "running" progress older than this is not trusted
REQUEST_STALE_AFTER = 15 * 60        # a request not taken by the server after this is reported

# Plain words for the components a manifest may name (others show the manifest's own title).
COMPONENT_WORDS = {
    "prashikshan-app": "the training app",
    "prashikshan-mock-ad": "the stand-in directory",
    "postgres": "the database",
    "caddy": "the web proxy",
    "quay-io-keycloak-keycloak": "single sign-on",
    "mattermost-mattermost-team-edition": "chat",
    "vaultwarden-server": "the password vault",
    "client-kit": "the client kit",
    "vault-firefox": "the vault extension for Firefox",
    "vault-edge": "the vault extension for Edge",
    "chat-windows": "the chat desktop app for Windows",
}


class UpdateError(Exception):
    """A problem the administrator can read and act on."""


# --------------------------------------------------------------------------- facts


def installed_version():
    """The installed version from the shared version module, or "development" when it is not a release number."""
    from config import version

    value = version.read_version()
    return value if VERSION_RE.match(value) else "development"


def build_date():
    """Build date, from the same place as the Licence page (config.version: environment, build
    stamp, else today's date for a development run)."""
    from config import version

    return str(version.build_info(edition()).get("build_date") or "").strip()[:40]


def attribution():
    """The creator line: the same words as the About page's notice and every manifest."""
    from config import version

    return version.credit()


def edition():
    return getattr(settings, "EDITION", "standalone")


def releases_url(site=None):
    """Where releases are published: PROJECT_URL (the licence page's address), else a releases
    address in the site's links. Only an http(s) address is returned."""
    from config import version

    value = version.project_url() or getattr(settings, "RELEASES_URL", "") or ""
    if not value and site is not None and isinstance(getattr(site, "links", None), dict):
        value = site.links.get("releases_url", "") or ""
    value = str(value).strip()
    return value if re.match(r"^https?://[^\s<>\"']{1,300}$", value) else ""


def max_package_bytes():
    return int(getattr(settings, "UPDATE_MAX_BYTES", 2 * 1024 ** 3))


def parse_version(text):
    """(major, minor, patch, is_release, pre-release parts) for ordering, or None."""
    text = str(text or "").strip()
    if not VERSION_RE.match(text):
        return None
    core, _, pre = text.partition("-")
    numbers = tuple(int(n) for n in core.split("."))
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")) if pre else ()
    # A release sorts after any pre-release of the same numbers.
    return numbers + ((1,) if not pre else (0,)) + (parts,)


def compare_versions(a, b):
    """-1, 0 or 1; None when either is not a version."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return None
    return (pa > pb) - (pa < pb)


def bundle_file_name(version="<version>", this_edition=None):
    return f"prashikshan-{version}-{this_edition or edition()}.update"


# --------------------------------------------------------------------------- folders and names


def updates_dir():
    folder = Path(settings.DATA_DIR) / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def folder_for(kind):
    if kind not in ("inbox", "archive", "requests"):
        raise UpdateError("Unknown updates folder.")
    folder = updates_dir() / kind
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def public_dir():
    """The server's update folder, read-only here (written by scripts/update.sh as root)."""
    configured = os.environ.get("CERTIFICATE_PUBLIC_DIR", "").strip()
    base = Path(configured) if configured else Path(settings.DATA_DIR) / "certs-public"
    return base / "update"


def kit_dir():
    return Path(settings.DATA_DIR) / "client-kit"


def bundle_name(name):
    """(kind, version, edition) for an allowed bundle name, or UpdateError. kind: release or client-kit."""
    name = str(name or "")
    if len(name) <= MAX_NAME:
        match = RELEASE_RE.match(name)
        if match:
            return "release", match["version"], match["edition"]
        match = KIT_RE.match(name)
        if match:
            return "client-kit", match["version"], "full"
    raise UpdateError("This is not the name of an update bundle. Bundles are named "
                      "prashikshan-<version>-<edition>.update, for example prashikshan-1.2.0-standalone.update, "
                      "or prashikshan-client-kit-<version>.update for the client kit alone.")


def safe_path(kind, name):
    """The path of a bundle (or its .sha256) in the inbox or archive.

    Only allow-listed names pass, and the resolved path must sit directly in the folder."""
    if kind not in ("inbox", "archive"):
        raise UpdateError("Unknown updates folder.")
    name = str(name or "")
    base = name[: -len(CHECKSUM_SUFFIX)] if name.endswith(CHECKSUM_SUFFIX) else name
    bundle_name(base)
    folder = folder_for(kind).resolve()
    path = (folder / name).resolve()
    if path.parent != folder or path.name != name:
        raise UpdateError("That file is not in the updates folder.")
    return path


def _listing(kind):
    out = []
    try:
        entries = list(os.scandir(folder_for(kind)))
    except OSError:
        return out
    names = {e.name for e in entries}
    for entry in entries:
        try:
            what, version, this_edition = bundle_name(entry.name)
        except UpdateError:
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            info = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        out.append({
            "name": entry.name,
            "kind": what,
            "version": version,
            "edition": this_edition,
            "size": info.st_size,
            "added": datetime.datetime.fromtimestamp(info.st_mtime, tz=datetime.timezone.utc),
            "has_checksum": entry.name + CHECKSUM_SUFFIX in names,
        })
    out.sort(key=lambda p: p["added"], reverse=True)
    return out


def inbox_packages():
    return _listing("inbox")


def archive_packages():
    items = _listing("archive")
    current = installed_version()
    for item in items:
        item["installed"] = (item["kind"] == "release" and item["version"] == current and item["edition"] == edition()) or (
            item["kind"] == "client-kit" and item["version"] == installed_kit_version())
    return items


def remove_from_inbox(name):
    """Remove a bundle and its checksum file from the inbox. Returns what went."""
    path = safe_path("inbox", name)
    removed = []
    for candidate in (path, path.with_name(path.name + CHECKSUM_SUFFIX)):
        try:
            if candidate.is_symlink():
                candidate.unlink()
            elif candidate.is_file():
                candidate.unlink()
                removed.append(candidate.name)
        except OSError:
            raise UpdateError("The file could not be removed. Check the folder's permissions on the server.") from None
    if not removed:
        raise UpdateError("That bundle is not in the inbox.")
    return removed


def clean_stale_parts():
    """Delete half-finished uploads left behind (older than a day)."""
    try:
        folder = folder_for("inbox")
        now = time.time()
        for entry in os.scandir(folder):
            if entry.name.startswith(PART_PREFIX) and entry.is_file(follow_symlinks=False):
                if now - entry.stat(follow_symlinks=False).st_mtime > PART_MAX_AGE:
                    os.unlink(entry.path)
    except OSError:
        pass


# --------------------------------------------------------------------------- reading files safely


def _read_bounded(path, limit, what):
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit + 1)
    except FileNotFoundError:
        raise UpdateError(f"The {what} is missing.") from None
    except OSError:
        raise UpdateError(f"The {what} cannot be read.") from None
    if len(data) > limit:
        raise UpdateError(f"The {what} is too large to be what it claims to be.")
    return data


def _read_small(path, limit):
    """Bytes of a small server-written file, or None (missing, a link, too large, unreadable)."""
    try:
        if Path(path).is_symlink():
            return None
        with open(path, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_checksum(data, name):
    """The expected SHA-256 (lower case) from a checksum file's bytes, or UpdateError."""
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise UpdateError("The checksum file is not a plain SHA-256 line.") from None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        raise UpdateError("The checksum file must hold exactly one line: the SHA-256 and the bundle's name.")
    match = CHECKSUM_LINE_RE.match(lines[0])
    if not match:
        raise UpdateError("The checksum file is not a plain SHA-256 line.")
    if match[2] is not None and match[2] != name:
        raise UpdateError(f"The checksum file is for {match[2][:MAX_NAME]}, not for {name}.")
    return match[1].lower()


def _octal(field_bytes):
    text = field_bytes.replace(b"\0", b" ").strip()
    if not text or not re.fullmatch(rb"[0-7]{1,12}", text):
        raise UpdateError("The bundle is not a tar archive this system can read.")
    return int(text, 8)


@dataclass
class Scan:
    sha256: str
    size: int
    manifest: bytes
    signature: bytes
    kit_manifest: bytes
    members: dict  # name -> (size, sha256) for files


class _HashingReader:
    """Reads a file in order, feeding every byte into the whole-file digest."""

    def __init__(self, fh):
        self.fh = fh
        self.digest = hashlib.sha256()
        self.count = 0

    def read(self, n):
        data = self.fh.read(n)
        self.digest.update(data)
        self.count += len(data)
        return data


def scan_bundle(path):
    """Read the whole bundle once: SHA-256 of the file, and of every member, by a minimal ustar
    header reader. Returns a Scan. Raises UpdateError for anything this system does not accept:
    a damaged or compressed file, links or special files, unexpected names, a manifest that is
    not first, too many members."""
    try:
        with open(path, "rb") as raw:
            fh = _HashingReader(raw)
            members, manifest, signature, kit_manifest = {}, None, b"", b""
            seen_dirs = set()
            index = 0
            while True:
                header = fh.read(512)
                if index == 0 and header[:2] == b"\x1f\x8b":
                    raise UpdateError("The bundle is compressed, so it is not the file as published. "
                                      "Use the .update file exactly as downloaded.")
                if len(header) < 512:
                    raise UpdateError("The bundle ends early: it may be damaged.")
                if header == b"\0" * 512:
                    if index == 0:
                        raise UpdateError("The bundle is not a tar archive this system can read.")
                    break
                stored = _octal(header[148:156])
                computed = sum(header[:148]) + 8 * 32 + sum(header[156:])
                if stored != computed:
                    raise UpdateError("The bundle is not a tar archive this system can read (or it is damaged).")
                raw_name = header[0:100].split(b"\0", 1)[0]
                if header[257:263] == b"ustar\0":
                    prefix = header[345:500].split(b"\0", 1)[0]
                    if prefix:
                        raw_name = prefix + b"/" + raw_name
                try:
                    name = raw_name.decode("ascii")
                except UnicodeDecodeError:
                    raise UpdateError("The bundle holds a file with an unexpected name.") from None
                size = _octal(header[124:136])
                typeflag = header[156:157]
                index += 1
                if index > MAX_MEMBERS:
                    raise UpdateError("The bundle holds too many files.")
                if index == 1 and name != MANIFEST_NAME:
                    raise UpdateError("The bundle has no manifest.json at its start, so it was not made by the update tool.")
                if typeflag == b"5":
                    if name not in MEMBER_DIRS or size != 0 or name in seen_dirs:
                        raise UpdateError(f"The bundle holds an unexpected folder: {name[:80]}")
                    seen_dirs.add(name)
                    continue
                if typeflag not in (b"0", b"\0"):
                    raise UpdateError("The bundle holds links or special files, which an update never needs.")
                if name == SIGNATURE_NAME and index != 2:
                    raise UpdateError("The signature must come right after the manifest.")
                if name not in (MANIFEST_NAME, SIGNATURE_NAME) and not MEMBER_FILE_RE.match(name):
                    raise UpdateError(f"The bundle holds an unexpected file: {name[:80]}")
                if name in members or (name == MANIFEST_NAME and index != 1):
                    raise UpdateError("The bundle holds a file twice.")
                keep = {MANIFEST_NAME: MAX_MANIFEST_BYTES, SIGNATURE_NAME: MAX_SIGNATURE_BYTES,
                        "client-kit/manifest.json": MAX_MANIFEST_BYTES}.get(name)
                if keep is not None and size > keep:
                    raise UpdateError(f"The bundle's {name} is too large.")
                digest = hashlib.sha256()
                kept = []
                left = size
                while left:
                    chunk = fh.read(min(left, 1024 * 1024))
                    if not chunk:
                        raise UpdateError("The bundle ends early: it may be damaged.")
                    digest.update(chunk)
                    if keep is not None:
                        kept.append(chunk)
                    left -= len(chunk)
                pad = (-size) % 512
                if pad and len(fh.read(pad)) != pad:
                    raise UpdateError("The bundle ends early: it may be damaged.")
                if name == MANIFEST_NAME:
                    manifest = b"".join(kept)
                elif name == SIGNATURE_NAME:
                    signature = b"".join(kept)
                else:
                    if name == "client-kit/manifest.json":
                        kit_manifest = b"".join(kept)
                    members[name] = (size, digest.hexdigest())
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                pass
            return Scan(sha256=fh.digest.hexdigest(), size=fh.count, manifest=manifest or b"",
                        signature=signature, kit_manifest=kit_manifest, members=members)
    except OSError:
        raise UpdateError("The bundle cannot be read.") from None


def parse_manifest(data, name):
    """A cleaned manifest dict, or UpdateError. Only known keys are kept, as plain values."""
    kind, version, this_edition = bundle_name(name)
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise UpdateError("The manifest in the bundle cannot be read.") from None
    if not isinstance(raw, dict) or raw.get("schema") != MANIFEST_SCHEMA:
        raise UpdateError("The manifest is not an update manifest this version understands.")

    def text(source, key, limit, required=False):
        value = source.get(key, "")
        if value is None:
            value = ""
        if not isinstance(value, str) or len(value) > limit:
            raise UpdateError(f"The manifest's {key} is not valid.")
        value = value.strip()
        if required and not value:
            raise UpdateError(f"The manifest has no {key}.")
        return value

    manifest = {
        "kind": text(raw, "kind", 20, required=True),
        "name": text(raw, "name", 120),
        "to_version": text(raw, "to_version", 60, required=True),
        "from_version": text(raw, "from_version", 60),
        "date": text(raw, "date", 10, required=True),
        "edition": text(raw, "edition", 20, required=True),
        "creator": text(raw, "creator", 200),
        "notes": text(raw, "notes", 2000),
    }
    minutes = raw.get("minutes", 0)
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 0 <= minutes <= 999:
        raise UpdateError("The manifest's minutes is not valid.")
    manifest["minutes"] = minutes
    if not VERSION_RE.match(manifest["to_version"]):
        raise UpdateError("The manifest's to_version is not a version number.")
    if manifest["from_version"] and not VERSION_RE.match(manifest["from_version"]):
        raise UpdateError("The manifest's from_version is not a version number.")
    if not DATE_RE.match(manifest["date"]):
        raise UpdateError("The manifest's date is not a date (YYYY-MM-DD).")
    if manifest["edition"] not in ("standalone", "full"):
        raise UpdateError("The manifest's edition is not standalone or full.")
    if manifest["kind"] != kind or manifest["to_version"] != version or manifest["edition"] != this_edition:
        raise UpdateError("The manifest does not match the bundle's name: the file may have been renamed.")
    if not manifest["creator"]:
        raise UpdateError("The manifest carries no creator attribution, so it was not made by the update tool.")

    files = raw.get("files")
    if not isinstance(files, list) or not files or len(files) > MAX_MEMBERS:
        raise UpdateError("The manifest's list of files is not valid.")
    declared = {}
    for item in files:
        if not isinstance(item, dict):
            raise UpdateError("The manifest's list of files is not valid.")
        path, size, sha = item.get("path"), item.get("size"), item.get("sha256")
        if (not isinstance(path, str) or not MEMBER_FILE_RE.match(path) or not isinstance(size, int)
                or isinstance(size, bool) or size < 0 or not isinstance(sha, str) or not SHA_RE.match(sha)
                or path in declared):
            raise UpdateError("The manifest's list of files is not valid.")
        declared[path] = (size, sha)
    manifest["files"] = declared

    images = raw.get("images", [])
    if not isinstance(images, list) or len(images) > 32:
        raise UpdateError("The manifest's list of images is not valid.")
    manifest["images"] = []
    for item in images:
        if (not isinstance(item, dict) or not isinstance(item.get("file"), str) or not isinstance(item.get("ref"), str)
                or not re.match(r"^images/[A-Za-z0-9._-]{1,120}\.tar$", item["file"]) or not IMAGE_REF_RE.match(item["ref"])
                or item["file"] not in declared):
            raise UpdateError("The manifest's list of images is not valid.")
        manifest["images"].append({"file": item["file"], "ref": item["ref"]})
    if len(manifest["images"]) != sum(1 for p in declared if p.startswith("images/")):
        raise UpdateError("Every image in the bundle must be named in the manifest's list of images.")

    components = raw.get("components", [])
    if not isinstance(components, list) or len(components) > 40:
        raise UpdateError("The manifest's list of components is not valid.")
    manifest["components"] = []
    for item in components:
        if not isinstance(item, dict) or not COMPONENT_KEY_RE.match(str(item.get("key", ""))):
            raise UpdateError("The manifest's list of components is not valid.")
        manifest["components"].append({
            "key": item["key"], "title": text(item, "title", 80),
            "from": text(item, "from", 60), "to": text(item, "to", 60),
        })

    if kind == "release":
        if not any(i["ref"] == f"prashikshan/app:{version}" for i in manifest["images"]):
            raise UpdateError(f"The bundle does not carry the app image for version {version}.")
        if this_edition != "full" and any(p.startswith("client-kit/") for p in declared):
            raise UpdateError("A standalone bundle cannot carry the client kit.")
    else:
        if any(not p.startswith("client-kit/") for p in declared):
            raise UpdateError("A client kit bundle carries only the client kit.")
        if "client-kit/manifest.json" not in declared:
            raise UpdateError("The client kit in the bundle has no manifest.json.")
    return manifest


def describe(manifest):
    """Plain words for the summary: (lines, sentence)."""
    lines = []
    for c in manifest.get("components", []):
        what = COMPONENT_WORDS.get(c["key"]) or (c["title"] or c["key"])
        if c["from"] and c["to"] and c["from"] != c["to"]:
            lines.append(f"Updates {what} from {c['from']} to {c['to']}")
        elif c["to"]:
            lines.append(f"Brings {what} {c['to']}")
        else:
            lines.append(f"Brings {what}")
    if manifest.get("kind") == "client-kit":
        sentence = "Installs the client kit for the Downloads page. The site stays available."
    else:
        minutes = manifest.get("minutes") or 0
        about = f"about {minutes} minute{'s' if minutes != 1 else ''}" if minutes else "a few minutes"
        sentence = f"Needs {about}; the site will be unavailable during that time (a backup is taken first)."
    return lines, sentence


# --------------------------------------------------------------------------- release keys


def release_key_files():
    """The trusted release public keys the server published (read-only here), sorted by name."""
    folder = public_dir() / "release-keys"
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return []
    out = []
    for entry in entries[:20]:
        if entry.name.endswith(".pem") and entry.is_file(follow_symlinks=False):
            data = _read_small(entry.path, MAX_KEY_BYTES)
            if data:
                out.append((entry.name, data))
    return out


def key_thumbprint(pem):
    """SHA-256 of the key's SubjectPublicKeyInfo, upper-case hex in groups of four, or ""."""
    try:
        from cryptography.hazmat.primitives import serialization

        key = serialization.load_pem_public_key(pem)
        der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    except Exception:  # noqa: BLE001 - any unreadable key simply has no thumbprint
        return ""
    digest = hashlib.sha256(der).hexdigest().upper()
    return " ".join(digest[i:i + 4] for i in range(0, 64, 4))


def release_keys():
    """[{"name", "thumbprint", "pem"}] for the trusted keys."""
    return [{"name": name, "thumbprint": key_thumbprint(pem), "pem": pem.decode("ascii", "replace")}
            for name, pem in release_key_files()]


def _policy():
    """{key: value} from policy.txt, which only root writes (scripts/lib.sh publish_update_state)."""
    data = _read_small(public_dir() / "policy.txt", 1024)
    found = {}
    if data is not None:
        for line in data.decode("ascii", "replace").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                found[key.strip()] = value.strip()
    return found


def is_test_server():
    """Whether the server is marked as a test server (TEST_SERVER=1 in its .env, set at install
    time with install.sh --test-server; published by root as test_server=yes in policy.txt).
    Shown on this page; only such a server accepts unsigned test packages."""
    return _policy().get("test_server") == "yes"


def test_packages_allowed():
    """Whether an unsigned "test package" may be applied from this page: only on a server marked
    as a test server. The server decides again from its own .env and never trusts this reading.
    No policy published means refused: a test package runs its own scripts as root on the server,
    so this page must never be the one to decide."""
    policy = _policy()
    return policy.get("test_server") == "yes" and policy.get("test_packages") == "allowed"


def verify_signature(key_pem, signature, data):
    """Raise UpdateError unless `signature` is a valid SHA-256 signature of `data` by the key.

    Same format as `openssl dgst -sha256 -sign`: RSA (PKCS#1 v1.5, at least 2048 bits) or EC
    (ECDSA). Uses the installed `cryptography` package; if it is missing the check fails closed."""
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    except ImportError:
        raise UpdateError("A release key is installed, but this server cannot check signatures here. "
                          "The server's update script checks it with openssl.") from None
    try:
        key = serialization.load_pem_public_key(key_pem)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise UpdateError("A release key on this server is not a PEM public key.") from None
    try:
        if isinstance(key, rsa.RSAPublicKey):
            if key.key_size < 2048:
                raise UpdateError("The release key is too short (RSA keys need at least 2048 bits).")
            key.verify(signature, data, padding.PKCS1v15(), hashes.SHA256())
        elif isinstance(key, ec.EllipticCurvePublicKey):
            key.verify(signature, data, ec.ECDSA(hashes.SHA256()))
        else:
            raise UpdateError("The release key is of a kind this system does not use (use RSA or EC).")
    except InvalidSignature:
        raise UpdateError("The signature does not match the release key.") from None


# --------------------------------------------------------------------------- the check


@dataclass
class Result:
    name: str
    ok: bool = False
    reason: str = ""
    checks: list = field(default_factory=list)   # (label, state "ok"/"fail"/"info", detail)
    manifest: dict = field(default_factory=dict)
    sha256: str = ""
    unsigned: bool = False
    summary: list = field(default_factory=list)
    sentence: str = ""

    def add(self, label, state, detail=""):
        self.checks.append({"label": label, "state": state, "detail": detail})

    def fail(self, label, detail):
        self.add(label, "fail", detail)
        self.ok = False
        self.reason = detail
        return self

    def as_dict(self):
        manifest = {k: v for k, v in self.manifest.items() if k not in ("files", "images")}
        return {"name": self.name, "ok": self.ok, "reason": self.reason, "checks": self.checks,
                "manifest": manifest, "sha256": self.sha256, "unsigned": self.unsigned,
                "summary": self.summary, "sentence": self.sentence}


def installed_kit_version():
    """The client kit's version from <data>/client-kit/manifest.json, or ""."""
    data = _read_small(kit_dir() / "manifest.json", MAX_MANIFEST_BYTES)
    try:
        raw = json.loads(data.decode("utf-8")) if data else {}
    except (UnicodeDecodeError, ValueError):
        return ""
    value = raw.get("version", "") if isinstance(raw, dict) else ""
    return value if isinstance(value, str) and VERSION_RE.match(value) else ""


def verify(name, kind="inbox", current=None, this_edition=None):
    """Check a bundle in the inbox (or archive). Returns a Result; never raises for a bad file."""
    result = Result(name=str(name or "")[:MAX_NAME])
    current = installed_version() if current is None else current
    this_edition = edition() if this_edition is None else this_edition
    try:
        path = safe_path(kind, name)
        what, _version, _edition = bundle_name(path.name)
    except UpdateError as exc:
        return result.fail("Name", str(exc))
    result.add("Name", "ok", "An update bundle's name.")

    try:
        if not path.is_file() or path.is_symlink():
            return result.fail("File", "The bundle is not in the updates folder.")
        size = path.stat().st_size
    except OSError:
        return result.fail("File", "The bundle cannot be read.")
    if size == 0:
        return result.fail("Size", "The bundle is empty.")
    if size > max_package_bytes():
        return result.fail("Size", f"The bundle is larger than this server accepts ({max_package_bytes()} bytes).")
    result.add("Size", "ok", f"{size} bytes.")

    try:
        scan = scan_bundle(path)
    except UpdateError as exc:
        return result.fail("Contents", str(exc))
    result.sha256 = scan.sha256
    checksum_path = path.with_name(path.name + CHECKSUM_SUFFIX)
    if checksum_path.exists() or checksum_path.is_symlink():
        try:
            expected = read_checksum(_read_bounded(checksum_path, MAX_CHECKSUM_BYTES, "checksum file"), path.name)
        except UpdateError as exc:
            return result.fail("Checksum", str(exc))
        if not hmac.compare_digest(scan.sha256, expected):
            return result.fail("Checksum", "The SHA-256 of the bundle does not match its checksum file: the copy is "
                                           "damaged or changed. Copy it again from the releases page.")
        result.add("Checksum", "ok", f"SHA-256 {scan.sha256} matches the .sha256 file.")
    else:
        result.add("Checksum", "info", f"SHA-256 {scan.sha256}. Compare it with the releases page "
                                       "(no .sha256 file was given).")

    keys = release_key_files()
    if keys and scan.signature:
        problems = []
        for key_name, pem in keys:
            try:
                verify_signature(pem, scan.signature, scan.manifest)
            except UpdateError as exc:
                problems.append(str(exc))
                continue
            result.add("Signature", "ok", f"Signed by the release key {key_thumbprint(pem)[:19]}...")
            break
        else:
            if any("cannot check" in p for p in problems):
                return result.fail("Signature", problems[0])
            return result.fail("Signature", "The signature does not match any release key installed here: the bundle "
                                            "was not made by the project, or it was changed.")
    else:
        why = "The bundle is not signed." if keys else "No release key is installed here, so its origin cannot be checked."
        if not test_packages_allowed():
            return result.fail("Signature", why + " This server is not marked as a test server, so it accepts "
                                                  "only bundles signed with a release key. Ask the supplier for a "
                                                  "signed release.")
        result.unsigned = True
        result.add("Signature", "info", why + " It can be applied only as a test package (a tick when you apply).")

    try:
        manifest = parse_manifest(scan.manifest, path.name)
    except UpdateError as exc:
        return result.fail("Manifest", str(exc))
    if set(manifest["files"]) != set(scan.members):
        return result.fail("Contents", "The files in the bundle are not the files its manifest lists.")
    for member, (msize, msha) in scan.members.items():
        dsize, dsha = manifest["files"][member]
        if msize != dsize or not hmac.compare_digest(msha, dsha):
            return result.fail("Contents", f"{member} does not match its size and SHA-256 in the manifest: the bundle "
                                           "is damaged or changed.")
    result.add("Contents", "ok", f"All {len(scan.members)} files match their SHA-256.")
    result.manifest = manifest
    result.add("Manifest", "ok", f"{manifest['name'] or path.name}, dated {manifest['date']}.")

    if what == "client-kit":
        if this_edition != "full":
            return result.fail("Edition", "The client kit is used by the full edition only.")
        try:
            kit = json.loads(scan.kit_manifest.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            kit = None
        if not isinstance(kit, dict) or kit.get("schema") != KIT_SCHEMA:
            return result.fail("Client kit", "The client kit's manifest is not one this version reads.")
        installed = installed_kit_version()
        order = compare_versions(manifest["to_version"], installed) if installed else 1
        if order is not None and order <= 0:
            return result.fail("Version", f"Client kit {manifest['to_version']} is not newer than the installed kit "
                                          f"({installed}).")
        result.add("Version", "ok", f"Newer than the installed kit ({installed or 'none recorded'}).")
    else:
        if manifest["edition"] != this_edition:
            return result.fail("Edition", f"This bundle is for the {manifest['edition']} edition; this server runs "
                                          f"the {this_edition} edition.")
        result.add("Edition", "ok", f"Matches this server ({this_edition}).")
        order = compare_versions(manifest["to_version"], current)
        if order is None:
            result.add("Version", "info", "The installed version is not recorded here; the server checks it "
                                          "against the running release.")
        elif order <= 0:
            word = "the version already installed" if order == 0 else "older than the installed version"
            return result.fail("Version", f"Version {manifest['to_version']} is {word} ({current}). "
                                          "Going back is the Roll back button, not an update.")
        else:
            result.add("Version", "ok", f"Newer than the installed version ({current}).")
        if manifest["from_version"] and parse_version(current) is not None:
            if compare_versions(current, manifest["from_version"]) < 0:
                return result.fail("Version", f"This update needs version {manifest['from_version']} or later "
                                              f"installed first (this server has {current}).")
    result.add("Attribution", "ok", manifest["creator"])
    result.summary, result.sentence = describe(manifest)
    result.ok = True
    result.reason = "Verified: ready to apply"
    return result


def apply_command(name):
    """The command-line way to apply a verified bundle on the server."""
    bundle_name(name)
    return f"sudo scripts/update.sh {name}"


# --------------------------------------------------------------------------- hand-over to the server


def _requests_dir():
    return folder_for("requests")


def pending_request():
    """The waiting request: {"name", "since", "stale"} or None."""
    folder = _requests_dir()
    for name in REQUEST_NAMES:
        path = folder / name
        try:
            if path.is_file() and not path.is_symlink():
                since = path.stat().st_mtime
                return {"name": name, "since": datetime.datetime.fromtimestamp(since, tz=datetime.timezone.utc),
                        "stale": time.time() - since > REQUEST_STALE_AFTER}
        except OSError:
            continue
    return None


def _write_request(file_name, lines):
    if file_name not in REQUEST_NAMES:
        raise UpdateError("Unknown request.")
    if pending_request() is not None:
        raise UpdateError("A request is already waiting for the server. Wait for it to finish.")
    if is_running():
        raise UpdateError("An update is running now. Wait for it to finish.")
    folder = _requests_dir()
    body = ("\n".join(lines) + "\n").encode("ascii")
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".request-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        os.chmod(tmp, 0o640)
        final = folder / file_name
        # Hard link then remove: never replaces a request that appeared meanwhile.
        try:
            os.link(tmp, final)
        except FileExistsError:
            raise UpdateError("A request is already waiting for the server. Wait for it to finish.") from None
        except OSError:
            if final.exists():
                raise UpdateError("A request is already waiting for the server.") from None
            os.rename(tmp, final)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return file_name


def submit_apply(name, sha256, test_package=False):
    """Hand "apply this bundle" to the server: only its name and SHA-256 go into the request."""
    bundle_name(name)
    sha256 = str(sha256 or "").lower()
    if not SHA_RE.match(sha256):
        raise UpdateError("The bundle's SHA-256 is missing.")
    return _write_request("apply-test.request" if test_package else "apply.request",
                          [f"bundle={name}", f"sha256={sha256}"])


def submit_rollback(version):
    """Hand "roll back to this version" to the server (it must be the version before the last update)."""
    version = str(version or "")
    if not VERSION_RE.match(version):
        raise UpdateError("There is no version to roll back to.")
    return _write_request("rollback.request", [f"version={version}"])


def cancel_request():
    """Withdraw a request the server has not taken yet. Returns True when there was one."""
    removed = False
    folder = _requests_dir()
    for name in REQUEST_NAMES:
        path = folder / name
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
                removed = True
        except OSError:
            pass
    return removed


# --------------------------------------------------------------------------- progress, roll back, history


def _parse_time(value):
    try:
        return datetime.datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def progress():
    """The server's last (or current) run, from progress.json, cleaned; or None."""
    data = _read_small(public_dir() / "progress.json", MAX_PROGRESS_BYTES)
    if not data:
        return None
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    out = {k: str(raw.get(k, ""))[:300] for k in ("id", "action", "state", "title", "bundle", "sha256",
                                                    "from_version", "to_version", "started", "updated")}
    try:
        out["step"] = max(0, min(int(raw.get("step", 0)), 20))
        out["steps"] = max(1, min(int(raw.get("steps", 1)), 20))
    except (TypeError, ValueError):
        out["step"], out["steps"] = 0, 1
    lines = raw.get("lines", [])
    out["lines"] = [str(x)[:200] for x in lines[-40:]] if isinstance(lines, list) else []
    updated = _parse_time(out["updated"])
    out["updated_at"] = updated
    out["running"] = out["state"] == "running" and updated is not None and (
        datetime.datetime.now(datetime.timezone.utc) - updated).total_seconds() < RUNNING_STALE_AFTER
    out["percent"] = int(100 * out["step"] / out["steps"]) if out["steps"] else 0
    return out


def is_running():
    current = progress()
    return bool(current and current["running"])


def rollback_info():
    """{"kind", "current", "previous", "time"} when the server can roll the last update back, else None."""
    data = _read_small(public_dir() / "rollback.txt", 1024)
    if not data:
        return None
    values = {}
    for line in data.decode("ascii", "replace").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()[:60]
    if values.get("available") != "1" or values.get("kind") not in ("release", "client-kit"):
        return None
    if values["kind"] == "release":
        if not VERSION_RE.match(values.get("previous", "")) or values.get("current") != installed_version():
            return None
    elif not VERSION_RE.match(values.get("previous", "") or "0.0.0"):
        return None
    return {"kind": values["kind"], "current": values.get("current", ""), "previous": values.get("previous", ""),
            "time": values.get("time", "")[:20]}


def log_path():
    """The history the server writes (read-only here)."""
    return public_dir() / "updates.json"


LOG_KEYS = ("time", "action", "result", "from_version", "to_version", "edition", "package", "sha256", "id", "note")


def _read_log(path):
    data = _read_small(path, MAX_LOG_BYTES)
    if not data:
        return []
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("history", [])
    if not isinstance(raw, list):
        return []
    return [{k: str(item.get(k, ""))[:300] for k in LOG_KEYS} for item in raw[-MAX_LOG_ENTRIES:] if isinstance(item, dict)]


def history():
    """Entries of the update history, newest first. The server's log, plus the log older
    versions kept in the app's folder (updates/updates.json)."""
    entries = _read_log(log_path()) + _read_log(updates_dir() / "updates.json")
    seen, out = set(), []
    for entry in sorted(entries, key=lambda e: e["time"], reverse=True):
        key = (entry["time"], entry["action"], entry["package"], entry["result"])
        if key not in seen:
            seen.add(key)
            out.append(entry)
    return out[:MAX_LOG_ENTRIES]


def system_report(checks):
    """A small report for the maintainer (and the Windows download helper): version, edition,
    build date, releases address, release key thumbprints, health summary.

    No personal data: no names, addresses of people, counts of people, or check details."""
    from config.features import enabled

    import django
    import platform

    keys = release_keys()
    return {
        "report": "prashikshan-system-report/1",
        "product": "Prashikshan OS",
        "attribution": attribution(),
        "version": installed_version(),
        "build_date": build_date() or "not recorded",
        "edition": edition(),
        "bundle_name": bundle_file_name("<version>"),
        "releases_url": releases_url(),
        "release_keys": [{"thumbprint": k["thumbprint"], "pem": k["pem"]} for k in keys],
        "client_kit_version": installed_kit_version() if edition() == "full" else "",
        "features": {name: bool(enabled(name)) for name in ("sso", "chat", "vault")},
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "django": django.get_version(),
        "health": [{"check": c.key, "state": c.state} for c in checks],
        "updates_applied": [{k: e[k] for k in ("time", "action", "result", "from_version", "to_version")}
                            for e in history()[:10]],
    }


# --------------------------------------------------------------------------- upload


@dataclass
class InboxPart:
    """A file received into the inbox under a temporary name."""
    field: str
    client_name: str
    path: Path
    size: int
    too_big: bool = False

    def discard(self):
        try:
            self.path.unlink()
        except OSError:
            pass


class InboxUploadHandler(FileUploadHandler):
    """Streams the upload straight into the inbox under a temporary name, never into memory
    or /tmp, and stops writing as soon as a file passes its size limit.

    Fields: bundle (required), checksum (optional .sha256). Any other file field is dropped unread."""

    def __init__(self, request=None):
        super().__init__(request)
        self.limits = {"bundle": max_package_bytes(), "checksum": MAX_CHECKSUM_BYTES}
        self.too_big = set()
        self.parts = []
        self._fh = None
        self._part = None
        self._seen = set()

    def new_file(self, field_name, file_name, content_type, content_length, charset=None, content_type_extra=None):
        super().new_file(field_name, file_name, content_type, content_length, charset, content_type_extra)
        self._fh = None
        self._part = None
        if field_name not in self.limits or field_name in self._seen:
            return
        self._seen.add(field_name)
        fd, tmp = tempfile.mkstemp(dir=folder_for("inbox"), prefix=PART_PREFIX, suffix=".part")
        self._fh = os.fdopen(fd, "wb")
        self._part = InboxPart(field=field_name, client_name=str(file_name or "")[:200], path=Path(tmp), size=0)
        self.parts.append(self._part)

    def receive_data_chunk(self, raw_data, start):
        if self._fh is None:
            return None
        self._part.size += len(raw_data)
        if self._part.size > self.limits[self._part.field]:
            self._close()
            self._part.too_big = True
            self.too_big.add(self._part.field)
            self._part.discard()
            return None
        self._fh.write(raw_data)
        return None

    def file_complete(self, file_size):
        part = self._part
        self._close()
        self._part = None
        if part is None or part.too_big:
            return None
        return part

    def upload_interrupted(self):
        self.discard_all()

    def _close(self):
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def discard_all(self):
        self._close()
        for part in self.parts:
            part.discard()


def store_upload(parts):
    """Move received parts to their final names in the inbox. Returns the bundle's name.

    `parts` maps field name to InboxPart. Raises UpdateError; the caller discards the parts."""
    bundle = parts.get("bundle")
    checksum = parts.get("checksum")
    if bundle is None:
        raise UpdateError("Choose the update bundle (.update) to upload.")
    name = Path(bundle.client_name.replace("\\", "/")).name
    bundle_name(name)
    if bundle.size == 0:
        raise UpdateError("The bundle is empty.")
    target = safe_path("inbox", name)
    if target.exists() or target.is_symlink():
        raise UpdateError("A bundle of that name is already in the inbox. Check it there, or remove it first.")
    sidecar = safe_path("inbox", name + CHECKSUM_SUFFIX)
    if sidecar.exists() or sidecar.is_symlink():
        sidecar.unlink()  # left over from a bundle that is no longer here: it belongs to nothing
    if checksum is not None:
        os.replace(checksum.path, sidecar)
    os.replace(bundle.path, target)
    return name
