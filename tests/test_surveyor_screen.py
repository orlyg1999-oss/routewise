"""The surveyor screen in a real browser: what the surveyor sees and presses, working without reception, and
that text from the property file is always shown as text and never runs as code. Synthetic data only."""
import io
import os
import tempfile

import openpyxl
import pytest

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from tests.auth_helpers import SURVEYOR_PASSWORD, as_manager, make_surveyor_user  # noqa: E402
from tests.browser_harness import ScreenBrowser, find_browser  # noqa: E402

from app import geocode  # noqa: E402
from app.main import app  # noqa: E402

geocode.geocode = lambda a: None

# Each one calls xss() in its own way if it ever becomes real HTML.
ATTACKS = ["<img src=x onerror=xss('img')>", "\"><svg onload=xss('svg')>", "'><script>xss('script')</script>",
           "<a href=\"javascript:xss('link')\">x</a>", "\" onmouseover=\"xss('attr')\" x=\""]
EVIL = " ".join(ATTACKS)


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


def stop(pid, address, status="pending", **kw):
    return {"property_id": pid, "seq": pid, "planned_seq": pid, "status": status, "reason": None, "updated_at": None,
            "address": address, "ext_id": f"100{pid}", "lat": 31.75 + pid / 1000, "lon": 35.2, "score": 1000 * pid,
            "skips": 0, "gap": None, "info": {"שימוש רשום": "מחסן"}, **kw}


def route(*stops, **kw):
    stops = list(stops) or [stop(1, "הדקל 1"), stop(2, "הגפן 2"), stop(3, "הזית 3")]
    counts = {k: sum(s["status"] == k for s in stops) for k in ("pending", "done", "not_done")}
    return {"id": 5, "neighborhood": "בקעה", "built": True, "start": {"lat": 31.75, "lon": 35.2, "source": "gps"},
            "rerouted_at": None, "remaining": None, "stops": stops, "counts": counts, **kw}


# ---- what the surveyor sees and presses ----

def test_the_next_property_is_on_top_with_navigation_and_the_list_in_visit_order(screen):
    r = screen.run("""
      await ready();
      report({ who: text("#whoami"), next: nextAddress(), meta: text("#nextCard .meta"), list: listed(), prog: text("#progText"),
        links: all("#nextCard a.btn").map((a) => [a.href, a.target, a.rel]) });
    """, route=route())
    assert r["who"] == "שכונת בקעה" and r["next"] == "הדקל 1" and r["list"] == ["הדקל 1", "הגפן 2", "הזית 3"]
    assert "1001" in r["meta"] and "רשום כמחסן" in r["meta"] and "₪1,000" in r["meta"]
    assert r["prog"] == "0 בוצעו · 0 לא בוצעו · 3 נותרו"
    assert r["links"] == [["https://waze.com/ul?ll=31.751,35.2&navigate=yes", "_blank", "noopener"],
                          ["https://www.google.com/maps/dir/?api=1&destination=31.751,35.2", "_blank", "noopener"]]


def test_done_sends_one_mark_moves_on_and_asks_if_a_gap_was_found(screen):
    r = screen.run("""
      await ready(); await press("#nextCard [data-act=done]");
      await until(() => marks().length && !S.q.waiting().length);
      const first = { next: nextAddress(), ask: text(".gap-ask .label"), prog: text("#progText"), toast: text("#toast") };
      await press(".gap-ask [data-act=gap_yes]");
      await until(() => marks().length === 2 && !S.q.waiting().length && !q(".gap-ask"));
      await until(() => !q("#nextCard [data-act=done]").disabled);
      report({ first, marks: marks(), done: text("#listPane .stop.done small"), focus: document.activeElement.dataset.act });
    """, route=route())
    assert r["first"] == {"next": "הגפן 2", "ask": "בנכס הדקל 1: נמצא פער?", "prog": "1 בוצעו · 0 לא בוצעו · 2 נותרו",
                          "toast": "סומן כבוצע"}
    done, gap = r["marks"]
    assert done["path"] == "/api/routes/5/stops/1" and done["body"]["action"] == "done"
    assert done["body"]["client_mark_id"] and done["body"]["client_ts"].endswith("Z")
    assert gap["path"] == "/api/routes/5/stops/1/gap" and gap["body"]["found"] is True
    assert r["done"].endswith("נמצא פער") and r["focus"] == "done"     # the keyboard stays on the main button


def test_not_done_asks_for_a_reason_before_anything_is_sent(screen):
    r = screen.run("""
      await ready(); await press("#nextCard [data-act=not]");
      const before = { sent: marks().length, reasons: all(".reasons button").map(text), focus: document.activeElement.dataset.reason };
      await press(".reasons [data-reason=refused]");
      await until(() => marks().length && !S.q.waiting().length);
      report({ before, body: marks()[0].body, small: text("#listPane .stop.not_done small"), ask: !!q(".gap-ask") });
    """, route=route())
    assert r["before"] == {"sent": 0, "reasons": ["נעול", "אין מענה", "סירוב", "אחר"], "focus": "locked"}
    assert (r["body"]["action"], r["body"]["reason"]) == ("not_done", "refused")
    assert r["small"] == "לא בוצע · סירוב" and r["ask"] is False


def test_skip_moves_to_the_end_and_undo_brings_a_property_back(screen):
    r = screen.run("""
      await ready(); await press("#nextCard [data-act=skip]");
      await until(() => marks().length === 1 && !S.q.waiting().length);
      const skipped = listed();
      await press("#nextCard [data-act=done]");
      await until(() => marks().length === 2 && !S.q.waiting().length);
      const done = listed();
      await press("#listPane [data-act=undo]");
      await until(() => marks().length === 3 && !S.q.waiting().length);
      report({ skipped, done, undone: listed(), actions: marks().map((m) => [m.body.action, m.path.split("/").pop()]) });
    """, route=route())
    assert r["skipped"] == ["הגפן 2", "הזית 3", "הדקל 1"]
    assert r["done"] == ["הזית 3", "הדקל 1", "הגפן 2"]        # closed properties go below the open ones
    assert r["undone"] == ["הגפן 2", "הזית 3", "הדקל 1"]
    assert r["actions"] == [["skip", "1"], ["done", "2"], ["undo", "2"]]


def test_a_double_tap_marks_only_one_property(screen):
    r = screen.run("""
      await ready();
      const tap = () => q("#nextCard [data-act=done]").click();
      tap(); const locked = q("#nextCard [data-act=done]").disabled; tap(); tap();
      await sleep(300);
      const n = marks().length;
      await press("#nextCard [data-act=done]");       // after a moment the button works again
      await until(() => marks().length === 2);
      report({ locked, n, pids: marks().map((m) => m.path.split("/").pop()) });
    """, route=route())
    assert r == {"locked": True, "n": 1, "pids": ["1", "2"]}


def test_the_last_property_cannot_be_skipped_and_the_end_is_announced(screen):
    r = screen.run("""
      await ready();
      const last = { skip: q("#nextCard [data-act=skip]").disabled, reroute: q("#rerouteBtn").offsetParent !== null };
      await press("#nextCard [data-act=done]");
      await until(() => q("#nextCard .finished"));
      report({ last, end: text("#nextCard .finished"), bar: q("#progBar").style.width, ask: text(".gap-ask .label") });
    """, route=route(stop(1, "הדקל 1", "not_done", reason="locked"), stop(2, "הגפן 2")))
    assert r["last"] == {"skip": True, "reroute": False}
    assert "סיימת את כל הנכסים במסלול" in r["end"] and r["bar"] == "100%"
    assert "הגפן 2" in r["ask"]                               # the question is still asked after the last one


def test_the_map_shows_every_property_and_marks_the_next_one(screen):
    r = screen.run("""
      await ready(); await press("#tabMap");
      report({ list: q("#listPane").offsetParent !== null, start: text(".start-marker"),
        next: all("#map .num-marker.next").map(text), done: all("#map .num-marker.done").map(text), n: all("#map .num-marker").length });
    """, route=route(stop(1, "הדקל 1", "done", updated_at="2026-12-29T08:00:00"), stop(2, "הגפן 2"), stop(3, "הזית 3")))
    assert r == {"list": False, "start": "התחלה", "next": ["1"], "done": ["✓"], "n": 3}


# ---- choosing and opening a route ----

def test_a_new_route_is_opened_from_the_phones_location(screen):
    r = screen.run("""
      if (!location.search.includes("route=")) {
        await until(() => q("[data-rid]"));
        shared.pick = text("[data-rid]"); shared.position = [31.76, 35.21];
        await press("[data-rid]"); await never;
      }
      await ready();
      report({ pick: shared.pick, url: location.search, open: server.calls.find((c) => c.path.endsWith("/open")), next: nextAddress() });
    """, url="surveyor.html?surveyor=7", route=route(built=False),
       server={"routes": [{"id": 5, "neighborhood": "בקעה", "round_name": "סבב בדיקה", "built_at": None, "pending": 0}]})
    assert r["pick"] == "בקעה · סבב בדיקה · חדש" and r["url"] == "?surveyor=7&route=5"
    assert r["open"] == {"path": "/api/routes/5/open", "body": {"lat": 31.76, "lon": 35.21}} and r["next"] == "הדקל 1"


def test_without_a_route_the_surveyor_is_told_to_wait(screen):
    r = screen.run("""await until(() => text("#pickView")); report([text("#whoami"), text("#pickView p")]);""",
                   url="surveyor.html?surveyor=7")
    assert r[0] == "סוקר בדיקה" and r[1].startswith("עדיין לא נשלח אליך מסלול")


def test_a_surveyor_who_opens_another_surveyors_page_is_sent_to_their_own(screen):
    r = screen.run("""
      if (location.search !== "?surveyor=7") await never;
      await until(() => text("#pickView")); report(text("#whoami"));
    """, url="surveyor.html?surveyor=8")
    assert r == "סוקר בדיקה"


def test_reroute_needs_a_location_and_waits_for_unsent_marks(screen):
    r = screen.run("""
      await ready(); const out = {};
      const rerouted = () => server.calls.filter((c) => c.path.endsWith("/reroute"));
      await press("#rerouteBtn"); await until(() => q("#toast.error")); out.noPlace = [text("#toast"), rerouted().length];
      shared.position = [31.76, 35.21];
      server.down = true; await press("#nextCard [data-act=done]"); await until(() => S.q.state().status === "offline");
      await press("#rerouteBtn"); await sleep(50); out.unsent = [text("#toast"), rerouted().length];
      server.down = false; await press("[data-sync=now]"); await until(() => !S.q.waiting().length);
      await press("#rerouteBtn"); await until(() => rerouted().length && nextAddress() === "הזית 3");
      report({ ...out, body: rerouted()[0].body, note: text("#startNote") });
    """, route=route())
    assert r["noPlace"][0].startswith("המיקום שלך לא זמין") and r["noPlace"][1] == 0
    assert r["unsent"][0].startswith("יש סימונים שעדיין לא נשלחו") and r["unsent"][1] == 0
    assert r["body"] == {"lat": 31.76, "lon": 35.21}
    assert r["note"].startswith("המסלול נבנה מחדש מהמיקום שלך ב-") and "10:00" in r["note"]   # Israel time


# ---- without reception ----

def test_a_mark_without_reception_survives_a_reload_and_is_sent_later(screen):
    r = screen.run("""
      await ready();
      if (!shared.reloaded) {
        server.down = true; await press("#nextCard [data-act=done]");
        await until(() => S.q.state().status === "offline");
        shared.before = { next: nextAddress(), bar: text("#syncBar .sync-wait b"), tag: text(".queued-tag"), id: marks()[0].body.client_mark_id };
        shared.reloaded = true; server.down = false; location.reload(); await never;
      }
      // the page is open again; the mark was kept on the phone and goes out with the same id
      await until(() => !S.q.waiting().length);
      const sent = marks().map((m) => m.body.client_mark_id);
      report({ before: shared.before, same: new Set(sent).size === 1, tries: sent.length, next: nextAddress(), bar: text("#syncBar") });
    """, route=route())
    b = r["before"]
    assert b["next"] == "הגפן 2" and "סימון אחד ממתין" in b["bar"] and b["tag"] == "ממתין לשליחה"
    assert r["same"] and r["tries"] >= 2 and r["next"] == "הגפן 2" and not r["bar"]


def test_marks_wait_and_go_out_in_order_when_the_connection_returns(screen):
    r = screen.run("""
      await ready(); server.down = true;
      await press("#nextCard [data-act=done]"); await press("#nextCard [data-act=skip]");
      await until(() => S.q.waiting().length === 2 && S.q.state().status === "offline");
      const waiting = text("#syncBar .sync-wait b"); server.calls.length = 0; server.down = false;
      dispatchEvent(new Event("online"));
      await sleep(700);         // at once, not at the next timed retry (which is seconds away)
      const left = S.q.waiting().length;
      report({ waiting, left, sent: marks().map((m) => m.body.action), toast: text("#toast"), bar: text("#syncBar") });
    """, route=route())
    assert "2 סימונים ממתינים" in r["waiting"] and r["left"] == 0 and r["sent"] == ["done", "skip"]
    assert r["toast"] == "נשלחו 2 סימונים שנשמרו בטלפון" and not r["bar"]


def test_leaving_with_unsent_marks_asks_first(screen):
    r = screen.run("""
      await ready(); server.down = true; shared.confirmAnswer = false;
      await press("#nextCard [data-act=done]"); await until(() => S.q.state().status === "offline");
      await press("#logoutBtn"); await sleep(50);
      report({ asked: shared.confirms, page: location.pathname, out: server.calls.some((c) => c.path.endsWith("/logout")) });
    """, route=route())
    assert len(r["asked"]) == 1 and "עדיין לא נשלחו" in r["asked"][0]
    assert r["page"].endswith("/surveyor.html") and r["out"] is False


def test_a_refused_mark_is_shown_and_the_screen_goes_back_to_the_truth(screen):
    r = screen.run("""
      await ready(); server.refuse = "הסבב הועבר לארכיון";
      await press("#nextCard [data-act=done]"); await until(() => q(".sync-rej"));
      const seen = { bar: text(".sync-rej"), next: nextAddress() };
      await press("[data-sync=dismiss]"); await until(() => !q(".sync-rej"));
      report(seen);
    """, route=route())
    assert "הדקל 1" in r["bar"] and "הסבב הועבר לארכיון" in r["bar"] and r["next"] == "הדקל 1"


def test_an_expired_login_goes_to_the_login_page_and_remembers_the_route(screen):
    r = screen.run("""
      if (location.pathname.endsWith("login.html")) return report(new URLSearchParams(location.search).get("next"));
      if (!shared.once) { shared.once = true; await ready(); server.loggedOut = true; location.reload(); }
      await never;
    """, route=route())
    assert r == "/static/surveyor.html?surveyor=7&route=5"


# ---- injected code: text from the property file, the round and the server is shown, never run ----

def test_the_trap_really_catches_code_that_runs(screen):
    """Without this, a broken trap would make every test below pass for nothing."""
    r = screen.run("""
      await ready();
      ROUTE.evil.forEach((a) => { q("#listPane").insertAdjacentHTML("beforeend", `<i title="${a}">${a}</i>`); });
      await until(() => shared.xss.length >= 2); report({ ran: shared.xss, found: injected().length });
    """, route=route(evil=ATTACKS))
    assert {"img", "svg"} <= set(r["ran"]) and r["found"] >= 4


SAFE = """await sleep(250); return report({ ran: shared.xss, found: injected(), ...seen });"""


def assert_safe(r):
    assert r["ran"] == [], f"injected code ran: {r['ran']}"
    assert r["found"] == [], f"injected text became HTML: {r['found']}"


def evil_stop(pid, status="pending", **kw):
    return stop(pid, f"{EVIL} {pid}", status, ext_id=EVIL, info={"שימוש רשום": EVIL}, **kw)


def test_injected_text_in_the_route_stays_text_in_every_part_of_the_screen(screen):
    r = screen.run("""
      await ready();
      const seen = { who: text("#whoami"), next: nextAddress(), meta: text("#nextCard .meta"), row: listed()[0], ask: text(".gap-ask .label") };
      await press("#tabMap"); seen.popup = text("#map .fake-marker b");
      await press("#nextCard [data-act=not]"); await press(".reasons [data-reason=other]");
      await until(() => !S.q.waiting().length);
    """ + SAFE, route=route(evil_stop(1), evil_stop(2), evil_stop(3, "done", updated_at="2026-12-29T08:00:00"),
                            evil_stop(4, "not_done", reason=EVIL), neighborhood=EVIL))
    assert_safe(r)
    shown = " ".join(EVIL.split())
    assert r["who"] == "שכונת " + shown and r["next"] == shown + " 1" and r["row"] == shown + " 1"
    assert r["meta"].count(shown) == 2 and shown + " 3" in r["ask"] and shown in r["popup"]


def test_injected_text_in_a_server_message_stays_text(screen):
    r = screen.run("""
      await ready(); await press("#nextCard [data-act=done]"); await until(() => q(".sync-rej"));
      const seen = { bar: text(".sync-rej"), toast: text("#toast") };
    """ + SAFE, route=route(evil_stop(1)), server={"refuse": EVIL})
    assert_safe(r)
    assert r["bar"].count(ATTACKS[0]) == 2 and ATTACKS[0] in r["toast"]        # the address and the message


def test_injected_text_in_the_printed_sheet_stays_text(screen):
    r = screen.run("""
      await ready(); await press("#printBtn"); await until(() => prints.length);
      const seen = { sheet: q("#printSheet").textContent };
    """ + SAFE, route=route(evil_stop(1), evil_stop(2, "not_done", reason="other"), neighborhood=EVIL),
       server={"routes": [{"id": 5, "neighborhood": EVIL, "round_name": EVIL, "built_at": "x", "pending": 1}]})
    assert_safe(r)
    assert r["sheet"].count(ATTACKS[0]) == 1 + 1 + 2 * 3     # neighborhood, round name, and three cells in each row


@pytest.mark.parametrize("who", ["surveyor", "manager"])
def test_injected_names_in_the_pickers_stay_text(screen, who):
    """The surveyor's list of routes, and the list of surveyors that only a manager gets."""
    server = {"surveyor": {"id": 7, "name": EVIL}, "people": [{"id": 7, "name": EVIL}],
              "routes": [{"id": 5, "neighborhood": EVIL, "round_name": EVIL, "built_at": None, "pending": 0}]}
    if who == "manager":
        server["me"] = {"id": 1, "role": "manager", "surveyor_id": None}
    r = screen.run("""
      await until(() => q(".pick-list button"));
      const seen = { button: text(".pick-list button"), who: text("#whoami") };
    """ + SAFE, url="surveyor.html" + ("" if who == "manager" else "?surveyor=7"), server=server)
    assert_safe(r)
    assert r["button"].count(ATTACKS[0]) == (1 if who == "manager" else 2)
    if who == "surveyor":
        assert ATTACKS[0] in r["who"]


# ---- end to end: a hostile property file, the real API and the real screen ----

def test_end_to_end_a_hostile_file_reaches_the_surveyor_as_text_and_the_visit_reaches_the_manager(screen):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["מזהה נכס", "כתובת", "שכונה", "lat", "lon", "שימוש רשום", "פער"])
    for i in range(3):
        ws.append([f"X{i}", f"{EVIL} {i}", EVIL, 31.75 + i / 1000, 35.2, EVIL, 10 + i])
    buf = io.BytesIO()
    wb.save(buf)
    manager = as_manager(TestClient(app))
    r = manager.post("/api/rounds", data={"name": EVIL}, files={"file": ("p.xlsx", buf.getvalue())})
    assert r.status_code == 200, r.text
    round_id = r.json()["id"]
    sid = manager.get("/api/surveyors").json()[0]["id"]
    hood = manager.get(f"/api/rounds/{round_id}").json()["neighborhoods"][0]["neighborhood"]
    assert "<img" in hood                                      # the server keeps the text as it was written
    r = manager.put(f"/api/rounds/{round_id}/assignments", json={hood: sid})
    assert r.status_code == 200, r.text
    assert manager.post(f"/api/rounds/{round_id}/approve").status_code == 200

    make_surveyor_user(manager, "screen-e2e", sid)
    surveyor = TestClient(app)
    assert surveyor.post("/api/auth/login", json={"username": "screen-e2e", "password": SURVEYOR_PASSWORD}).status_code == 200

    out = screen.run("""
      if (!location.search.includes("route=")) { await press("[data-rid]"); await never; }
      await ready();
      const seen = { address: nextAddress() };
      await press("#nextCard [data-act=done]"); await until(() => !S.q.waiting().length && q(".gap-ask"));
      await press(".gap-ask [data-act=gap_yes]"); await until(() => !S.q.waiting().length && !q(".gap-ask"));
      seen.prog = text("#progText");
    """ + SAFE, url=f"surveyor.html?surveyor={sid}", client=surveyor)
    assert_safe(out)
    assert ATTACKS[0] in out["address"] and out["prog"] == "1 בוצעו · 0 לא בוצעו · 2 נותרו"
    live = manager.get(f"/api/rounds/{round_id}/live").json()
    assert live["totals"]["done"] == 1 and live["totals"]["pending"] == 2


# ---- opening the screen without reception ----

def test_the_saved_route_opens_without_reception_and_marks_go_out_when_it_returns(screen):
    r = screen.run("""
      await ready();
      if (!shared.reloaded) { shared.reloaded = true; server.down = true; location.reload(); await never; }
      const offline = { next: nextAddress(), list: listed().length, bar: text("#syncBar") };
      await press("#nextCard [data-act=done]"); await until(() => S.q.state().status === "offline");
      offline.after = nextAddress();
      server.down = false; server.calls.length = 0; await press("[data-sync=reconnect]");
      await until(() => !S.offline && !S.q.waiting().length);
      report({ offline, sent: marks().map((m) => m.body.action), next: nextAddress(), bar: text("#syncBar") });
    """, route=route())
    o = r["offline"]
    assert o["next"] == "הדקל 1" and o["list"] == 3 and "אין קליטה" in o["bar"] and o["after"] == "הגפן 2"
    assert r["sent"] == ["done"] and r["next"] == "הגפן 2" and not r["bar"]


def test_a_route_that_was_never_opened_says_so_without_reception(screen):
    r = screen.run("""
      if (!shared.reloaded) { await ready(); shared.reloaded = true; server.down = true; location.search = "?surveyor=7&route=6"; await never; }
      await until(() => q("#pickView [role=alert]")); report(text("#pickView [role=alert]"));
    """, route=route())
    assert "אין קליטה" in r and "עדיין לא שמור בטלפון" in r


def test_logout_deletes_the_saved_route(screen):
    r = screen.run("""
      if (location.pathname.endsWith("login.html")) return report([shared.had, localStorage.getItem("rw-route-copy")]);
      if (shared.had) await never;
      await ready(); shared.had = !!localStorage.getItem("rw-route-copy"); server.loggedOut = true;
      await press("#logoutBtn"); await never;
    """, route=route())
    assert r == [True, None]


def test_the_browser_installs_the_service_worker_and_keeps_the_screens_files(screen):
    r = screen.run("""
      await ready(); await navigator.serviceWorker.ready;
      const kept = async (f) => !!(await caches.match(new URL(f, location.href).href));
      report([await kept("surveyor.html"), await kept("surveyor.js"), await kept("style.css"), await kept("manager.html")]);
    """, route=route())
    assert r == [True, True, True, False]
