"""Talks to chat (Mattermost) on the internal network with the app's bot token.

The bot is made by scripts/install.sh. It is an ordinary account with team-administrator
rights in the organisation's team only: it creates each batch's private channel and adds the
people who have already signed in to chat. It cannot change chat's own settings.

Settings (full edition): CHAT_API_URL (internal address), CHAT_BOT_TOKEN (only in the
root-only .env) and CHAT_TEAM (the team's URL name).
"""
import requests
from django.conf import settings


class ChatError(Exception):
    """Something chat refused or could not do; the message is safe to show and log."""


class ChatClient:
    def __init__(self, base_url=None, token=None, team=None, session=None, timeout=10):
        self.base = (base_url or settings.CHAT_API_URL).rstrip("/")
        self.token = token if token is not None else settings.CHAT_BOT_TOKEN
        self.team_name = team or settings.CHAT_TEAM
        self.http = session or requests.Session()
        self.timeout = timeout

    @property
    def configured(self):
        return bool(self.base and self.token and self.team_name)

    def _call(self, method, path, json=None, ok=(200, 201), missing_ok=False, forbidden_ok=False):
        try:
            response = self.http.request(method, f"{self.base}/api/v4{path}", json=json, timeout=self.timeout,
                                         headers={"Authorization": f"Bearer {self.token}",
                                                  "X-Requested-With": "XMLHttpRequest"})
        except requests.RequestException as exc:
            raise ChatError("Chat does not answer on the internal network.") from exc
        if missing_ok and response.status_code == 404:
            return None
        if forbidden_ok and response.status_code == 403:
            return {"_forbidden": True}
        if response.status_code not in ok:
            try:
                message = response.json().get("message", "")
            except ValueError:
                message = ""
            if response.status_code == 401:
                message = "the app's chat token is not accepted (CHAT_BOT_TOKEN in .env)"
            raise ChatError(f"Chat answered {response.status_code}" + (f": {str(message)[:200]}" if message else "."))
        try:
            return response.json()
        except ValueError:
            return {}

    # --- team ---------------------------------------------------------------------------------

    def team(self):
        found = self._call("GET", f"/teams/name/{self.team_name}", missing_ok=True)
        if not found:
            raise ChatError(f"The chat team '{self.team_name}' does not exist. Run the installer again.")
        return found

    def me(self):
        return self._call("GET", "/users/me")

    def create_team(self, display_name):
        """Open team: anyone signed in to chat (only directory accounts can) may join it."""
        return self._call("POST", "/teams", json={"name": self.team_name, "display_name": display_name[:64],
                                                    "type": "O", "allow_open_invite": True})

    def patch_team(self, team_id, display_name):
        return self._call("PUT", f"/teams/{team_id}/patch", json={"display_name": display_name[:64],
                                                                   "allow_open_invite": True})

    def ensure_team_member(self, team_id, user_id, roles=None):
        member = self._call("GET", f"/teams/{team_id}/members/{user_id}", missing_ok=True)
        if not member or member.get("delete_at"):
            self._call("POST", f"/teams/{team_id}/members", json={"team_id": team_id, "user_id": user_id})
        if roles:
            self._call("PUT", f"/teams/{team_id}/members/{user_id}/roles", json={"roles": roles})

    # --- channels -----------------------------------------------------------------------------

    def channel_by_id(self, channel_id):
        return self._call("GET", f"/channels/{channel_id}", missing_ok=True)

    def channel_by_name(self, team_id, name):
        """The channel of that name, None when there is none, or {"_forbidden": True} when one exists
        that the app may not see (someone else's private channel)."""
        return self._call("GET", f"/teams/{team_id}/channels/name/{name}?include_deleted=true", missing_ok=True,
                          forbidden_ok=True)

    def create_private_channel(self, team_id, name, display_name, purpose=""):
        return self._call("POST", "/channels", json={"team_id": team_id, "name": name,
                                                     "display_name": display_name[:64], "type": "P",
                                                     "purpose": purpose[:250]})

    def restore_channel(self, channel_id):
        return self._call("POST", f"/channels/{channel_id}/restore")

    def channel_members(self, channel_id):
        """{user id: member} of the channel; each member says whether it is a channel admin
        (`scheme_admin`)."""
        found, page = {}, 0
        while True:
            batch = self._call("GET", f"/channels/{channel_id}/members?page={page}&per_page=200") or []
            found.update({m.get("user_id"): m for m in batch})
            if len(batch) < 200:
                return found
            page += 1

    def channel_member_ids(self, channel_id):
        return set(self.channel_members(channel_id))

    def set_channel_admin(self, channel_id, user_id, admin):
        """Make a member a channel administrator, or an ordinary member again."""
        self._call("PUT", f"/channels/{channel_id}/members/{user_id}/schemeRoles",
                   json={"scheme_admin": bool(admin), "scheme_user": True})

    def add_to_channel(self, channel_id, user_id):
        self._call("POST", f"/channels/{channel_id}/members", json={"user_id": user_id})

    def remove_from_channel(self, channel_id, user_id):
        self._call("DELETE", f"/channels/{channel_id}/members/{user_id}", missing_ok=True)

    def post(self, channel_id, message):
        self._call("POST", "/posts", json={"channel_id": channel_id, "message": message[:4000]})

    # --- people -------------------------------------------------------------------------------

    def users_by_username(self, usernames):
        """{lower-case username: user} for those who have a chat account (signed in once)."""
        names = sorted({u.strip().lower() for u in usernames if u and u.strip()})
        if not names:
            return {}
        found = self._call("POST", "/users/usernames", json=names) or []
        return {u["username"].lower(): u for u in found if not u.get("delete_at")}
