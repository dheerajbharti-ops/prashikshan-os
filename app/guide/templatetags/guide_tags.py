from django import template
from django.urls import reverse

from guide import tours

register = template.Library()


@register.inclusion_tag("guide/_tour_offer.html", takes_context=True)
def tour_offer(context):
    """The "Show me around" dialog: once after each sign-in, until acknowledged."""
    request = context.get("request")
    user = getattr(request, "user", None)
    if request is None or user is None or not user.is_authenticated or not request.session.get("tour_offer"):
        return {"offer": None}
    offer = tours.offer_for(user)
    del request.session["tour_offer"]
    if not offer or not offer["steps"]:
        return {"offer": None}
    ack = reverse("guide:tour_ack")
    # The tick box says "understood" for the tour on offer only: a person with a second role
    # (supervisor, coordinator) is still offered that role's own tour once.
    flow = f"{ack}?flow={offer['audience']}"
    return {"offer": offer, "ack_all_url": flow, "ack_flow_url": flow}
