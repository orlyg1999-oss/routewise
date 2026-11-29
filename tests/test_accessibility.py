"""The accessibility menu and statement are present on every page and stay in sync."""
import os
import re

STATIC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
PAGES = ["index.html", "manager.html", "surveyor.html", "accessibility.html"]
MODES = ["contrast", "links", "readable", "nomotion"]


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


def test_every_page_loads_menu_and_is_hebrew_rtl():
    for page in PAGES:
        html = read(page)
        assert '<html lang="he" dir="rtl">' in html, page
        assert '<script src="a11y.js"></script>' in html, page
        assert re.search(r"<title>.+</title>", html), page


def test_every_page_links_to_statement():
    for page in ["index.html", "manager.html", "surveyor.html"]:
        assert 'href="accessibility.html"' in read(page), page
    assert 'href="accessibility.html"' in read("a11y.js")  # also inside the menu itself


def test_each_menu_option_has_styles():
    js, css = read("a11y.js"), read("style.css")
    for mode in MODES:
        assert f'"{mode}"' in js, mode
        assert f"html.a11y-{mode}" in css, mode


def test_text_size_scales_all_fixed_font_sizes():
    for name in ["style.css", "surveyor.html", "index.html", "accessibility.html"]:
        fixed = re.findall(r"font-size:\s*[0-9.]+px", read(name))
        assert not fixed, f"{name} has font sizes that ignore the text-size setting: {fixed}"


def test_menu_is_operable_by_assistive_tech():
    js = read("a11y.js")
    for attr in ["aria-expanded", "aria-controls", "aria-pressed", 'role="dialog"', "Escape"]:
        assert attr in js, attr


def test_statement_describes_every_option_and_contact():
    html = read("accessibility.html")
    for text in ["גודל טקסט", "ניגודיות גבוהה", "הדגשת קישורים", "גופן קריא", "עצירת אנימציות",
                 "ת\"י 5568", "מגבלות ידועות", "רכז/ת נגישות"]:
        assert text in html, text
