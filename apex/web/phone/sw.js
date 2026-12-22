// APEX remote: keeps the app's shell on the phone so it opens without the laptop.
// The API is never cached: jobs, answers and the brief always come live from the laptop.
const SHELL = "apex-phone-v1";
const FILES = ["/", "/app.js", "/app.css", "/icon.svg", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== SHELL).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  // Network first, so a new version shows at once; the cached shell when the laptop can't be reached.
  e.respondWith(fetch(e.request).then((res) => {
    if (res.ok && FILES.includes(url.pathname)) {
      const copy = res.clone();
      caches.open(SHELL).then((c) => c.put(e.request, copy));
    }
    return res;
  }).catch(() => caches.match(e.request, {ignoreSearch: true}).then((hit) => hit || caches.match("/"))));
});
