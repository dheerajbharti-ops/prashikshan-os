"""The addresses of the other systems, as people should see them.

Settings, Links holds what the Super Admin typed. Where a field is blank and its system is
part of this installation, the installer's own address is used instead, so the chat and vault
buttons work from the first day (full edition). The practice lab has no default.

    from config.links import effective_links, default_links
    effective_links(site)   # {"vault_url": ..., "chat_url": ..., "lab_url": ..., "sso_account_url": ...}
"""
from urllib.parse import urlencode

from django.conf import settings

from .features import enabled


def default_links():
    """{key: address} the installer gives for the systems switched on here."""
    found = {}
    if enabled("chat") and settings.CHAT_URL:
        found["chat_url"] = chat_team_url()
    if enabled("vault") and settings.VAULT_URL:
        found["vault_url"] = settings.VAULT_URL
    if enabled("sso") and getattr(settings, "OIDC_OP_BASE_URL", ""):
        found["sso_account_url"] = f"{settings.OIDC_OP_BASE_URL.rstrip('/')}/account/"
    return found


def chat_team_url():
    """Chat's sign-in page, asked to open the organisation's team afterwards: chat adds a directory
    account to that (open) team on arrival. Chat accepts only a full address to go back to."""
    if not settings.CHAT_URL:
        return ""
    if not settings.CHAT_TEAM:
        return settings.CHAT_URL
    team = f"{settings.CHAT_URL}/{settings.CHAT_TEAM}"
    return f"{settings.CHAT_URL}/login?{urlencode({'redirect_to': team})}"


def saved_links(site):
    return dict(site.links) if isinstance(site.links, dict) else {}


def effective_links(site):
    """Saved links, with the installer's address in each blank field it has one for."""
    links = saved_links(site)
    for key, url in default_links().items():
        if not str(links.get(key) or "").strip():
            links[key] = url
    return links
