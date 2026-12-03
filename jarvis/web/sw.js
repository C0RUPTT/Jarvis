// Opens the Jarvis app instantly: the page is kept on the phone and shown at once, and a fresh copy
// is fetched from the server in the background for next time (updates show from the next opening).
// Only the app page and the HUD's code are cached; everything Jarvis says or does still goes to the server.
const CACHE = "jarvis-app-v3";
const KEPT = ["/", "/hud.js"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(KEPT)).then(() => self.skipWaiting()).catch(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => e.waitUntil((async () => {
  for (const key of await caches.keys()) if (key !== CACHE) await caches.delete(key);
  await self.clients.claim();
})()));

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  const key = e.request.mode === "navigate" && url.pathname === "/" ? "/"
    : url.origin === location.origin && url.pathname === "/hud.js" ? "/hud.js" : null;
  if (!key) return;   // only the app page and the HUD code
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const fresh = fetch(e.request).then(r => { if (r.ok) cache.put(key, r.clone()); return r; });
    const saved = await cache.match(key);
    if (saved) { e.waitUntil(fresh.catch(() => {})); return saved; }   // instant; refreshed for next time
    return fresh;                                                      // first time: from the server
  })());
});
