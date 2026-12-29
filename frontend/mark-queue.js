// The surveyor's marks when there is no reception: each press is saved on the phone first, shown as "waiting to
// be sent", and sent by itself, in order, when the connection is back. Every mark keeps the same client_mark_id
// and client_ts for every attempt, so the server records it once however many times it arrives.
//
// What is stored on the phone: ids, the action, the reason and the time of the press. Never addresses or other
// details. The queue belongs to one logged-in user (the storage key holds the user id) and is never sent as
// another user. No dependency on the page, so the same file also loads in Node for the tests.
(function (root) {
  const KEY_PREFIX = "rw-marks-queue:";
  // gap_yes / gap_no: the answer to "was a gap found?" after "done" (PDR, team decision 1). It goes through the
  // same queue, so an answer given without reception is kept and sent after its "done", in order.
  const ACTIONS = ["done", "not_done", "skip", "undo", "gap_yes", "gap_no"];
  const isGap = (action) => action === "gap_yes" || action === "gap_no";
  const FIELDS = ["id", "userId", "routeId", "propertyId", "action", "reason", "ts", "state", "error"];
  const RETRY_FIRST_MS = 2000, RETRY_MAX_MS = 60000;
  const SEND_TIMEOUT_MS = 20000;   // one request, including reading its answer

  // "No answer from the server" and "the server had a problem": the mark is kept and tried again.
  const isTemporary = (e) => !!e && (e.network === true || e.status >= 500 || e.status === 408 || e.status === 429);

  // A unique id for each press. randomUUID needs HTTPS or localhost, so fall back to random text.
  function newMarkId() {
    const c = root.crypto;
    if (c && c.randomUUID) return c.randomUUID();
    return "m" + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  function valid(i, userId) {
    return i && typeof i.id === "string" && i.userId === userId && Number.isInteger(i.routeId) &&
      Number.isInteger(i.propertyId) && ACTIONS.includes(i.action) && typeof i.ts === "string" &&
      (i.state === "waiting" || i.state === "rejected");
  }

  function clean(i) {  // only the allowed fields ever reach the storage
    const out = {};
    FIELDS.forEach((f) => { out[f] = i[f] === undefined ? null : i[f]; });
    return out;
  }

  // opts: userId, storage (localStorage-like, may be null or throw), send(item) -> response body or throws
  // { network, status, detail }, and optional onChange(), onResult(item, result), onBlocked(kind), onIdle({sent}),
  // setTimer / clearTimer (for tests).
  function createMarkQueue(opts) {
    const { userId, storage, send } = opts;
    const setTimer = opts.setTimer || ((f, ms) => setTimeout(f, ms));
    const clearTimer = opts.clearTimer || ((h) => clearTimeout(h));
    const key = KEY_PREFIX + userId;
    let memory = [], persistent = true;
    let status = "idle", failures = 0, timer = null, nextTryAt = null, running = null;
    const emit = (name, ...a) => { if (opts[name]) { try { opts[name](...a); } catch (e) { /* a screen error never stops sending */ } } };

    function load() {
      if (!persistent) return memory.slice();   // the phone refused to keep it: the page's own copy is the truth
      try {
        const raw = storage && storage.getItem(key);
        if (raw === null || raw === undefined) return [];
        const list = JSON.parse(raw);
        return Array.isArray(list) ? list.filter((i) => valid(i, userId)) : [];
      } catch (e) {
        return [];
      }
    }

    function save(list) {
      try {
        if (!storage) throw new Error("no storage");
        storage.setItem(key, JSON.stringify(list.map(clean)));
        persistent = true;
      } catch (e) {
        memory = list.map(clean);   // the phone would not keep it: still works until the page is closed
        persistent = false;
      }
    }

    const update = (id, patch) => save(load().map((i) => (i.id === id ? { ...i, ...patch } : i)));
    const remove = (id) => save(load().filter((i) => i.id !== id));

    function add({ routeId, propertyId, action, reason, id, ts }) {
      if (!ACTIONS.includes(action)) throw new Error("unknown action");
      const item = clean({ id: id || newMarkId(), userId, routeId, propertyId, action, reason: reason || null,
        ts: ts || new Date().toISOString(), state: "waiting", error: null });
      save(load().concat(item));
      emit("onChange");
      return item;
    }

    function schedule() {
      clearTimer(timer);
      const delay = Math.min(RETRY_MAX_MS, RETRY_FIRST_MS * 2 ** Math.max(0, failures - 1));
      nextTryAt = Date.now() + delay;
      timer = setTimer(() => { timer = null; nextTryAt = null; flush(); }, delay);
    }

    function messageFor(e) {
      if (typeof e.detail === "string" && e.detail) return e.detail;
      return `השרת לא קיבל את הסימון (קוד ${e.status || "?"})`;
    }

    async function run() {
      let sent = 0;
      for (;;) {
        const item = load().find((i) => i.state === "waiting");
        if (!item) break;
        status = "sending";
        emit("onChange");
        let body;
        try {
          body = await send(item);
        } catch (e) {
          if (e && e.status === 401) {          // logged out: keep everything until the same user logs in again
            status = "auth"; nextTryAt = null; emit("onChange"); emit("onBlocked", "auth");
            return sent;
          }
          if (isTemporary(e)) {                 // no connection or a server problem: keep, retry later, slower each time
            failures += 1; status = "offline"; schedule(); emit("onChange"); emit("onBlocked", "offline");
            return sent;
          }
          // any other 4xx: this mark can never succeed. Keep it visible as rejected, and go on with the rest.
          update(item.id, { state: "rejected", error: messageFor(e || {}) });
          emit("onResult", item, { kind: "rejected", error: messageFor(e || {}), status: e && e.status });
          continue;
        }
        remove(item.id);                        // applied, duplicate and stale all mean "the server has it"
        failures = 0; sent += 1;
        emit("onResult", item, { kind: "sent", mark_result: body && body.mark_result, body });
        emit("onChange");
      }
      status = "idle"; failures = 0; nextTryAt = null; clearTimer(timer); timer = null;
      emit("onChange");
      if (sent) emit("onIdle", { sent });
      return sent;
    }

    // One sender at a time, so a mark is never in flight twice from this page. Marks added meanwhile are picked up.
    function flush() {
      if (running) return running;
      clearTimer(timer); timer = null;
      running = run().finally(() => { running = null; });
      return running;
    }

    return {
      add, flush,
      waiting: () => load().filter((i) => i.state === "waiting"),
      rejected: () => load().filter((i) => i.state === "rejected"),
      dismiss(id) { remove(id); emit("onChange"); },
      state: () => ({ status, persistent, nextTryAt, waiting: load().filter((i) => i.state === "waiting").length }),
      key,
    };
  }

  // Sends one queued mark with fetch. Anything that is not a real answer from our server (a captive portal's page,
  // a redirect, a body that is not a route) counts as "no connection", so the mark is kept, never dropped.
  // A request that gets no answer within timeoutMs (the headers AND the body) is cancelled and also counts as "no
  // connection": on weak reception one stuck request must not hold the whole queue.
  function httpSender(fetchFn, o = {}) {
    const timeoutMs = o.timeoutMs || SEND_TIMEOUT_MS;
    const setT = o.setTimer || ((f, ms) => setTimeout(f, ms));
    const clearT = o.clearTimer || ((h) => clearTimeout(h));
    return function sendMark(item) {
      const net = (msg) => Object.assign(new Error(msg), { network: true });
      const ctl = typeof AbortController !== "undefined" ? new AbortController() : null;
      let timer = null;
      // Rejects when the time is up, even if the fetch implementation ignores the abort signal.
      const timedOut = new Promise((_, reject) => {
        timer = setT(() => { try { if (ctl) ctl.abort(); } catch (e) { /* already done */ } reject(net("timeout")); }, timeoutMs);
      });
      const work = (async () => {
        let res;
        try {
          const gap = isGap(item.action);
          res = await fetchFn(`/api/routes/${item.routeId}/stops/${item.propertyId}${gap ? "/gap" : ""}`, {
            method: "POST", headers: { "Content-Type": "application/json" }, signal: ctl ? ctl.signal : undefined,
            // an answer is a value, so sending it again sets the same value: it needs no mark id
            body: JSON.stringify(gap ? { found: item.action === "gap_yes", client_ts: item.ts }
              : { action: item.action, reason: item.reason, client_mark_id: item.id, client_ts: item.ts }),
          });
        } catch (e) {
          throw net("no connection");
        }
        if (res.redirected) throw net("redirected");
        let body = null, bodyError = false;
        try { body = await res.json(); } catch (e) { bodyError = e && e.name === "AbortError"; }
        if (bodyError) throw net("cancelled while reading the answer");
        if (!res.ok) {
          throw Object.assign(new Error("http " + res.status), { status: res.status, detail: body && body.detail });
        }
        if (!body || !Array.isArray(body.stops)) throw net("not an answer from the server");
        return body;
      })();
      work.catch(() => {});  // if the time ran out first, a later failure of the cancelled request is not reported twice
      return Promise.race([work, timedOut]).finally(() => clearT(timer));
    };
  }

  // The route as the surveyor should see it: what the server knows, plus the marks still waiting to be sent.
  // Returns a new object; `queued` is set on the stops that have a mark waiting.
  function applyQueued(route, items) {
    const r = JSON.parse(JSON.stringify(route));
    items.forEach((i) => {
      if (i.routeId !== r.id || i.state !== "waiting") return;
      const s = r.stops.find((x) => x.property_id === i.propertyId);
      if (!s) return;
      if (isGap(i.action)) {                      // an answer applies to a stop that is done (on screen)
        if (s.status === "done") { s.gap = i.action === "gap_yes"; s.queued = true; }
        return;
      }
      s.queued = true;
      if (i.action === "done") { s.status = "done"; s.reason = null; s.updated_at = i.ts; s.gap = null; }
      else if (i.action === "not_done") { s.status = "not_done"; s.reason = i.reason; s.updated_at = i.ts; s.gap = null; }
      else if (i.action === "undo") { s.status = "pending"; s.reason = null; s.updated_at = i.ts; s.gap = null; }
      else if (i.action === "skip" && s.status === "pending") {
        s.seq = Math.max(...r.stops.map((x) => x.seq)) + 1; s.skips = (s.skips || 0) + 1; s.updated_at = i.ts;
      }
    });
    r.stops.sort((a, b) => a.seq - b.seq);
    r.counts = { pending: 0, done: 0, not_done: 0 };
    r.stops.forEach((s) => { r.counts[s.status] += 1; });
    return r;
  }

  // The one message after a stretch of sending. `sent` counts every mark that went out, the one just pressed too.
  // One mark that already got its own message (shownOwn) needs no second one; a refused mark has its own message.
  function batchNotice({ sent, shownOwn, hadReject }) {
    if (hadReject || !sent) return null;
    if (sent > 1) return `נשלחו ${sent} סימונים שנשמרו בטלפון`;
    return shownOwn ? null : "נשלח סימון אחד שנשמר בטלפון";
  }

  const api = { batchNotice, createMarkQueue, httpSender, applyQueued, newMarkId, isTemporary, KEY_PREFIX, SEND_TIMEOUT_MS };
  root.MarkQueue = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
