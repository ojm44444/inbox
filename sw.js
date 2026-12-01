/**
 * The only reason this exists: Chrome will not offer "install as an app" without a service worker
 * (Owen, 1 Dec 2026: "I want the ability to save it to my Mac"). It caches NOTHING on purpose,
 * every request goes straight to the network, so the app window can never show a stale build.
 */
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (e) { e.respondWith(fetch(e.request)); });
