// @ts-nocheck -- the app's DOM-only tsconfig does not include WebWorker lib types.
/* Root-scoped worker: never trust provider payload URLs. */
function notificationPath(raw: unknown): string {
  if (typeof raw !== "string") return "/";
  try {
    const parsed = new URL(raw, self.location.origin);
    // The browser resolves the extracted path again when opening the client.
    if (parsed.origin === self.location.origin && parsed.pathname.startsWith("/") && !parsed.pathname.startsWith("//")) {
      return `${parsed.pathname}${parsed.search}${parsed.hash}`;
    }
  } catch { /* Use the home page for malformed links. */ }
  return "/";
}

self.addEventListener("push", (event) => {
  let data: { title?: unknown; body?: unknown; url?: unknown } = {};
  try { data = event.data?.json() ?? {}; } catch { /* Use default notification text. */ }
  const title = typeof data.title === "string" ? data.title.slice(0, 180) : "Melodarr";
  const body = typeof data.body === "string" ? data.body.slice(0, 500) : "New music is available.";
  const url = notificationPath(data.url);
  event.waitUntil(self.registration.showNotification(title, {
    body, data: { url }, icon: "/icons/melodarr-180.png", badge: "/icons/melodarr.svg",
  }));
});
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = notificationPath(event.notification.data?.url);
  event.waitUntil(clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
    const existing = windows.find((client) => new URL(client.url).origin === self.location.origin);
    return existing ? existing.focus().then(() => existing.navigate(url)) : clients.openWindow(url);
  }));
});
