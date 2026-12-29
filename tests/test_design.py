"""The shared colors stay readable: WCAG AA contrast in the normal palette, AAA for text in high contrast."""
import re
from pathlib import Path

CSS = (Path(__file__).resolve().parent.parent / "frontend" / "style.css").read_text(encoding="utf-8")


def _palette(selector):
    block = CSS[CSS.index(selector + " {"):]
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", block[:block.index("}")]))


def _contrast(a, b):
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


NORMAL = _palette(":root")
HIGH = {**NORMAL, **_palette("html.high-contrast")}


def test_text_and_filled_buttons_are_readable():
    for p, need in ((NORMAL, 4.5), (HIGH, 7)):
        for text in ("ink", "muted", "brand"):
            for back in ("bg", "card", "soft"):
                assert _contrast(p[text], p[back]) >= need, (text, back)
        for name in ("ok", "warn", "bad"):
            assert _contrast(p[name], p[name + "-bg"]) >= need, name
        assert _contrast(p["brand"], p["info-bg"]) >= need
        for fill in ("brand", "brand-dark", "ok", "bad", "next", "pending"):  # white text on them, or they on white
            assert _contrast(p[fill], "#ffffff") >= need, fill


def test_borders_of_controls_are_visible():
    assert _contrast(NORMAL["control"], "#ffffff") >= 3
