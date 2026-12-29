"""The manager screen in a real browser, against the real API: upload, validation, weights, ranking, assignment and
approval, round management, surveyors and users, the report and its metrics, and that text from the property file
or from other users is always shown as text and never runs as code. Synthetic data only."""
import csv
import io
import json
import os
import tempfile
import uuid

import pytest

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from tests.auth_helpers import SURVEYOR_PASSWORD, as_manager, make_surveyor_user  # noqa: E402
from tests.browser_harness import ScreenBrowser, find_browser  # noqa: E402

from app import geocode  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.main import app  # noqa: E402

geocode.geocode = lambda a: None

# Each one calls xss() in its own way if it ever becomes real HTML (the same set as the surveyor screen's tests).
ATTACKS = ["<img src=x onerror=xss('img')>", "\"><svg onload=xss('svg')>", "'><script>xss('script')</script>",
           "<a href=\"javascript:xss('link')\">x</a>", "\" onmouseover=\"xss('attr')\" x=\""]
EVIL = " ".join(ATTACKS)
SHOWN = " ".join(EVIL.split())   # how the screen shows it once spaces are collapsed

# What every scenario uses: load a file through the upload form, wait for things, and report what was injected.
HELPERS = """
  window.prompt = (m, d) => (shared.promptAnswer === undefined ? d : shared.promptAnswer);
  const visible = (sel) => { const e = q(sel); return !!e && e.offsetParent !== null; };
  // loaded = the surveyors, the users and the upload limits are drawn (the round picker has an option from the start)
  const loaded = () => until(() => state.me && state.surveyors.length && q("#usersBody tr") && q("#userSurveyor option") && uploadLimits, "the manager screen");
  const opened = (id) => until(() => state.round && (!id || state.round.id === id) && q("#rankBody tr[data-id]") && visible("#roundArea"), "the round");
  async function upload(name, content, filename) {
    await loaded();
    $("roundName").value = name;
    const dt = new DataTransfer();
    dt.items.add(new File([content], filename || "props.csv"));
    $("fileInput").files = dt.files;
    const before = state.round && state.round.id;
    await press("#uploadBtn");
    await until(() => (state.round && state.round.id !== before && q("#rankBody tr[data-id]")) || (q("#toast").className.includes("error") && text("#toast")), "the upload");
  }
  const toastText = () => text("#toast");
  const selectOptions = (sel) => all(sel + " option").map((o) => o.textContent.trim());
"""
SAFE = """await sleep(250); return report({ ran: shared.xss, found: injected(), ...seen });"""


@pytest.fixture(scope="module")
def screen():
    path = find_browser()
    if path is None:
        if os.environ.get("CI"):
            pytest.fail("no browser on the CI machine: the screen tests must run there")
        pytest.skip("Chrome, Edge or Chromium is not installed")
    b = ScreenBrowser(path)
    yield b
    b.close()


@pytest.fixture()
def manager():
    return as_manager(TestClient(app))


def run(screen, manager, scenario, url="manager.html", **kw):
    return screen.run(HELPERS + scenario, url=url, client=manager, **kw)


def make_csv(rows, header=("מזהה נכס", "כתובת", "שכונה", "lat", "lon", "פער", "חוב (₪)", "שימוש רשום")):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def good_rows(tag, n=8):
    """n properties in two neighborhoods, with lat/lon, so nothing is geocoded."""
    return [[f"{tag}{i}", f"{tag} הרצל {i}", "רחביה" if i % 2 else "טלביה", 31.77 + i / 1000, 35.21 + i / 1000,
             i % 3, 100 * (i + 1), "מגורים"] for i in range(n)]


def new_surveyor(name):
    with get_conn() as conn:
        return conn.execute("INSERT INTO surveyors(name) VALUES (?)", (name,)).lastrowid


def uid():
    return uuid.uuid4().hex[:6]


def assert_safe(out):
    assert out["ran"] == [], f"injected code ran on the manager screen: {out['ran']}"
    assert out["found"] == [], f"injected text became HTML on the manager screen: {out['found']}"


# ---- upload, validation, weights and ranking ----

def test_upload_shows_the_limits_the_validation_the_criteria_and_the_ranking(screen, manager):
    t = uid()
    rows = good_rows(t) + [[f"{t}x", "", "רחביה", 31.77, 35.21, 1, 100, ""],                 # no address
                           [f"{t}0", f"{t} הרצל 0", "טלביה", 31.77, 35.21, 1, 100, ""]]       # duplicate
    r = run(screen, manager, f"""
      await upload("סבב {t}", {json.dumps(make_csv(rows))});
      report({{ limits: text("#uploadLimits"), stats: all("#valSummary .stat b").map(text), issues: all("#valIssues tr").length,
        kinds: all("#valIssues .chip").map(text), criteria: all("#critBody tr b").map(text),
        ranks: all("#rankBody tr[data-id] td:first-child").map((x) => +text(x)), hoods: selectOptions("#hoodFilter"),
        toast: toastText(), upload: visible("#secUpload"), url: location.search }});
    """)
    assert "5MB" in r["limits"] and "2,000" in r["limits"]
    assert r["stats"] == ["10", "8", "2", "0"]
    assert sorted(r["kinds"]) == ["כפילות", "כתובת חסרה"] and r["issues"] == 2
    assert r["criteria"] == ["פער", "חוב (₪)"]
    assert r["ranks"] == list(range(1, 9))
    assert r["hoods"][0] == "כל השכונות" and sorted(r["hoods"][1:]) == ["טלביה", "רחביה"]
    assert r["toast"] == "הסבב נוצר: 8 נכסים תקינים" and r["upload"] is False and r["url"].startswith("?round=")


def test_a_file_that_is_too_big_is_refused_before_it_is_sent(screen, manager):
    before = len(manager.get("/api/rounds").json())
    r = run(screen, manager, """
      await loaded();
      $("roundName").value = "גדול מדי";
      const dt = new DataTransfer(); dt.items.add(new File([new Uint8Array(6 * 1024 * 1024)], "big.csv")); $("fileInput").files = dt.files;
      await until(() => uploadLimits, "the limits"); await press("#uploadBtn");
      await until(() => q("#toast").className.includes("error"), "the message");
      report({ toast: toastText(), round: !!state.round });
    """)
    assert "גדול מדי" in r["toast"] and "5MB" in r["toast"] and r["round"] is False
    assert len(manager.get("/api/rounds").json()) == before


def test_a_server_refusal_of_the_file_is_shown_in_hebrew(screen, manager):
    r = run(screen, manager, """
      await upload("בלי עמודות", "a,b\\n1,2\\n", "bad.csv");
      report({ toast: toastText(), error: q("#toast").className.includes("error"), round: !!state.round });
    """)
    assert "חסרות עמודות חובה" in r["toast"] and r["error"] and r["round"] is False


def test_a_new_weight_is_saved_and_the_score_is_recomputed(screen, manager):
    t = uid()
    r = run(screen, manager, f"""
      await upload("משקלים {t}", {json.dumps(make_csv(good_rows(t)))});
      const w = q("#critBody input[data-k=weight]");
      w.value = "5"; w.dispatchEvent(new Event("change", {{ bubbles: true }}));
      const hint = text("#rescoreHint");
      await press("#rescoreBtn");
      await until(() => toastText().includes("חושב מחדש"), "the rescore");
      report({{ hint, toast: toastText(), id: state.round.id, after: text("#rescoreHint") }});
    """)
    assert r["hint"] == "יש שינויים שלא חושבו עדיין" and r["after"] == ""
    assert r["toast"].startswith("הציון חושב מחדש")
    crit = manager.get(f"/api/rounds/{r['id']}").json()["criteria"]
    assert crit[0]["name"] == "פער" and crit[0]["weight"] == 5


def test_a_weight_set_that_cannot_score_is_refused_with_the_reason(screen, manager):
    t = uid()
    r = run(screen, manager, f"""
      await upload("בלי סכום {t}", {json.dumps(make_csv(good_rows(t)))});
      const role = all("#critBody select[data-k=role]")[1];      // the amount column
      role.value = "ignore"; role.dispatchEvent(new Event("change", {{ bubbles: true }}));
      await press("#rescoreBtn");
      await until(() => q("#toast").className.includes("error"), "the refusal");
      report({{ toast: toastText() }});
    """)
    assert "סכום" in r["toast"]


def test_a_row_opens_its_score_breakdown_and_search_filters_the_list_and_the_map(screen, manager):
    t = uid()
    r = run(screen, manager, f"""
      await upload("פירוק {t}", {json.dumps(make_csv(good_rows(t)))});
      const pins = all("#rankMap .fake-marker").length;
      await press("#rankBody tr[data-id]");
      await until(() => q("#rankBody .breakdown"), "the breakdown");
      const open = {{ expanded: q("#rankBody tr[data-id]").getAttribute("aria-expanded"), formula: text("#rankBody .formula"),
        rows: all("#rankBody .breakdown tbody tr").length }};
      $("rankSearch").value = "{t} הרצל 3"; $("rankSearch").dispatchEvent(new Event("input"));
      const found = all("#rankBody tr[data-id]").map((x) => text(x.children[1]));
      const foundPins = all("#rankMap .fake-marker").length;
      $("rankSearch").value = "אין כזה"; $("rankSearch").dispatchEvent(new Event("input"));
      report({{ pins, open, found, foundPins, none: text("#rankBody") }});
    """)
    assert r["pins"] == 8 and r["open"]["expanded"] == "true" and r["open"]["rows"] == 2
    assert "הכנסה צפויה" in r["open"]["formula"]
    assert r["found"] == [f"{t} הרצל 3"] and r["foundPins"] == 1
    assert r["none"] == "אין נכסים שמתאימים לחיפוש"


def test_the_neighborhood_filter_asks_the_server_for_one_neighborhood(screen, manager):
    t = uid()
    r = run(screen, manager, f"""
      await upload("סינון {t}", {json.dumps(make_csv(good_rows(t)))});
      $("hoodFilter").value = "רחביה"; $("hoodFilter").dispatchEvent(new Event("change"));
      await until(() => all("#rankBody tr[data-id]").length === 4, "the filtered list");
      report({{ hoods: [...new Set(all("#rankBody tr[data-id]").map((x) => text(x.children[2])))] }});
    """)
    assert r["hoods"] == ["רחביה"]


# ---- assignment, approval and the live dashboard ----

def test_assign_and_approve_locks_the_round_and_shows_the_report_and_the_dashboard(screen, manager):
    t = uid()
    sid = new_surveyor(f"סוקר אישור {t}")
    r = run(screen, manager, f"""
      await upload("אישור {t}", {json.dumps(make_csv(good_rows(t)))});
      const empty = q("#approveBtn"); await press("#approveBtn");
      const noAssign = toastText();
      const sel = all("#assignBody select")[0]; sel.value = "{sid}";
      await press("#approveBtn");
      await until(() => state.round.status === "approved" && visible("#secLive") && q("#liveRoutes .live-route"), "the approval");
      await until(() => q("#reportBody > div"), "the report");
      report({{ noAssign, confirm: shared.confirms.slice(-1)[0], toast: toastText(), id: state.round.id,
        locked: {{ approve: q("#approveBtn").disabled, save: q("#saveAssignBtn").disabled, rescore: q("#rescoreBtn").disabled,
          note: visible("#lockedNote"), selects: all("#assignBody select").every((s) => s.disabled),
          weights: all("#critBody input, #critBody select").every((x) => x.disabled), del: q("#deleteBtn").disabled }},
        live: text("#liveRoutes .live-route .chip"), report: text("#reportBody > div b"), option: text("#roundSelect option:checked") }});
    """)
    assert r["noAssign"] == "צריך לשבץ סוקר לפחות לשכונה אחת"
    assert "לשלוח 1 מסלולים" in r["confirm"] and r["toast"] == "המסלולים נשלחו לסוקרים"
    assert all(r["locked"].values()), r["locked"]
    assert r["live"] == "טרם נפתח" and r["option"].endswith("· אושר")
    rnd = manager.get(f"/api/rounds/{r['id']}").json()
    assert rnd["status"] == "approved"
    assert [h["surveyor_id"] for h in rnd["neighborhoods"]].count(sid) == 1


def test_saving_an_assignment_keeps_it_after_a_reload(screen, manager):
    t = uid()
    sid = new_surveyor(f"סוקר שיבוץ {t}")
    r = run(screen, manager, f"""
      if (!shared.done) {{
        await upload("שיבוץ {t}", {json.dumps(make_csv(good_rows(t)))});
        all("#assignBody select")[1].value = "{sid}";
        await press("#saveAssignBtn"); await until(() => toastText() === "השיבוץ נשמר");
        shared.done = true; location.reload(); await never;
      }}
      await opened();
      report({{ chosen: all("#assignBody select").map((s) => s.value), url: location.search }});
    """)
    assert r["chosen"][1] == str(sid) and r["chosen"][0] == "" and r["url"].startswith("?round=")


# ---- round management ----

def test_duplicate_archive_and_delete_from_the_screen(screen, manager):
    t = uid()
    r = run(screen, manager, f"""
      await upload("ניהול {t}", {json.dumps(make_csv(good_rows(t)))});
      const source = state.round.id;
      shared.promptAnswer = "עותק {t}";
      await press("#duplicateBtn"); await opened(); await until(() => state.round.id !== source, "the copy");
      const copy = {{ id: state.round.id, name: state.round.name, status: text("#manageStatus") }};
      await press("#archiveBtn"); await until(() => state.round.archived_at, "the archive");
      const archived = {{ status: text("#manageStatus"), button: text("#archiveBtn"),
        group: all("#roundSelect optgroup[label=ארכיון] option").map((o) => o.textContent.trim()) }};
      shared.confirmAnswer = false; await press("#deleteBtn"); const kept = !!state.round;
      shared.confirmAnswer = true; await press("#deleteBtn"); await until(() => !state.round, "the delete");
      report({{ source, copy, archived, kept, toast: toastText(), upload: visible("#secUpload"),
        left: selectOptions("#roundSelect").filter((o) => o.includes("{t}")), confirms: shared.confirms }});
    """)
    assert r["copy"]["name"] == f"עותק {t}" and r["copy"]["status"] == "הסבב עדיין לא אושר."
    assert r["archived"]["status"].startswith("בארכיון מאז") and r["archived"]["button"] == "החזרה מהארכיון"
    assert any(o.startswith(f"עותק {t}") for o in r["archived"]["group"])
    assert r["kept"] is True and r["toast"] == f'הסבב "עותק {t}" נמחק' and r["upload"] is True
    assert len(r["left"]) == 1 and r["left"][0].startswith(f"ניהול {t}")
    assert "יימחקו 8 נכסים" in r["confirms"][-1]
    assert manager.get(f"/api/rounds/{r['copy']['id']}").status_code == 404
    assert manager.get(f"/api/rounds/{r['source']}").status_code == 200


def test_cancelling_the_duplicate_name_creates_nothing(screen, manager):
    t = uid()
    before = len(manager.get("/api/rounds").json())
    r = run(screen, manager, f"""
      await upload("ביטול {t}", {json.dumps(make_csv(good_rows(t)))});
      const id = state.round.id;
      shared.promptAnswer = null; q("#duplicateBtn").click(); await sleep(300);
      report({{ same: state.round.id === id }});
    """)
    assert r["same"] is True and len(manager.get("/api/rounds").json()) == before + 1


# ---- surveyors and users ----

def test_add_rename_deactivate_and_delete_a_surveyor_from_the_screen(screen, manager):
    t = uid()
    r = run(screen, manager, f"""
      await upload("סוקרים {t}", {json.dumps(make_csv(good_rows(t)))});
      $("surveyorName").value = "נועם {t}"; await press("#surveyorForm button[type=submit]");
      // wait for what is drawn, not for the data: the cards are redrawn one after the other
      await until(() => selectOptions("#assignBody select").includes("נועם {t}") && selectOptions("#userSurveyor").includes("נועם {t}"), "the new surveyor");
      const s = state.surveyors.find((x) => x.name === "נועם {t}");
      const inAssign = true, inUsers = true;
      shared.promptAnswer = "נועה {t}"; await press(`[data-rename="${{s.id}}"]`);
      await until(() => state.surveyors.some((x) => x.name === "נועה {t}"), "the new name");
      await press(`[data-sactive="${{s.id}}"]`);
      await until(() => text(`#surveyorsBody tr:has([data-sactive="${{s.id}}"])`).includes("מושבת") && !selectOptions("#userSurveyor").includes("נועה {t}"), "deactivated");
      const off = {{ assign: selectOptions("#assignBody select").includes("נועה {t}"), users: selectOptions("#userSurveyor").includes("נועה {t}"),
        row: text(`#surveyorsBody tr:has([data-sactive="${{s.id}}"])`) }};
      await press(`[data-sdelete="${{s.id}}"]`); await until(() => !state.surveyors.some((x) => x.id === s.id), "deleted");
      $("surveyorName").value = "דנה כהן"; await press("#surveyorForm button[type=submit]");
      await until(() => q("#toast").className.includes("error"), "the duplicate name");
      report({{ inAssign, inUsers, off, dup: toastText() }});
    """)
    assert r["inAssign"] and r["inUsers"], r
    assert r["off"]["assign"] is False and r["off"]["users"] is False and "מושבת" in r["off"]["row"]
    assert "כבר יש סוקר בשם" in r["dup"]


def test_add_a_surveyor_login_and_reset_its_password(screen, manager):
    t = uid()
    sid = new_surveyor(f"סוקר משתמש {t}")
    r = run(screen, manager, f"""
      await loaded();
      const f = q("#userForm");
      f.full_name.value = "משתמש {t}"; f.username.value = "u{t}"; f.password.value = "{SURVEYOR_PASSWORD}";
      f.role.value = "surveyor"; $("userSurveyor").value = "{sid}";
      await press("#userForm button[type=submit]"); await until(() => toastText(), "a message"); if (toastText() !== "המשתמש נוסף") return report({{ failedToast: toastText() }}); await until(() => all("#usersBody tr").some((tr) => tr.innerText.includes("u{t}")), "the new user");
      const row = text(all("#usersBody tr").find((tr) => tr.innerText.includes("u{t}")));
      const stillOffered = selectOptions("#userSurveyor").includes("סוקר משתמש {t}");
      shared.promptAnswer = "new-pass-{t}9";
      const mine = all("#usersBody tr").find((tr) => tr.children[1] && text(tr.children[1]) === "u{t}");
      mine.querySelector("[data-pw]").click();                       // this user's row, never the manager's
      await until(() => toastText() === "הסיסמה עודכנה", "the reset");
      report({{ row, stillOffered, toast: toastText() }});
    """)
    assert "failedToast" not in r, r
    assert f"סוקר משתמש {t}" in r["row"] and "פעיל" in r["row"] and r["stillOffered"] is False
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": f"u{t}", "password": SURVEYOR_PASSWORD}).status_code == 401
    assert c.post("/api/auth/login", json={"username": f"u{t}", "password": f"new-pass-{t}9"}).status_code == 200
    assert as_manager(TestClient(app))   # the manager's own password was not touched


# ---- the report and the success metrics ----

def _approved_with_a_done_stop(manager, t):
    sid = new_surveyor(f"סוקר דוח {t}")
    f = make_csv(good_rows(t, 4))
    rid = manager.post("/api/rounds", data={"name": f"דוח {t}"}, files={"file": ("r.csv", f.encode("utf-8"))}).json()["id"]
    hood = manager.get(f"/api/rounds/{rid}").json()["neighborhoods"][0]["neighborhood"]
    manager.put(f"/api/rounds/{rid}/assignments", json={hood: sid})
    manager.post(f"/api/rounds/{rid}/approve")
    make_surveyor_user(manager, f"r{t}", sid)
    s = TestClient(app)
    s.post("/api/auth/login", json={"username": f"r{t}", "password": SURVEYOR_PASSWORD})
    route = s.get(f"/api/surveyor/{sid}/routes").json()["routes"][0]["id"]
    pids = [x["property_id"] for x in s.post(f"/api/routes/{route}/open", json={"lat": 31.77, "lon": 35.21}).json()["stops"]]
    s.post(f"/api/routes/{route}/stops/{pids[0]}", json={"action": "done"})
    s.post(f"/api/routes/{route}/stops/{pids[1]}", json={"action": "not_done", "reason": "locked"})
    return rid, route, pids


def test_the_report_takes_the_gap_answer_the_amount_and_the_paper_count(screen, manager):
    t = uid()
    rid, route, pids = _approved_with_a_done_stop(manager, t)
    r = run(screen, manager, f"""
      await opened({rid}); await until(() => q("#reportBody select[data-gap]"), "the report");
      const sel = q("#reportBody select[data-gap]"); sel.value = "yes"; sel.dispatchEvent(new Event("change", {{ bubbles: true }}));
      await until(() => q("#reportBody input[data-debt]"), "the amount field");
      const debt = q("#reportBody input[data-debt]"); debt.value = "1800"; debt.dispatchEvent(new Event("change", {{ bubbles: true }}));
      await until(() => text("#metricsSummary").includes("1,800"), "the total");
      const actual = q("#reportBody input[data-actual]"); actual.value = "2"; actual.dispatchEvent(new Event("change", {{ bubbles: true }}));
      await until(() => text("#metricsSummary").includes("50%"), "the adoption");
      report({{ stats: all("#metricsSummary .stat").map(text), csv: q("#csvLink").getAttribute("href"),
        metrics: q("#metricsCsvLink").getAttribute("href"), selects: all("#reportBody select[data-gap]").length }});
    """, url=f"manager.html?round={rid}")
    assert r["stats"][0].startswith("₪1,800") and "50%" in r["stats"][3]
    assert r["csv"] == f"/api/rounds/{rid}/report.csv" and r["metrics"] == f"/api/rounds/{rid}/metrics.csv"
    assert r["selects"] == 1                                    # only the done property can be asked about
    rep = manager.get(f"/api/rounds/{rid}/report").json()["routes"][0]
    assert rep["debt_total"] == 1800 and rep["actual_visits"] == 2 and rep["adoption"] == 0.5


def test_an_amount_out_of_range_is_refused_and_the_screen_shows_the_saved_value(screen, manager):
    t = uid()
    rid, route, pids = _approved_with_a_done_stop(manager, t)
    manager.post(f"/api/routes/{route}/stops/{pids[0]}/gap", json={"found": True})
    r = run(screen, manager, f"""
      await opened({rid}); await until(() => q("#reportBody input[data-debt]"), "the amount field");
      const debt = q("#reportBody input[data-debt]"); debt.value = "-5"; debt.dispatchEvent(new Event("change", {{ bubbles: true }}));
      await until(() => q("#toast").className.includes("error"), "the refusal");
      await sleep(200);
      report({{ toast: toastText(), value: q("#reportBody input[data-debt]").value }});
    """, url=f"manager.html?round={rid}")
    assert "סכום החוב צריך להיות" in r["toast"] and r["value"] == ""


def test_an_archived_round_shows_its_report_read_only(screen, manager):
    t = uid()
    rid, route, pids = _approved_with_a_done_stop(manager, t)
    manager.post(f"/api/rounds/{rid}/archive", json={"archived": True})
    r = run(screen, manager, f"""
      await opened({rid}); await until(() => q("#reportBody select[data-gap]"), "the report");
      report({{ disabled: all("#reportBody select, #reportBody input").every((x) => x.disabled), del: q("#deleteBtn").disabled,
        status: text("#manageStatus") }});
    """, url=f"manager.html?round={rid}")
    assert r["disabled"] is True and r["del"] is False and r["status"].startswith("בארכיון")


# ---- text from the file or from other users is shown as text, never run ----

def test_the_trap_really_catches_code_that_runs(screen, manager):
    r = run(screen, manager, """
      await loaded();
      const d = document.createElement("div"); d.innerHTML = "<img src=x onerror=xss('probe')>"; q("#main").append(d);
      await until(() => shared.xss.length); report({ ran: shared.xss, found: injected().length });
    """)
    assert r == {"ran": ["probe"], "found": 1}


def test_a_hostile_file_and_hostile_names_stay_text_everywhere_on_the_manager_screen(screen, manager):
    """Every place the manager screen shows text from a file or from people: the round picker, validation issues,
    criteria, ranking with its breakdown and map tooltips, the neighborhood filter, the assignment table, the round
    status, the live dashboard with its map, the report, the surveyors and the users."""
    t = uid()
    sid = new_surveyor(f"{EVIL} {t}")
    make_surveyor_user(manager, f"x{t}", sid)
    with get_conn() as conn:
        conn.execute("UPDATE users SET full_name = ? WHERE username = ?", (EVIL, f"x{t}"))
    short = f"{ATTACKS[0]} {ATTACKS[1]} {t}"   # under the 80-character limit: the server's "already exists" quotes it
    assert manager.post("/api/surveyors", json={"name": short}).status_code == 200
    header = ("מזהה נכס", "כתובת", "שכונה", "lat", "lon", "פער", f"{EVIL} חוב", EVIL)
    rows = [[f"{EVIL}{i}", f"{EVIL} {i}", EVIL, 31.77 + i / 1000, 35.21, i % 2, 100 * (i + 1), EVIL] for i in range(4)]
    rows.append([f"{EVIL}9", f"{EVIL} 0", EVIL, 31.77, 35.21, 1, 1, EVIL])          # duplicate: its message quotes the address
    rows.append(["z", f"{EVIL} 7", EVIL, 31.77, 35.21, EVIL, 1, EVIL])              # a non-numeric value: a warning
    r = run(screen, manager, f"""
      await upload({json.dumps(EVIL)}, {json.dumps(make_csv(rows, header))}, {json.dumps(EVIL + ".csv")});
      const seen = {{ issue: text("#valIssues"), criterion: text("#critBody"), file: text("#valSummary .hint") }};
      await press("#rankBody tr[data-id]"); await until(() => q("#rankBody .breakdown"));
      seen.breakdown = text("#rankBody .breakdown");
      seen.tooltip = text("#rankMap .fake-tooltip");
      seen.option = text("#roundSelect option:checked");
      seen.hood = selectOptions("#hoodFilter")[1];
      all("#assignBody select")[0].value = "{sid}";
      await press("#approveBtn");
      await until(() => state.round.status === "approved" && q("#liveRoutes .live-route") && q("#reportBody > div"), "the approval");
      seen.live = text("#liveRoutes"); seen.report = text("#reportBody");
      seen.surveyor = text(`#surveyorsBody`); seen.users = text("#usersBody");
      $("surveyorName").value = {json.dumps(short)}; await press("#surveyorForm button[type=submit]");
      await until(() => q("#toast").className.includes("error")); seen.toast = toastText();
      shared.confirmAnswer = false; await press("#archiveBtn"); seen.confirm = shared.confirms.slice(-1)[0];
    """ + SAFE)
    assert_safe(r)
    assert ATTACKS[0] in r["issue"] and ATTACKS[0] in r["criterion"] and ATTACKS[0] in r["file"]
    assert ATTACKS[0] in r["breakdown"] and ATTACKS[0] in r["tooltip"] and ATTACKS[0] in r["option"]
    assert ATTACKS[0] in r["hood"] and ATTACKS[0] in r["live"] and ATTACKS[0] in r["report"]
    assert ATTACKS[0] in r["surveyor"] and ATTACKS[0] in r["users"]
    assert ATTACKS[0] in r["toast"] and ATTACKS[0] in r["confirm"]


def test_the_live_dashboard_shows_a_hostile_address_from_the_field_as_text(screen, manager):
    t = uid()
    sid = new_surveyor(f"{EVIL} שטח {t}")
    rows = [[f"L{t}{i}", f"{EVIL} {t} {i}", EVIL, 31.77 + i / 1000, 35.21, i % 2, 100 * (i + 1), ""] for i in range(3)]
    rid = manager.post("/api/rounds", data={"name": EVIL}, files={"file": ("e.csv", make_csv(rows).encode("utf-8"))}).json()["id"]
    manager.put(f"/api/rounds/{rid}/assignments", json={EVIL: sid})
    manager.post(f"/api/rounds/{rid}/approve")
    make_surveyor_user(manager, f"l{t}", sid)
    s = TestClient(app)
    s.post("/api/auth/login", json={"username": f"l{t}", "password": SURVEYOR_PASSWORD})
    route = s.get(f"/api/surveyor/{sid}/routes").json()["routes"][0]["id"]
    pids = [x["property_id"] for x in s.post(f"/api/routes/{route}/open", json={"lat": 31.77, "lon": 35.21}).json()["stops"]]
    s.post(f"/api/routes/{route}/stops/{pids[0]}", json={"action": "done"})
    s.post(f"/api/routes/{route}/stops/{pids[1]}", json={"action": "not_done", "reason": "other"})
    r = run(screen, manager, f"""
      await opened({rid}); await until(() => q("#liveFeed li time") && q("#liveMap .fake-tooltip"), "the dashboard");
      const seen = {{ feed: text("#liveFeed"), route: text("#liveRoutes"), pins: all("#liveMap .fake-tooltip").map(text) }};
    """ + SAFE, url=f"manager.html?round={rid}")
    assert_safe(r)
    assert ATTACKS[0] in r["feed"] and ATTACKS[0] in r["route"] and len(r["pins"]) == 3
    assert any(ATTACKS[0] in p for p in r["pins"])


# ---- the design: the steps bar and the round's header ----

def test_the_steps_bar_follows_the_round_and_an_unavailable_step_does_nothing(screen, manager):
    t = uid()
    sid = new_surveyor(f"סוקר שלבים {t}")
    r = run(screen, manager, f"""
      await loaded();
      const states = () => Object.fromEntries(all("#stepNav a[data-step]").map((a) => [a.dataset.step, a.className.replace("team-link ", "") + (a.getAttribute("aria-disabled") === "true" ? "/x" : "")]));
      await until(() => q("#stepNav a[data-step=upload]").className === "open", "the steps bar");
      const empty = states();
      await upload("שלבים {t}", {json.dumps(make_csv(good_rows(t)))});
      const draft = states();
      const before = scrollY; q("#stepNav a[data-step=live]").click(); await sleep(100);
      const offClick = {{ hash: location.hash, moved: scrollY !== before }};
      all("#assignBody select")[0].value = "{sid}";
      await press("#approveBtn"); await until(() => state.round.status === "approved" && visible("#secLive"), "the approval");
      await until(() => q("#stepNav a[data-step=live]").className === "open", "the steps after approval");
      const approved = states();
      report({{ empty, draft, offClick, approved }});
    """)
    assert r["empty"] == {"upload": "open", "validation": "off/x", "criteria": "off/x", "ranking": "off/x", "assign": "off/x",
                          "live": "off/x", "report": "off/x", "team": "open"}
    assert r["draft"] == {"upload": "done/x", "validation": "done", "criteria": "open", "ranking": "open", "assign": "open",
                          "live": "off/x", "report": "off/x", "team": "open"}
    assert r["offClick"] == {"hash": "", "moved": False}
    assert r["approved"] == {"upload": "done/x", "validation": "done", "criteria": "done", "ranking": "done", "assign": "done",
                             "live": "open", "report": "open", "team": "open"}


def test_the_rounds_header_shows_its_name_status_and_numbers(screen, manager):
    t = uid()
    sid = new_surveyor(f"סוקר כותרת {t}")
    r = run(screen, manager, f"""
      await upload("כותרת {t}", {json.dumps(make_csv(good_rows(t)))});
      const draft = {{ title: text("#roundTitle"), chip: text("#roundChip"), cls: q("#roundChip").className, facts: all("#roundFacts .stat").map(text) }};
      all("#assignBody select")[0].value = "{sid}";
      await press("#approveBtn"); await until(() => state.round.status === "approved", "the approval");
      await until(() => text("#roundChip") === "אושר ונשלח");
      const approved = {{ chip: text("#roundChip"), cls: q("#roundChip").className, facts: all("#roundFacts .stat").map(text) }};
      await press("#archiveBtn"); await until(() => text("#roundChip") === "בארכיון");
      report({{ draft, approved, archived: q("#roundChip").className }});
    """)
    assert r["draft"]["title"] == f"כותרת {t}" and r["draft"]["chip"] == "טיוטה" and r["draft"]["cls"] == "chip warn"
    assert r["draft"]["facts"][:3] == ["8 נכסים", "2 שכונות", "0/2 שכונות משובצות"]
    assert r["draft"]["facts"][3].endswith("הכנסה צפויה בסבב")
    assert r["approved"]["cls"] == "chip ok" and r["approved"]["facts"][2] == "1/2 שכונות משובצות"
    assert r["archived"] == "chip muted"
