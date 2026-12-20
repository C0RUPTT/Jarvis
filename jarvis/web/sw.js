// Keeps a copy of the Jarvis app on the phone for when the server can't be reached.
// Network first: the app always opens on the version the server has now. (Until Dec 2026 the saved
// copy was shown first and only refreshed for next time, so after an update the phone kept showing
// the old app; an app left open in the background never picked the update up at all.)
// Only the app page and the HUD's code are kept; everything Jarvis says or does goes to the server.
const CACHE = "jarvis-app-v5";
const KEPT = ["/", "/hud.js"];
const WAIT_MS = 4000;   // the server is slow or away: show the saved copy instead of a blank screen

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(KEPT)).catch(() => {}).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  const ready = (async () => {
    let upgraded = false;
    for (const key of await caches.keys()) if (key !== CACHE) { await caches.delete(key); upgraded = true; }
    await self.clients.claim();
    return upgraded;
  })();
  e.waitUntil(ready);
  // Replacing an older version: an app already open is still the old page, so reload it once. Only
  // after activation has finished: the reload's own request waits for it, so waiting for the reload
  // inside activation froze the page.
  ready.then(async (upgraded) => {
    if (!upgraded) return;
    await new Promise(r => setTimeout(r, 300));
    for (const c of await self.clients.matchAll({ type: "window" })) { try { c.navigate(c.url); } catch {} }
  }).catch(() => {});
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (url.origin !== location.origin) return;
  const key = e.request.mode === "navigate" && url.pathname === "/" ? "/"
    : url.pathname === "/hud.js" ? "/hud.js" : null;
  if (!key) return;   // only the app page and the HUD code
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const fresh = fetch(e.request, { cache: "no-store" }).then(r => {
      if (r.ok) cache.put(key, r.clone()).catch(() => {});
      return r;
    });
    const timeout = new Promise(resolve => setTimeout(resolve, WAIT_MS, null));
    try {
      const r = await Promise.race([fresh, timeout]);
      if (r) return r;
    } catch {}
    const saved = await cache.match(key);
    if (saved) { e.waitUntil(fresh.catch(() => {})); return saved; }
    return fresh;
  })());
});
