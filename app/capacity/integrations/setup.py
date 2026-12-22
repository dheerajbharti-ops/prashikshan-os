"""One-time set-up of chat and the vault for the organisation (run by scripts/install.sh through
`manage.py setup_services`; safe to run again):

- chat: the organisation's team exists and is open to every chat account (only directory accounts
  exist), and the app's bot is a team administrator there;
- vault: the app's own vault account exists and owns the organisation's organisation.
"""
from org.models import SiteSettings

from .chat import ChatClient, ChatError
from .vault import VaultClient, VaultError


def setup_chat(client=None):
    client = client or ChatClient()
    if not client.configured:
        raise ChatError("The app has no chat token (CHAT_BOT_TOKEN in .env): run scripts/install.sh.")
    me = client.me()
    team = client._call("GET", f"/teams/name/{client.team_name}", missing_ok=True)
    if team is None:
        team = client.create_team(SiteSettings.get().product_name)
        done = f"Chat team '{client.team_name}' made."
    else:
        if not team.get("allow_open_invite") or team.get("type") != "O":
            client.patch_team(team["id"], team.get("display_name") or SiteSettings.get().product_name)
        done = f"Chat team '{client.team_name}' already there."
    client.ensure_team_member(team["id"], me["id"], roles="team_user team_admin")
    return done + " The app's bot administers it."


def setup_vault(admin_token, client=None):
    client = client or VaultClient()
    if not client.configured:
        raise VaultError("The app's vault account is not set (VAULT_SYNC_PASSWORD in .env): run scripts/install.sh.")
    made = ""
    try:
        client.login()
    except VaultError as exc:
        if "incorrect" not in str(exc).lower():
            raise
        if not admin_token:
            raise VaultError("The app's vault account does not exist yet and no admin token was given.") from exc
        client.register(admin_token)
        client.login()
        made = "The app's vault account was made. "
    org_id, _ = client.organisation()
    if org_id:
        return made + f"Vault organisation '{client.organisation_name(org_id)}' already there."
    name = SiteSettings.get().product_name
    org_id, _ = client.create_organisation(name)
    if not org_id:
        raise VaultError("The vault did not make the organisation.")
    return made + f"Vault organisation '{name}' made."
