"""Printable route for the surveyor (backup when there is no reception): the page wiring, the print
layout rules, and the sheet itself. The sheet builder is plain JS, so it is run with Node when available."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from tests.auth_helpers import as_manager  # noqa: E402

from app import geocode  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_synthetic import main as make_file  # noqa: E402

geocode.geocode = lambda a: None

FRONT = Path(__file__).resolve().parent.parent / "frontend"
node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")


def read(name):
    return (FRONT / name).read_text(encoding="utf-8")


def build_sheet(route, meta=None):
    """Run print-route.js in Node and return the sheet's HTML."""
    code = ("const {buildPrintSheet}=require(process.argv[1]);const d=JSON.parse(process.argv[2]);"
            "if(d.meta&&d.meta.date)d.meta.date=new Date(d.meta.date);"
            "process.stdout.write(buildPrintSheet(d.route,d.meta||{}));")
    out = subprocess.run(["node", "-e", code, str(FRONT / "print-route.js"),
                          json.dumps({"route": route, "meta": meta or {}})],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return out.stdout


def stop(seq, address, ext_id="1001", use="מגורים", status="pending", **kw):
    return {"property_id": seq, "seq": seq, "status": status, "reason": None, "updated_at": None,
            "address": address, "ext_id": ext_id, "info": {"שימוש רשום": use}, **kw}


# ---- page wiring and print layout (static) ----

def test_surveyor_page_has_print_button_and_script():
    html = read("surveyor.html")
    assert 'id="printBtn"' in html and "הדפסת המסלול" in html
    assert 'id="printSheet"' in html
    scripts = re.findall(r'<script src="([^"]+)"', html)
    assert scripts.index("print-route.js") < scripts.index("surveyor.js")
    # no new library: only our own files plus the existing Leaflet
    assert [s for s in scripts if s.startswith("http")] == ["https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"]
    js = read("surveyor.js")
    assert "window.print()" in js and "RoutePrint.buildPrintSheet" in js


def test_print_css_is_a4_and_hides_the_app_only_while_printing_the_route():
    css = read("style.css")
    assert re.search(r"@page\s*\{[^}]*size:\s*A4", css)
    printing = css[css.index("@media print"):]
    assert "body.print-route > *:not(#printSheet)" in printing        # the app is hidden only for our print
    assert "table-header-group" in printing and "break-inside: avoid" in printing
    assert re.search(r"#printSheet\s*\{\s*display:\s*none", css)      # never visible on screen


# ---- the sheet ----

@node
def test_sheet_is_rtl_with_header_fields_and_stops_in_visit_order():
    route = {"neighborhood": "רחביה", "stops": [
        stop(3, "רחוב ג 3", "1003", "מסחר"), stop(1, "רחוב א 1", "1001", "מגורים"), stop(2, "רחוב ב 2", "1002", "משרדים")]}
    html = build_sheet(route, {"roundName": "סבב בדיקה", "date": "2026-12-27T10:00:00"})
    assert 'dir="rtl"' in html and 'lang="he"' in html
    for text in ("רחביה", "סבב בדיקה", "27.12.2026"):
        assert text in html
    for col in ("כתובת", "מספר נכס", "שימוש רשום", "בוצע", "לא בוצע", "הערות"):
        assert f"<th>{col}</th>" in html
    assert html.index("רחוב א 1") < html.index("רחוב ב 2") < html.index("רחוב ג 3")  # sorted by visit order
    assert html.count("<tbody>") == 1 and html.count('<td class="ps-n">') == 3
    for v in ("1001", "1002", "1003", "מגורים", "משרדים", "מסחר"):
        assert v in html
    assert html.count("☐") == 6 and "☑" not in html                   # two empty boxes per property


@node
def test_sheet_without_round_name_has_no_empty_round_line():
    html = build_sheet({"neighborhood": "רחביה", "stops": [stop(1, "רחוב א 1")]}, {"date": "2026-12-27T10:00:00"})
    assert "סבב:" not in html and "undefined" not in html and "null" not in html


@node
def test_closed_stops_are_pre_marked_so_paper_matches_screen():
    route = {"neighborhood": "רחביה", "stops": [
        stop(1, "א", status="done", updated_at="2026-12-27T08:30:00"),
        stop(2, "ב", status="not_done", reason="locked"),
        stop(3, "ג")]}
    html = build_sheet(route, {"reasons": {"locked": "נעול"}, "date": "2026-12-27T10:00:00"})
    assert html.count("☑") == 2 and html.count("☐") == 4
    assert "לא בוצע: נעול" in html


@node
def test_sheet_escapes_html_in_every_field():
    evil = '<img src=x onerror=alert(1)>'
    route = {"neighborhood": '<script>alert("n")</script>', "stops": [
        stop(1, evil, ext_id='"><script>1</script>', use="<b onmouseover=1>x</b>")]}
    html = build_sheet(route, {"roundName": "<svg onload=alert(2)>", "date": "2026-12-27T10:00:00"})
    for raw in ("<img", "<script", "<svg", "<b onmouseover"):
        assert raw not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html and "&lt;script&gt;" in html


@node
def test_sheet_for_empty_route_still_renders():
    html = build_sheet({"neighborhood": "רחביה", "stops": []}, {"date": "2026-12-27T10:00:00"})
    assert "<tbody></tbody>" in html


# ---- a real route from the API (synthetic data) ----

@node
def test_real_route_prints_every_property_in_order():
    c = as_manager(TestClient(app))
    path = os.path.join(tempfile.mkdtemp(), "p.xlsx")
    make_file(path)
    with open(path, "rb") as f:
        rnd = c.post("/api/rounds", data={"name": "סבב הדפסה"}, files={"file": ("p.xlsx", f.read())}).json()
    rid, hood = rnd["id"], rnd["neighborhoods"][0]["neighborhood"]
    c.put(f"/api/rounds/{rid}/assignments", json={hood: 2})
    c.post(f"/api/rounds/{rid}/approve")
    listed = c.get("/api/surveyor/2/routes").json()["routes"]
    mine = next(r for r in listed if r["round_id"] == rid)
    route = c.post(f"/api/routes/{mine['id']}/open", json={}).json()

    stops = route["stops"]
    assert stops and all(s["address"] and s["ext_id"] and s["info"].get("שימוש רשום") for s in stops)
    html = build_sheet(route, {"roundName": mine["round_name"], "date": "2026-12-27T10:00:00"})
    assert hood in html and "סבב הדפסה" in html
    assert html.count('<td class="ps-n">') == len(stops)
    positions = [html.index(s["address"]) for s in sorted(stops, key=lambda s: s["seq"])]
    assert positions == sorted(positions)
    assert all(s["ext_id"] in html for s in stops)
