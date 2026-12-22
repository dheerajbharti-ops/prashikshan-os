"""Feature switches: one codebase, two editions.

`EDITION=standalone` (the default) is just the app: people and passwords are managed here.
`EDITION=full` adds single sign-on with group mapping, chat and the password vault.
Each feature can also be set on its own with `FEATURE_SSO`, `FEATURE_CHAT`, `FEATURE_VAULT`.

    from config.features import enabled, feature_required
    if enabled("chat"): ...
    @feature_required("sso")            # the view answers 404 when the feature is off
    {% load feature_tags %}{% feature "vault" %}...{% endfeature %}

Stored text (help topics, tour steps, questions, help blocks) carries an optional tag:
"" always, "chat" only with chat, "!sso" only without single sign-on. `shown(tag)` decides.
"""
from functools import wraps

from django.conf import settings
from django.http import Http404

FEATURES = ("sso", "chat", "vault")
TAGS = [""] + [f"{mark}{name}" for name in FEATURES for mark in ("", "!")]


def enabled(name):
    if name not in FEATURES:
        raise ValueError(f"Unknown feature: {name}")
    return bool(settings.FEATURES.get(name))


def shown(tag):
    """True when something tagged like this belongs on screen in this installation.
    An unknown tag hides the item: text for a feature this build does not know is never shown."""
    tag = (tag or "").strip()
    if not tag:
        return True
    wanted = not tag.startswith("!")
    name = tag.lstrip("!")
    if name not in FEATURES:
        return False
    return enabled(name) == wanted


def flags():
    """{"sso": bool, "chat": bool, "vault": bool} for templates."""
    return {name: enabled(name) for name in FEATURES}


def edition():
    return settings.EDITION


def feature_required(name):
    """View decorator: the page does not exist when its feature is switched off."""
    if name not in FEATURES:
        raise ValueError(f"Unknown feature: {name}")

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not enabled(name):
                raise Http404
            return view(request, *args, **kwargs)

        return wrapped

    return decorator
