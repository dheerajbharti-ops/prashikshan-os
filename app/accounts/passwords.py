"""Temporary passwords and first sign-in slips.

A temporary password is made with `secrets`, kept only as a hash, and handed back to the
caller exactly once so the page that issued it can show it. It is never written to a log,
the audit trail, the session or a file. The person must replace it at first sign-in.

    slip = issue_temporary_password(person, actor, request, reason="reset")
    slip.password        # show once, then let go
"""
import secrets
from dataclasses import dataclass

from django.db import transaction

from .audit import audit
from .models import PasswordRequest, User

# Easy to read from paper and to type: no 0/o, 1/l/i, and no capitals.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
GROUPS, GROUP_SIZE = 4, 4


def temporary_password():
    """Four groups of four, for example kq7m-x2rp-9bth-w4cd (about 79 bits)."""
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(GROUP_SIZE)) for _ in range(GROUPS))


@dataclass(frozen=True)
class Slip:
    """What goes on one first sign-in slip. Lives only for the response that shows it."""

    name: str
    username: str
    password: str
    # The person's level of access, for the role marker on the slip.
    tier: str = ""
    is_supervisor: bool = False
    is_coordinator: bool = False
    # A person who signs in with their organisation account: no password, a different address.
    directory: bool = False

    def __repr__(self):  # never let a password reach a log through a stray repr
        return f"Slip(username={self.username!r})"


REASONS = {
    "create": "Account created with a temporary password",
    "first": "First temporary password issued",
    "reset": "Password reset: new temporary password issued",
    "request": "Password reset after a request: new temporary password issued",
    "console": "Password reset from the server console",
}


def can_have_password(person):
    return person.source == User.Source.LOCAL


@transaction.atomic
def issue_temporary_password(person, actor=None, request=None, reason="reset"):
    """Give a local account a new temporary password and return the Slip (the only copy).
    The old password stops working, a lock is lifted, and open reset requests are closed."""
    if not can_have_password(person):
        raise ValueError("Only an account with a password kept here can be given one.")
    password = temporary_password()
    person.set_password(password)
    person.must_change_password = True
    person.failed_logins, person.locked_until = 0, None
    person.save(update_fields=["password", "must_change_password", "failed_logins", "locked_until", "updated_at"])
    PasswordRequest.close_for(person, actor)
    if reason != "create":  # creating the account is audited by the caller
        audit(actor, "user.password_reset", person, request=request,
              summary=f"{REASONS.get(reason, REASONS['reset'])}: {person.username}"[:255])
    return Slip(name=person.name, username=person.username, password=password, tier=person.tier or "",
                is_supervisor=person.is_supervisor, is_coordinator=person.is_coordinator)


def directory_slip(person):
    """A slip for someone who signs in with their organisation account: no password at all."""
    return Slip(name=person.name, username=person.username, password="", tier=person.tier or "",
                is_supervisor=person.is_supervisor, is_coordinator=person.is_coordinator, directory=True)


def waiting_for_first_password(queryset=None):
    """Active local accounts that nobody can sign in to yet (made by an import, for example)."""
    people = User.objects.all() if queryset is None else queryset
    return people.filter(source=User.Source.LOCAL, is_active=True, password__startswith="!")

