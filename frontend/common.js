// Shared helpers for both screens.
async function api(path, opts = {}) {
  const init = { ...opts };
  // timeoutMs: give up on a request that gets no answer (weak reception), like having no connection
  const ctl = opts.timeoutMs ? new AbortController() : null;
  const timer = ctl && setTimeout(() => ctl.abort(), opts.timeoutMs);
  if (ctl) init.signal = ctl.signal;
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.json);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch {
    // the browser could not reach the server at all (it is down, or there is no connection)
    clearTimeout(timer);
    throw noConnection();
  }
  const body = await res.json().catch(() => ({}));
  clearTimeout(timer);
  if (ctl && ctl.signal.aborted) throw noConnection();
  if (res.status === 401 && !opts.noRedirect) {
    goToLogin();
    throw new Error("יש להתחבר למערכת");
  }
  if (!res.ok) {
    const msg = body.detail ? (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail)) : res.statusText;
    throw Object.assign(new Error(msg), { status: res.status });
  }
  return body;
}

const noConnection = () => Object.assign(
  new Error("אין חיבור לשרת. כדאי לבדוק שהשרת פועל ושיש אינטרנט, ולנסות שוב"), { network: true });

// The surveyor's route saved for working without reception (route-cache.js) goes away with the login.
function forgetSavedRoute() {
  try { localStorage.removeItem("rw-route-copy"); } catch {}
}

function goToLogin() {
  forgetSavedRoute();
  location.href = "login.html?next=" + encodeURIComponent(location.pathname + location.search);
}

// Where a user lands after login: managers -> manager screen, surveyors -> their own routes.
function homeFor(user) {
  return user.role === "manager" ? "manager.html" : `surveyor.html?surveyor=${user.surveyor_id}`;
}

// The logged-in user. Sends visitors to the login page, and surveyors away from manager-only pages.
async function requireUser(role) {
  const me = await api("/api/auth/me");
  if (role === "manager" && me.role !== "manager") {
    location.href = homeFor(me);
    throw new Error("אין הרשאה");
  }
  return me;
}

async function logout() {
  forgetSavedRoute();
  try { await api("/api/auth/logout", { method: "POST", noRedirect: true }); } catch {}
  location.href = "login.html";
}

function toast(msg, isError = false) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.className = "toast" + (isError ? " error" : "");
  t.style.display = "block";
  clearTimeout(toast._h);
  toast._h = setTimeout(() => (t.style.display = "none"), isError ? 5000 : 2500);
}

const nf = new Intl.NumberFormat("he-IL", { maximumFractionDigits: 0 });
const money = (v) => "₪" + nf.format(v || 0);
const pct = (v) => Math.round((v || 0) * 100) + "%";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// The server's times have no zone and mean UTC (backend/app/clock.py). Always shown in Israel time.
const serverDate = (iso) => new Date(/(Z|[+-]\d\d:\d\d)$/.test(iso) ? iso : iso + "Z");
const fmtTime = (iso) => (iso ? serverDate(iso).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short", timeZone: "Asia/Jerusalem" }) : "");

// A design color from style.css (":root"), for the maps, which are drawn by script. Follows high contrast too.
const cssColor = (name) => getComputedStyle(document.documentElement).getPropertyValue("--" + name).trim();

function osmLayer() {
  return L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: "&copy; OpenStreetMap",
  });
}

function numIcon(n, cls = "") {
  return L.divIcon({ className: "", html: `<div class="num-marker ${cls}">${n}</div>`, iconSize: [28, 28], iconAnchor: [14, 14] });
}

// Display preferences (high contrast, large text). Saved per device and applied
// to <html> as soon as this script loads, so it is included in <head>.
const DISPLAY_PREFS = ["high-contrast", "large-text"];

function getDisplayPref(name) {
  try { return localStorage.getItem("rw-" + name) === "1"; } catch { return false; }
}

function setDisplayPref(name, on) {
  try { localStorage.setItem("rw-" + name, on ? "1" : "0"); } catch {}
  document.documentElement.classList.toggle(name, on);
  document.querySelectorAll(`[data-pref="${name}"]`).forEach((b) => b.setAttribute("aria-pressed", String(on)));
  // Leaflet caches the map size; let it re-measure after fonts change the layout.
  window.dispatchEvent(new Event("resize"));
}

DISPLAY_PREFS.forEach((name) => document.documentElement.classList.toggle(name, getDisplayPref(name)));

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-pref]").forEach((btn) => {
    const name = btn.dataset.pref;
    btn.setAttribute("aria-pressed", String(getDisplayPref(name)));
    btn.addEventListener("click", () => setDisplayPref(name, btn.getAttribute("aria-pressed") !== "true"));
  });
});
