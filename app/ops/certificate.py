"""Admin -> Certificate: which certificate the proxy shows, and changing it by clicks.

Three choices (Super Admin):
  organisation  the organisation's certificate: PEM certificate + key, or a .pfx with its password;
                its names must cover every name this edition serves; expiry shown and reminded.
  builtin       the built-in certificate (the default): the proxy's own local authority. Its root
                lasts 10 years and lives in the data folder, so PCs trust it once ("Trust this
                server" guide, root download, Group Policy note for IT).
  http          no certificate, plain HTTP: standalone edition only (private networks).

The app cannot change the proxy itself: its container is read-only, has no Docker socket and no
privileges. It checks an upload here, then hands a request to the server:

    <DATA_DIR>/certificate/request/   request.txt, and for organisation fullchain.pem,
                                      privkey.pem (0600) and, when known, ca.pem

The server's systemd path unit (prashikshan-certificate.path, installed by install.sh) starts
scripts/apply-certificate.sh as root, which moves the folder out of the app's reach, checks it
again, applies it, restarts the proxy, checks what the proxy now shows (rolling back if needed),
shreds the key from the request and writes the outcome to the public folder, mounted read-only
here (CERTIFICATE_PUBLIC_DIR): status.txt, in-use.pem and root.crt. No private key is ever
read back, logged or audited.
"""
import datetime
import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from django.conf import settings
from django.utils import timezone

MODES = ("builtin", "organisation", "http")
MODE_NAMES = {
    "builtin": "Built-in certificate",
    "organisation": "Organisation's certificate",
    "http": "No certificate (plain HTTP)",
}
MAX_FILE_BYTES = 64 * 1024
MAX_CERTS = 10
WARN_DAYS = 30
PROBLEM_DAYS = 7
PENDING_STALE_MINUTES = 10
NOT_APPLIED_HOURS = 24  # Health shows a refused or failed change for this long
STATUS_KEYS = {"mode", "edition", "published", "last_id", "last_result", "last_mode", "last_by",
               "last_message", "last_time"}
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,150}$")


class CertificateError(Exception):
    """A plain-words reason why an upload or a change cannot go ahead."""


# --------------------------------------------------------------------------- places


def public_dir():
    """The public certificate folder written by the server (read-only here)."""
    configured = os.environ.get("CERTIFICATE_PUBLIC_DIR", "").strip()
    return Path(configured) if configured else Path(settings.DATA_DIR) / "certs-public"


def work_dir():
    return Path(settings.DATA_DIR) / "certificate"


def request_dir():
    return work_dir() / "request"


def edition():
    return getattr(settings, "EDITION", "standalone")


def plain_http_offered():
    return edition() == "standalone"


def base_domain():
    """BASE_DOMAIN from the environment, else the one in the app's own address; "" when unknown."""
    value = os.environ.get("BASE_DOMAIN", "").strip().lower()
    if not value:
        for origin in getattr(settings, "CSRF_TRUSTED_ORIGINS", []) or []:
            host = (urlsplit(origin).hostname or "").lower()
            if host.startswith("training."):
                value = host[len("training."):]
                break
    return value if re.match(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$", value) else ""


def required_hosts():
    """Every name this edition serves: training., and in the full edition sso., chat., vault."""
    base = base_domain()
    if not base:
        return []
    names = ["training"] + (["sso", "chat", "vault"] if edition() == "full" else [])
    return [f"{n}.{base}" for n in names]


def app_host():
    hosts = required_hosts()
    return hosts[0] if hosts else ""


# --------------------------------------------------------------------------- reading certificates


@dataclass
class CertInfo:
    subject: str
    issuer: str
    names: list
    not_before: datetime.datetime
    not_after: datetime.datetime
    sha1: str
    sha256: str
    self_signed: bool
    is_ca: bool

    def days_left(self, now=None):
        now = now or timezone.now()
        return (self.not_after - now).total_seconds() / 86400

    @property
    def sha1_grouped(self):
        return " ".join(self.sha1[i:i + 4] for i in range(0, len(self.sha1), 4))

    @property
    def sha256_grouped(self):
        return " ".join(self.sha256[i:i + 4] for i in range(0, len(self.sha256), 4))


def _name(n):
    try:
        values = n.get_attributes_for_oid(NameOID.COMMON_NAME)
        if values:
            return str(values[0].value)
        return n.rfc4514_string()
    except Exception:
        return ""


def _dns_names(cert):
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    except x509.ExtensionNotFound:
        return []
    return [str(v).lower() for v in ext.value.get_values_for_type(x509.DNSName)]


def _is_ca(cert):
    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def _self_signed(cert):
    if cert.subject != cert.issuer:
        return False
    try:
        cert.verify_directly_issued_by(cert)
        return True
    except Exception:
        return False


def info(cert):
    return CertInfo(
        subject=_name(cert.subject),
        issuer=_name(cert.issuer),
        names=_dns_names(cert),
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        sha1=cert.fingerprint(hashes.SHA1()).hex().upper(),  # noqa: S303 - the thumbprint Windows shows
        sha256=cert.fingerprint(hashes.SHA256()).hex().upper(),
        self_signed=_self_signed(cert),
        is_ca=_is_ca(cert),
    )


def load_certs(data):
    """Every certificate in PEM (or one DER) data; [] when there is none."""
    if not data:
        return []
    if b"-----BEGIN" in data:
        try:
            return x509.load_pem_x509_certificates(data)
        except ValueError:
            return []
    try:
        return [x509.load_der_x509_certificate(data)]
    except ValueError:
        return []


def read_cert_file(path):
    """The first certificate in a public file written by the server, or None."""
    try:
        data = Path(path).read_bytes()[:MAX_FILE_BYTES * 4]
    except OSError:
        return None
    certs = load_certs(data)
    return certs[0] if certs else None


def covers(names, host):
    """True when a certificate's DNS names cover `host` (exact, or one-label wildcard)."""
    host = host.lower().rstrip(".")
    for name in names:
        name = name.lower().rstrip(".")
        if name == host:
            return True
        if name.startswith("*.") and "." in host:
            label, rest = host.split(".", 1)
            if label and rest == name[2:]:
                return True
    return False


# --------------------------------------------------------------------------- checking an upload


@dataclass
class Prepared:
    """An upload ready to hand over: chain (server certificate first), key, CA certificates."""
    chain: list
    key: object
    cas: list
    checks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def leaf(self):
        return self.chain[0]

    def fullchain_pem(self):
        return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in self.chain)

    def ca_pem(self):
        return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in self.cas)

    def key_pem(self):
        return self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption())


def _spki(public_key):
    return public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _load_key(data, password):
    if b"-----BEGIN" not in data:
        raise CertificateError("The key file is not a PEM private key (it should start with -----BEGIN).")
    try:
        return serialization.load_pem_private_key(data, password=password or None)
    except TypeError:
        if password:
            raise CertificateError("The key file is not protected by a password: leave the password empty.") from None
        raise CertificateError("The key file is protected by a password: type it in the password box.") from None
    except ValueError:
        raise CertificateError("The key file could not be opened: the password is wrong or it is not a private key.") from None
    except Exception:
        raise CertificateError("The key file could not be opened.") from None


def _check_key_type(key):
    if isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < 2048:
            raise CertificateError(f"The key is RSA {key.key_size} bits: at least 2048 bits are needed.")
        return f"RSA {key.key_size} bits"
    if isinstance(key, ec.EllipticCurvePrivateKey):
        if key.curve.name not in ("secp256r1", "secp384r1"):
            raise CertificateError("The key uses an elliptic curve browsers do not accept: use P-256 or P-384.")
        return f"EC {key.curve.name}"
    raise CertificateError("The key type is not accepted by browsers: use RSA (2048 bits or more) or EC P-256/P-384.")


def _read_upload(upload, what):
    if upload is None:
        return b""
    if upload.size > MAX_FILE_BYTES:
        raise CertificateError(f"The {what} is larger than {MAX_FILE_BYTES // 1024} KB: it is not a certificate file.")
    data = upload.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise CertificateError(f"The {what} is larger than {MAX_FILE_BYTES // 1024} KB: it is not a certificate file.")
    return data


def prepare(cert_file=None, key_file=None, pfx_file=None, password="", ca_file=None, now=None):
    """Read and check an upload. Returns a Prepared, or raises CertificateError with the reason."""
    now = now or timezone.now()
    password_bytes = (password or "").encode("utf-8")
    cas = []
    if pfx_file is not None:
        if cert_file is not None or key_file is not None:
            raise CertificateError("Upload either a .pfx file, or a certificate and a key: not both.")
        data = _read_upload(pfx_file, ".pfx file")
        try:
            key, cert, extra = pkcs12.load_key_and_certificates(data, password_bytes or None)
        except Exception:
            raise CertificateError("The .pfx file could not be opened: the password is wrong or it is not a .pfx file.") from None
        if key is None or cert is None:
            raise CertificateError("The .pfx file does not hold both a certificate and its private key.")
        certs = [cert] + list(extra or [])
    else:
        if cert_file is None or key_file is None:
            raise CertificateError("Upload the certificate and its key, or one .pfx file.")
        certs = load_certs(_read_upload(cert_file, "certificate file"))
        if not certs:
            raise CertificateError("The certificate file holds no certificate (PEM, or one DER certificate).")
        key = _load_key(_read_upload(key_file, "key file"), password_bytes)
    if ca_file is not None:
        ca_certs = load_certs(_read_upload(ca_file, "CA certificate file"))
        if not ca_certs:
            raise CertificateError("The CA certificate file holds no certificate.")
        certs += ca_certs
    if len(certs) > MAX_CERTS:
        raise CertificateError(f"More than {MAX_CERTS} certificates were uploaded: give the server certificate, its chain and the root only.")

    key_type = _check_key_type(key)
    spki = _spki(key.public_key())
    leaf = next((c for c in certs if _spki(c.public_key()) == spki), None)
    if leaf is None:
        raise CertificateError("The private key does not belong to any uploaded certificate.")
    seen = {leaf.fingerprint(hashes.SHA256())}
    intermediates = []
    for c in certs:
        fp = c.fingerprint(hashes.SHA256())
        if fp in seen:
            continue
        seen.add(fp)
        (cas if _self_signed(c) else intermediates).append(c)
    prepared = Prepared(chain=[leaf] + intermediates, key=key, cas=cas)
    checks = prepared.checks

    li = info(leaf)
    checks.append(("Key", "ok", f"Matches the certificate ({key_type})."))
    if li.is_ca:
        raise CertificateError("The certificate with this key is a CA certificate, not a server certificate.")
    try:
        eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if ExtendedKeyUsageOID.SERVER_AUTH not in eku:
            raise CertificateError("The certificate is not made for web servers (its extended key usage has no server authentication).")
    except x509.ExtensionNotFound:
        pass
    if li.not_before > now:
        raise CertificateError(f"The certificate is not valid yet: it starts on {li.not_before:%Y-%m-%d %H:%M} UTC.")
    if li.not_after <= now:
        raise CertificateError(f"The certificate expired on {li.not_after:%Y-%m-%d}.")
    if not li.names:
        raise CertificateError("The certificate has no DNS names (subject alternative names): browsers refuse such certificates.")
    hosts = required_hosts()
    if not hosts:
        raise CertificateError("The server's domain is not known (BASE_DOMAIN), so the names cannot be checked.")
    missing = [h for h in hosts if not covers(li.names, h)]
    if missing:
        raise CertificateError("The certificate does not cover " + ", ".join(missing)
                               + ". It covers: " + ", ".join(li.names[:12]) + ".")
    checks.append(("Names", "ok", "Covers " + ", ".join(hosts) + "."))
    days = li.days_left(now)
    if days <= WARN_DAYS:
        prepared.warnings.append(f"It expires in {int(days)} days, on {li.not_after:%Y-%m-%d}: plan the next one now.")
        checks.append(("Expiry", "warn", f"Expires on {li.not_after:%Y-%m-%d} ({int(days)} days)."))
    else:
        checks.append(("Expiry", "ok", f"Expires on {li.not_after:%Y-%m-%d} ({int(days)} days)."))

    if cas:
        try:
            _verify_chain(prepared, hosts[0], now)
        except CertificateError as exc:
            raise CertificateError(str(exc)) from None
        checks.append(("Chain", "ok", f"Verified up to {info(cas[0]).subject}."))
    elif edition() == "full":
        raise CertificateError("The full edition also needs your organisation's root CA certificate (the vault must trust "
                               "the certificate): add it under CA certificate.")
    else:
        checks.append(("Chain", "warn", "No root CA certificate given: PCs must already trust the issuing CA."))
    return prepared


def _verify_chain(prepared, host, now):
    try:
        from cryptography.x509.verification import PolicyBuilder, Store
    except ImportError:  # older cryptography: the server script checks the chain with openssl
        return
    try:
        verifier = (PolicyBuilder().store(Store(prepared.cas)).time(now.replace(tzinfo=None) if now.tzinfo else now)
                    .build_server_verifier(x509.DNSName(host)))
        verifier.verify(prepared.leaf, prepared.chain[1:])
    except Exception as exc:
        raise CertificateError(f"The certificate does not verify against the root CA given ({_short(exc)}).") from None


def _short(exc):
    text = re.sub(r"\s+", " ", str(exc)).strip()
    return text[:160] or exc.__class__.__name__


# --------------------------------------------------------------------------- handing over


def pending():
    """The waiting request: {"id", "mode", "since"} or None."""
    path = request_dir()
    if not (path.exists() or path.is_symlink()):
        return None
    result = {"id": "", "mode": "", "since": None}
    try:
        result["since"] = datetime.datetime.fromtimestamp(path.lstat().st_mtime, tz=datetime.timezone.utc)
        if path.is_dir() and not path.is_symlink():
            for line in (path / "request.txt").read_text(encoding="ascii", errors="replace").splitlines()[:10]:
                key, _, value = line.partition("=")
                if key in ("id", "mode"):
                    result[key] = value.strip()[:40]
    except OSError:
        pass
    return result


def _write_new(path, data, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _clean_user(user):
    name = getattr(user, "username", "") or ""
    return name if USERNAME_RE.match(name) else f"user-{getattr(user, 'pk', 0)}"


def submit(mode, user, prepared=None, confirm_plain_http=False):
    """Hand a change to the server. Returns the request id. Raises CertificateError."""
    if mode not in MODES:
        raise CertificateError("Unknown choice.")
    if mode == "http":
        if not plain_http_offered():
            raise CertificateError("Plain HTTP is not offered in the full edition: the vault and sign-on need HTTPS.")
        if not confirm_plain_http:
            raise CertificateError("Tick the box to confirm that nobody can intercept traffic on this network.")
    if mode == "organisation" and prepared is None:
        raise CertificateError("Upload the certificate first.")
    base = work_dir()
    base.mkdir(mode=0o750, parents=True, exist_ok=True)
    final = request_dir()
    if final.exists() or final.is_symlink():
        raise CertificateError("A certificate change is already waiting for the server. Wait for it, or cancel it.")
    request_id = secrets.token_hex(16)
    tmp = Path(tempfile.mkdtemp(prefix="request.", dir=base))
    try:
        if mode == "organisation":
            _write_new(tmp / "fullchain.pem", prepared.fullchain_pem(), 0o600)
            _write_new(tmp / "privkey.pem", prepared.key_pem(), 0o600)
            if prepared.cas:
                _write_new(tmp / "ca.pem", prepared.ca_pem(), 0o600)
        lines = [f"id={request_id}", f"mode={mode}", f"by={_clean_user(user)}"]
        if mode == "http":
            lines.append("confirm_plain_http=1")
        _write_new(tmp / "request.txt", ("\n".join(lines) + "\n").encode("ascii"), 0o600)
        if final.exists() or final.is_symlink():
            raise CertificateError("A certificate change is already waiting for the server.")
        os.rename(tmp, final)
    except BaseException:
        _remove_tree(tmp)
        raise
    return request_id


def _remove_tree(path):
    """Delete a request folder; the key file is overwritten first."""
    path = Path(path)
    if path.is_symlink():
        path.unlink(missing_ok=True)
        return
    key = path / "privkey.pem"
    try:
        if key.is_file() and not key.is_symlink():
            size = key.stat().st_size
            with open(key, "r+b") as handle:
                handle.write(b"\0" * size)
                handle.flush()
                os.fsync(handle.fileno())
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def cancel():
    """Withdraw the waiting request. Returns True when there was one."""
    path = request_dir()
    if not (path.exists() or path.is_symlink()):
        return False
    _remove_tree(path)
    return True


def clean_stale_parts():
    """Half-written request folders (request.*) left by an interrupted upload."""
    base = work_dir()
    try:
        entries = list(base.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith("request."):
            _remove_tree(entry)


# --------------------------------------------------------------------------- what is in use


def read_status():
    """status.txt from the server, as a dict of the known keys."""
    values = {}
    try:
        text = (public_dir() / "status.txt").read_text(encoding="utf-8", errors="replace")[:8192]
    except OSError:
        return values
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key in STATUS_KEYS:
            values[key] = value.strip()[:300]
    return values


def current_mode(status=None):
    status = read_status() if status is None else status
    mode = status.get("mode", "")
    return mode if mode in MODES else "builtin"


def root_info():
    cert = read_cert_file(public_dir() / "root.crt")
    return info(cert) if cert is not None else None


def root_pem():
    try:
        data = (public_dir() / "root.crt").read_bytes()[:MAX_FILE_BYTES]
    except OSError:
        return b""
    certs = load_certs(data)
    return certs[0].public_bytes(serialization.Encoding.PEM) if certs else b""


def in_use_info():
    cert = read_cert_file(public_dir() / "in-use.pem")
    return info(cert) if cert is not None else None


def expiry_state(cert_info, now=None):
    """("ok"|"warn"|"problem", plain words) for a certificate's expiry."""
    if cert_info is None:
        return "off", "Not known yet."
    now = now or timezone.now()
    days = cert_info.days_left(now)
    date = f"{cert_info.not_after:%Y-%m-%d}"
    if days <= 0:
        return "problem", f"Expired on {date}."
    if days <= PROBLEM_DAYS:
        return "problem", f"Expires in {max(1, int(days))} day{'s' if int(days) != 1 else ''}, on {date}."
    if days <= WARN_DAYS:
        return "warn", f"Expires in {int(days)} days, on {date}."
    return "ok", f"Valid until {date}."


def overview(now=None):
    """Everything the Certificate page and the Health card show."""
    now = now or timezone.now()
    status = read_status()
    mode = current_mode(status)
    in_use = in_use_info() if mode != "http" else None
    root = root_info()
    state, words = expiry_state(in_use, now) if mode != "http" else ("warn", "No certificate: traffic is not encrypted.")
    wait = pending()
    stale = bool(wait and wait.get("since") and (now - wait["since"]).total_seconds() > PENDING_STALE_MINUTES * 60)
    last = None
    if status.get("last_id"):
        last = {k[5:]: status.get(k, "") for k in ("last_id", "last_result", "last_mode", "last_by", "last_message", "last_time")}
        last["when"] = last["time"][:16].replace("T", " ")
        last["from_cli"] = last["id"] == "cli"
        last["asked"] = asked_words(last)
        last["seen"] = seen_event(last) if last.get("result") in ("refused", "failed") else None
    return {
        "mode": mode,
        "mode_name": MODE_NAMES[mode],
        "edition": edition(),
        "hosts": required_hosts(),
        "app_host": app_host(),
        "base_domain": base_domain(),
        "in_use": in_use,
        "root": root,
        "expiry_state": state,
        "expiry_words": words,
        "pending": wait,
        "pending_stale": stale,
        "last": last,
        "known": bool(status),
        "plain_http_offered": plain_http_offered(),
    }


def result_key(last):
    """What names one outcome of the server: its request id and time (a command-line run has the id "cli")."""
    return f"{last.get('id', '')} {last.get('time', '')}".strip()


def asked_words(last):
    """Where the change came from, in plain words."""
    by = last.get("by", "")
    if last.get("id") == "cli":
        return "asked on the server's command line" + (f" by {by}" if by else "")
    return "asked in Admin -> Certificate" + (f" by {by}" if by else "")


def seen_event(last):
    """The audit record of a Super Admin marking this refused or failed outcome as seen, or None."""
    from accounts.models import AuditEvent

    key = result_key(last)
    if not key or not last.get("time"):
        return None
    return (AuditEvent.objects.filter(action="certificate.seen", summary__contains=key)
            .select_related("actor").order_by("-created_at").first())


def _recent(stamp, now):
    """True when the UTC time stamp in status.txt is less than NOT_APPLIED_HOURS old (or unreadable)."""
    try:
        when = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return True
    return (now - when).total_seconds() < NOT_APPLIED_HOURS * 3600


def health(now=None):
    """The Health card: {"state", "title", "detail"}; reminders at 30 and 7 days before expiry."""
    now = now or timezone.now()
    data = overview(now)
    mode = data["mode"]
    if data["pending_stale"]:
        return {"state": "warn", "title": "Certificate change waiting",
                "detail": "A change made in Admin -> Certificate has not been applied by the server yet. "
                          "Ask whoever looks after the server to run: sudo scripts/apply-certificate.sh --from-app"}
    last = data["last"]
    if (last and last.get("result") in ("refused", "failed") and not data["pending"] and not last.get("seen")
            and _recent(last.get("time", ""), now)):
        return {"state": "warn", "title": "Certificate: last change not applied",
                "detail": f"{last.get('message', '')} ({last.get('when', '')} UTC, {last.get('asked', '')}). "
                          "The certificate in use did not change. Once you have read this, select Mark as seen "
                          "in Admin -> Certificate."}
    if mode == "http":
        return {"state": "warn", "title": "Certificate: none (plain HTTP)",
                "detail": "Chosen in Admin -> Certificate for a private network. Sign-ins travel unencrypted."}
    if not data["known"]:
        return {"state": "off", "title": "Certificate",
                "detail": "The server has not reported its certificate yet (scripts/apply-certificate.sh --publish)."}
    state, words = data["expiry_state"], data["expiry_words"]
    if mode == "organisation":
        title = "Certificate: organisation's"
        if state in ("warn", "problem"):
            words += " Get a new one and upload it in Admin -> Certificate."
    else:
        title = "Certificate: built-in"
        words = ("Server certificates renew by themselves. Root " + words[0].lower() + words[1:]) if words else words
        if state in ("warn", "problem"):
            words += " Plan a new root and its distribution to PCs."
    return {"state": state, "title": title, "detail": words}


# --------------------------------------------------------------------------- notes for people


def it_note(product_name="the training server"):
    """The one-page Group Policy note for IT (plain text)."""
    root = root_info()
    host = app_host() or "training.<domain>"
    lines = [
        f"Trusting {product_name} on every PC (built-in certificate)",
        "=" * 60,
        "",
        f"Server: https://{host}/",
        f"Root certificate: download it from Admin -> Certificate, or http://{host}/root-certificate.crt",
    ]
    if root:
        lines += [
            f"Root name: {root.subject}",
            f"Thumbprint (SHA-1): {root.sha1}",
            f"SHA-256: {root.sha256}",
            f"Valid until: {root.not_after:%Y-%m-%d}",
        ]
    lines += [
        "",
        "Check the thumbprint of the file before you import it.",
        "",
        "Group Policy (all Windows PCs of the domain)",
        "1. Open Group Policy Management; edit (or create and link) a policy for the PCs.",
        "2. Computer Configuration -> Policies -> Windows Settings -> Security Settings ->",
        "   Public Key Policies -> Trusted Root Certification Authorities.",
        "3. Right-click -> Import..., select the root certificate file, Next, Next, Finish.",
        "4. PCs pick it up at the next policy refresh (or run gpupdate /force).",
        "",
        "Firefox",
        "Firefox uses its own certificate store. Make it trust the Windows store by policy:",
        "- Group Policy with the Firefox templates: Computer Configuration -> Administrative",
        "  Templates -> Mozilla -> Firefox -> Certificates -> Use Certificates In Windows Store",
        "  (ImportEnterpriseRoots) = Enabled; or",
        "- policies.json in the Firefox distribution folder:",
        '  {"policies": {"Certificates": {"ImportEnterpriseRoots": true}}}',
        "  (the same as setting security.enterprise_roots.enabled to true in about:config).",
        "",
        "Edge and Chrome use the Windows store: nothing more to do.",
        "",
        "The root lasts 10 years and is kept across reinstalls, updates and restores of the",
        "server, so this is done once. Server certificates renew by themselves.",
    ]
    return "\n".join(lines) + "\n"
