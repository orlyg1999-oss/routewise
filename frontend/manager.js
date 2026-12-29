// Manager screen: upload -> validation -> weights -> ranking -> assignment/approve -> report.
const state = { round: null, surveyors: [], ranking: [], map: null, markers: null, openRow: null };
const $ = (id) => document.getElementById(id);

const ROLE_LABEL = { prob: "סיכוי לפער", amount: "סכום (₪)", ignore: "לא בשימוש" };
const KIND_LABEL = {
  missing_address: ["כתובת חסרה", "bad"], missing_neighborhood: ["שכונה חסרה", "bad"],
  duplicate: ["כפילות", "bad"], geocode_failed: ["אין מיקום", "bad"],
  bad_number: ["ערך לא מספרי", "warn"], geocoded: ["מיקום מכתובת", "muted"],
};
const STATUS = { done: ["בוצע", "ok"], not_done: ["לא בוצע", "bad"], pending: ["ממתין", "muted"] };

async function init() {
  state.me = await requireUser("manager");
  $("meName").textContent = state.me.full_name;
  $("logoutBtn").onclick = logout;
  await loadSurveyors();
  await loadRounds();
  const last = new URLSearchParams(location.search).get("round");
  if (last) await selectRound(+last);
  else renderSteps();
}

async function loadRounds(selected) {
  const rounds = await api("/api/rounds");
  const sel = $("roundSelect");
  const option = (r) =>
    `<option value="${r.id}">${esc(r.name)} · ${r.properties} נכסים${r.status === "approved" ? " · אושר" : ""}</option>`;
  const active = rounds.filter((r) => !r.archived_at), archived = rounds.filter((r) => r.archived_at);
  sel.innerHTML = '<option value="">— סבב חדש —</option>' + active.map(option).join("") +
    (archived.length ? `<optgroup label="ארכיון">${archived.map(option).join("")}</optgroup>` : "");
  if (selected) sel.value = selected;
}

async function selectRound(id) {
  if (!id) {
    state.round = null;
    stopLive();
    $("roundArea").classList.add("hidden");
    $("secUpload").classList.remove("hidden");
    history.replaceState(null, "", "manager.html");
    renderSteps();
    return;
  }
  state.round = await api(`/api/rounds/${id}`);
  $("roundSelect").value = id;
  history.replaceState(null, "", `manager.html?round=${id}`);
  $("secUpload").classList.add("hidden");
  $("roundArea").classList.remove("hidden");
  renderManage();
  renderValidation();
  renderCriteria();
  renderHoodFilter();
  renderAssignments();
  await loadRanking();
  if (state.round.status === "approved") {
    await loadReport();
    startLive();
  } else {
    $("secReport").classList.add("hidden");
    stopLive();
  }
  renderSteps();
}

// ---------- the steps bar: where the round stands ----------
// done: finished (and locked after approval); open: the manager can work on it now; off: not available yet.
function renderSteps() {
  const r = state.round, approved = r && r.status === "approved";
  const states = {
    upload: r ? "done" : "open",
    validation: r ? "done" : "off",
    criteria: !r ? "off" : approved ? "done" : "open",
    ranking: !r ? "off" : approved ? "done" : "open",
    assign: !r ? "off" : approved ? "done" : "open",
    live: approved ? "open" : "off",
    report: approved ? "open" : "off",
    team: "open",
  };
  const said = { done: "הושלם", open: "פתוח", off: "עדיין לא זמין" };
  document.querySelectorAll("#stepNav a[data-step]").forEach((a) => {
    const s = states[a.dataset.step];
    a.className = (a.dataset.step === "team" ? "team-link " : "") + s;
    // the upload form is hidden while a round is open: its step selects "a new round" instead of scrolling
    const unusable = s === "off" || (a.dataset.step === "upload" && !!r);
    a.setAttribute("aria-disabled", String(unusable));
    a.tabIndex = unusable ? -1 : 0;
    a.title = said[s];
  });
}

$("stepNav").addEventListener("click", (e) => {
  const a = e.target.closest("a[data-step]");
  if (a && a.getAttribute("aria-disabled") === "true") e.preventDefault();
});

// ---------- round management: duplicate, archive, delete ----------
function renderManage() {
  const r = state.round;
  const status = r.archived_at ? `בארכיון מאז ${fmtTime(r.archived_at)}. הסבב נעול לשינויים, והסוקרים לא רואים אותו.`
    : r.status === "approved" ? "הסבב אושר ונשלח לסוקרים." : "הסבב עדיין לא אושר.";
  $("manageStatus").textContent = status;
  $("roundTitle").textContent = r.name;   // text, never HTML: the name comes from the manager's input
  const [chip, cls] = r.archived_at ? ["בארכיון", "muted"] : r.status === "approved" ? ["אושר ונשלח", "ok"] : ["טיוטה", "warn"];
  $("roundChip").textContent = chip;
  $("roundChip").className = "chip " + cls;
  const hoods = r.neighborhoods || [];
  const props = hoods.reduce((s, h) => s + h.n, 0), value = hoods.reduce((s, h) => s + (h.total || 0), 0);
  const assigned = hoods.filter((h) => h.surveyor_id).length;
  $("roundFacts").innerHTML = `
    <div class="stat"><b>${nf.format(props)}</b><span>נכסים</span></div>
    <div class="stat"><b>${hoods.length}</b><span>שכונות</span></div>
    <div class="stat"><b>${assigned}/${hoods.length}</b><span>שכונות משובצות</span></div>
    <div class="stat"><b>${money(value)}</b><span>הכנסה צפויה בסבב</span></div>`;
  $("archiveBtn").textContent = r.archived_at ? "החזרה מהארכיון" : "העברה לארכיון";
  // an approved round holds field work: it is archived first, and only then can it be deleted
  const blocked = r.status === "approved" && !r.archived_at;
  $("deleteBtn").disabled = blocked;
  $("deleteBtn").title = blocked ? "סבב שאושר צריך קודם להעביר לארכיון" : "";
}

$("duplicateBtn").onclick = async () => {
  const name = prompt("שם לסבב החדש:", `${state.round.name} (עותק)`);
  if (name === null) return;
  try {
    const r = await api(`/api/rounds/${state.round.id}/duplicate`, { json: { name } });
    await loadRounds(r.id);
    await selectRound(r.id);
    toast("הסבב שוכפל. אפשר לשנות משקלים ושיבוץ ולאשר אותו");
  } catch (err) { toast(err.message, true); }
};

$("archiveBtn").onclick = async () => {
  const archived = !state.round.archived_at;
  if (archived && !confirm(`להעביר את "${state.round.name}" לארכיון?\nהסוקרים לא יראו יותר את המסלולים שלו, והוא יינעל לשינויים. הדוח נשמר.`)) return;
  try {
    const r = await api(`/api/rounds/${state.round.id}/archive`, { json: { archived } });
    await loadRounds(r.id);
    await selectRound(r.id);
    toast(archived ? "הסבב הועבר לארכיון" : "הסבב הוחזר מהארכיון");
  } catch (err) { toast(err.message, true); }
};

$("deleteBtn").onclick = async () => {
  const r = state.round;
  const n = (r.neighborhoods || []).reduce((s, h) => s + h.n, 0);
  if (!confirm(`למחוק לצמיתות את "${r.name}"?\nיימחקו ${n} נכסים, וגם המסלולים והביקורים של הסבב. אי אפשר לבטל את זה.`)) return;
  try {
    await api(`/api/rounds/${r.id}`, { method: "DELETE" });
    await loadRounds();
    await selectRound(null);
    toast(`הסבב "${r.name}" נמחק`);
  } catch (err) { toast(err.message, true); }
};

// ---------- 1. upload ----------
let uploadLimits = null;
api("/api/upload-limits").then((l) => {
  uploadLimits = l;
  $("uploadLimits").textContent = `מגבלות: קובץ עד ${l.max_mb}MB, עד ${nf.format(l.max_rows)} שורות, ` +
    `ועד ${nf.format(l.max_geocode_rows)} שורות בלי lat/lon (המיקום שלהן מאותר לפי הכתובת, כשנייה לכל כתובת).`;
}).catch(() => {});

$("uploadForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = $("fileInput").files[0];
  if (!f) return;
  // checked here too, so a big file is refused before it is sent
  if (uploadLimits && f.size > uploadLimits.max_mb * 1024 * 1024) {
    return toast(`הקובץ גדול מדי (${(f.size / 1024 / 1024).toFixed(1)}MB). הגודל המקסימלי הוא ${uploadLimits.max_mb}MB. ` +
      "כדאי לפצל אותו לכמה סבבים, למשל לפי שכונה", true);
  }
  const fd = new FormData();
  fd.append("name", $("roundName").value);
  fd.append("file", f);
  $("uploadBtn").disabled = true;
  $("uploadBtn").textContent = "בודק את הקובץ…";
  try {
    const r = await api("/api/rounds", { method: "POST", body: fd });
    await loadRounds(r.id);
    await selectRound(r.id);
    toast(`הסבב נוצר: ${r.validation.summary.valid} נכסים תקינים`);
  } catch (err) {
    toast(err.message, true);
  } finally {
    $("uploadBtn").disabled = false;
    $("uploadBtn").textContent = "העלאה ובדיקת תקינות";
  }
});
$("roundSelect").addEventListener("change", (e) => selectRound(+e.target.value || null));

// ---------- 2. validation ----------
function renderValidation() {
  const v = state.round.validation;
  const s = v.summary || {};
  $("valSummary").innerHTML = `
    <div class="stat"><b>${s.rows ?? "-"}</b><span>שורות בקובץ</span></div>
    <div class="stat"><b style="color:var(--ok)">${s.valid ?? "-"}</b><span>נכסים תקינים</span></div>
    <div class="stat"><b style="color:var(--bad)">${s.errors ?? 0}</b><span>שורות שהושמטו</span></div>
    <div class="stat"><b style="color:var(--warn)">${s.warnings ?? 0}</b><span>אזהרות</span></div>
    <div class="hint" style="margin:0">קובץ: ${esc(v.filename || "")}</div>`;
  const issues = v.issues || [];
  $("valIssuesWrap").classList.toggle("hidden", !issues.length);
  $("valIssues").innerHTML = issues.map((i) => {
    const [label, cls] = KIND_LABEL[i.kind] || [i.kind, "muted"];
    return `<tr><td>${i.row}</td><td><span class="chip ${cls}">${label}</span></td><td>${esc(i.message)}</td></tr>`;
  }).join("");
}

// ---------- 3. criteria ----------
function renderCriteria() {
  const locked = state.round.status === "approved";
  $("lockedNote").classList.toggle("hidden", !locked);
  $("rescoreBtn").disabled = locked;
  $("critBody").innerHTML = state.round.criteria.map((c, i) => `
    <tr>
      <td><b>${esc(c.name)}</b></td>
      <td><select data-i="${i}" data-k="role" ${locked ? "disabled" : ""}>
        ${Object.entries(ROLE_LABEL).map(([k, l]) => `<option value="${k}" ${c.role === k ? "selected" : ""}>${l}</option>`).join("")}
      </select></td>
      <td><input type="number" min="0" step="0.5" value="${c.weight}" data-i="${i}" data-k="weight" ${locked || c.role === "ignore" ? "disabled" : ""}></td>
      <td><input type="checkbox" data-i="${i}" data-k="invert" ${c.invert ? "checked" : ""} ${locked || c.role !== "prob" ? "disabled" : ""}></td>
    </tr>`).join("");
  $("rescoreHint").textContent = "";
}

$("critBody").addEventListener("change", (e) => {
  const el = e.target, i = +el.dataset.i, k = el.dataset.k;
  if (k === undefined) return;
  const c = state.round.criteria[i];
  c[k] = k === "weight" ? +el.value : k === "invert" ? el.checked : el.value;
  if (k === "role") renderCriteria();
  $("rescoreHint").textContent = "יש שינויים שלא חושבו עדיין";
});

$("rescoreBtn").addEventListener("click", async () => {
  try {
    const before = new Map(state.ranking.map((p) => [p.id, p.rank]));
    state.round = await api(`/api/rounds/${state.round.id}/criteria`, { method: "PUT", json: state.round.criteria });
    renderCriteria();
    renderAssignments();
    await loadRanking();
    const moved = state.ranking.filter((p) => before.get(p.id) !== p.rank).length;
    toast(`הציון חושב מחדש · ${moved} נכסים שינו מיקום בדירוג`);
  } catch (err) {
    toast(err.message, true);
  }
});

// ---------- 4. ranking ----------
function renderHoodFilter() {
  $("hoodFilter").innerHTML = '<option value="">כל השכונות</option>' +
    state.round.neighborhoods.map((h) => `<option>${esc(h.neighborhood)}</option>`).join("");
}
$("hoodFilter").addEventListener("change", loadRanking);
$("rankSearch").addEventListener("input", () => {
  renderRanking();
  renderRankMap();
});

// Properties whose address or ext_id contains the search text.
function visibleRanking() {
  const q = $("rankSearch").value.trim().toLowerCase();
  if (!q) return state.ranking;
  return state.ranking.filter((p) => `${p.address || ""} ${p.ext_id || ""}`.toLowerCase().includes(q));
}

async function loadRanking() {
  const hood = $("hoodFilter").value;
  state.ranking = await api(`/api/rounds/${state.round.id}/ranking` + (hood ? `?neighborhood=${encodeURIComponent(hood)}` : ""));
  state.openRow = null;
  renderRanking();
  renderRankMap();
}

function renderRanking() {
  const maxScore = Math.max(1, ...state.ranking.map((p) => p.score || 0));
  const rows = visibleRanking();
  if (!rows.length) {
    $("rankBody").innerHTML = `<tr><td colspan="6" class="hint">אין נכסים שמתאימים לחיפוש</td></tr>`;
    return;
  }
  $("rankBody").innerHTML = rows.map((p) => `
    <tr class="clickable" data-id="${p.id}" tabindex="0" aria-expanded="${state.openRow === p.id}">
      <td>${p.rank}</td>
      <td>${esc(p.address)}<div class="bar" style="margin-top:4px"><i style="width:${(100 * (p.score || 0)) / maxScore}%"></i></div></td>
      <td>${esc(p.neighborhood)}</td>
      <td>${pct(p.prob)}</td>
      <td class="num">${nf.format(p.amount || 0)}</td>
      <td class="num"><b>${nf.format(p.score || 0)}</b></td>
    </tr>
    ${state.openRow === p.id ? `<tr><td colspan="6" class="breakdown">${breakdownHtml(p)}</td></tr>` : ""}`).join("");
}

function breakdownHtml(p) {
  const probRows = p.breakdown.filter((b) => b.role === "prob");
  const amtRows = p.breakdown.filter((b) => b.role === "amount");
  const info = Object.entries(p.info || {}).map(([k, v]) => `${esc(k)}: <b>${esc(v)}</b>`).join(" · ");
  return `
    <div><b>${esc(p.ext_id || "")}</b> ${esc(p.address)} ${info ? " · " + info : ""}</div>
    <table style="margin-top:6px">
      <thead><tr><th>קריטריון</th><th>ערך בקובץ</th><th>מנורמל</th><th>משקל</th><th>תרומה</th></tr></thead>
      <tbody>
        ${probRows.map((b) => `<tr><td>${esc(b.name)} <span class="chip">סיכוי</span></td><td>${b.value ?? "חסר"}</td>
          <td>${pct(b.normalized)}</td><td>${b.weight}</td><td><span dir="ltr">+${pct(b.contribution)}</span></td></tr>`).join("")}
        ${amtRows.map((b) => `<tr><td>${esc(b.name)} <span class="chip ok">סכום</span></td><td>${b.value ?? "חסר"}</td>
          <td>—</td><td>${b.weight}</td><td><span dir="ltr" style="white-space:nowrap">+${money(b.contribution)}</span></td></tr>`).join("")}
      </tbody>
    </table>
    <div class="formula">סיכוי <b>${pct(p.prob)}</b> × סכום <b>${money(p.amount)}</b> = הכנסה צפויה <b>${money(p.score)}</b> · מקום <b>${p.rank}</b> בסבב</div>`;
}

function toggleRow(tr) {
  const id = +tr.dataset.id;
  state.openRow = state.openRow === id ? null : id;
  renderRanking();
  // The rows are re-rendered, so put keyboard focus back on the same property.
  document.querySelector(`#rankBody tr[data-id="${id}"]`)?.focus({ preventScroll: true });
  const p = state.ranking.find((x) => x.id === id);
  if (p && state.openRow) state.map.setView([p.lat, p.lon], 16);
}

$("rankBody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-id]");
  if (tr) toggleRow(tr);
});

// Rows open with Enter / Space too, like a button (keyboard users can't click).
$("rankBody").addEventListener("keydown", (e) => {
  const tr = e.target.closest("tr[data-id]");
  if (!tr || e.target !== tr || (e.key !== "Enter" && e.key !== " ")) return;
  e.preventDefault();
  toggleRow(tr);
});

function renderRankMap() {
  if (!state.map) {
    state.map = L.map("rankMap").setView([31.77, 35.21], 12);
    osmLayer().addTo(state.map);
    state.markers = L.layerGroup().addTo(state.map);
  }
  state.markers.clearLayers();
  const maxScore = Math.max(1, ...state.ranking.map((p) => p.score || 0));
  const pts = [];
  visibleRanking().forEach((p) => {
    const r = 4 + 10 * Math.sqrt((p.score || 0) / maxScore);
    L.circleMarker([p.lat, p.lon], { radius: r, color: cssColor("brand"), weight: 1, fillOpacity: 0.45 })
      .bindTooltip(`#${p.rank} ${esc(p.address)}<br>${money(p.score)}`, { direction: "top" })
      .on("click", () => { state.openRow = p.id; renderRanking(); })
      .addTo(state.markers);
    pts.push([p.lat, p.lon]);
  });
  if (pts.length) state.map.fitBounds(pts, { padding: [20, 20] });
  setTimeout(() => state.map.invalidateSize(), 50);
}

// ---------- 5. assignment / approve ----------
// `keep`: choices made on the screen and not saved yet ({neighborhood: surveyor id or null}). Drawing the table
// again (e.g. after adding or deactivating a surveyor) keeps them instead of going back to the saved assignment.
function renderAssignments(keep = {}) {
  const locked = state.round.status === "approved";
  $("assignBody").innerHTML = state.round.neighborhoods.map((h) => {
    const chosen = h.neighborhood in keep ? keep[h.neighborhood] : h.surveyor_id;
    return `
    <tr>
      <td><b>${esc(h.neighborhood)}</b></td>
      <td class="num">${h.n}</td>
      <td class="num">${nf.format(h.total || 0)}</td>
      <td><select data-hood="${esc(h.neighborhood)}" ${locked ? "disabled" : ""}>
        <option value="">— לא שובץ —</option>
        ${state.surveyors.filter((s) => s.active || s.id === chosen).map((s) =>
          `<option value="${s.id}" ${chosen === s.id ? "selected" : ""}>${esc(s.name)}${s.active ? "" : " (מושבת)"}</option>`).join("")}
      </select></td>
    </tr>`;
  }).join("");
  $("saveAssignBtn").disabled = locked;
  $("approveBtn").disabled = locked;
  $("approveBtn").textContent = locked ? "המסלולים נשלחו לסוקרים" : "אישור הדירוג ושליחת המסלולים";
}

function collectAssignments() {
  const out = {};
  document.querySelectorAll("#assignBody select").forEach((s) => (out[s.dataset.hood] = s.value ? +s.value : null));
  return out;
}

$("saveAssignBtn").addEventListener("click", async () => {
  try {
    state.round = await api(`/api/rounds/${state.round.id}/assignments`, { method: "PUT", json: collectAssignments() });
    renderAssignments();
    toast("השיבוץ נשמר");
  } catch (err) { toast(err.message, true); }
});

$("approveBtn").addEventListener("click", async () => {
  const a = collectAssignments();
  const n = Object.values(a).filter(Boolean).length;
  if (!n) return toast("צריך לשבץ סוקר לפחות לשכונה אחת", true);
  if (!confirm(`לאשר את הדירוג ולשלוח ${n} מסלולים לסוקרים? אחרי האישור אי אפשר לשנות משקלים או שיבוץ בסבב הזה.`)) return;
  try {
    await api(`/api/rounds/${state.round.id}/assignments`, { method: "PUT", json: a });
    await api(`/api/rounds/${state.round.id}/approve`, { method: "POST" });
    await loadRounds(state.round.id);
    await selectRound(state.round.id);
    toast("המסלולים נשלחו לסוקרים");
  } catch (err) { toast(err.message, true); }
});

// ---------- 6. live dashboard ----------
const LIVE_MS = 15000;
const LIVE_STATUS = {
  active: ["בעבודה", "ok"], idle: ["אין עדכון", "warn"], finished: ["סיים", "ok"], not_opened: ["טרם נפתח", "muted"],
};
const STOP_COLOR = { pending: "brand", done: "ok", not_done: "pending" }; // names of colors in style.css
const live = { timer: null, paused: false, map: null, layer: null, fitted: false, round: null, last: null };

function startLive() {
  $("secLive").classList.remove("hidden");
  if (live.round !== state.round.id) { live.fitted = false; live.round = state.round.id; }
  stopLive();
  loadLive();
  live.timer = setInterval(() => {
    if (!live.paused && document.visibilityState === "visible") loadLive();
  }, LIVE_MS);
}

function stopLive() {
  clearInterval(live.timer);
  live.timer = null;
  if (!state.round || state.round.status !== "approved") $("secLive").classList.add("hidden");
}

async function loadLive() {
  const rid = state.round?.id;
  if (!rid) return;
  try {
    const d = await api(`/api/rounds/${rid}/live`);
    if (state.round?.id !== rid) return;  // the manager switched rounds while this was loading
    live.last = Date.now();
    renderLive(d);
  } catch (e) {
    $("liveStamp").textContent = "העדכון נכשל: " + e.message;
  }
}

function ago(min) {
  if (min === null || min === undefined) return "";
  if (min < 1) return "עכשיו";
  if (min < 60) return `לפני ${min} דק'`;
  return `לפני ${Math.floor(min / 60)} שע' ו-${min % 60} דק'`;
}

function renderLive(d) {
  const t = d.totals, closed = t.done + t.not_done;
  $("liveStamp").textContent = `עודכן ${new Date().toLocaleTimeString("he-IL", { timeStyle: "short" })}`;
  $("liveTotals").innerHTML = `
    <div class="stat"><b>${t.active_routes}/${d.routes.length}</b><span>מסלולים פעילים</span></div>
    <div class="stat"><b style="color:var(--ok)">${t.done}</b><span>בוצעו</span></div>
    <div class="stat"><b style="color:var(--bad)">${t.not_done}</b><span>לא בוצעו</span></div>
    <div class="stat"><b>${t.pending}</b><span>ממתינים</span></div>
    <div class="stat"><b>${pct(closed / Math.max(1, t.total))}</b><span>מהנכסים טופלו</span></div>
    <div class="stat"><b>${money(t.visited_value)}</b><span>הכנסה צפויה מהביקורים</span></div>`;

  $("liveRoutes").innerHTML = d.routes.map((r) => {
    const [label, cls] = LIVE_STATUS[r.status];
    const ev = r.last_event;
    const lastLine = ev ? `פעולה אחרונה: ${esc(ev.action_label)} · ${esc(ev.address)} · ${ago(r.minutes_since_activity)}`
      : r.status === "not_opened" ? "הסוקר עדיין לא פתח את המסלול" : `המסלול נפתח ${ago(r.minutes_since_activity)}, עדיין אין סימונים`;
    return `<div class="live-route ${r.status}">
      <div class="head"><div><b>${esc(r.neighborhood)}</b> · ${esc(r.surveyor)}</div><span class="chip ${cls}">${label}</span></div>
      <div class="bar" role="img" aria-label="${r.done} בוצעו, ${r.not_done} לא בוצעו, מתוך ${r.total}">
        <i class="d" style="width:${(100 * r.done) / Math.max(1, r.total)}%"></i>
        <i class="n" style="width:${(100 * r.not_done) / Math.max(1, r.total)}%"></i></div>
      <small>${r.done} בוצעו · ${r.not_done} לא בוצעו · ${r.pending} ממתינים · ${money(r.visited_value)}</small>
      <small>${lastLine}</small>
      ${r.next && r.status !== "not_opened" ? `<small>הנכס הבא: ${esc(r.next.address)}</small>` : ""}
      ${r.status === "idle" ? `<small style="color:var(--warn)">אין סימון כבר ${d.idle_minutes} דקות או יותר</small>` : ""}
    </div>`;
  }).join("") || '<p class="hint">אין מסלולים בסבב.</p>';

  $("liveFeed").innerHTML = d.events.map((e) => `<li><time datetime="${esc(e.ts)}">${fmtTime(e.ts)}</time>
    <b>${esc(e.surveyor)}</b> (${esc(e.neighborhood)}): ${esc(e.action_label)}${e.reason_label ? ` · ${esc(e.reason_label)}` : ""}
    · ${esc(e.address)}</li>`).join("") || '<li class="hint">עדיין אין פעילות בשטח.</li>';

  renderLiveMap(d.stops);
}

function renderLiveMap(stops) {
  if (!live.map) {
    live.map = L.map("liveMap").setView([31.77, 35.21], 12);
    osmLayer().addTo(live.map);
    live.layer = L.layerGroup().addTo(live.map);
  }
  live.layer.clearLayers();
  const pts = [];
  // draw closed stops first so pending ones (and the next stop) stay on top
  const order = { done: 0, not_done: 0, pending: 1 };
  [...stops].sort((a, b) => order[a.status] - order[b.status] || a.is_next - b.is_next).forEach((s) => {
    const color = cssColor(s.is_next ? "next" : STOP_COLOR[s.status]);
    const status = s.is_next ? "הנכס הבא" : STATUS[s.status][0];
    L.circleMarker([s.lat, s.lon], { radius: s.is_next ? 9 : 6, color: "#fff", weight: 1.5, fillColor: color, fillOpacity: 0.9 })
      .bindTooltip(`${esc(s.address)}<br>${status}${s.reason_label ? ` · ${esc(s.reason_label)}` : ""}${s.status !== "pending" ? `<br>${fmtTime(s.updated_at)}` : ""}`, { direction: "top" })
      .addTo(live.layer);
    pts.push([s.lat, s.lon]);
  });
  if (!live.fitted && pts.length) { live.map.fitBounds(pts, { padding: [20, 20] }); live.fitted = true; }
  setTimeout(() => live.map.invalidateSize(), 50);
}

$("livePauseBtn").addEventListener("click", () => {
  live.paused = !live.paused;
  $("livePauseBtn").setAttribute("aria-pressed", String(live.paused));
  $("livePauseBtn").textContent = live.paused ? "המשך עדכון" : "השהיית עדכון";
  if (!live.paused) loadLive();
});
$("liveRefreshBtn").addEventListener("click", () => loadLive());

// ---------- 7. report ----------
async function loadReport() {
  $("secReport").classList.remove("hidden");
  $("csvLink").href = `/api/rounds/${state.round.id}/report.csv`;
  $("metricsCsvLink").href = `/api/rounds/${state.round.id}/metrics.csv`;
  const rep = await api(`/api/rounds/${state.round.id}/report`);
  const m = rep.metrics, ro = !!state.round.archived_at;  // an archived round is read-only
  const pctOr = (v) => (v == null ? "—" : pct(v));
  $("metricsSummary").innerHTML = `
    <div class="stat kpi"><b>${money(m.debt_total)}</b><span>חובות חדשים שזוהו</span></div>
    <div class="stat"><b>${m.debt_per_surveyor_day == null ? "—" : money(m.debt_per_surveyor_day)}</b><span>חוב ליום עבודה של סוקר</span></div>
    <div class="stat"><b>${m.visits_per_surveyor_day ?? "—"}</b><span>ביקורים לסוקר ביום</span></div>
    <div class="stat"><b>${pctOr(m.adoption)}</b><span>שיעור אימוץ${m.adoption_routes ? ` (${m.adoption_routes} מסלולים)` : ""}</span></div>
    <div class="stat"><b>${m.gaps_yes}</b><span>נכסים עם פער${m.debt_missing ? ` · ${m.debt_missing} ממתינים לסכום` : ""}</span></div>`;
  const gapCell = (r, s) => {
    if (s.status !== "done") return "<td></td><td></td>";
    const v = s.gap === true ? "yes" : s.gap === false ? "no" : "";
    const sel = `<select data-gap="${r.route_id}:${s.property_id}" ${ro ? "disabled" : ""} aria-label="נמצא פער">
      <option value="" ${v === "" ? "selected" : ""}>לא נענה</option>
      <option value="yes" ${v === "yes" ? "selected" : ""}>כן</option>
      <option value="no" ${v === "no" ? "selected" : ""}>לא</option></select>`;
    const debt = s.gap === true ? `<input type="number" min="0" step="1" style="width:110px" placeholder="₪ לשנה"
      data-debt="${r.route_id}:${s.property_id}" value="${s.debt_amount ?? ""}" ${ro ? "disabled" : ""} aria-label="סכום חוב">` : "";
    return `<td>${sel}</td><td>${debt}</td>`;
  };
  $("reportBody").innerHTML = rep.routes.map((r) => `
    <div class="report-route">
      <div class="row" style="justify-content:space-between">
        <div><b>${esc(r.neighborhood)}</b> · ${esc(r.surveyor)}
          ${r.opened ? `<span class="hint">· המסלול נפתח ${fmtTime(r.built_at)}</span>` : '<span class="chip muted">הסוקר עדיין לא פתח את המסלול</span>'}</div>
        <a href="surveyor.html?route=${r.route_id}" target="_blank" class="hint">תצוגת הסוקר ↗</a>
      </div>
      ${r.opened ? `
      <div class="row" style="margin:10px 0">
        <div class="stat"><b style="color:var(--ok)">${r.done}</b><span>בוצעו</span></div>
        <div class="stat"><b style="color:var(--bad)">${r.not_done}</b><span>לא בוצעו</span></div>
        <div class="stat"><b>${r.pending}</b><span>ממתינים</span></div>
        <div class="stat"><b>${money(r.visited_value)}</b><span>הכנסה צפויה מהביקורים</span></div>
        <div class="stat"><b>${r.visits_per_day}</b><span>ביקורים ליום</span></div>
        <div class="stat"><b>${money(r.debt_total)}</b><span>חובות חדשים (${r.gaps_yes} פערים)</span></div>
        <div class="stat"><b>${pctOr(r.adoption)}</b><span>שיעור אימוץ</span></div>
        <label class="field">ביקורים בפועל (לפי הטפסים)
          <input type="number" min="0" step="1" data-actual="${r.route_id}" value="${r.actual_visits ?? ""}" ${ro ? "disabled" : ""}></label>
      </div>
      <div class="scroll" style="max-height:260px">
        <table><thead><tr><th>סדר</th><th>כתובת</th><th class="num">ציון ₪</th><th>סטטוס</th><th>סיבה</th><th>דילוגים</th><th>זמן סימון</th><th>נמצא פער</th><th>סכום חוב</th></tr></thead>
        <tbody>${r.stops.map((s) => {
          const [l, c] = STATUS[s.status];
          return `<tr><td>${s.planned_seq}</td><td>${esc(s.address)}</td><td class="num">${nf.format(s.score || 0)}</td>
            <td><span class="chip ${c}">${l}</span></td><td>${esc(s.reason_label || "")}</td><td>${s.skips || ""}</td>
            <td>${s.status !== "pending" ? fmtTime(s.updated_at) : ""}</td>${gapCell(r, s)}</tr>`;
        }).join("")}</tbody></table>
      </div>` : ""}
    </div>`).join("") || '<p class="hint">אין מסלולים בסבב.</p>';
}
$("refreshReportBtn").addEventListener("click", () => loadReport().then(() => toast("הדוח עודכן")));

// what the manager enters from the paper forms: the gap answer (when the surveyor did not answer), the debt
// amount, and the number of visits really made on each route. Each change is saved at once.
$("reportBody").addEventListener("change", async (e) => {
  const t = e.target;
  const num = (v) => (v.trim() === "" ? null : Number(v));
  try {
    if (t.dataset.gap) {
      const [route, pid] = t.dataset.gap.split(":");
      await api(`/api/routes/${route}/stops/${pid}/gap`, { json: { found: t.value === "" ? null : t.value === "yes" } });
    } else if (t.dataset.debt) {
      const [route, pid] = t.dataset.debt.split(":");
      await api(`/api/routes/${route}/stops/${pid}/debt`, { method: "PUT", json: { amount: num(t.value) } });
    } else if (t.dataset.actual) {
      await api(`/api/routes/${t.dataset.actual}/actual-visits`, { method: "PUT", json: { count: num(t.value) } });
    } else return;
    toast("נשמר");
  } catch (err) { toast(err.message, true); }
  await loadReport();  // the totals change with every entry
});

// ---------- field surveyors ----------
async function loadSurveyors() {
  state.surveyors = await api("/api/surveyors");
  $("surveyorsBody").innerHTML = state.surveyors.map((s) => `<tr>
    <td>${esc(s.name)}</td>
    <td>${s.username ? esc(s.username) : '<span class="hint" style="margin:0">אין</span>'}</td>
    <td>${s.active ? "פעיל" : "מושבת"}</td>
    <td class="row">
      <button type="button" data-rename="${s.id}">שינוי שם</button>
      <button type="button" data-sactive="${s.id}" data-active="${s.active ? 1 : 0}">${s.active ? "השבתה" : "הפעלה"}</button>
      ${s.in_use ? "" : `<button type="button" class="danger" data-sdelete="${s.id}">מחיקה</button>`}
    </td></tr>`).join("");
  await loadUsers();  // the users card picks from the active surveyors
  if (state.round && state.round.status !== "approved") renderAssignments(unsavedAssignments());
}

// the choices on the screen that differ from the saved assignment
function unsavedAssignments() {
  const saved = Object.fromEntries(state.round.neighborhoods.map((h) => [h.neighborhood, h.surveyor_id ?? null]));
  return Object.fromEntries(Object.entries(collectAssignments()).filter(([hood, sid]) => saved[hood] !== sid));
}

$("surveyorForm").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const s = await api("/api/surveyors", { json: { name: $("surveyorName").value } });
    e.target.reset();
    toast(`הסוקר "${s.name}" נוסף`);
    await loadSurveyors();
  } catch (err) { toast(err.message, true); }
};

$("surveyorsBody").onclick = async (e) => {
  const rn = e.target.closest("[data-rename]"), ac = e.target.closest("[data-sactive]"), del = e.target.closest("[data-sdelete]");
  const s = state.surveyors.find((x) => x.id === +(rn || ac || del)?.dataset[rn ? "rename" : ac ? "sactive" : "sdelete"]);
  if (!s) return;
  try {
    if (rn) {
      const name = prompt("שם חדש לסוקר:", s.name);
      if (!name || name === s.name) return;
      await api(`/api/surveyors/${s.id}`, { method: "PATCH", json: { name } });
      toast("השם עודכן");
    } else if (ac) {
      const active = !s.active;
      if (!active && !confirm(`להשבית את "${s.name}"?\nההיסטוריה שלו נשמרת, אבל הוא ינותק מיד, לא יוכל להיכנס למערכת, ואי אפשר יהיה לשבץ אותו לסבבים חדשים.`)) return;
      await api(`/api/surveyors/${s.id}`, { method: "PATCH", json: { active } });
      toast(active ? "הסוקר הופעל" : "הסוקר הושבת");
    } else {
      if (!confirm(`למחוק את "${s.name}"?`)) return;
      await api(`/api/surveyors/${s.id}`, { method: "DELETE" });
      toast("הסוקר נמחק");
    }
    await loadSurveyors();
  } catch (err) { toast(err.message, true); }
};

// ---------- users ----------
const USER_ROLE = { manager: "מנהל", surveyor: "סוקר" };

async function loadUsers() {
  const users = await api("/api/users");
  const taken = new Set(users.map((u) => u.surveyor_id).filter(Boolean));
  $("userSurveyor").innerHTML = state.surveyors.filter((s) => s.active && !taken.has(s.id))
    .map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("") || '<option value="">לכל הסוקרים הפעילים כבר יש משתמש</option>';
  $("usersBody").innerHTML = users.map((u) => `<tr>
    <td>${esc(u.full_name)}</td><td>${esc(u.username)}</td>
    <td>${USER_ROLE[u.role] || esc(u.role)}${u.surveyor_name ? ` · ${esc(u.surveyor_name)}` : ""}</td>
    <td>${!u.active ? "חסום" : u.surveyor_inactive ? "הסוקר מושבת" : u.locked ? `<span title="יותר מדי ניסיונות כניסה כושלים. איפוס סיסמה משחרר את הנעילה">נעול זמנית</span>` : "פעיל"}</td>
    <td class="row">
      <button type="button" data-pw="${u.id}">איפוס סיסמה</button>
      ${u.id === state.me.id ? "" : `<button type="button" data-toggle="${u.id}" data-active="${u.active ? 1 : 0}">${u.active ? "חסימה" : "הפעלה"}</button>`}
    </td></tr>`).join("");
}

$("userRole").onchange = () => $("userSurveyorField").classList.toggle("hidden", $("userRole").value !== "surveyor");

$("userForm").onsubmit = async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target).entries());
  body.surveyor_id = body.role === "surveyor" && body.surveyor_id ? +body.surveyor_id : null;
  try {
    await api("/api/users", { json: body });
    e.target.reset();
    $("userSurveyorField").classList.remove("hidden");
    toast("המשתמש נוסף");
    await loadSurveyors();  // also refreshes the users card and each surveyor's login
  } catch (err) { toast(err.message, true); }
};

$("usersBody").onclick = async (e) => {
  const pw = e.target.closest("[data-pw]"), tg = e.target.closest("[data-toggle]");
  try {
    if (pw) {
      const p = prompt("סיסמה חדשה (8 תווים לפחות):");
      if (!p) return;
      await api(`/api/users/${pw.dataset.pw}`, { method: "PATCH", json: { password: p } });
      toast("הסיסמה עודכנה");
      await loadUsers();
    } else if (tg) {
      await api(`/api/users/${tg.dataset.toggle}`, { method: "PATCH", json: { active: tg.dataset.active !== "1" } });
      await loadUsers();
    }
  } catch (err) { toast(err.message, true); }
};

init().catch((e) => toast(e.message, true));
