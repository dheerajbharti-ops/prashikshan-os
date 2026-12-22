"""{% load directory_tags %}{% directory_health_card %}: the Health page's directory card
(nothing at all when single sign-on is off)."""
from django import template
from django.template.loader import render_to_string

from config.features import enabled

register = template.Library()


@register.simple_tag(takes_context=True)
def directory_health_card(context):
    if not enabled("sso"):
        return ""
    from directory.models import DirectorySignOn
    from directory.service import state_words

    obj = DirectorySignOn.get()
    word, pill = state_words(obj)
    request = context.get("request")
    return render_to_string("ops/directory_health_card.html",
                            {"obj": obj, "state_word": word, "state_pill": pill}, request=request)
