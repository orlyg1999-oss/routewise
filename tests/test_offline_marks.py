"""Marks without reception: the queue on the phone (frontend/mark-queue.js, run with Node), the page wiring, and a
replay of a queue against the real API. Synthetic data only."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from tests.auth_helpers import as_manager  # noqa: E402

from app import geocode  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_synthetic import main as make_file  # noqa: E402

geocode.geocode = lambda a: None

FRONT = Path(__file__).resolve().parent.parent / "frontend"
node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")

PRELUDE = """
const Q = require(process.argv[1]);
const store = () => { const d = {}; return { d, getItem: (k) => (k in d ? d[k] : null), setItem: (k, v) => { d[k] = String(v); } }; };
const netErr = () => Object.assign(new Error('net'), { network: true });
const httpErr = (status, detail) => Object.assign(new Error('http'), { status, detail });
// a queue with a scripted sender: `plan` is a function(item, callNumber) that returns a body or throws
function make(plan, extra = {}) {
  const timers = [], calls = [], results = [], blocked = [], idle = [];
  const storage = extra.storage === undefined ? store() : extra.storage;
  let n = 0;
  const q = Q.createMarkQueue({
    userId: extra.userId === undefined ? 7 : extra.userId, storage,
    send: async (item) => { calls.push(item.id); return plan(item, ++n); },
    setTimer: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimer: () => {},
    onResult: (i, r) => results.push([i.id, r.kind, r.mark_result || r.error || null]),
    onBlocked: (k) => blocked.push(k), onIdle: (x) => idle.push(x.sent),
  });
  return { q, timers, calls, results, blocked, idle, storage };
}
const ok = (mr) => ({ id: 1, stops: [], counts: {}, mark_result: mr || 'applied' });
const add = (q, id, action = 'done', pid = 1) => q.add({ id, routeId: 1, propertyId: pid, action, reason: action === 'not_done' ? 'locked' : null, ts: '2026-12-27T10:00:0' + id.slice(-1) + '.000Z' });
const out = (v) => process.stdout.write(JSON.stringify(v));
"""


def run_js(body):
    code = PRELUDE + "(async () => {" + body + "})().catch((e) => { console.error(e); process.exit(1); });"
    r = subprocess.run(["node", "-e", code, str(FRONT / "mark-queue.js")], capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ---- page wiring (static) ----

def test_page_loads_the_queue_before_the_screen_and_has_the_sync_bar():
    html = (FRONT / "surveyor.html").read_text(encoding="utf-8")
    scripts = re.findall(r'<script src="([^"]+)"', html)
    assert scripts.index("mark-queue.js") < scripts.index("surveyor.js")
    assert 'id="syncBar"' in html and 'aria-live="polite"' in html
    assert [s for s in scripts if s.startswith("http")] == ["https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"]


def test_print_checks_that_the_route_is_loaded_before_using_it():
    js = (FRONT / "surveyor.js").read_text(encoding="utf-8")
    body = js[js.index("async function printRoute()"):]
    assert re.match(r"async function printRoute\(\) \{\s*const r = S\.route;\s*if \(!r\) return toast\(", body)


def test_a_mark_goes_through_the_queue_and_never_straight_to_the_api():
    js = (FRONT / "surveyor.js").read_text(encoding="utf-8")
    act = js[js.index("async function act("):js.index('document.addEventListener("click"')]
    assert "S.q.add(" in act and "api(" not in act
    assert "navigator.onLine" not in js          # the browser's "online" flag is unreliable; real sends decide


# ---- the queue (Node) ----

@node
def test_marks_made_offline_are_sent_in_order_with_the_same_id_and_time_when_the_connection_returns():
    r = run_js("""
      let online = false; const seen = [];
      const m = make((item) => { if (!online) throw netErr(); seen.push([item.id, item.ts, item.action]); return ok(); });
      const a = add(m.q, 'mark-aaa1'), b = add(m.q, 'mark-bbb2', 'not_done', 2), c = add(m.q, 'mark-ccc3', 'skip', 3);
      await m.q.flush();
      const during = { waiting: m.q.waiting().map((i) => i.id), status: m.q.state().status, blocked: m.blocked.slice() };
      online = true;
      await m.q.flush();
      out({ during, seen, after: m.q.waiting().length, idle: m.idle, stored: m.storage.d[m.q.key] });
    """)
    assert r["during"] == {"waiting": ["mark-aaa1", "mark-bbb2", "mark-ccc3"], "status": "offline", "blocked": ["offline"]}
    assert [s[0] for s in r["seen"]] == ["mark-aaa1", "mark-bbb2", "mark-ccc3"]                 # first pressed, first sent
    assert [s[1] for s in r["seen"]] == ["2026-12-27T10:00:01.000Z", "2026-12-27T10:00:02.000Z", "2026-12-27T10:00:03.000Z"]
    assert r["after"] == 0 and r["idle"] == [3] and json.loads(r["stored"]) == []


@node
def test_retry_waits_longer_each_time_up_to_a_minute_and_a_server_error_is_retried_too():
    r = run_js("""
      let kind = 'net'; const m = make(() => { throw kind === 'net' ? netErr() : httpErr(503, 'x'); });
      add(m.q, 'mark-aaa1');
      for (let i = 0; i < 7; i++) { await m.q.flush(); if (i === 2) kind = '5xx'; }
      out({ delays: m.timers.map((t) => t.ms), waiting: m.q.waiting().length });
    """)
    assert r["delays"] == [2000, 4000, 8000, 16000, 32000, 60000, 60000] and r["waiting"] == 1


@node
def test_a_timer_retry_sends_by_itself_and_clears_the_queue():
    r = run_js("""
      let up = false; const m = make(() => { if (!up) throw netErr(); return ok(); });
      add(m.q, 'mark-aaa1'); await m.q.flush();
      up = true; await m.timers[0].fn(); await new Promise((r) => setTimeout(r, 20));
      out({ waiting: m.q.waiting().length, calls: m.calls });
    """)
    assert r == {"waiting": 0, "calls": ["mark-aaa1", "mark-aaa1"]}


@node
def test_login_expired_keeps_the_marks_without_retrying_until_the_same_user_is_back():
    r = run_js("""
      let loggedIn = false; const m = make(() => { if (!loggedIn) throw httpErr(401, 'x'); return ok(); });
      add(m.q, 'mark-aaa1'); add(m.q, 'mark-bbb2', 'done', 2);
      await m.q.flush();
      const stuck = { status: m.q.state().status, waiting: m.q.waiting().length, timers: m.timers.length, blocked: m.blocked, calls: m.calls.length };
      loggedIn = true; await m.q.flush();
      out({ stuck, waiting: m.q.waiting().length, rejected: m.q.rejected().length });
    """)
    assert r["stuck"] == {"status": "auth", "waiting": 2, "timers": 0, "blocked": ["auth"], "calls": 1}   # stops at the first 401
    assert r["waiting"] == 0 and r["rejected"] == 0


@node
def test_a_refused_mark_stays_visible_with_the_reason_and_does_not_block_the_rest():
    r = run_js("""
      const m = make((item) => { if (item.id === 'mark-bbb2') throw httpErr(400, 'אפשר לדלג רק על נכס שממתין'); return ok(); });
      add(m.q, 'mark-aaa1'); add(m.q, 'mark-bbb2', 'skip', 2); add(m.q, 'mark-ccc3', 'done', 3);
      await m.q.flush();
      const rej = m.q.rejected();
      const kept = JSON.parse(m.storage.d[m.q.key]).map((i) => [i.id, i.state]);
      m.q.dismiss('mark-bbb2');
      out({ calls: m.calls, rej: rej.map((i) => [i.id, i.error]), kept, waiting: m.q.waiting().length,
            results: m.results, after: m.q.rejected().length });
    """)
    assert r["calls"] == ["mark-aaa1", "mark-bbb2", "mark-ccc3"]                      # the third was still sent
    assert r["rej"] == [["mark-bbb2", "אפשר לדלג רק על נכס שממתין"]]
    assert r["kept"] == [["mark-bbb2", "rejected"]]                                    # not deleted, only the sent ones left
    assert ["mark-bbb2", "rejected", "אפשר לדלג רק על נכס שממתין"] in r["results"]
    assert r["waiting"] == 0 and r["after"] == 0                                      # gone only after the surveyor said so


@node
def test_a_refusal_without_a_text_gets_a_plain_hebrew_message_with_the_code():
    r = run_js("""
      const m = make(() => { throw httpErr(422, [{ loc: ['body'] }]); });
      add(m.q, 'mark-aaa1'); await m.q.flush();
      out(m.q.rejected()[0].error);
    """)
    assert "קוד 422" in r and "השרת לא קיבל את הסימון" in r


@node
def test_duplicate_and_stale_answers_count_as_sent_and_clear_the_queue():
    r = run_js("""
      const m = make((item, n) => ok(n === 1 ? 'duplicate' : n === 2 ? 'stale' : 'applied'));
      add(m.q, 'mark-aaa1'); add(m.q, 'mark-bbb2'); add(m.q, 'mark-ccc3');
      await m.q.flush();
      out({ waiting: m.q.waiting().length, rejected: m.q.rejected().length, results: m.results.map((x) => x[2]) });
    """)
    assert r == {"waiting": 0, "rejected": 0, "results": ["duplicate", "stale", "applied"]}


@node
def test_the_queue_belongs_to_the_logged_in_user_only():
    r = run_js("""
      const shared = store();
      const sentFor = [];
      const mk = (uid) => { const m = make((item) => { sentFor.push([uid, item.id]); return ok(); }, { storage: shared, userId: uid }); return m; };
      const a = mk(7); add(a.q, 'mark-aaa1');                       // user 7 marks, with no reception: it stays on the phone
      const b = mk(8);                                              // user 8 logs in on the same phone
      const seenByB = b.q.waiting().length;
      add(b.q, 'mark-bbb2'); await b.q.flush();
      const keys = Object.keys(shared.d).sort();
      // a stored item that claims another user is ignored even under this user's key
      shared.d['rw-marks-queue:8'] = JSON.stringify([{ id: 'mark-evil9', userId: 7, routeId: 1, propertyId: 1, action: 'done', ts: 'x', state: 'waiting' }]);
      const b2 = mk(8); await b2.q.flush();
      const a2 = mk(7); await a2.q.flush();                         // user 7 comes back
      out({ seenByB, keys, sentFor, key7: JSON.parse(shared.d['rw-marks-queue:7']).length });
    """)
    assert r["seenByB"] == 0                                                        # user 8 does not even see user 7's marks
    assert r["keys"] == ["rw-marks-queue:7", "rw-marks-queue:8"]
    assert r["sentFor"] == [[8, "mark-bbb2"], [7, "mark-aaa1"]]                     # each sent only by its own user
    assert r["key7"] == 0


@node
def test_only_ids_action_reason_and_time_are_kept_on_the_phone():
    r = run_js("""
      const m = make(() => { throw netErr(); });
      m.q.add({ id: 'mark-aaa1', routeId: 4, propertyId: 9, action: 'not_done', reason: 'locked',
                address: 'רחוב סודי 1', ext_id: '555', info: { שם: 'x' }, name: 'y' });
      await m.q.flush();
      out(JSON.parse(m.storage.d[m.q.key])[0]);
    """)
    assert set(r) == {"id", "userId", "routeId", "propertyId", "action", "reason", "ts", "state", "error"}
    assert r["reason"] == "locked" and "סודי" not in json.dumps(r, ensure_ascii=False)


@node
def test_marks_still_work_when_the_phone_refuses_to_store_them():
    r = run_js("""
      const bad = { getItem: () => null, setItem: () => { throw new Error('quota'); } };
      let up = false; const m = make(() => { if (!up) throw netErr(); return ok(); }, { storage: bad });
      add(m.q, 'mark-aaa1'); add(m.q, 'mark-bbb2');
      await m.q.flush();
      const st = { waiting: m.q.waiting().length, persistent: m.q.state().persistent };
      up = true; await m.q.flush();
      out({ st, after: m.q.waiting().length, calls: m.calls });
    """)
    assert r["st"] == {"waiting": 2, "persistent": False}                             # the screen can warn
    assert r["after"] == 0 and r["calls"][-2:] == ["mark-aaa1", "mark-bbb2"]


@node
def test_damaged_stored_data_does_not_break_the_page():
    r = run_js("""
      const s = store(); s.d['rw-marks-queue:7'] = '{not json';
      const m = make(() => ok(), { storage: s });
      add(m.q, 'mark-aaa1'); await m.q.flush();
      s.d['rw-marks-queue:7'] = JSON.stringify([{ id: 1 }, null, 'x']);
      out({ waiting: m.q.waiting().length });
    """)
    assert r == {"waiting": 0}


@node
def test_flush_called_twice_at_once_sends_each_mark_once():
    r = run_js("""
      const m = make(async () => { await new Promise((r) => setTimeout(r, 10)); return ok(); });
      add(m.q, 'mark-aaa1'); add(m.q, 'mark-bbb2');
      await Promise.all([m.q.flush(), m.q.flush(), m.q.flush()]);
      out(m.calls);
    """)
    assert r == ["mark-aaa1", "mark-bbb2"]


@node
def test_a_mark_added_while_sending_is_picked_up_by_the_same_run():
    r = run_js("""
      let first = true;
      const m = make(async () => { if (first) { first = false; add(m.q, 'mark-bbb2', 'done', 2); } return ok(); });
      add(m.q, 'mark-aaa1'); await m.q.flush();
      out({ calls: m.calls, waiting: m.q.waiting().length });
    """)
    assert r == {"calls": ["mark-aaa1", "mark-bbb2"], "waiting": 0}


# ---- the sender: only a real answer from our server counts as sent ----

@node
def test_a_portal_page_a_redirect_or_a_broken_answer_never_counts_as_sent():
    r = run_js("""
      const item = { id: 'mark-aaa1', routeId: 3, propertyId: 5, action: 'not_done', reason: 'locked', ts: '2026-12-27T10:00:00.000Z' };
      const res = (o) => ({ ok: true, status: 200, redirected: false, json: async () => ({ id: 3, stops: [] }), ...o });
      const tryIt = async (f) => { try { const b = await Q.httpSender(f)(item); return ['ok', b.id]; }
        catch (e) { return [e.network ? 'network' : 'http', e.status || null, e.detail || null]; } };
      let sentBody, sentUrl;
      const good = await tryIt(async (url, init) => { sentUrl = url; sentBody = JSON.parse(init.body); return res({}); });
      out({
        good, sentUrl, sentBody,
        portalHtml: await tryIt(async () => res({ json: async () => { throw new Error('html'); } })),
        notARoute: await tryIt(async () => res({ json: async () => ({ hello: 1 }) })),
        redirected: await tryIt(async () => res({ redirected: true })),
        dead: await tryIt(async () => { throw new TypeError('Failed to fetch'); }),
        s401: await tryIt(async () => res({ ok: false, status: 401, json: async () => ({ detail: 'x' }) })),
        s400: await tryIt(async () => res({ ok: false, status: 400, json: async () => ({ detail: 'אין' }) })),
        s502: await tryIt(async () => res({ ok: false, status: 502, json: async () => { throw new Error('html'); } })),
      });
    """)
    assert r["good"] == ["ok", 3] and r["sentUrl"] == "/api/routes/3/stops/5"
    assert r["sentBody"] == {"action": "not_done", "reason": "locked", "client_mark_id": "mark-aaa1",
                             "client_ts": "2026-12-27T10:00:00.000Z"}                    # the same id and time on every attempt
    for k in ("portalHtml", "notARoute", "redirected", "dead"):
        assert r[k][0] == "network", k
    assert r["s401"] == ["http", 401, "x"] and r["s400"] == ["http", 400, "אין"] and r["s502"] == ["http", 502, None]


@node
def test_a_request_that_is_never_answered_times_out_and_the_queue_goes_on():
    r = run_js("""
      const item = { id: 'mark-aaa1', routeId: 3, propertyId: 5, action: 'done', reason: null, ts: '2026-12-27T10:00:00.000Z' };
      const fire = [];                        // the sender's own (fake) timers
      const sender = (f) => Q.httpSender(f, { setTimer: (fn, ms) => { fire.push({ fn, ms }); return fire.length; }, clearTimer: () => {} });
      const kind = async (p) => { try { await p; return 'ok'; } catch (e) { return e.network ? 'network' : 'http'; } };
      // 1. no answer at all, and the fetch even ignores the abort signal
      let sig1;
      const p1 = sender(async (u, init) => { sig1 = init.signal; return new Promise(() => {}); })(item);
      await Promise.resolve(); fire[0].fn();
      const k1 = await kind(p1);
      // 2. headers arrive, but the body never does (the page stays stuck without a time limit)
      const p2 = sender(async () => ({ ok: true, status: 200, redirected: false, json: () => new Promise(() => {}) }))(item);
      await new Promise((r) => setImmediate(r)); fire[1].fn();
      const k2 = await kind(p2);
      // 3. a fetch that honors the signal rejects with AbortError while reading the body
      let rejectBody;
      const p3 = sender(async (u, init) => ({ ok: true, status: 200, redirected: false,
        json: () => new Promise((_, rej) => { init.signal.addEventListener('abort', () => rej(Object.assign(new Error('abort'), { name: 'AbortError' }))); }) }))(item);
      await new Promise((r) => setImmediate(r)); fire[2].fn();
      const k3 = await kind(p3);
      // 4. a good answer clears the timer and is not hurt by it
      const cleared = []; 
      const good = await Q.httpSender(async () => ({ ok: true, status: 200, redirected: false, json: async () => ({ id: 3, stops: [] }) }),
        { setTimer: () => 99, clearTimer: (h) => cleared.push(h) })(item);
      out({ k1, k2, k3, aborted: sig1.aborted, ms: fire.map((x) => x.ms), goodId: good.id, cleared });
    """)
    assert r["k1"] == r["k2"] == r["k3"] == "network"
    assert r["aborted"] is True and r["ms"] == [20000, 20000, 20000]
    assert r["goodId"] == 3 and r["cleared"] == [99]


@node
def test_a_stuck_request_does_not_block_the_queue_and_loses_no_mark():
    r = run_js("""
      const retry = [], fire = [];
      let calls = 0;
      const fetchFn = async (url, init) => {
        calls += 1;
        if (calls === 1) return new Promise(() => {});                    // the first mark never gets an answer
        return { ok: true, status: 200, redirected: false, json: async () => ({ id: 1, stops: [], mark_result: 'applied' }) };
      };
      const q = Q.createMarkQueue({
        userId: 7, storage: store(),
        send: Q.httpSender(fetchFn, { setTimer: (fn, ms) => { fire.push(fn); return fire.length; }, clearTimer: () => {} }),
        setTimer: (fn, ms) => { retry.push({ fn, ms }); return retry.length; }, clearTimer: () => {},
      });
      add(q, 'mark-aaa1'); add(q, 'mark-bbb2', 'done', 2);
      const flushing = q.flush();
      await new Promise((r) => setImmediate(r));
      const stuck = { waiting: q.waiting().length, status: q.state().status };      // waiting for the answer
      fire[0]();                                                                       // 20 seconds pass
      await flushing;
      const afterTimeout = { waiting: q.waiting().map((i) => i.id), status: q.state().status, retryIn: retry.map((x) => x.ms) };
      retry[0].fn();                                                                   // the growing delay is over
      await new Promise((r) => setTimeout(r, 20));
      out({ stuck, afterTimeout, waitingEnd: q.waiting().length, calls });
    """)
    assert r["stuck"] == {"waiting": 2, "status": "sending"}
    # the stuck mark is kept (not deleted, not rejected), the queue is "offline" and tries again after 2 s
    assert r["afterTimeout"] == {"waiting": ["mark-aaa1", "mark-bbb2"], "status": "offline", "retryIn": [2000]}
    assert r["waitingEnd"] == 0 and r["calls"] == 3


@node
def test_the_summary_counts_every_mark_that_was_sent_including_the_first():
    r = run_js("""
      out({
        three: Q.batchNotice({ sent: 3, shownOwn: true, hadReject: false }),     // 3 were waiting: the first used to be left out
        two: Q.batchNotice({ sent: 2, shownOwn: false, hadReject: false }),
        one: Q.batchNotice({ sent: 1, shownOwn: false, hadReject: false }),
        oneOwn: Q.batchNotice({ sent: 1, shownOwn: true, hadReject: false }),    // its own message was already shown
        none: Q.batchNotice({ sent: 0, shownOwn: false, hadReject: false }),
        rejected: Q.batchNotice({ sent: 3, shownOwn: false, hadReject: true }),  // the refusal message stays on screen
      });
    """)
    assert r == {"three": "נשלחו 3 סימונים שנשמרו בטלפון", "two": "נשלחו 2 סימונים שנשמרו בטלפון",
                 "one": "נשלח סימון אחד שנשמר בטלפון", "oneOwn": None, "none": None, "rejected": None}


def test_the_page_counts_every_sent_mark_and_uses_the_shared_summary():
    js = (FRONT / "surveyor.js").read_text(encoding="utf-8")
    assert "MarkQueue.batchNotice(" in js
    sent_branch = js[js.index('if (res.kind === "sent")'):js.index("} else {", js.index('if (res.kind === "sent")'))]
    # counted before any branch that depends on the kind of message, so the pressed mark is counted too
    assert sent_branch.index("S.bgSent += 1") < sent_branch.index('res.mark_result === "duplicate"')


def test_messages_on_the_surveyor_screen_do_not_address_one_gender():
    text = "\n".join((FRONT / f).read_text(encoding="utf-8") for f in ("surveyor.js", "surveyor.html", "mark-queue.js"))
    # feminine imperatives / futures such as "תסגרי", "תיכנסי", "לחצי", "בחרי", "הקישי"
    assert not re.search(r"(?<![א-ת])ת[א-ת]{1,7}י(?![א-ת])", text)
    for bad in ("לחצי", "בחרי", "הקישי", "המתיני", "שימי", "וודאי", "ודאי", "אל תסגרי", "כשתיכנסי"):
        assert bad not in text, bad
    assert "אין לסגור את הדף" in text and "בכניסה הבאה" in text


# ---- what the surveyor sees: the server's route plus the waiting marks ----

@node
def test_waiting_marks_show_on_the_route_without_changing_the_servers_copy():
    r = run_js("""
      const stop = (id, seq, status = 'pending') => ({ property_id: id, seq, status, reason: null, skips: 0, updated_at: null });
      const base = { id: 1, stops: [stop(1, 1), stop(2, 2), stop(3, 3), stop(4, 4, 'done')], counts: {} };
      const copy = JSON.stringify(base);
      const items = [
        { routeId: 1, propertyId: 1, action: 'done', ts: 'T1', state: 'waiting' },
        { routeId: 1, propertyId: 2, action: 'skip', ts: 'T2', state: 'waiting' },
        { routeId: 1, propertyId: 4, action: 'undo', ts: 'T3', state: 'waiting' },
        { routeId: 1, propertyId: 3, action: 'not_done', reason: 'locked', ts: 'T4', state: 'waiting' },
        { routeId: 1, propertyId: 3, action: 'done', ts: 'T5', state: 'rejected' },     // refused marks are not applied
        { routeId: 2, propertyId: 1, action: 'done', ts: 'T6', state: 'waiting' },      // another route
      ];
      const v = Q.applyQueued(base, items);
      out({ untouched: JSON.stringify(base) === copy, order: v.stops.map((s) => s.property_id),
            status: Object.fromEntries(v.stops.map((s) => [s.property_id, s.status])),
            queued: v.stops.filter((s) => s.queued).map((s) => s.property_id), counts: v.counts,
            reason3: v.stops.find((s) => s.property_id === 3).reason, skips2: v.stops.find((s) => s.property_id === 2).skips });
    """)
    assert r["untouched"] is True
    assert r["status"] == {"1": "done", "2": "pending", "3": "not_done", "4": "pending"}
    assert r["order"] == [1, 3, 4, 2]                                    # the skipped stop moved to the end
    assert r["queued"] == [1, 3, 4, 2] and r["skips2"] == 1 and r["reason3"] == "locked"
    assert r["counts"] == {"pending": 2, "done": 1, "not_done": 1}


# ---- a queue replayed against the real API ----

def _route(c):
    path = os.path.join(tempfile.mkdtemp(), "p.xlsx")
    make_file(path)
    with open(path, "rb") as f:
        rnd = c.post("/api/rounds", data={"name": "סבב ללא קליטה"}, files={"file": ("p.xlsx", f.read())}).json()
    rid, hood = rnd["id"], rnd["neighborhoods"][0]["neighborhood"]
    c.put(f"/api/rounds/{rid}/assignments", json={hood: 2})
    c.post(f"/api/rounds/{rid}/approve")
    route_id = next(r["id"] for r in c.get("/api/surveyor/2/routes").json()["routes"] if r["round_id"] == rid)
    route = c.post(f"/api/routes/{route_id}/open", json={}).json()
    return route_id, [s["property_id"] for s in route["stops"]]


def _at(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def test_a_queue_sent_late_and_sent_again_after_a_lost_answer_ends_in_the_right_state():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    p0, p1, p2, p3 = pids[:4]
    # what a phone without reception collected, oldest first, each with the time of the press
    queue = [
        ("skip", p0, None, _at(40)),         # skipped, then visited later and marked done
        ("done", p1, None, _at(35)),
        ("not_done", p2, "locked", _at(30)),
        ("done", p0, None, _at(20)),
        ("done", p3, None, _at(15)),
        ("undo", p3, None, _at(10)),         # changed their mind
        ("skip", p1, None, _at(5)),          # a skip for a stop already done: refused
    ]
    items = [{"id": uuid.uuid4().hex, "action": a, "pid": p, "reason": r, "ts": t} for a, p, r, t in queue]

    def send(i):
        body = {"action": i["action"], "reason": i["reason"], "client_mark_id": i["id"], "client_ts": i["ts"]}
        return c.post(f"/api/routes/{rid}/stops/{i['pid']}", json=body)

    first = [send(i) for i in items]
    assert [r.status_code for r in first] == [200, 200, 200, 200, 200, 200, 400]      # only the last is refused
    again = [send(i) for i in items]                                                   # the phone sends everything again
    assert [r.status_code for r in again[:6]] == [200] * 6
    assert [r.json()["mark_result"] for r in again[:6]] == ["duplicate"] * 6
    assert again[6].status_code == 400                                                  # refused again, same reason

    route = c.get(f"/api/routes/{rid}").json()
    status = {s["property_id"]: (s["status"], s["reason"], s["skips"]) for s in route["stops"]}
    assert status[p0] == ("done", None, 1) and status[p1] == ("done", None, 0)
    assert status[p2] == ("not_done", "locked", 0) and status[p3] == ("pending", None, 0)
    with get_conn() as conn:
        n = conn.execute("SELECT COUNT(*) FROM visit_events WHERE route_id = ? AND action != 'reroute'", (rid,)).fetchone()[0]
    assert n == 6                                                                       # every mark recorded once
