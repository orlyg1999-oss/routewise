// Accessibility menu (תפריט נגישות), shown on every page.
// Complements, and does not replace, the accessible markup of each screen.
// Preferences are classes on <html>, saved per device in localStorage.
(function () {
  const KEY = "routewise-a11y";
  const FONT_STEPS = [1, 1.15, 1.3, 1.5];
  const TOGGLES = [
    ["contrast", "ניגודיות גבוהה"],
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
    const step = Math.min(Math.max(state.font || 0, 0), FONT_STEPS.length - 1);
    root.style.setProperty("--fs", FONT_STEPS[step]);
    TOGGLES.forEach(([k]) => root.classList.toggle("a11y-" + k, !!state[k]));
  }
  apply(); // as early as possible, before the menu is built

  function build() {
    const wrap = document.createElement("div");
    wrap.className = "a11y-wrap";
    wrap.innerHTML = `
      <button type="button" class="a11y-toggle" aria-expanded="false" aria-controls="a11yPanel">
        <span aria-hidden="true">♿</span> נגישות
      </button>
      <div class="a11y-panel" id="a11yPanel" role="dialog" aria-label="תפריט נגישות" hidden>
        <div class="a11y-head">
          <h2 id="a11yTitle">תפריט נגישות</h2>
          <button type="button" class="a11y-close" aria-label="סגירת תפריט הנגישות">✕</button>
        </div>
        <div class="a11y-group" role="group" aria-label="גודל טקסט">
          <span class="a11y-label">גודל טקסט</span>
          <div class="a11y-font">
            <button type="button" data-font="-1" aria-label="הקטנת טקסט">א-</button>
            <output class="a11y-font-val" aria-live="polite"></output>
            <button type="button" data-font="1" aria-label="הגדלת טקסט">א+</button>
          </div>
        </div>
        ${TOGGLES.map(([k, l]) => `<button type="button" class="a11y-opt" data-opt="${k}" aria-pressed="false">${l}</button>`).join("")}
        <button type="button" class="a11y-reset">איפוס הגדרות נגישות</button>
        <a class="a11y-statement" href="accessibility.html">הצהרת נגישות</a>
      </div>`;
    document.body.appendChild(wrap);

    const btn = wrap.querySelector(".a11y-toggle");
    const panel = wrap.querySelector(".a11y-panel");
    const fontVal = wrap.querySelector(".a11y-font-val");

    function refresh() {
      fontVal.textContent = Math.round(FONT_STEPS[state.font || 0] * 100) + "%";
      wrap.querySelectorAll("[data-opt]").forEach((b) => b.setAttribute("aria-pressed", String(!!state[b.dataset.opt])));
      wrap.querySelector('[data-font="-1"]').disabled = !(state.font > 0);
      wrap.querySelector('[data-font="1"]').disabled = (state.font || 0) >= FONT_STEPS.length - 1;
    }
    function open(v) {
      panel.hidden = !v;
      btn.setAttribute("aria-expanded", String(v));
      if (v) panel.querySelector("button").focus();
      else btn.focus();
    }
    function update(next) {
      state = { ...state, ...next };
      save(state);
      apply();
      refresh();
      window.dispatchEvent(new Event("resize")); // let maps re-measure after text size changes
    }

    btn.addEventListener("click", () => open(panel.hidden));
    wrap.querySelector(".a11y-close").addEventListener("click", () => open(false));
    wrap.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) open(false); });
    panel.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.font) update({ font: Math.min(Math.max((state.font || 0) + +b.dataset.font, 0), FONT_STEPS.length - 1) });
      else if (b.dataset.opt) update({ [b.dataset.opt]: !state[b.dataset.opt] });
      else if (b.classList.contains("a11y-reset")) { state = {}; update({}); }
    });
    refresh();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", build);
  else build();
})();
