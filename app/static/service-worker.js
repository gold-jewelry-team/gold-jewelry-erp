/* Safe PWA cache: app shells are not cached; private API responses are never intercepted. */
"use strict";

const CACHE_NAME = "gold-jewelry-erp-static-v1";
const CORE_ASSETS = [
  "/offline",
  "/manifest.webmanifest",
  "/pwa.js",
  "/pwa-icon.svg",
  "/pwa-icon-192.png",
  "/pwa-icon-512.png",
  "/theme.css"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(CORE_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(
        names.filter((name) => name.startsWith("gold-jewelry-erp-") && name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  /* HTML is network-only. If it cannot load, show only a generic offline page. */
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request, { cache: "no-store" })
        .catch(() => caches.match("/offline"))
    );
    return;
  }

  /* Cache only explicitly approved, non-personal static assets. */
  const cacheablePaths = new Set([
    "/manifest.webmanifest",
    "/pwa.js",
    "/pwa-icon.svg",
    "/pwa-icon-192.png",
    "/pwa-icon-512.png",
    "/theme.css"
  ]);
  if (!cacheablePaths.has(url.pathname)) return;

  const cacheKey = new Request(url.origin + url.pathname, { method: "GET" });
  event.respondWith(
    caches.open(CACHE_NAME).then((cache) => {
      const cached = cache.match(cacheKey);
      const network = fetch(request)
        .then((response) => {
          if (response && response.ok && response.type === "basic") {
            cache.put(cacheKey, response.clone());
          }
          return response;
        })
        .catch(() => cached);
      return cached.then((response) => response || network);
    })
  );
});

