"""The base design ("Jerusalem stone"): text stays readable on every background, in the regular colors and in high
contrast, and the screens take their colors from style.css instead of writing their own."""
import re
from pathlib import Path

import pytest

FRONT = Path(__file__).resolve().parent.parent / "frontend"
PAGES = ("index.html", "login.html", "manager.html", "surveyor.html", "accessibility.html")


def tokens(selector):
    css = re.sub(r"/\*.*?\*/", "", (FRONT / "style.css").read_text(encoding="utf-8"), flags=re.S)
    block = re.search(re.escape(selector) + r"\s*\{(.*?)\n\}", css, re.S).group(1)
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;", block))


REGULAR = tokens(":root")
HIGH = {**REGULAR, **tokens("html.high-contrast")}


def contrast(a, b):
    def light(c):
        parts = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b_ = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b_
    hi, lo = sorted((light(a), light(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# (text, background) pairs the screens really use
ON_SURFACES = [(t, s) for t in ("ink", "muted", "brand", "ok", "warn", "bad", "next") for s in ("card", "soft", "bg")]
CHIPS = [("ok", "ok-bg"), ("warn", "warn-bg"), ("bad", "bad-bg"), ("brand", "info-bg")]
WHITE_ON = ("brand", "ok", "next", "pending", "ink", "bad")      # buttons, map numbers, messages


@pytest.mark.parametrize("name,colors,least", [("regular", REGULAR, 4.5), ("high contrast", HIGH, 7)])
def test_text_is_readable_on_every_background(name, colors, least):
    pairs = [(t, s, contrast(colors[t], colors[s])) for t, s in ON_SURFACES + CHIPS]
    pairs += [("white", s, contrast("#ffffff", colors[s])) for s in WHITE_ON]
    weak = [f"{t} on {s}: {c:.2f}" for t, s, c in pairs if c < least]
    assert weak == [], f"{name}: below {least}:1"


def test_edges_of_fields_and_buttons_can_be_seen():
    for colors in (REGULAR, HIGH):
        assert contrast(colors["line-strong"], colors["card"]) >= 3      # WCAG 1.4.11


def test_the_maps_use_the_colors_of_the_design():
    for name in ("manager.js", "surveyor.js"):
        js = (FRONT / name).read_text(encoding="utf-8")
        assert "cssColor(" in js
        assert set(re.findall(r"#[0-9a-fA-F]{6}\b", js)) == set(), name


@pytest.mark.parametrize("page", PAGES)
def test_fonts_never_hold_back_a_page_on_weak_reception(page):
    """The web font loads in the background; until it arrives (or without it) the phone's own font is used."""
    html = (FRONT / page).read_text(encoding="utf-8")
    links = re.findall(r"<link[^>]*fonts\.googleapis\.com[^>]*>", html)
    assert len(links) == 1 and 'media="print"' in links[0] and "display=swap" in links[0]
    assert REGULAR and '"Segoe UI", Arial, sans-serif' in (FRONT / "style.css").read_text(encoding="utf-8")


def test_the_greenery_is_decoration_only():
    """The plants never catch a tap, are off in high contrast, and hold nothing but shapes."""
    css, login = ((FRONT / f).read_text(encoding="utf-8") for f in ("style.css", "login.html"))
    for text, image, rule in ((css, "vine-top.svg", "header.top::before"), (login, "vine-gate.svg", ".login::after")):
        block = text[text.index(rule + " {"):]
        block = block[:block.index("}")]
        assert image in block and "pointer-events: none" in block
        assert f"html.high-contrast {rule} {{ display: none; }}" in text
        svg = (FRONT / image).read_text(encoding="utf-8")
        assert set(re.findall(r"<([a-z]+)", svg)) <= {"svg", "g", "path"}
