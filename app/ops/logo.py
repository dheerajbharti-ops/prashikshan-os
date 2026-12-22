"""Logo checks: PNG or SVG, at most 512 KB, and an SVG must be inert.

One SVG check is used by both the logo upload and the data pack.
It is an allow-list: the file is parsed as XML and every element and attribute must be a
plain drawing one. Anything else (scripts in any namespace, event handlers, style sheets,
embedded pages, pictures, links, animation, entities) is refused."""
import re
import xml.etree.ElementTree as ET

from django.conf import settings
from django.core.exceptions import ValidationError

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"

SVG_ELEMENTS = {
    "svg", "g", "defs", "title", "desc", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "text", "tspan", "linearGradient", "radialGradient", "stop", "clipPath", "mask", "symbol", "use",
}
SVG_ATTRIBUTES = {
    "id", "class", "version", "viewBox", "preserveAspectRatio", "width", "height", "x", "y", "x1", "y1", "x2", "y2",
    "cx", "cy", "r", "rx", "ry", "fx", "fy", "fr", "d", "points", "pathLength", "transform", "offset",
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin",
    "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset", "stroke-opacity", "opacity",
    "stop-color", "stop-opacity", "gradientUnits", "gradientTransform", "spreadMethod",
    "clip-path", "clip-rule", "clipPathUnits", "mask", "maskUnits", "maskContentUnits", "color", "display",
    "visibility", "vector-effect", "shape-rendering", "font-family", "font-size", "font-weight", "font-style",
    "text-anchor", "dominant-baseline", "letter-spacing", "word-spacing", "dx", "dy", "rotate", "textLength",
    "role", "focusable", "href",
}
_BAD_VALUE = re.compile(r"url\(\s*['\"]?\s*(?!#)|javascript:|data:|@import|expression\(", re.I)
REFUSED = ("This SVG contains scripts, links or embedded content, which are not allowed. "
           "Export it as a plain SVG with shapes only, or use a PNG.")


def svg_problem(data):
    """None when `data` is a plain drawing, otherwise a plain-words reason."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "This SVG file cannot be read. Save it again as plain SVG."
    if "<svg" not in text.lower():
        return "This file is not an SVG picture."
    if re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
        return REFUSED
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return "This SVG file cannot be read. Save it again as plain SVG."
    if root.tag != f"{{{SVG_NS}}}svg":
        return "This file is not an SVG picture (the svg namespace is missing)."
    for element in root.iter():
        if not isinstance(element.tag, str) or not element.tag.startswith(f"{{{SVG_NS}}}"):
            return REFUSED
        if element.tag[len(SVG_NS) + 2:] not in SVG_ELEMENTS:
            return REFUSED
        for name, value in element.attrib.items():
            if name.startswith("{"):
                ns, local = name[1:].split("}", 1)
                if not ((ns == XLINK_NS and local == "href") or (ns == XML_NS and local == "space")):
                    return REFUSED
                name = local
            elif name not in SVG_ATTRIBUTES and not name.startswith("aria-"):
                return REFUSED
            if name == "href" and not value.strip().startswith("#"):
                return REFUSED
            if _BAD_VALUE.search(value):
                return REFUSED
    return None


def check_logo(upload):
    """Return ("logo.png" | "logo.svg", bytes) or raise ValidationError in plain words."""
    limit = getattr(settings, "LOGO_MAX_BYTES", 512 * 1024)
    if upload.size > limit:
        raise ValidationError("This picture is larger than 512 KB. Use a smaller PNG or SVG file.")
    data = upload.read(limit + 1)
    if len(data) > limit:
        raise ValidationError("This picture is larger than 512 KB. Use a smaller PNG or SVG file.")
    name = (upload.name or "").lower()
    if name.endswith(".png"):
        if not data.startswith(PNG_MAGIC):
            raise ValidationError("This file is named .png but is not a PNG picture.")
        return "logo.png", data
    if name.endswith(".svg"):
        problem = svg_problem(data)
        if problem:
            raise ValidationError(problem)
        return "logo.svg", data
    raise ValidationError("The logo must be a PNG or SVG file.")
