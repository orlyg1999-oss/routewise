// The surveyor's own route, kept on the phone so the screen can open without reception.
//
// What is stored: who is logged in (id, name, surveyor), the list of their routes, and each route they opened, as
// the server sent it, addresses included. Only one user's copy at a time. It is thrown away on logout, when the
// server asks to log in again (see common.js), when a manager uses this browser, and 12 hours after the last
// answer from the server, the same as a login. No dependency on the page, so it also loads in Node for the tests.
(function (root) {
  const KEY = "rw-route-copy";   // the same name as in common.js
  const MAX_AGE_MS = 12 * 3600 * 1000;

  function createRouteCache({ storage, now = () => Date.now() }) {
    function clear() {
      try { storage.removeItem(KEY); } catch (e) { /* storage is blocked: nothing was saved */ }
    }

    function load() {
      let c = null;
      try { c = JSON.parse(storage.getItem(KEY)); } catch (e) { /* blocked or damaged */ }
      if (!c) return null;
      const age = now() - c.savedAt;
      const ok = c.user && Number.isInteger(c.user.id) && c.routes && age >= 0 && age < MAX_AGE_MS;
      if (!ok) { clear(); return null; }
      return c;
    }

    function save(c) {
      try { storage.setItem(KEY, JSON.stringify({ ...c, savedAt: now() })); }
      catch (e) { clear(); }     // full or blocked: better no copy than an old one
    }

    return {
      clear,
      // Call with every answer from the server about who is logged in.
      saveUser(me) {
        if (me.role !== "surveyor") return clear();
        const c = load();
        const user = { id: me.id, full_name: me.full_name, role: me.role, surveyor_id: me.surveyor_id };
        save(c && c.user.id === me.id ? { ...c, user } : { user, list: null, routes: {} });
      },
      saveList(list) {
        const c = load();
        if (!c) return;
        const mine = new Set(list.routes.map((r) => String(r.id)));   // a route taken away is forgotten too
        save({ ...c, list, routes: Object.fromEntries(Object.entries(c.routes).filter(([id]) => mine.has(id))) });
      },
      saveRoute(route) {
        const c = load();
        if (c && route.built !== false) save({ ...c, routes: { ...c.routes, [route.id]: route } });
      },
      user: () => load()?.user || null,
      list: () => load()?.list || null,
      route: (id) => load()?.routes[id] || null,
      savedAt: () => load()?.savedAt || null,
    };
  }

  const api = { createRouteCache, KEY, MAX_AGE_MS };
  root.RouteCache = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
