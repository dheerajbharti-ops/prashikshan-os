"""{% feature "chat" %}...{% endfeature %}: the part between shows only when the feature is on.
{% feature "!sso" %} shows only when it is off. {% else %} is allowed."""
from django import template

from config.features import shown

register = template.Library()


class FeatureNode(template.Node):
    def __init__(self, tag, inside, otherwise):
        self.tag, self.inside, self.otherwise = tag, inside, otherwise

    def render(self, context):
        tag = self.tag.resolve(context)
        return (self.inside if shown(str(tag)) else self.otherwise).render(context)


@register.tag
def feature(parser, token):
    bits = token.split_contents()
    if len(bits) != 2:
        raise template.TemplateSyntaxError('Use {% feature "name" %} ... {% endfeature %}')
    inside = parser.parse(("else", "endfeature"))
    otherwise = template.NodeList()
    if parser.next_token().contents == "else":
        otherwise = parser.parse(("endfeature",))
        parser.delete_first_token()
    return FeatureNode(parser.compile_filter(bits[1]), inside, otherwise)
