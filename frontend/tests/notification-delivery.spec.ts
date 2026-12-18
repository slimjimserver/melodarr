import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/api/auth/me", route => route.fulfill({
    json: { id: 1, username: "ada", role: "admin", csrfToken: "fixture" },
  }));
});

test("enabling Web Push reuses the current subscription and preserves music preferences", async ({ page }) => {
  const endpoint = "https://push.example.test/device";
  await page.addInitScript(endpoint => {
    Object.defineProperty(Notification, "requestPermission", { value: async () => "granted" });
    Object.defineProperty(navigator.serviceWorker, "register", { value: async () => ({
      pushManager: {
        getSubscription: async () => ({
          endpoint,
          options: { applicationServerKey: Uint8Array.of(1, 2, 3).buffer },
          toJSON: () => ({ endpoint, keys: { auth: "test", p256dh: "key" } }),
        }),
        subscribe: async () => { throw new Error("Already subscribed"); },
      },
    }) });
  }, endpoint);
  await page.route("**/api/account/notifications", route => route.fulfill({ json: {
    enabled: true, followedReleases: true, allNewMusic: true, adminRequestNotifications: true,
    global: { webPushAvailable: true, publicKey: "AQID" },
  } }));
  await page.goto("/ada/settings/notifications");
  await expect(page.getByRole("heading", { name: "Manage Devices" })).toBeVisible();
  const device = page.waitForRequest("**/api/account/notifications/subscriptions");
  const preferences = page.waitForRequest(request => request.method() === "PUT" && request.url().endsWith("/api/account/notifications"));
  await page.getByRole("button", { name: "Enable this device" }).click();
  const subscription = (await device).postDataJSON();
  expect(subscription).toMatchObject({
    endpoint, keys: { auth: "test", p256dh: "key" }, deviceName: expect.any(String), browser: expect.any(String),
  });
  expect(subscription).not.toHaveProperty("userAgent");
  expect((await preferences).postDataJSON()).toMatchObject({
    enabled: true, webPushEnabled: true, followedReleases: true,
    allNewMusic: true, requestedAvailable: false, adminRequestNotifications: true,
  });
});

test("album mute control reflects the saved state and sends changes for that album", async ({ page }) => {
  const id = "11111111-2222-3333-4444-555555555555";
  await page.route("**/api/music/release-group/" + id, route => route.fulfill({
    json: { id, title: "Test Album", artist: "Test Artist", releases: [] },
  }));
  const path = "/api/account/notifications/mutes/release-group/" + id;
  await page.route("**" + path, route => route.fulfill({
    json: route.request().method() === "GET" ? { muted: true } : route.request().postDataJSON(),
  }));
  await page.goto("/albums/" + id);
  const bell = page.getByRole("button", { name: "Mute availability notifications" });
  await expect(bell).toHaveAttribute("aria-pressed", "true");
  await expect(bell.locator("img")).toHaveAttribute("src", "/icons/bell-snooze.svg");
  const save = page.waitForRequest(request => request.url().endsWith(path) && request.method() === "PUT");
  await bell.click();
  expect((await save).postDataJSON()).toEqual({ muted: false });
  await expect(bell).toHaveAttribute("aria-pressed", "false");
  await expect(bell.locator("img")).toHaveAttribute("src", "/icons/bell-alert.svg");
});

test("the installed worker keeps push links and notification clicks on this origin", async ({ page, context }) => {
  await page.goto("/library");
  const worker = context.waitForEvent("serviceworker");
  await page.evaluate(async () => {
    await navigator.serviceWorker.register("/service-worker.js", { scope: "/" });
    await navigator.serviceWorker.ready;
  });
  const results = await (await worker).evaluate(async () => {
    // Exercise the built service worker, intercepting only the OS and browser actions.
    const notifications: string[] = [];
    const opened: string[] = [];
    Object.defineProperty(self.registration, "showNotification", {
      value: async (_title: string, options: NotificationOptions) => { notifications.push(options.data.url); },
    });
    Object.defineProperty(self.clients, "matchAll", { value: async () => [] });
    Object.defineProperty(self.clients, "openWindow", { value: async (url: string) => { opened.push(url); } });
    for (const url of ["/albums/a?mode=1#tracks", "https://other.example.test/x", "//other.example.test/y",
      self.location.origin + "//other.example.test/y", null]) {
      for (const kind of ["push", "notificationclick"]) {
        const work: Promise<unknown>[] = [];
        const event = Object.assign(new Event(kind), {
          data: { json: () => url === null ? null : { title: "Fixture", url } },
          notification: { data: { url }, close() {} },
          waitUntil(promise: Promise<unknown>) { work.push(promise); },
        });
        self.dispatchEvent(event);
        await Promise.all(work);
      }
    }
    return { notifications, opened };
  });
  const allowed = ["/albums/a?mode=1#tracks", "/", "/", "/", "/"];
  expect(results).toEqual({ notifications: allowed, opened: allowed });
});
