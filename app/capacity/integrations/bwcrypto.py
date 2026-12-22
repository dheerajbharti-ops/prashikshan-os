"""The small part of the password vault's client-side encryption the app needs.

The vault (a Bitwarden-compatible server) never sees plain keys or collection names: clients
encrypt them. The app's own vault account (the organisation owner) therefore does what a
Bitwarden client does, with the `cryptography` package that is already installed:

    master key      PBKDF2-SHA256(password, salt = e-mail in lower case, iterations)
    sign-in hash    PBKDF2-SHA256(master key, salt = password, 1)
    stretched key   HKDF-Expand(master key, "enc") + HKDF-Expand(master key, "mac")
    "2." strings    AES-256-CBC with an HMAC-SHA256 over iv + data (type 2)
    "4." strings    RSA-2048 OAEP with SHA-1 (type 4), used to hand an organisation key to a member

Nothing here talks to the network.
"""
import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives import hashes, padding as sym_padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand

DEFAULT_ITERATIONS = 600_000


class CryptoError(Exception):
    """A value could not be decrypted or checked (wrong key or damaged data)."""


def b64(data):
    return base64.b64encode(data).decode("ascii")


def unb64(text):
    return base64.b64decode(text)


class SymmetricKey:
    """64 bytes: 32 to encrypt, 32 to sign."""

    def __init__(self, raw):
        if len(raw) != 64:
            raise CryptoError("A symmetric key has 64 bytes.")
        self.raw = raw
        self.enc, self.mac = raw[:32], raw[32:]

    @classmethod
    def generate(cls):
        return cls(os.urandom(64))


def master_key(password, email, iterations=DEFAULT_ITERATIONS):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), email.strip().lower().encode("utf-8"),
                               int(iterations), 32)


def password_hash(key, password):
    """What the client sends as its password: it never sends the password itself."""
    return b64(hashlib.pbkdf2_hmac("sha256", key, password.encode("utf-8"), 1, 32))


def stretch(key):
    enc = HKDFExpand(algorithm=hashes.SHA256(), length=32, info=b"enc").derive(key)
    mac = HKDFExpand(algorithm=hashes.SHA256(), length=32, info=b"mac").derive(key)
    return SymmetricKey(enc + mac)


def encrypt(key, data):
    """Type 2 string: "2." + iv | data | mac, each in base 64."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    iv = os.urandom(16)
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key.enc), modes.CBC(iv)).encryptor()
    body = encryptor.update(padded) + encryptor.finalize()
    mac = hmac.new(key.mac, iv + body, hashlib.sha256).digest()
    return f"2.{b64(iv)}|{b64(body)}|{b64(mac)}"


def decrypt(key, text):
    try:
        kind, rest = text.split(".", 1)
        iv, body, mac = (unb64(p) for p in rest.split("|"))
    except (AttributeError, ValueError) as exc:
        raise CryptoError("Not an encrypted value of type 2.") from exc
    if kind != "2":
        raise CryptoError("Only type 2 values are handled.")
    if not hmac.compare_digest(hmac.new(key.mac, iv + body, hashlib.sha256).digest(), mac):
        raise CryptoError("The value does not match its key.")
    decryptor = Cipher(algorithms.AES(key.enc), modes.CBC(iv)).decryptor()
    padded = decryptor.update(body) + decryptor.finalize()
    unpadder = sym_padding.PKCS7(128).unpadder()
    try:
        return unpadder.update(padded) + unpadder.finalize()
    except ValueError as exc:
        raise CryptoError("The value does not match its key.") from exc


def decrypt_text(key, text):
    return decrypt(key, text).decode("utf-8")


_OAEP_SHA1 = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA1()), algorithm=hashes.SHA1(), label=None)
_OAEP_SHA256 = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def new_key_pair():
    """(private key object, public key as base-64 DER, private key as PKCS#8 DER bytes)."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_der = private.public_key().public_bytes(serialization.Encoding.DER,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
    private_der = private.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption())
    return private, b64(public_der), private_der


def load_private_key(der):
    try:
        return serialization.load_der_private_key(der, password=None)
    except ValueError as exc:
        raise CryptoError("The private key could not be read.") from exc


def rsa_encrypt(public_key_b64, data):
    """Type 4 string, for a member's public key (base-64 DER as the vault hands it out)."""
    try:
        public = serialization.load_der_public_key(unb64(public_key_b64))
    except ValueError as exc:
        raise CryptoError("The public key could not be read.") from exc
    return "4." + b64(public.encrypt(data, _OAEP_SHA1))


def rsa_decrypt(private, text):
    try:
        kind, rest = text.split(".", 1)
        body = unb64(rest.split("|")[0])
    except (AttributeError, ValueError) as exc:
        raise CryptoError("Not an RSA-encrypted value.") from exc
    scheme = {"4": _OAEP_SHA1, "3": _OAEP_SHA256}.get(kind)
    if scheme is None:
        raise CryptoError("Only RSA values of type 3 and 4 are handled.")
    try:
        return private.decrypt(body, scheme)
    except ValueError as exc:
        raise CryptoError("The value does not match the private key.") from exc
