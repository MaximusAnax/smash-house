// node --test tools/test_service_worker.cjs -- no browser permission or real push is involved.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function worker(windows = []) {
  const handlers = {}, shown = [], opened = [];
  const scope = "https://house.example.test/board/";
  const self = {
    addEventListener(name, fn) { handlers[name] = fn; },
    registration: { scope, showNotification: async (...args) => shown.push(args) },
    clients: { matchAll: async () => windows, openWindow: async (url) => opened.push(url) },
  };
  vm.runInNewContext(fs.readFileSync(__dirname + "/../site/sw.js", "utf8"), { self, URL });
  async function event(name, extra) {
    let pending;
    handlers[name]({ ...extra, waitUntil(task) { pending = task; } });
    await pending;
  }
  return { event, shown, opened };
}

test("malformed push is ignored; created and live use one notification tag and a local URL", async () => {
  const w = worker();
  await w.event("push", { data: { json() { throw Error("bad"); } } });
  assert.equal(w.shown.length, 0);
  for (const kind of ["created", "live"]) {
    await w.event("push", { data: { json: () => ({ kind, challenge_id: "one", title: "Match", body: "Comet vs. Quill", url: "https://evil.test/" }) } });
  }
  assert.equal(w.shown.length, 2);
  assert.equal(w.shown[0][1].tag, w.shown[1][1].tag);
  assert.equal(w.shown[0][1].data.url, "https://house.example.test/board/#/stream");
});

test("click focuses an existing house window and preserves its install query", async () => {
  let navigated, focused = false, closed = false;
  const w = worker([{ url: "https://other.example.test/", navigate() { throw Error("wrong window"); } },
    { url: "https://house.example.test/board/?install=1&k=FAKE_INVITE&u=Comet#/players", async navigate(url) { navigated = url; }, async focus() { focused = true; } }]);
  await w.event("notificationclick", { notification: { close() { closed = true; } } });
  assert.equal(navigated, "https://house.example.test/board/?install=1&k=FAKE_INVITE&u=Comet#/stream");
  assert.ok(focused && closed);
  assert.equal(w.opened.length, 0);
});

test("click opens House stream when there is no existing window", async () => {
  const w = worker();
  await w.event("notificationclick", { notification: { close() {} } });
  assert.equal(w.opened[0], "https://house.example.test/board/#/stream");
});
