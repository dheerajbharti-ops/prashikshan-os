# Run by scripts/install.sh (full edition) inside the app container, through "manage.py shell",
# with two values in the environment of that one command:
#   CHAT_SETUP_TOKEN  a token of chat's first administrator, made for this step and revoked by the
#                     installer straight after
#   CHAT_BOT_USER     the app's bot account (training-app)
# It makes sure the organisation's team exists and is open to every chat account, and that the bot is
# a team administrator there. That is all the bot needs to make each batch's private channel and add
# its people, so the bot never holds chat's System Admin role. Safe to run again.
import os
import sys

from capacity.integrations.chat import ChatClient, ChatError
from org.models import SiteSettings

admin = ChatClient(token=os.environ.get("CHAT_SETUP_TOKEN", ""))
bot_name = os.environ.get("CHAT_BOT_USER", "training-app")
try:
    if not admin.configured:
        raise ChatError("no chat address or token")
    team = admin._call("GET", f"/teams/name/{admin.team_name}", missing_ok=True)
    if team is None:
        team = admin.create_team(SiteSettings.get().product_name)
        print(f"chat: team '{admin.team_name}' made")
    elif team.get("delete_at"):
        admin._call("POST", f"/teams/{team['id']}/restore")
        print(f"chat: team '{admin.team_name}' restored")
    if not team.get("allow_open_invite") or team.get("type") != "O":
        admin.patch_team(team["id"], team.get("display_name") or SiteSettings.get().product_name)
    bot = admin._call("GET", f"/users/username/{bot_name}")
    admin.ensure_team_member(team["id"], bot["id"], roles="team_user team_admin")
    print(f"chat: {bot_name} is a team administrator of '{admin.team_name}' (no System Admin role)")
except (ChatError, KeyError, TypeError) as exc:
    print(f"chat: team set-up did not finish: {exc}", file=sys.stderr)
    sys.exit(1)
