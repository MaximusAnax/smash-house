// Push only. No fetch handler or caching of invite links, boards, or API responses.
self.addEventListener("push", (event) => {
  let payload;
  try { payload = event.data.json(); } catch { return; }
  if (!payload || !["created", "live"].includes(payload.kind) || typeof payload.challenge_id !== "string") return;
  event.waitUntil(self.registration.showNotification(String(payload.title || "Smash House").slice(0, 100), {
    body: String(payload.body || "A house match is starting.").slice(0, 200),
    icon: new URL("assets/icon-180.png", self.registration.scope).href,
    tag: "smash-challenge-" + payload.challenge_id,
    data: { url: new URL("./#/stream", self.registration.scope).href },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    const base = new URL(self.registration.scope);
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of windows) {
      const url = new URL(client.url);
      if (url.origin !== base.origin || !url.pathname.startsWith(base.pathname)) continue;
      url.hash = "/stream"; // Preserve an existing install address and its invite query.
      await client.navigate(url.href);
      return client.focus();
    }
    return self.clients.openWindow(new URL("./#/stream", base).href);
  })());
});
