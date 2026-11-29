// Shared helpers for both screens.
async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.json);
  }
  const res = await fetch(path, init);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail ? (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail)) : res.statusText);
  return body;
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
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" }) : "");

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
