// Clipping Studio app shell: only the page itself, its script, styles, fonts and icons are cached, so the app opens
// fast. Clips, thumbnails, downloads and every /api answer are NEVER cached (they always come from the PC).
const SHELL = "cs-shell-v1";
const FILES = ["/", "/static/app.js", "/static/style.css", "/static/fonts/Inter-Variable.ttf",
  "/static/fonts/PlayfairDisplay-Variable.ttf", "/static/icons/icon-192.png", "/static/vendor/qrcode.js"];
const PRIVATE = /^\/(api|media|download|thumb|cardthumb)\b/;
self.addEventListener("install", (e) => e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener("activate", (e) => e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL).map((k) => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", (e) => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin || PRIVATE.test(u.pathname)) return;   // straight to the PC
  if (!FILES.includes(u.pathname)) return;
  e.respondWith(fetch(e.request).then((r) => { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); return r; })
    .catch(() => caches.match(e.request)));
});
