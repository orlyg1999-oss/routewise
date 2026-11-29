// Accessibility menu (תפריט נגישות), shown on every page.
// Options: highlighted links, readable font, stop animations, reset, and a link to the
// accessibility statement (also added at the bottom of every page).
// High contrast and large text are separate header toggles.
// Preferences are classes on <html>, saved per device in localStorage.
(function () {
  const KEY = "routewise-a11y";
  const OPTIONS = [
    ["links", "הדגשת קישורים"],
    ["readable", "גופן קריא"],
    ["nomotion", "עצירת אנימציות"],
  ];
  const root = document.documentElement;

  function load() {
    try { return JSON.parse(localStorage.getItem(KEY)) || {}; } catch { return {}; }
  }
  function save(s) {
    try { localStorage.setItem(KEY, JSON.stringify(s)); } catch { /* storage unavailable: settings last for this page only */ }
  }

  let state = load();

  function apply() {
    OPTIONS.forEach(([k]) => root.classList.toggle("a11y-" + k, !!state[k]));
  }
  apply(); // runs in <head>, before the page is drawn

  function build() {
    const wrap = document.createElement("div");
    wrap.className = "a11y-wrap";
    wrap.innerHTML = `
      <button type="button" class="a11y-toggle" aria-expanded="false" aria-controls="a11yPanel">
        <span aria-hidden="true">♿</span> נגישות
      </button>
      <div class="a11y-panel" id="a11yPanel" role="dialog" aria-labelledby="a11yTitle" hidden>
        <div class="a11y-head">
          <h2 id="a11yTitle">תפריט נגישות</h2>
          <button type="button" class="a11y-close" aria-label="סגירת תפריט הנגישות">✕</button>
        </div>
        ${OPTIONS.map(([k, l]) => `<button type="button" class="a11y-opt" data-opt="${k}" aria-pressed="false">${l}</button>`).join("")}
        <button type="button" class="a11y-reset">איפוס הגדרות</button>
        <a class="a11y-statement" href="accessibility.html">הצהרת נגישות</a>
      </div>`;
    document.body.appendChild(wrap);

    // A link to the accessibility statement at the bottom of every page (except the statement itself).
    if (!/accessibility\.html$/.test(location.pathname)) {
      const foot = document.createElement("footer");
      foot.className = "a11y-foot";
      foot.innerHTML = '<a href="accessibility.html">הצהרת נגישות</a>';
      document.body.insertBefore(foot, wrap);
    }

    const btn = wrap.querySelector(".a11y-toggle");
    const panel = wrap.querySelector(".a11y-panel");

    function refresh() {
      wrap.querySelectorAll("[data-opt]").forEach((b) => b.setAttribute("aria-pressed", String(!!state[b.dataset.opt])));
    }
    function open(v) {
      panel.hidden = !v;
      btn.setAttribute("aria-expanded", String(v));
      (v ? panel.querySelector(".a11y-opt") : btn).focus();
    }
    function update(next) {
      state = next;
      save(state);
      apply();
      refresh();
      window.dispatchEvent(new Event("resize")); // let maps re-measure after the layout changes
    }

    btn.addEventListener("click", () => open(panel.hidden));
    wrap.querySelector(".a11y-close").addEventListener("click", () => open(false));
    wrap.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) open(false); });
    panel.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.opt) update({ ...state, [b.dataset.opt]: !state[b.dataset.opt] });
      else if (b.classList.contains("a11y-reset")) update({});
    });
    refresh();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", build);
  else build();
})();
