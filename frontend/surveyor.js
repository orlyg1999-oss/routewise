// Surveyor screen: one-hand, glanceable. Next property on top, then list / map.
const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
// S.base is the route as the server last told us; S.route is what the surveyor sees: S.base plus the marks that
// are still waiting on the phone to be sent (see mark-queue.js).
const S = { route: null, base: null, q: null, map: null, layer: null, showReasons: false, lockUntil: 0, pressed: {}, bgSent: 0,
  offline: false, sentCount: 0 };
const REASONS = [["locked", "נעול"], ["no_answer", "אין מענה"], ["refused", "סירוב"], ["other", "אחר"]];
const REASON_LABEL = Object.fromEntries(REASONS);

// ---------- opening without reception: the server first, and the copy on this phone when it does not answer ----------
const LOAD_TIMEOUT_MS = 10000, RECONNECT_MS = 30000;
const copy = RouteCache.createRouteCache({ storage: phoneStorage() });

function phoneStorage() {
  try { return window.localStorage; } catch (e) { return null; }
}

// No answer, or an answer that is not from our server (a Wi-Fi login page): the same as no reception.
const noAnswer = (e) => e.network === true || e.status >= 500;

async function load(path, isOurs) {
  const r = await api(path, { timeoutMs: LOAD_TIMEOUT_MS });
  if (!isOurs(r)) throw noConnection();
  return r;
}

// isOurs checks the answer, keep saves it on the phone, saved reads the phone's copy.
async function serverOrCopy(path, isOurs, keep, saved) {
  if (S.offline && saved()) return saved();   // already known: do not make the surveyor wait for each request
  try {
    const r = await load(path, isOurs);
    keep(r);
    return r;
  } catch (e) {
    if (!noAnswer(e) || !saved()) throw e;
    goOffline();
    return saved();
  }
}

const loadMe = () => serverOrCopy("/api/auth/me", (r) => Number.isInteger(r.id), copy.saveUser, copy.user);
const loadList = (sid) => serverOrCopy(`/api/surveyor/${sid}/routes`, (r) => Array.isArray(r.routes), copy.saveList,
  () => { const l = copy.list(); return l && l.surveyor.id === sid ? l : null; });
const loadRoute = (rid) => serverOrCopy(`/api/routes/${rid}`, (r) => r.id === rid, copy.saveRoute, () => copy.route(rid));

function goOffline() {
  S.offline = true;
  clearTimeout(S.reconnectTimer);
  S.reconnectTimer = setTimeout(reconnect, RECONNECT_MS);
  if (S.q) renderSync();
}

function backOnline() {
  S.offline = false;
  clearTimeout(S.reconnectTimer);
  renderSync();
}

// The screen was opened from the phone's copy: get the real route as soon as the server answers.
async function reconnect() {
  if (!S.offline || S.reconnecting) return;
  S.reconnecting = true;
  const sent = S.sentCount;
  try {
    const me = await load("/api/auth/me", (r) => Number.isInteger(r.id));
    if (me.id !== S.userId || !S.base) return location.reload();
    const r = await load(`/api/routes/${S.base.id}`, (x) => x.id === S.base.id);
    copy.saveUser(me);
    if (S.sentCount === sent) {  // otherwise the answer to a mark sent meanwhile is newer than this one
      copy.saveRoute(r);
      setBase(r);
    }
    backOnline();
    S.q.flush();
  } catch (e) {
    if (noAnswer(e)) goOffline();
    else { backOnline(); toast(e.message, true); }
  } finally {
    S.reconnecting = false;
  }
}

function showLoadError(e) {
  show("pickView");
  const text = noAnswer(e) ? "אין קליטה, והמסלול הזה עדיין לא שמור בטלפון. מסלול נשמר אחרי שפותחים אותו פעם אחת עם קליטה."
    : e.message;
  $("pickView").innerHTML = `<p role="alert" style="font-size:17px">${esc(text)}</p>
    <button type="button" class="primary" onclick="location.reload()">ניסיון נוסף</button>`;
}

async function init() {
  const me = await loadMe();
  S.userId = me.id;
  if (me.role === "surveyor" && "serviceWorker" in navigator) {
    navigator.serviceWorker.register("sw.js").catch(() => { /* the screen works, only not without reception */ });
  }
  startQueue(me);
  $("logoutBtn").onclick = () => {
    const n = S.q.waiting().length;
    if (n && !confirm(`יש ${n} סימונים שעדיין לא נשלחו. הם יישמרו בטלפון ויישלחו בכניסה הבאה. לצאת בכל זאת?`)) return;
    logout();
  };
  // A surveyor always works as themselves; only a manager may pick a surveyor.
  if (me.role !== "manager" && params.get("surveyor") !== String(me.surveyor_id)) {
    params.set("surveyor", me.surveyor_id);
    if (!params.get("route")) return (location.search = "?" + params.toString());
  }
  if (params.get("route")) return openRoute(+params.get("route"));
  const sid = params.get("surveyor");
  if (sid) return pickRoute(+sid);
  const people = await api("/api/surveyors");
  show("pickView");
  $("pickView").innerHTML = `<h2 style="font-size:18px">מי את/ה?</h2><div class="pick-list">` +
    people.map((p) => `<button data-sid="${p.id}">${esc(p.name)}</button>`).join("") + "</div>";
  $("pickView").onclick = (e) => {
    const b = e.target.closest("button[data-sid]");
    if (b) location.search = `?surveyor=${b.dataset.sid}`;
  };
}

function show(id) {
  ["pickView", "routeView"].forEach((v) => $(v).classList.toggle("hidden", v !== id));
}

async function pickRoute(sid) {
  const { surveyor, routes } = await loadList(sid);
  $("whoami").textContent = surveyor.name;
  show("pickView");
  if (!routes.length) {
    $("pickView").innerHTML = `<p class="hint" style="font-size:16px">עדיין לא נשלח אליך מסלול. המסלול יופיע כאן אחרי שמנהל השומה יאשר את הסבב.</p>
      <button onclick="location.reload()">רענון</button>`;
    return;
  }
  $("pickView").innerHTML = (S.offline ? `<p class="hint" role="status">אין קליטה. אלה המסלולים שנשמרו בטלפון.</p>` : "") +
    `<h2 style="font-size:18px">המסלולים שלך</h2><div class="pick-list">` +
    routes.map((r) => `<button data-rid="${r.id}"><b>${esc(r.neighborhood)}</b> · ${esc(r.round_name)}
      <span class="hint">${r.built_at ? `· נותרו ${r.pending}` : "· חדש"}</span></button>`).join("") + "</div>";
  $("pickView").onclick = (e) => {
    const b = e.target.closest("button[data-rid]");
    if (b) location.search = `?surveyor=${sid}&route=${b.dataset.rid}`;
  };
}

function getPosition() {
  return new Promise((resolve) => {
    if (!navigator.geolocation) return resolve({});
    navigator.geolocation.getCurrentPosition(
      (p) => resolve({ lat: p.coords.latitude, lon: p.coords.longitude }),
      () => resolve({}), { timeout: 6000, maximumAge: 60000 });
  });
}

async function openRoute(rid) {
  let r = await loadRoute(rid);
  if (!r.built) {
    toast("בונה מסלול מהמיקום שלך…");
    r = await api(`/api/routes/${rid}/open`, { json: await getPosition() });
    copy.saveRoute(r);
  }
  setBase(r);
  show("routeView");
  $("whoami").textContent = `שכונת ${r.neighborhood}`;
  render();
  S.q.flush(); // marks saved earlier on this phone, if any
}

function startNote() {
  const r = S.route;
  if (r.start.source === "reroute") return `המסלול נבנה מחדש מהמיקום שלך ב-${fmtTime(r.rerouted_at)}.`;
  return r.start.source === "gps"
    ? "המסלול נבנה מהמיקום שלך כשפתחת אותו."
    : "המיקום שלך לא זמין או רחוק מהשכונה, ולכן המסלול נבנה ממרכז השכונה.";
}

async function reroute() {
  // The server does not know about marks that are still waiting, so it would re-order stops that are already done.
  if (S.q.waiting().length) return toast("יש סימונים שעדיין לא נשלחו. אפשר לבנות מסלול מחדש אחרי שיישלחו", true);
  const btn = $("rerouteBtn");
  btn.disabled = true;
  btn.textContent = "מאתר את המיקום שלך…";
  try {
    const pos = await getPosition();
    if (pos.lat === undefined) throw new Error("המיקום שלך לא זמין. צריך לאפשר לדפדפן גישה למיקום ולנסות שוב");
    const r = await api(`/api/routes/${S.route.id}/reroute`, { json: pos });
    copy.saveRoute(r);
    setBase(r);
    S.showReasons = false;
    S.fitted = false;
    render();
    toast("המסלול נבנה מחדש מהמיקום שלך");
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "בנייה מחדש מהמיקום שלי";
  }
}
$("rerouteBtn").onclick = reroute;

// Backup for no reception: fill the hidden A4 sheet and open the browser's print dialog
// (which also offers "save as PDF"). The sheet is shown only by @media print in style.css.
async function printRoute() {
  const r = S.route;
  if (!r) return toast("המסלול עדיין לא נטען. אפשר להדפיס כשהוא מופיע על המסך", true);
  // The route itself has no round name; the surveyor's route list does. Printing still works without it.
  let roundName = "";
  try {
    const sid = params.get("surveyor");
    if (sid) roundName = ((await loadList(+sid)).routes.find((x) => x.id === r.id) || {}).round_name || "";
  } catch (e) { /* offline: print without the round name */ }
  $("printSheet").innerHTML = RoutePrint.buildPrintSheet(r, { roundName, date: new Date(), reasons: REASON_LABEL });
  const oldTitle = document.title;
  document.title = `מסלול ${r.neighborhood} ${RoutePrint.formatDate(new Date())}`; // default file name for "save as PDF"
  document.body.classList.add("print-route"); // only now does the print layout hide the app and show the sheet
  window.addEventListener("afterprint", () => {
    document.title = oldTitle;
    document.body.classList.remove("print-route");
    $("printSheet").innerHTML = "";
  }, { once: true });
  window.print();
}
$("printBtn").onclick = printRoute;

const pending = () => S.route.stops.filter((s) => s.status === "pending");

function render() {
  const r = S.route, total = r.stops.length, closed = total - r.counts.pending;
  $("progTotal").textContent = `${closed} מתוך ${total} טופלו`;
  $("progText").textContent = `${r.counts.done} בוצעו · ${r.counts.not_done} לא בוצעו · ${r.counts.pending} נותרו`;
  $("progBar").style.width = `${(100 * closed) / Math.max(1, total)}%`;
  $("progDone").style.width = `${(100 * r.counts.done) / Math.max(1, closed)}%`;  // the rest of the bar: not done
  // with one stop left there is nothing to re-order
  $("rerouteBtn").classList.toggle("hidden", pending().length < 2);
  $("startNote").textContent = startNote();
  renderNext();
  renderList();
  if (S.map) renderMap();
  lockButtonsBriefly();
}

// For a moment after a mark the buttons are off, so a double tap cannot mark the next property by mistake.
function lockButtonsBriefly() {
  const left = S.lockUntil - Date.now();
  clearTimeout(S.lockTimer);
  if (left <= 0) return;
  document.querySelectorAll("button[data-act]").forEach((b) => { b.disabled = true; });
  S.lockTimer = setTimeout(() => {
    render();
    if (S.route && (!document.activeElement || document.activeElement === document.body)) {
      $("nextCard").querySelector("button[data-act=done]")?.focus({ preventScroll: true });
    }
  }, left + 20);
}

function navLinks(s) {
  return {
    waze: `https://waze.com/ul?ll=${s.lat},${s.lon}&navigate=yes`,
    gmaps: `https://www.google.com/maps/dir/?api=1&destination=${s.lat},${s.lon}`,
  };
}

// The last property marked done that has no answer yet to "was a gap found?" (PDR, team decision 1).
function lastUnanswered() {
  return S.route.stops.filter((s) => s.status === "done" && s.gap == null)
    .sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)))[0];
}

function gapQuestion() {
  const s = lastUnanswered();
  if (!s) return "";
  return `<div class="gap-ask" role="group" aria-label="נמצא פער בנכס">
      <div class="label">בנכס ${esc(s.address)}: <b>נמצא פער?</b></div>
      <div class="gap-btns">
        <button class="btn-gap-yes" data-act="gap_yes" data-pid="${s.property_id}">כן, נמצא פער</button>
        <button data-act="gap_no" data-pid="${s.property_id}">לא</button>
      </div>
    </div>`;
}

function renderNext() {
  const next = pending()[0];
  if (!next) {
    $("nextCard").innerHTML = gapQuestion() + `<div class="finished">סיימת את כל הנכסים במסלול ✓</div>`;
    return;
  }
  const n = navLinks(next);
  const use = next.info && next.info["שימוש רשום"] ? ` · רשום כ${esc(next.info["שימוש רשום"])}` : "";
  $("nextCard").innerHTML = gapQuestion() + `
    <div class="next">
      <div class="label">הנכס הבא${next.skips ? " · חזרה לנכס שדילגת עליו" : ""}</div>
      <div class="body">
      <div class="addr">${esc(next.address)}</div>
      <div class="meta">${esc(next.ext_id || "")}${use} · ערך צפוי ${money(next.score)}</div>
      <div class="btns">
        <a class="btn btn-nav" href="${n.waze}" target="_blank" rel="noopener">ניווט Waze</a>
        <a class="btn" href="${n.gmaps}" target="_blank" rel="noopener">Google Maps</a>
        <button class="btn-done" data-act="done" data-pid="${next.property_id}">✓ בוצע</button>
        <button class="btn-not" data-act="not" aria-expanded="${S.showReasons}" data-pid="${next.property_id}">✕ לא בוצע</button>
        <button data-act="skip" data-pid="${next.property_id}" ${pending().length < 2 ? "disabled" : ""}>דילוג לסוף ↓</button>
      </div>
      ${S.showReasons ? `<div class="reasons" role="group" aria-label="סיבה לכך שלא בוצע"><p>למה לא בוצע?</p><div>${REASONS.map(([k, l]) =>
        `<button data-act="reason" data-reason="${k}" data-pid="${next.property_id}">${l}</button>`).join("")}</div></div>` : ""}
      </div>
    </div>`;
}

function renderList() {
  const nextId = pending()[0]?.property_id;
  const closed = S.route.stops.filter((s) => s.status !== "pending");
  let i = 0;
  const row = (s) => {
    const isPending = s.status === "pending";
    const label = isPending ? ++i : s.status === "done" ? "✓" : "✕";
    const gap = s.gap === true ? " · נמצא פער" : s.gap === false ? " · לא נמצא פער" : "";
    const sub = s.status === "done" ? `בוצע ${fmtTime(s.updated_at)}${gap}`
      : s.status === "not_done" ? `לא בוצע · ${REASON_LABEL[s.reason] || ""}`
      : `ערך צפוי ${money(s.score)}${s.skips ? " · דילגת" : ""}`;
    const waiting = s.queued ? ` <span class="queued-tag">ממתין לשליחה</span>` : "";
    return `<li class="stop ${s.status} ${s.property_id === nextId ? "is-next" : ""} ${s.queued ? "queued" : ""}">
      <div class="n">${label}</div>
      <div class="a"><b>${esc(s.address)}</b><small>${sub}${waiting}</small></div>
      ${s.status === "done" && s.gap == null ? `<span class="gap-mini">פער?
        <button data-act="gap_yes" data-pid="${s.property_id}">כן</button><button data-act="gap_no" data-pid="${s.property_id}">לא</button></span>` : ""}
      ${!isPending ? `<button data-act="undo" data-pid="${s.property_id}">ביטול</button>` : ""}
    </li>`;
  };
  $("listPane").innerHTML = `<ol class="line">${pending().map(row).join("")}</ol>` +
    (closed.length ? `<h2 class="closed-title">נכסים שטופלו (${closed.length})</h2><ul class="line">${closed.map(row).join("")}</ul>` : "");
}

function renderMap() {
  if (typeof L === "undefined") {   // the map library did not reach this phone yet
    $("map").innerHTML = `<p class="hint" style="padding:16px">המפה לא זמינה בלי קליטה. הרשימה עובדת כרגיל.</p>`;
    return;
  }
  if (!S.map) {
    S.map = L.map("map");
    osmLayer().addTo(S.map);
    S.layer = L.layerGroup().addTo(S.map);
  }
  S.layer.clearLayers();
  const pts = [];
  const start = [S.route.start.lat, S.route.start.lon];
  L.marker(start, { icon: L.divIcon({ className: "", html: `<div class="start-marker">${S.route.start.source === "reroute" ? "בנייה מחדש" : "התחלה"}</div>`, iconAnchor: [24, 10] }) }).addTo(S.layer);
  const line = [start];
  pending().forEach((s, i) => {
    const m = L.marker([s.lat, s.lon], { icon: numIcon(i + 1, i === 0 ? "next" : ""), zIndexOffset: i === 0 ? 1000 : -i });
    m.bindPopup(`<b>${i + 1}. ${esc(s.address)}</b><br>ערך צפוי ${money(s.score)}<br>
      <a href="${navLinks(s).waze}" target="_blank">Waze</a> · <a href="${navLinks(s).gmaps}" target="_blank">Google Maps</a>`);
    m.addTo(S.layer);
    line.push([s.lat, s.lon]);
    pts.push([s.lat, s.lon]);
  });
  S.route.stops.filter((s) => s.status !== "pending").forEach((s) => {
    L.marker([s.lat, s.lon], { icon: numIcon(s.status === "done" ? "✓" : "✕", s.status), zIndexOffset: -2000 }).addTo(S.layer);
    pts.push([s.lat, s.lon]);
  });
  L.polyline(line, { color: cssColor("brand"), weight: 3, opacity: 0.6, dashArray: "6 6" }).addTo(S.layer);
  if (!S.fitted && pts.length) { S.map.fitBounds([start, ...pts], { padding: [24, 24] }); S.fitted = true; }
  setTimeout(() => S.map.invalidateSize(), 30);
}

// ---------- marks: saved on the phone first, then sent (works without reception) ----------

function startQueue(me) {
  const storage = phoneStorage();  // null when blocked: the queue keeps marks until the page is closed
  S.q = MarkQueue.createMarkQueue({
    userId: me.id, storage, send: MarkQueue.httpSender((...a) => window.fetch(...a)),
    onChange: () => { refreshView(); renderSync(); },
    onResult: onMarkResult,
    onBlocked: (kind) => {
      if (S.blockedToast === kind) return;  // once per stretch without a connection
      S.blockedToast = kind;
      toast(kind === "auth" ? "צריך להיכנס מחדש כדי לשלוח את הסימונים. הם שמורים בטלפון"
        : "אין קליטה. הסימון נשמר בטלפון ויישלח כשהחיבור יחזור", true);
    },
    onIdle: () => {
      S.blockedToast = null;
      // a refused mark has its own message, which this one must not cover
      // every mark that went out counts, the one just pressed too
      const msg = MarkQueue.batchNotice({ sent: S.bgSent, shownOwn: S.shownOwn, hadReject: S.hadReject });
      if (msg) toast(msg);
      S.bgSent = 0; S.shownOwn = false;
      S.hadReject = false;
    },
  });
  // Try again when the connection is back or the surveyor returns to the screen.
  window.addEventListener("online", () => { S.q.flush(); reconnect(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    if (S.q.waiting().length) S.q.flush();
    reconnect();
  });
  renderSync();
}

// What the server said about one sent mark.
function onMarkResult(item, res) {
  if (res.kind === "sent") {
    const r = res.body;
    S.blockedToast = null;
    if (S.base && item.routeId === S.base.id) {
      const { mark_result, ...route } = r;
      S.base = route;
      copy.saveRoute(route);
      S.sentCount += 1;
      if (S.offline) backOnline();
    }
    const mine = S.pressed[item.id];
    delete S.pressed[item.id];
    S.bgSent += 1;
    S.shownOwn = true;
    if (res.mark_result === "duplicate") toast("הסימון כבר נקלט");
    else if (res.mark_result === "stale") toast("קיים סימון חדש יותר לנכס הזה, לכן הסימון הישן לא נשמר");
    else if (mine) toast({ done: "סומן כבוצע", not_done: "סומן כלא בוצע", skip: "הנכס הועבר לסוף הרשימה", undo: "הסימון בוטל",
      gap_yes: "נרשם: נמצא פער", gap_no: "נרשם: לא נמצא פער" }[mine]);
    else S.shownOwn = false;
  } else {
    delete S.pressed[item.id];
    S.hadReject = true;
    toast("סימון לא נשלח: " + res.error, true);
  }
}

function setBase(route) {
  S.base = route;
  refreshView();
}

// S.route = what the server knows + the marks still waiting on this phone
function refreshView() {
  if (!S.base) return;
  const view = MarkQueue.applyQueued(S.base, S.q.waiting());
  const sig = JSON.stringify(view);
  if (sig === S.sig) return; // nothing changed on screen: no redraw, so focus and scroll stay where they are
  S.sig = sig;
  S.route = view;
  if ($("routeView").classList.contains("hidden")) return;
  const a = document.activeElement, keep = a && a.closest && a.closest("#nextCard") ? a.dataset.act : null;
  render();
  if (keep) $("nextCard").querySelector(`button[data-act=${keep}]:not([disabled])`)?.focus({ preventScroll: true });
}

const ACTION_LABEL = { done: "בוצע", not_done: "לא בוצע", skip: "דילוג", undo: "ביטול סימון",
  gap_yes: "נמצא פער", gap_no: "לא נמצא פער" };

function renderSync() {
  const st = S.q.state(), rejected = S.q.rejected();
  const addr = (pid) => (S.base && S.base.stops.find((x) => x.property_id === pid) || {}).address || "נכס במסלול אחר";
  let html = "";
  if (S.offline) {
    html += `<div class="sync-wait"><b>אין קליטה.</b> זה המסלול שנשמר בטלפון ב-${fmtTime(new Date(copy.savedAt() || Date.now()).toISOString())}.
      אפשר להמשיך לסמן, והסימונים יישלחו כשהקליטה תחזור. <button type="button" data-sync="reconnect">ניסיון נוסף</button></div>`;
  }
  if (st.waiting) {
    const note = st.status === "auth" ? `צריך <a href="login.html?next=${encodeURIComponent(location.pathname + location.search)}">להיכנס מחדש</a> כדי לשלוח`
      : st.status === "sending" ? "שולח…"
      : st.status === "offline" ? "אין קליטה, ננסה שוב אוטומטית" : "";
    html += `<div class="sync-wait"><b>⏳ ${st.waiting === 1 ? "סימון אחד ממתין" : `${st.waiting} סימונים ממתינים`} לשליחה</b>${note ? ` · ${note}` : ""}
      <button type="button" data-sync="now">שליחה עכשיו</button></div>`;
  }
  if (!st.persistent) html += `<div class="sync-warn">הטלפון לא מאפשר לשמור סימונים. אין לסגור את הדף עד שהם יישלחו.</div>`;
  html += rejected.map((i) => `<div class="sync-rej"><b>הסימון לא נשלח</b> · ${esc(addr(i.propertyId))} · ${esc(ACTION_LABEL[i.action])}:
    ${esc(i.error || "")} <button type="button" data-sync="dismiss" data-id="${esc(i.id)}">הבנתי</button></div>`).join("");
  $("syncBar").innerHTML = html;
}

$("syncBar").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-sync]");
  if (!b) return;
  if (b.dataset.sync === "now") S.q.flush();
  else if (b.dataset.sync === "reconnect") reconnect();
  else S.q.dismiss(b.dataset.id);
});

async function act(action, pid, reason) {
  if (!S.route) return;
  // A second tap right after a mark would land on the next property. Say so, not nothing.
  if (Date.now() < S.lockUntil) return toast("רגע, הסימון הקודם נקלט");
  S.lockUntil = Date.now() + 700;
  const item = S.q.add({ routeId: S.base.id, propertyId: pid, action, reason });
  // one message for the mark just pressed; marks that waited are announced together when they are sent
  if (S.q.waiting().length === 1) S.pressed[item.id] = action;
  S.showReasons = false;
  refreshView(); // the mark shows at once, marked "waiting to be sent" until the server has it
  // The pressed button was re-rendered away; keep keyboard focus on the next property's main action.
  ($("nextCard").querySelector("button[data-act=done]") || $("tabList")).focus({ preventScroll: true });
  S.q.flush();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const pid = +b.dataset.pid;
  switch (b.dataset.act) {
    case "done": return act("done", pid);
    case "not":
      S.showReasons = !S.showReasons;
      renderNext();
      // Move focus to the first reason, or back to "not done" when the reasons close.
      return $("nextCard").querySelector(S.showReasons ? "button[data-act=reason]" : "button[data-act=not]")?.focus();
    case "reason": return act("not_done", pid, b.dataset.reason);
    case "skip": return act("skip", pid);
    case "undo": return act("undo", pid);
    case "gap_yes": return act("gap_yes", pid);
    case "gap_no": return act("gap_no", pid);
  }
});

function showTab(map) {
  [["tabMap", map], ["tabList", !map]].forEach(([id, on]) => {
    $(id).classList.toggle("on", on);
    $(id).setAttribute("aria-pressed", String(on));
  });
  $("mapPane").classList.toggle("hidden", !map);
  $("listPane").classList.toggle("hidden", map);
  if (map) renderMap();
}
$("tabList").onclick = () => showTab(false);
$("tabMap").onclick = () => showTab(true);

init().catch(showLoadError);
