/* Service worker DocVault : met en cache uniquement les ressources statiques (jamais les documents ni l'API). */
const CACHE = "docvault-static-v2";
const ASSETS = ["/static/css/app.css", "/static/js/app.js", "/static/js/theme.js", "/static/img/favicon.svg",
  "/static/img/icon-192.png", "/manifest.webmanifest"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/static/")) {
    // Statique : le reseau d'abord (toujours a jour), le cache en secours hors ligne.
    event.respondWith(fetch(event.request).then((response) => {
      const copy = response.clone();
      caches.open(CACHE).then((cache) => cache.put(event.request, copy));
      return response;
    }).catch(() => caches.match(event.request)));
  }
  // Pages et API : jamais mises en cache (donnees confidentielles de l'entreprise).
});
