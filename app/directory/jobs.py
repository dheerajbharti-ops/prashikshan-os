"""The nightly membership refresh. `run_daily` calls `nightly_sync()` every time it runs (the
job runner starts it every hour); it does the work once a night, between 01:00 and 05:00 site
time, or at once when the last refresh is more than two days old."""
import datetime

from django.utils import timezone

from config.features import enabled

NIGHT = range(1, 5)


def is_due(obj, now=None):
    now = timezone.localtime(now or timezone.now())
    last = obj.last_sync_at
    if last is None:
        return now.hour in NIGHT
    if now - last > datetime.timedelta(days=2):
        return True
    return now.hour in NIGHT and now - last > datetime.timedelta(hours=20)


def nightly_sync(out=None, now=None):
    """Returns the outcome message, or "" when nothing was due."""
    if not enabled("sso"):
        return ""
    from .models import DirectorySignOn
    from .service import server, sync_now
    from .signon_server import SignOnServerError

    obj = DirectorySignOn.get()
    if obj.state == DirectorySignOn.State.OFF or not is_due(obj, now):
        return ""
    client = server()
    if not client.configured:
        return ""
    try:
        outcome = sync_now(client, obj, None, None, how="Nightly")
        message = outcome.message
    except SignOnServerError as exc:  # recorded by sync_now where possible
        message = f"Directory sync did not complete: {exc}"
    if out is not None:
        out.write(f"Directory: {message}")
    return message
