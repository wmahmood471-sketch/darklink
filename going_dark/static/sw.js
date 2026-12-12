// Going Dark service worker: keeps the app shell available offline.
// API responses are never cached here; the app keeps its own clearly labelled
// "cached copy" of the last report list in localStorage.
// Browsers only run service workers on https:// or http://localhost.
'use strict';

const CACHE = 'going-dark-shell-v2';
// The shell includes the bundled OpenStreetMap basemap (ODbL), so the map works offline.
const SHELL = [
  '/',
  '/static/app.css',
  '/static/app.js',
  '/static/icon.svg',
  '/static/manifest.webmanifest',
  '/static/map/uom-basemap.json',
];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/map/')) return;
  const key = url.pathname === '/index.html' ? '/' : url.pathname;
  if (!SHELL.includes(key)) return;
  // Network first (so updates apply), cached shell when the node is unreachable.
  event.respondWith(
    fetch(event.request)
      .then((resp) => {
        if (resp.ok) {
          const copy = resp.clone();
          caches.open(CACHE).then((c) => c.put(key, copy));
        }
        return resp;
      })
      .catch(() => caches.match(key))
  );
});
