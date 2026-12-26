/* Krikbuzz Live service worker: caches app shell only; never caches auth, API, or private data. */
'use strict';

const CACHE_NAME = 'krikbuzz-shell-v6';
const SHELL_ASSETS = [
  '/',
  '/style.css',
  '/app.js',
  '/manifest.webmanifest',
  '/assets/k.svg',
  '/assets/icon-192.png',
  '/assets/icon-512.png',
  '/assets/icons.svg',
  '/assets/desktop.png',
  '/assets/mobile.png',
  '/assets/display.ttf',
  '/assets/bold.ttf',
  '/assets/regular.ttf',
];

function isSensitive(request, url) {
  if (request.method !== 'GET') return true;
  if (url.origin !== self.location.origin) return true;
  if (request.headers.has('Authorization')) return true;
  if (url.pathname.startsWith('/api/')) return true;
  if (url.pathname === '/ws' || url.pathname.startsWith('/ws/')) return true;
  return false;
}

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(
        keys
          .filter(key => key.startsWith('krikbuzz-shell-') && key !== CACHE_NAME)
          .map(key => caches.delete(key))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const { request } = event;
  const url = new URL(request.url);

  // Never cache or intercept API, auth, WebSocket, non-GET, or cross-origin requests.
  if (isSensitive(request, url)) return;

  // Navigation requests: network-first so updates arrive promptly; cached shell when offline.
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request)
        .then(response => {
          if (response && response.ok && response.type === 'basic') {
            const copy = response.clone();
            caches.open(CACHE_NAME).then(cache => cache.put('/', copy)).catch(() => {});
          }
          return response;
        })
        .catch(() => caches.match('/'))
    );
    return;
  }

  // Static app shell assets: cache-first with background refresh when online.
  if (SHELL_ASSETS.includes(url.pathname) || url.pathname.startsWith('/assets/')) {
    event.respondWith(
      caches.open(CACHE_NAME).then(async cache => {
        const cached = await cache.match(request);
        const network = fetch(request)
          .then(response => {
            if (response && response.ok && response.type === 'basic') {
              cache.put(request, response.clone()).catch(() => {});
            }
            return response;
          })
          .catch(() => null);
        if (cached) {
          event.waitUntil(network);
          return cached;
        }
        return (await network) || Response.error();
      })
    );
  }
});
