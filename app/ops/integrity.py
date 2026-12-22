"""Integrity manifest: a SHA-256 for every Python, template and static file of the app.

    write_manifest()           build `integrity.sha256` from the files as they are now
    check_manifest()           compare the files with the manifest
    status()                   the same result, remembered for a few minutes (used on every page)

The manifest is plain text, one line per file: "<sha256>  <path>", the same layout the
`sha256sum` tool writes, so a manifest made while building the container image is read too.
Paths are relative to the app folder; absolute paths inside the app folder are accepted.
"""
import hashlib
import os
import time
from pathlib import Path

from django.conf import settings

MANIFEST_NAME = "integrity.sha256"
SUFFIXES = {".py", ".html", ".txt", ".css", ".js", ".svg", ".json", ".csv", ".png", ".ico"}
SKIP_DIRS = {"__pycache__", ".git", "node_modules"}
CACHE_SECONDS = 600

_cache = {"at": 0.0, "result": None}


def base_dir():
    return Path(settings.BASE_DIR)


def manifest_path():
    """Where the manifest lives. INTEGRITY_MANIFEST may point somewhere else."""
    return Path(os.environ.get("INTEGRITY_MANIFEST") or base_dir() / MANIFEST_NAME)


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def covered_files(root=None):
    """Relative posix paths of the app's own code, templates and static files."""
    root = Path(root or base_dir())
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if name == MANIFEST_NAME or Path(name).suffix.lower() not in SUFFIXES:
                continue
            found.append((Path(folder) / name).relative_to(root).as_posix())
    return found


def build_manifest(root=None):
    root = Path(root or base_dir())
    return {rel: file_hash(root / rel) for rel in covered_files(root)}


def write_manifest(path=None, root=None):
    """Write the manifest and return how many files it lists."""
    entries = build_manifest(root)
    path = Path(path or manifest_path())
    path.write_text("".join(f"{digest}  {rel}\n" for rel, digest in sorted(entries.items())), encoding="utf-8")
    clear_cache()
    return len(entries)


def read_manifest(path):
    """{path: sha256} and whether every path was written relative to the app folder."""
    entries, relative = {}, True
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        digest, _, name = line.strip().partition(" ")
        name = name.strip().lstrip("*")
        if len(digest) == 64 and name:
            entries[name] = digest.lower()
            relative = relative and not Path(name).is_absolute() and not name.startswith("/")
    return entries, relative


def check_manifest(path=None, root=None):
    """Compare files with the manifest.

    Returns {"status": "ok" | "mismatch" | "missing", "changed": [...], "removed": [...],
    "added": [...], "files": n}. "missing" means there is no manifest to compare with."""
    root = Path(root or base_dir()).resolve()
    path = Path(path or manifest_path())
    result = {"status": "missing", "changed": [], "removed": [], "added": [], "files": 0}
    if not path.is_file():
        return result
    entries, relative = read_manifest(path)
    result["files"] = len(entries)
    for name, digest in entries.items():
        target = (root / name).resolve() if relative else Path(name).resolve()
        if root != target and root not in target.parents:
            result["changed"].append(name)  # a line that points outside the app is itself tampering
        elif not target.is_file():
            result["removed"].append(name)
        elif file_hash(target) != digest:
            result["changed"].append(name)
    if relative:
        result["added"] = [rel for rel in covered_files(root) if rel not in entries]
    result["status"] = "mismatch" if (result["changed"] or result["removed"] or result["added"]) else "ok"
    return result


def clear_cache():
    _cache.update(at=0.0, result=None)


def status(force=False):
    """`check_manifest()` for the installed app, remembered for a few minutes."""
    now = time.monotonic()
    if force or _cache["result"] is None or now - _cache["at"] > CACHE_SECONDS:
        try:
            _cache["result"] = check_manifest()
        except OSError:
            _cache["result"] = {"status": "missing", "changed": [], "removed": [], "added": [], "files": 0}
        _cache["at"] = now
    return _cache["result"]
