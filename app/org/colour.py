"""Accent colours and the contrast arithmetic behind them (WCAG 2.1).

Standard library only, so the design checker can read the same list of accents.
An accent is one colour for light mode and one for dark mode, each with the colour of the
text that sits on it (the primary button). Every accent offered here passes 4.5:1 for accent
text on every surface and for button text on the accent, in all six theme and mode
combinations; a custom colour is accepted only when it does the same.
"""
import re
from functools import lru_cache

# (key, name, light, text on light, dark, text on dark)
ACCENTS = (
    ("indigo", "Indigo", "#4A3FD6", "#FFFFFF", "#A9A6FF", "#100C3A"),
    ("blue", "Blue", "#1F55B8", "#FFFFFF", "#8DB3F2", "#0B1A33"),
    ("teal", "Teal", "#0B6670", "#FFFFFF", "#6CCAD2", "#05272B"),
    ("green", "Green", "#22683C", "#FFFFFF", "#82CF9C", "#0B2615"),
    ("brass", "Brass", "#76540F", "#FFFFFF", "#D9B25F", "#1E1608"),
    ("red", "Red", "#A82A22", "#FFFFFF", "#F59A90", "#2E0A07"),
    ("plum", "Plum", "#86307A", "#FFFFFF", "#E39AD6", "#2A0A25"),
    ("graphite", "Graphite", "#3D4552", "#FFFFFF", "#B8C2D0", "#14181F"),
)
ACCENT_KEYS = tuple(a[0] for a in ACCENTS)
TEXT_MIN = 4.5
DARK_INK = "#111114"
LIGHT_INK = "#FFFFFF"
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def accent(key):
    """{"key", "name", "light", "light_ink", "dark", "dark_ink"} or None."""
    for row in ACCENTS:
        if row[0] == key:
            return dict(zip(("key", "name", "light", "light_ink", "dark", "dark_ink"), row))
    return None


# --------------------------------------------------------------------------- arithmetic


def rgba(value):
    value = value.strip()
    m = re.fullmatch(r"var\(--[\w-]+,\s*(.+)\)", value)
    if m:
        value = m.group(1).strip()
    if value == "transparent":
        return (0, 0, 0, 0.0)
    if value.startswith("#"):
        h = value[1:]
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
    m = re.fullmatch(r"rgba?\(([^)]+)\)", value)
    if m:
        parts = [float(p) for p in re.split(r"[,\s/]+", m.group(1).strip()) if p]
        return (parts[0], parts[1], parts[2], parts[3] if len(parts) > 3 else 1.0)
    raise ValueError(value)


def to_hex(c):
    return "#" + "".join(f"{max(0, min(255, round(v))):02X}" for v in c[:3])


def over(top, under):
    """`top` (may be translucent) laid over the opaque colour `under`."""
    a = top[3]
    return tuple(top[i] * a + under[i] * (1 - a) for i in range(3)) + (1.0,)


def mix(a, b, share):
    """color-mix(in srgb, a share%, b)"""
    return tuple(a[i] * share + b[i] * (1 - share) for i in range(3)) + (1.0,)


def luminance(c):
    def lin(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2])


def ratio(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# --------------------------------------------------------------------------- themes


def parse_tokens(css):
    """{(theme, mode): {token: value}} from the `/* @theme <name> <mode> */` blocks of tokens.css;
    a dark block inherits its theme's light block."""
    blocks = {}
    for m in re.finditer(r"/\* @theme (\w+) (\w+) \*/[^{]*\{(.*?)\n\}", css, re.S):
        theme, mode, body = m.groups()
        blocks[(theme, mode)] = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", body))
    out = {}
    for (theme, mode), tokens in blocks.items():
        merged = dict(blocks.get((theme, "light"), {}))
        merged.update(tokens)
        out[(theme, mode)] = merged
    return out


def surfaces(tokens):
    """The colours an accent is measured against, from one theme/mode block."""
    c = {}
    for name, value in tokens.items():
        try:
            c[name[2:]] = rgba(value)
        except ValueError:
            pass
    return c


def accent_pairs(c):
    """(foreground, background, what) for every pair that involves the accent, in the same
    terms as the design checker: accent text, focus ring and the primary button."""
    found = []
    for bg in ("bg", "bg-sunk", "surface", "surface-2"):
        found.append(("accent", c[bg], "text", f"accent text on {bg}"))
    found.append(("accent", mix(c["accent"], c["surface"], 0.14), "text", "accent text on its soft tint"))
    for under in ("bg", "bg-sunk", "surface", "surface-2"):
        found.append(("accent", over(c["glass-chrome"], c[under]), "text", f"accent text on the top bar over {under}"))
    for under in ("bg", "surface", "surface-2"):
        found.append(("accent", over(c["glass-sheet"], c[under]), "text", f"accent text in a dialog over {under}"))
    found.append(("accent-ink", c["accent"], "button", "button text on the accent"))
    found.append(("accent-ink", mix(c["accent"], c["ink"], 0.84), "button", "button text on the accent, hover"))
    return found


def measure(tokens, colour, ink):
    """{"text": lowest ratio, "button": lowest ratio, "failures": [what, ...]} for one theme/mode."""
    c = surfaces(tokens)
    c["accent"], c["accent-ink"] = rgba(colour), rgba(ink)
    lowest = {"text": 99.0, "button": 99.0}
    failures = []
    for fg, bg, kind, what in accent_pairs(c):
        got = ratio(c[fg], bg)
        lowest[kind] = min(lowest[kind], got)
        if got < TEXT_MIN:
            failures.append(f"{what}: {got:.2f}")
    return {"text": lowest["text"], "button": lowest["button"], "failures": failures}


def best_ink(colour, mode):
    """White text on a light-mode accent, near-black on a dark-mode one, unless the other reads better."""
    first, second = (LIGHT_INK, DARK_INK) if mode == "light" else (DARK_INK, LIGHT_INK)
    c = rgba(colour)
    return first if ratio(rgba(first), c) >= ratio(rgba(second), c) else second


def check_mode(themes, mode, colour, ink):
    """The lowest text and button ratios of one colour across the themes in one mode, and any failures."""
    worst = {"text": 99.0, "button": 99.0, "failures": []}
    for (theme, block_mode), tokens in sorted(themes.items()):
        if block_mode != mode:
            continue
        got = measure(tokens, colour, ink)
        worst["text"] = min(worst["text"], got["text"])
        worst["button"] = min(worst["button"], got["button"])
        worst["failures"] += [f"{theme}: {f}" for f in got["failures"]]
    worst["text"], worst["button"] = round(worst["text"], 2), round(worst["button"], 2)
    return worst


def check_pair(themes, light, light_ink, dark, dark_ink):
    """Measure an accent in every theme. Returns {"ok", "light": {...}, "dark": {...}} where each
    mode has the lowest text and button ratios across the themes and any failures."""
    result = {"light": check_mode(themes, "light", light, light_ink),
              "dark": check_mode(themes, "dark", dark, dark_ink)}
    result["ok"] = not (result["light"]["failures"] or result["dark"]["failures"])
    return result


def derive_dark(light, themes):
    """A dark-mode partner for a custom light colour: the same hue lifted toward white until
    it reads on every dark surface. None when no step passes."""
    base = rgba(light)
    white = (255, 255, 255, 1.0)
    for step in range(0, 101, 4):
        candidate = to_hex(mix(white, base, step / 100))
        if not check_mode(themes, "dark", candidate, best_ink(candidate, "dark"))["failures"]:
            return candidate
    return None


@lru_cache(maxsize=4)
def _themes_from(path, stamp):
    with open(path, encoding="utf-8") as fh:
        return parse_tokens(fh.read())


def themes_from_file(path):
    """Theme blocks of a tokens.css, re-read when the file changes."""
    import os

    return _themes_from(str(path), os.path.getmtime(path))
