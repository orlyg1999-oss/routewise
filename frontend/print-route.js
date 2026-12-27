// Printable copy of a surveyor's route: an A4 right-to-left sheet the surveyor can carry when there is
// no reception. It only builds HTML; printing (and "save as PDF") is the browser's own print dialog.
// No dependency on the page, so the same file also loads in Node for the tests.
(function (root) {
  const escHtml = (v) => String(v ?? "").replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // dd.mm.yyyy, written by hand so it does not depend on the browser's locale data.
  function formatDate(d) {
    const p = (n) => String(n).padStart(2, "0");
    return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()}`;
  }

  function formatTime(iso) {
    if (!iso) return "";
    // a time without a zone comes from the server and means UTC; the sheet shows Israel time
    const d = new Date(/(Z|[+-]\d\d:\d\d)$/.test(iso) ? iso : iso + "Z");
    return isNaN(d) ? "" : d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Jerusalem" });
  }

  // The stops in visit order: the order the route has now (planned order, with skipped stops moved last).
  function inVisitOrder(stops) {
    return [...stops].sort((a, b) => a.seq - b.seq);
  }

  function row(s, i, reasons) {
    const use = s.info && s.info["שימוש רשום"] ? s.info["שימוש רשום"] : "";
    const done = s.status === "done", notDone = s.status === "not_done";
    // A stop that was already marked in the app is pre-filled, so the paper matches the screen.
    const note = done ? `בוצע ${formatTime(s.updated_at)}`
      : notDone ? `לא בוצע: ${(reasons && reasons[s.reason]) || ""}` : "";
    return `<tr>
      <td class="ps-n">${i + 1}</td>
      <td class="ps-addr">${escHtml(s.address)}</td>
      <td class="ps-id">${escHtml(s.ext_id || "")}</td>
      <td class="ps-use">${escHtml(use)}</td>
      <td class="ps-box" aria-label="בוצע">${done ? "☑" : "☐"}</td>
      <td class="ps-box" aria-label="לא בוצע">${notDone ? "☑" : "☐"}</td>
      <td class="ps-notes">${escHtml(note.trim())}</td>
    </tr>`;
  }

  // route: the object from GET /api/routes/{id}. meta: { roundName, date (Date), reasons: {code: label} }.
  function buildPrintSheet(route, meta = {}) {
    const date = formatDate(meta.date || new Date());
    const stops = inVisitOrder(route.stops || []);
    const round = meta.roundName
      ? `<div><span>סבב:</span> <b>${escHtml(meta.roundName)}</b></div>` : "";
    return `<div class="ps" dir="rtl" lang="he">
      <header class="ps-head">
        <h1>מסלול ביקורים להדפסה</h1>
        <div class="ps-meta">
          <div><span>שכונה:</span> <b>${escHtml(route.neighborhood)}</b></div>
          ${round}
          <div><span>תאריך:</span> <b>${escHtml(date)}</b></div>
          <div><span>מספר נכסים:</span> <b>${stops.length}</b></div>
        </div>
      </header>
      <table class="ps-table">
        <thead><tr>
          <th>#</th><th>כתובת</th><th>מספר נכס</th><th>שימוש רשום</th><th>בוצע</th><th>לא בוצע</th><th>הערות</th>
        </tr></thead>
        <tbody>${stops.map((s, i) => row(s, i, meta.reasons)).join("")}</tbody>
      </table>
      <footer class="ps-foot">הסדר הוא המלצה, ואפשר לשנות אותו לפי שיקול דעתך. ממצאי הביקור נרשמים בטפסי הנייר.</footer>
    </div>`;
  }

  const api = { buildPrintSheet, formatDate, inVisitOrder };
  root.RoutePrint = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
