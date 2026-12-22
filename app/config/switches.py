"""The "Show detail" switch of a screen (Home, Capacity, Assignments).

A screen is plain by default; `?detail=1` shows its charts and dense detail and `?detail=0`
hides them again. The choice is kept in the session under the screen's own key, so it stays
as it was when the person comes back. Any other value leaves the switch as it was.
The switch itself is `templates/partials/detail_switch.html` (a GET form, no script).
"""

PARAM = "detail"


def detail_switch(request, key):
    """True when this person has the screen's detail switched on. `key` names the screen."""
    session_key = f"{key}_detail"
    value = request.GET.get(PARAM)
    if value in ("0", "1"):
        request.session[session_key] = value == "1"
    return bool(request.session.get(session_key, False))
