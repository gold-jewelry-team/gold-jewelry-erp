import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import test from "node:test";

const source = fs.readFileSync("app/static/service-worker.js", "utf8");

function createHarness({ fetchAsset, cacheEntries = new Map() }) {
  const listeners = new Map();
  const cache = new Map(cacheEntries);
  const cacheStorage = {
    async open() {
      return {
        async match(request) {
          return cache.get(new URL(request.url).pathname);
        },
        async put(request, response) {
          cache.set(new URL(request.url).pathname, response.clone());
        },
        async addAll() {}
      };
    },
    async match(request) {
      return cache.get(new URL(request).pathname);
    },
    async keys() {
      return ["gold-jewelry-erp-static-v1"];
    },
    async delete() {
      return true;
    }
  };

  const context = {
    self: {
      location: { origin: "https://erp.example" },
      addEventListener(name, handler) {
        listeners.set(name, handler);
      },
      skipWaiting: async () => {},
      clients: { claim: async () => {} }
    },
    caches: cacheStorage,
    URL,
    Request,
    fetch: fetchAsset
  };

  vm.runInNewContext(source, context, { filename: "service-worker.js" });
  return { listeners, cache };
}

function assetResponse(body) {
  return {
    ok: true,
    type: "basic",
    async text() {
      return body;
    },
    clone() {
      return assetResponse(body);
    }
  };
}

async function dispatchStaticFetch(harness, url) {
  let responsePromise;
  harness.listeners.get("fetch")({
    request: new Request(url),
    respondWith(value) {
      responsePromise = Promise.resolve(value);
    }
  });
  assert.ok(responsePromise, "approved static asset should be intercepted");
  return responsePromise;
}

test("online static asset requests refresh an existing cache entry", async () => {
  let fetchCalls = 0;
  let fetchOptions;
  const harness = createHarness({
    cacheEntries: new Map([["/theme.css", assetResponse("old theme")]]),
    fetchAsset: async (_request, options) => {
      fetchCalls += 1;
      fetchOptions = options;
      return assetResponse("new theme");
    }
  });

  const response = await dispatchStaticFetch(
    harness,
    "https://erp.example/theme.css?v=mobile"
  );

  assert.equal(await response.text(), "new theme");
  assert.equal(fetchCalls, 1, "network must be checked even when a cached copy exists");
  assert.equal(fetchOptions.cache, "no-store", "browser HTTP cache must be bypassed");
  assert.equal(await harness.cache.get("/theme.css").text(), "new theme");
});

test("offline static asset requests fall back to the last cached copy", async () => {
  const harness = createHarness({
    cacheEntries: new Map([["/theme.css", assetResponse("saved theme")]]),
    fetchAsset: async () => {
      throw new TypeError("Network unavailable");
    }
  });

  const response = await dispatchStaticFetch(
    harness,
    "https://erp.example/theme.css"
  );

  assert.equal(await response.text(), "saved theme");
});

test("private company API responses are never intercepted or cached", async () => {
  let fetchCalls = 0;
  const harness = createHarness({
    fetchAsset: async () => {
      fetchCalls += 1;
      return assetResponse("private data");
    }
  });

  let intercepted = false;
  harness.listeners.get("fetch")({
    request: new Request("https://erp.example/companies/company-1/repairs"),
    respondWith() {
      intercepted = true;
    }
  });

  assert.equal(intercepted, false);
  assert.equal(fetchCalls, 0);
  assert.equal(harness.cache.size, 0);
});
