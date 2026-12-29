// Loaded before the screen's own scripts (see browser_harness.py). It gives a test: a fake server, a trap for
// injected code, a stand-in for the map library, and helpers that use the screen the way a person does.
const shared = parent.shared;             // survives a reload of the screen
const errors = [];
addEventListener("error", (e) => { if (e.message) errors.push(e.message); });
addEventListener("unhandledrejection", (e) => errors.push(String((e.reason && e.reason.message) || e.reason)));

// ---------- the trap: injected code calls xss() ----------
shared.xss = shared.xss || [];
window.xss = (where) => { shared.xss.push(String(where)); };
window.alert = (m) => window.xss("alert " + m);

// ---------- the browser's own dialogs ----------
shared.confirms = shared.confirms || [];
shared.confirmAnswer = shared.confirmAnswer ?? true;
window.confirm = (m) => { shared.confirms.push(m); return shared.confirmAnswer; };
const prints = [];
window.print = () => { prints.push(1); };
shared.position = shared.position || null;  // null: the phone gives no location
Object.defineProperty(navigator, "geolocation", { value: {
  getCurrentPosition: (ok, no) => setTimeout(() => { const p = shared.position; p ? ok({ coords: { latitude: p[0], longitude: p[1] } }) : no({}); }, 5) } });

// ---------- the map: popups and icons become real HTML, as Leaflet does ----------
// Each map remembers its element (the surveyor's "map", the manager's "rankMap" and "liveMap"), and its markers are
// drawn inside it. Popups and tooltips become real HTML there, as Leaflet does.
const map = { markers: [], tiles: [] };
function fakeMarker(html) {
  return {
    bindPopup(h) { this.popup = h; return this; },
    bindTooltip(h) { this.tooltip = h; return this; },
    on() { return this; },
    addTo(layer) {
      const el = document.createElement("div");
      el.className = "fake-marker";
      el.innerHTML = html + (this.popup || "") + (this.tooltip ? `<span class="fake-tooltip">${this.tooltip}</span>` : "");
      document.getElementById((layer && layer.el) || "map").append(el);
      map.markers.push(el);
      return this;
    },
  };
}
window.L = {
  map: (el) => ({ el, fitBounds() {}, invalidateSize() {}, setView() { return this; } }),
  tileLayer: (u) => { map.tiles.push(u); return { addTo() {} }; },
  layerGroup: () => ({
    addTo(m) { this.el = m && m.el; return this; },
    clearLayers() {
      const id = this.el || "map";   // only this layer's markers: the manager screen has two maps
      map.markers = map.markers.filter((x) => x.isConnected && x.parentElement.id !== id);
      document.querySelectorAll(`#${id} .fake-marker`).forEach((x) => x.remove());
    },
  }),
  divIcon: (o) => o,
  polyline: () => ({ addTo() {} }),
  marker: (at, o) => fakeMarker(o.icon.html),
  circleMarker: () => fakeMarker(""),
};

// ---------- the fake server ----------
const copy = (x) => JSON.parse(JSON.stringify(x));
const server = shared.server = shared.server || {
  me: { id: 3, role: "surveyor", surveyor_id: 7, username: "s" }, surveyor: { id: 7, name: "סוקר בדיקה" },
  route: ROUTE, routes: [], people: [], calls: [], down: false, refuse: null, loggedOut: false, ...SERVER,
};
function answer(method, path, body) {
  if (server.loggedOut && !path.startsWith("/api/auth/status")) return [401, { detail: "יש להתחבר" }];
  const r = server.route;
  let m;
  if (path === "/api/auth/me") return [200, server.me];
  if (path === "/api/auth/status") return [200, { setup_needed: false }];
  if (path === "/api/auth/logout") return [200, {}];
  if (path === "/api/surveyors") return [200, server.people];
  if (/^\/api\/surveyor\/\d+\/routes$/.test(path)) return [200, { surveyor: server.surveyor, routes: server.routes }];
  if (/^\/api\/routes\/\d+$/.test(path)) return [200, r];
  if (/\/open$/.test(path)) { r.built = true; r.start.source = body.lat === undefined ? "centroid" : "gps"; return [200, r]; }
  if (/\/reroute$/.test(path)) {
    r.start.source = "reroute"; r.rerouted_at = "2026-12-29T08:00:00";
    const open = r.stops.filter((s) => s.status === "pending").reverse();
    open.forEach((s, i) => { s.seq = 100 + i; });
  } else if ((m = path.match(/\/stops\/(\d+)(\/gap)?$/))) {
    if (server.refuse) return [400, { detail: server.refuse }];
    const s = r.stops.find((x) => x.property_id === +m[1]);
    if (m[2]) s.gap = body.found;
    else if (body.action === "skip") { s.seq = Math.max(...r.stops.map((x) => x.seq)) + 1; s.skips += 1; }
    else {
      s.status = body.action === "undo" ? "pending" : body.action;
      s.reason = body.reason; s.gap = null; s.updated_at = body.client_ts;
    }
  } else return [404, { detail: "not found" }];
  r.stops.sort((a, b) => a.seq - b.seq);
  r.counts = { pending: 0, done: 0, not_done: 0 };
  r.stops.forEach((s) => { r.counts[s.status] += 1; });
  return [200, { ...r, mark_result: "applied" }];
}
const realFetch = window.fetch.bind(window);
if (!REAL_API) window.fetch = async (path, init = {}) => {
  const method = init.method || "GET", body = init.body ? JSON.parse(init.body) : null;
  if (method === "POST") server.calls.push({ path, body: copy(body) });
  if (server.down) throw new TypeError("Failed to fetch");
  const [status, data] = copy(answer(method, path, body));
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
};

// ---------- helpers for the scenarios ----------
const q = (sel) => document.querySelector(sel);
const all = (sel) => [...document.querySelectorAll(sel)];
const text = (sel) => { const e = typeof sel === "string" ? q(sel) : sel; return e ? e.innerText.replace(/\s+/g, " ").trim() : null; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const never = new Promise(() => {});       // the page is about to change: the scenario goes on in the next one
async function until(what, name) {
  for (let i = 0; i < 400; i++) { const v = what(); if (v) return v; await sleep(15); }
  throw new Error("waited too long for: " + (name || what));
}
// Press like a person: only a button that is there, visible and not disabled.
async function press(sel) {
  const b = await until(() => all(sel).find((x) => !x.disabled && x.offsetParent), "button " + sel);
  b.focus();
  b.click();
}
const nextAddress = () => text("#nextCard .addr");
const listed = () => all("#listPane .stop").map((s) => text(s.querySelector(".a b")));
const marks = () => server.calls.filter((c) => c.path.includes("/stops/"));
const ready = () => until(() => q("#nextCard .addr") || q("#nextCard .finished"), "the route");
// Elements that injected text could have created. The screens never create these from data themselves.
const injected = () => all("body img, body svg, body iframe, body [onclick*=xss], body [onerror], body [onload], body [onmouseover], body a[href^='javascript'], #main script, #printSheet script").map((e) => e.outerHTML);

async function send(data) {
  await realFetch("/__result", { method: "POST", body: JSON.stringify({ errors, ...data }) });
}
let reported = false;
async function report(value) {
  if (reported) return;
  reported = true;
  await send({ value });
}
function start(scenario) {
  const go = () => scenario().catch((e) => { if (!reported) { reported = true; send({ failed: e.message }); } });
  if (document.readyState === "complete") go(); else addEventListener("load", go);
}
