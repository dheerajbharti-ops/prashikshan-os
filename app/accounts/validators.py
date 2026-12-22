"""Password rules in plain words. The checks are the framework's own; only the wording and
one extra rule (not your user name or your own name) are ours. Everything works offline:
the common-password list is a file that ships inside the framework."""
from django.contrib.auth import password_validation as base
from django.core.exceptions import ValidationError


class LongEnoughValidator(base.MinimumLengthValidator):
    def get_error_message(self):
        return f"Use at least {self.min_length} characters. A few words run together work well."

    def get_help_text(self):
        return f"At least {self.min_length} characters."


class NotCommonValidator(base.CommonPasswordValidator):
    def get_error_message(self):
        return "That password is on the list of the most used passwords, so it is easy to guess. Choose another."

    def get_help_text(self):
        return "Not a commonly used password."


class NotOnlyDigitsValidator(base.NumericPasswordValidator):
    def get_error_message(self):
        return "Use letters as well as digits."

    def get_help_text(self):
        return "Not only digits."


class NotYourNameValidator(base.UserAttributeSimilarityValidator):
    """Not the user name, not built around it, and not close to the person's own name."""

    def __init__(self, user_attributes=("username", "display_name", "first_name", "last_name", "email"),
                 max_similarity=0.7):
        super().__init__(user_attributes=user_attributes, max_similarity=max_similarity)

    def validate(self, password, user=None):
        if user is None:
            return
        username = (getattr(user, "username", "") or "").strip().lower()
        if len(username) >= 3 and username in password.lower():
            raise ValidationError("Do not use your user name in your password.", code="password_is_username")
        try:
            super().validate(password, user)
        except ValidationError:
            raise ValidationError("That is too close to your own name or user name. Choose something else.",
                                  code="password_too_similar") from None

    def get_help_text(self):
        return "Not your user name or your own name."


def rules_line():
    """The rules as one sentence, for the hint under a new-password box."""
    from django.conf import settings

    return (f"At least {settings.PASSWORD_MIN_LENGTH} characters. Not your user name, not only digits and not a "
            "commonly used password.")
