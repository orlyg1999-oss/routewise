"""Opening the surveyor screen without reception: the service worker (frontend/sw.js) and the saved route
(frontend/route-cache.js), both run with Node. Synthetic data only."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONT = Path(__file__).resolve().parent.parent / "frontend"
node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")


def read(name):
    return (FRONT / name).read_text(encoding="utf-8")


def run_js(prelude, body, path):
    code = prelude + "(async () => {" + body + "})().catch((e) => { console.error(e); process.exit(1); });"
    r = subprocess.run(["node", "-e", code, str(FRONT / path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ---- the saved route ----

CACHE_JS = """
const { createRouteCache, KEY, MAX_AGE_MS } = require(process.argv[1]);
const d = {}; let t = 1e12, full = false;
const storage = { getItem: (k) => (k in d ? d[k] : null), removeItem: (k) => { delete d[k]; },
  setItem: (k, v) => { if (full) throw new Error('full'); d[k] = String(v); } };
const c = createRouteCache({ storage, now: () => t });
const me = (id, role = 'surveyor') => ({ id, role, full_name: 'דמו', surveyor_id: id, username: 'u' + id });
const out = (v) => process.stdout.write(JSON.stringify(v));
"""


@node
def test_route_is_kept_for_the_same_user_only():
    r = run_js(CACHE_JS, """
      c.saveUser(me(1)); c.saveList({ surveyor: { id: 1 }, routes: [{ id: 5 }, { id: 6 }] });
      c.saveRoute({ id: 5, built: true, stops: [] }); c.saveRoute({ id: 6, built: false });
      const same = [c.user().id, c.list().routes.length, c.route(5).id, c.route(6)];
      c.saveUser(me(1)); const again = c.route(5).id;
      c.saveUser(me(2)); const other = [c.user().id, c.list(), c.route(5)];
      out({ same, again, other });
    """, "route-cache.js")
    assert r == {"same": [1, 2, 5, None], "again": 5, "other": [2, None, None]}


@node
def test_copy_expires_and_is_deleted():
    r = run_js(CACHE_JS, """
      c.saveUser(me(1)); c.saveRoute({ id: 5, built: true });
      t += MAX_AGE_MS - 1; const before = !!c.route(5);
      t += 1; const after = c.route(5); out({ before, after, left: Object.keys(d) });
    """, "route-cache.js")
    assert r == {"before": True, "after": None, "left": []}


@node
def test_manager_blocked_storage_and_damaged_copy_leave_nothing():
    r = run_js(CACHE_JS, """
      c.saveRoute({ id: 5, built: true }); const noUser = Object.keys(d).length;
      c.saveUser(me(1)); c.saveUser(me(9, 'manager')); const manager = Object.keys(d).length;
      c.saveUser(me(1)); full = true; c.saveRoute({ id: 5, built: true }); const fullStorage = Object.keys(d).length;
      full = false; d[KEY] = '{broken'; const damaged = c.user();
      const blocked = createRouteCache({ storage: null }); blocked.saveUser(me(1));
      out({ noUser, manager, fullStorage, damaged, blocked: blocked.user() });
    """, "route-cache.js")
    assert r == {"noUser": 0, "manager": 0, "fullStorage": 0, "damaged": None, "blocked": None}


@node
def test_route_that_was_taken_away_is_forgotten():
    r = run_js(CACHE_JS, """
      c.saveUser(me(1)); c.saveRoute({ id: 5, built: true }); c.saveRoute({ id: 6, built: true });
      c.saveList({ surveyor: { id: 1 }, routes: [{ id: 6 }] }); out([c.route(5), c.route(6).id]);
    """, "route-cache.js")
    assert r == [None, 6]


def test_logout_and_login_page_delete_the_copy():
    common = read("common.js")
    key = re.search(r'const KEY = "([^"]+)"', read("route-cache.js")).group(1)
    assert f'removeItem("{key}")' in common
    for fn in ("function goToLogin() {", "async function logout() {"):
        assert common[common.index(fn):].split("\n")[1].strip() == "forgetSavedRoute();"


# ---- the service worker ----

def test_every_file_of_the_screen_is_saved():
    html, sw = read("surveyor.html"), read("sw.js")
    files = re.findall(r'<(?:script src|link rel="stylesheet" href)="([^"]+)"', html)
    assert len(files) > 6
    for image in re.findall(r'url\("([\w-]+\.svg)"\)', read("style.css")):
        assert f'"{image}"' in sw, image
    shell = re.search(r"const SHELL = \[(.*?)\]", sw, re.S).group(1)
    leaflet = re.search(r'const LEAFLET = "([^"]+)"', sw).group(1)
    for f in files:
        if "fonts.googleapis.com" in f:
            continue                                # loads in the background; the phone's own font is the fallback
        if f.startswith("http"):
            assert f.startswith(leaflet) and f'LEAFLET + "{f[len(leaflet):]}"' in sw, f
        else:
            assert f'"{f}"' in shell and (FRONT / f).exists(), f


SW_JS = """
const vm = require('vm'), fs = require('fs');
const store = new Map(), on = {}, waits = []; let net;
const res = (body, o = {}) => ({ body, ok: (o.status || 200) < 400, status: 200, redirected: false, type: 'basic',
  clone() { return this; }, ...o });
const cache = { match: async (u) => store.get(u), put: async (u, r) => { store.set(u, r); } };
const ctx = { URL, Promise, Error, console, setTimeout: (f) => setTimeout(f, 20), clearTimeout,
  caches: { open: async () => cache, keys: async () => [], delete: async () => true },
  Response: { redirect: (u) => ({ redirectedTo: u }) },
  fetch: (r) => net(typeof r === 'string' ? r : r.url),
  self: { location: { href: 'http://x/static/sw.js' }, addEventListener: (n, f) => { on[n] = f; },
          skipWaiting: async () => {}, clients: { claim: async () => {} } } };
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const install = async () => { let p; on.install({ waitUntil: (x) => { p = x; } }); await p; };
const get = async (path, o = {}) => { let p; on.fetch({ request: { url: 'http://x' + path, method: 'GET', mode: 'no-cors', ...o },
  respondWith: (x) => { p = x; }, waitUntil: (x) => waits.push(x) }); return p === undefined ? 'browser' : p; };
const down = async () => { throw new TypeError('offline'); };
const out = (v) => process.stdout.write(JSON.stringify(v));
"""


@node
def test_new_version_wins_online_and_the_saved_one_serves_offline():
    r = run_js(SW_JS, """
      net = async () => res('v1'); await install();
      net = async () => res('v2'); const online = (await get('/static/surveyor.html?surveyor=2&route=5')).body;
      net = down; const offline = (await get('/static/surveyor.html?route=9')).body;
      net = async () => res('bad gateway', { status: 502 }); const broken = (await get('/static/surveyor.js')).body;
      net = () => new Promise(() => {}); const stuck = (await get('/static/style.css')).body;
      out({ online, offline, broken, stuck });
    """, "sw.js")
    assert r == {"online": "v2", "offline": "v2", "broken": "v1", "stuck": "v1"}


@node
def test_api_and_other_pages_are_left_to_the_browser():
    r = run_js(SW_JS, """
      net = async () => res('x'); await install();
      out([await get('/api/auth/me'), await get('/api/routes/5'), await get('/static/manager.html', { mode: 'navigate' }),
           await get('/static/surveyor.js', { method: 'POST' })]);
    """, "sw.js")
    assert r == ["browser"] * 4


@node
def test_login_page_leads_to_the_route_only_when_offline():
    r = run_js(SW_JS, """
      net = async () => res('login'); await install();
      const online = (await get('/static/login.html', { mode: 'navigate' })).body;
      net = down; const offline = (await get('/static/login.html', { mode: 'navigate' })).redirectedTo;
      out([online, offline]);
    """, "sw.js")
    assert r == ["login", "http://x/static/surveyor.html"]


@node
def test_missing_map_library_or_decoration_does_not_stop_it_and_a_foreign_page_is_not_saved():
    r = run_js(SW_JS, """
      net = async (u) => { if (u.includes('cdnjs')) throw new Error('blocked'); if (u.endsWith('.svg')) return res('', { status: 404 }); return res('ok'); };
      await install(); const files = store.size;
      net = async () => res('wifi login', { redirected: true }); await get('/static/surveyor.js');
      await Promise.all(waits); net = down;
      out([files, (await get('/static/surveyor.js')).body]);
    """, "sw.js")
    assert r == [9, "ok"]


# ---- the screen ----

def test_screen_asks_the_server_first_and_registers_only_for_surveyors():
    js = read("surveyor.js")
    fn = js[js.index("async function serverOrCopy("):js.index("const loadMe")]
    assert fn.index("await load(path, isOurs)") < fn.index("goOffline()")
    assert "if (!noAnswer(e) || !saved()) throw e;" in fn       # a refusal (401, 403) never falls back to the copy
    assert re.search(r'me\.role === "surveyor" && "serviceWorker" in navigator', js)
