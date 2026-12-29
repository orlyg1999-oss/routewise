"""The surveyor screen stays usable with one hand and with assistive technology."""
import re
from pathlib import Path

FRONT = Path(__file__).resolve().parent.parent / "frontend"
HTML = (FRONT / "surveyor.html").read_text(encoding="utf-8")
JS = (FRONT / "surveyor.js").read_text(encoding="utf-8")


def _min_height(selector):
    rule = re.search(r"^  " + re.escape(selector) + r" \{([^}]*)\}", HTML, re.M).group(1)
    return int(re.search(r"min-height: (\d+)px", rule).group(1))


def test_marking_buttons_are_big_and_done_is_the_biggest():
    normal = int(re.search(r"\.btns button, \.btns a\.btn \{[^}]*?min-height: (\d+)px", HTML).group(1))
    assert normal >= 56 and _min_height(".btns .btn-done") > normal
    for selector in (".reasons button", ".tools button", ".tabs button", ".stop button"):
        assert _min_height(selector) >= 44, selector


def test_state_is_not_shown_by_color_alone():
    assert 'aria-pressed="true">רשימה' in HTML and 'setAttribute("aria-pressed"' in JS
    assert 'aria-expanded="${S.showReasons}"' in JS
    assert '"✓" : "✕"' in JS


def test_closed_stops_are_not_faded():  # opacity pushed their small text below readable contrast
    assert "opacity" not in HTML
