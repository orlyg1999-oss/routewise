// Service worker: lets the surveyor screen open when there is no reception. It keeps a copy of the screen's own
// files on the phone. The network always comes first, so a new version of the site shows as soon as there is a
// connection. It never touches /api: the route itself is kept by route-cache.js, and marks by mark-queue.js.
const CACHE = "rw-surveyor-1";
const LEAFLET = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/";
const PAGE = "surveyor.html";
// Everything surveyor.html loads, except the web font: without it the phone's own font is used (tests/test_offline_screen.py checks that nothing is missing).
const SHELL = [PAGE, "a11y.css", "a11y.js", "style.css", "common.js", "print-route.js", "mark-queue.js",
  "route-cache.js", "surveyor.js"];
const DECORATION = ["vine-top.svg"];   // nice to have: may be missing without stopping the installation
const LIBS = [LEAFLET + "leaflet.min.css", LEAFLET + "leaflet.min.js"];
const WAIT_MS = 4000;   // on weak reception: after this, use the saved copy and let the download go on

const here = (name) => new URL(name, self.location.href).href;
const SHELL_URLS = SHELL.map(here);
const DECORATION_URLS = DECORATION.map(here);
// Without a connection these lead to the surveyor screen, the only one that works offline.
const ENTRY_URLS = ["login.html", "index.html"].map(here);

self.addEventListener("install", (e) => {
  e.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await Promise.all(SHELL_URLS.map(async (url) => {
      const res = await fetch(url, { cache: "no-cache" });
      if (!usable(res)) throw new Error("not saved: " + url);
      await cache.put(url, res);
    }));
    // The map library and decoration are a bonus: without them the list still works, so they must not stop it.
    await Promise.all([...LIBS, ...DECORATION_URLS].map((url) => fetch(url, { mode: "cors" })
      .then((res) => (usable(res) ? cache.put(url, res) : null)).catch(() => null)));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    const old = (await caches.keys()).filter((k) => k.startsWith("rw-surveyor-") && k !== CACHE);
    await Promise.all(old.map((k) => caches.delete(k)));
    await self.clients.claim();
  })());
});

const usable = (res) => !!res && res.ok && !res.redirected && res.type !== "opaque";

async function fileFirstFromNetwork(event, url) {
  const cache = await caches.open(CACHE);
  const saved = await cache.match(url);
  const network = fetch(event.request).then(async (res) => {
    if (usable(res)) await cache.put(url, res.clone());
    return res;
  });
  event.waitUntil(network.catch(() => null));
  if (!saved) return network;
  let timer;
  const late = new Promise((resolve) => { timer = setTimeout(() => resolve(null), WAIT_MS); });
  const res = await Promise.race([network.catch(() => null), late]);
  clearTimeout(timer);
  return !res || res.status >= 500 ? saved : res;
}

async function library(event, url) {   // the version is part of the address, so a saved copy is never out of date
  const cache = await caches.open(CACHE);
  const saved = await cache.match(url);
  if (saved) return saved;
  const res = await fetch(url, { mode: "cors" });
  if (usable(res)) await cache.put(url, res.clone());
  return res;
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = req.url.split(/[?#]/)[0];   // surveyor.html?surveyor=2&route=5 is the same file
  if (SHELL_URLS.includes(url) || DECORATION_URLS.includes(url)) event.respondWith(fileFirstFromNetwork(event, url));
  else if (LIBS.includes(url)) event.respondWith(library(event, url));
  else if (req.mode === "navigate" && ENTRY_URLS.includes(url)) {
    event.respondWith(fetch(req).catch(() => Response.redirect(here(PAGE), 302)));
  }
});
