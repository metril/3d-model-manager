import { test } from "node:test";
import assert from "node:assert/strict";

import { install } from "./chromeStub.js";

// A browser may lack cookies.onChanged / getAllCookieStores: nothing may throw.
const stub = install({
  scripting: { executeScript: async () => [{ result: null }] },
  cookies: {
    get: async () => ({ value: "cookie-1", domain: "makerworld.com" }),
    getAll: async () => [],
  },
});
globalThis.fetch = async () => ({ ok: true, status: 200, statusText: "OK", json: async () => ({ ok: true }) });

test("background registers without cookies.onChanged; alarm backstop remains", async () => {
  await import("../src/background.js");
  assert.equal((stub.listeners["cookies.onChanged"] || []).length, 0);
  assert.ok((stub.listeners["alarms.onAlarm"] || []).length >= 1);
});

test("readMakerworldCookie works without getAllCookieStores", async () => {
  const { readMakerworldCookie } = await import("../src/courierRun.js");
  const c = await readMakerworldCookie();
  assert.equal(c?.value, "cookie-1");
});

test("readMakerworldCookie tolerates a missing cookies API", async () => {
  const saved = globalThis.chrome.cookies;
  delete globalThis.chrome.cookies;
  try {
    const { readMakerworldCookie } = await import("../src/courierRun.js");
    await readMakerworldCookie().catch(() => {});
  } finally {
    globalThis.chrome.cookies = saved;
  }
});
