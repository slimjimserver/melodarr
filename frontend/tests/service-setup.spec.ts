import { expect, test } from "@playwright/test";

const admin = { id: 1, username: "ada", role: "admin", csrfToken: "fixture" };
const options = {
  rootFolders: [{ path: "/music" }], tags: [],
  qualityProfiles: [{ id: 1, name: "Quality" }],
  metadataProfiles: [{ id: 2, name: "Metadata" }],
};

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
});

test("retrying a failed settings link keeps the admin signed in and restores Lidarr focus", async ({ page }) => {
  await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
  let failed = true;
  await page.route("**/api/settings", route => failed
    ? route.fulfill({ status: 503, json: { error: "Temporarily unavailable" } })
    : route.fulfill({ json: { lidarr: { configured: false }, plex: { configured: false } } }));
  await page.goto("/settings#lidarr-settings");
  const retry = page.getByRole("button", { name: "Retry loading settings" });
  await expect(retry).toBeFocused();
  await expect(page.locator("#login-form")).toBeHidden();
  await expect(page.locator("#lidarr-settings")).toBeHidden();
  failed = false;
  await retry.press("Enter");
  await expect(retry).toBeHidden();
  await expect(page.getByLabel("Hostname or IP Address")).toBeFocused();
  await expect(page.locator("#lidarr-state")).toHaveText("Not configured");
});

test("the setup progress follows the selected owner account path", async ({ page }) => {
  await page.route("**/api/auth/status", route => route.fulfill({ json: { firstAccount: true } }));
  await page.goto("/");
  const progress = page.getByRole("list", { name: "Setup progress" });
  const current = progress.locator('[aria-current="step"]');
  await expect(current).toHaveAttribute("data-setup-step", "1");
  await expect(page.locator(".skip-link")).toBeHidden();
  const local = page.getByRole("button", { name: "Create local administrator" });
  const plex = page.getByRole("button", { name: "Connect Plex" });
  await expect(local).toHaveAccessibleDescription(/connect Plex later/i);
  await expect(plex).toHaveAccessibleDescription(/Plex server owner account/);
  await local.click();
  await expect(progress.getByRole("listitem")).toHaveCount(2);
  await expect(current).toContainText("Admin account");
  await expect(current).toHaveAttribute("data-setup-step", "2");
  await page.getByRole("button", { name: "Go back" }).click();
  await expect(progress.getByRole("listitem")).toHaveCount(3);
  await plex.click();
  await expect(current).toContainText("Sign in");
  await expect(page.getByRole("button", { name: "Sign in with Plex" })).toHaveText("Sign in with Plex");
});

test("setup choices and the owner form fit narrow and zoomed screens", async ({ page }) => {
  await page.route("**/api/auth/status", route => route.fulfill({ json: { firstAccount: true } }));
  await page.goto("/");
  for (const width of [320, 187]) {
    await page.setViewportSize({ width, height: 680 });
    const wizard = page.locator("#setup-wizard");
    await expect(wizard).toBeVisible();
    for (const panel of ["#setup-choice", "#setup-local-account"]) {
      const controls = page.locator(panel).locator("button, input");
      await expect(controls.first()).toBeVisible();
      expect(await controls.evaluateAll(items => items.every(item => {
        const rect = item.getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && item.scrollWidth <= item.clientWidth;
      }))).toBe(true);
      expect(await wizard.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
      if (panel === "#setup-choice") await page.getByRole("button", { name: "Create local administrator" }).click();
      else await page.getByRole("button", { name: "Go back" }).click();
    }
  }
});

test("mobile owners can jump to Lidarr and the tip disappears after saving", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  let configured = false;
  await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
  await page.route("**/api/health", route => route.fulfill({ json: { lidarr: configured, plex: false } }));
  await page.route("**/api/settings", route => route.fulfill({ json: {
    lidarr: { configured, url: configured ? "http://lidarr:8686" : "" }, plex: { configured: false },
  } }));
  await page.route("**/api/settings/lidarr/test", route => route.fulfill({ json: { message: "OK", options } }));
  await page.route("**/api/settings/lidarr", route => {
    configured = true;
    return route.fulfill({ json: { options } });
  });
  await page.route("**/api/lidarr/options", route => route.fulfill({ json: options }));
  await page.goto("/");
  await expect(page.locator("#status")).toBeHidden();
  const setup = page.getByRole("link", { name: "Set up Lidarr" });
  await expect(setup).toBeInViewport();
  await setup.press("Enter");
  await expect(page).toHaveURL(/\/settings#lidarr-settings$/);
  const form = page.locator("#lidarr-settings");
  const hostname = form.getByLabel("Hostname or IP Address");
  await expect(page.locator("#lidarr-state")).toHaveText("Not configured");
  await expect(hostname).toBeFocused();
  await expect(hostname).toBeInViewport();
  await hostname.fill("lidarr");
  await form.getByLabel("Port").fill("8686");
  await form.getByLabel("API key").fill("fixture-key");
  await form.getByRole("button", { name: "Test connection" }).click();
  await form.getByRole("button", { name: "Save Lidarr settings" }).click();
  await expect(page.locator("#lidarr-state")).toHaveText("Configured · http://lidarr:8686");
  await page.getByRole("link", { name: "Discover", exact: true }).click();
  await expect(page.locator("#search-input")).toBeVisible();
  await expect(setup).toBeHidden();
});

test("saved settings do not claim a live connection when Lidarr options fail", async ({ page }) => {
  await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
  await page.route("**/api/health", route => route.fulfill({ json: { lidarr: true, plex: true } }));
  await page.route("**/api/settings", route => route.fulfill({ json: {
    lidarr: { configured: true, url: "http://lidarr:8686" }, plex: { configured: true, serverName: "Home" },
  } }));
  await page.route("**/api/lidarr/options", route => route.fulfill({ status: 502, json: { error: "Unreachable" } }));
  await page.goto("/");
  const status = page.locator("#status");
  await expect(status).toHaveText("Lidarr configured · Plex configured");
  await expect(page.locator("#lidarr-setup-tip")).toBeHidden();
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(page.locator("#lidarr-state")).toHaveText("Configured · Couldn’t load options");
  await expect(page.locator("#plex-state")).toHaveText("Configured · Home");
  await expect(status).toHaveText("Lidarr configured · Plex configured");
});

for (const delayed of [false, true]) {
  test(`a listener never sees the previous admin’s ${delayed ? "late" : "loaded"} setup guidance`, async ({ page }) => {
    await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
    await page.route("**/api/auth/login", route => route.fulfill({ json: { username: "bea", role: "user" } }));
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    await page.route("**/api/health", async route => {
      if (delayed) await gate;
      await route.fulfill({ json: { lidarr: false, plex: false } });
    });
    const pending = page.waitForRequest("**/api/health");
    await page.goto("/");
    await pending;
    const tip = page.locator("#lidarr-setup-tip");
    if (!delayed) await expect(tip).toBeVisible();
    await page.locator("#logout").click();
    const login = page.locator("#login-form");
    await login.getByLabel("Username").fill("bea");
    await login.getByLabel("Password").fill("fixture-password");
    await login.getByRole("button", { name: "Sign in" }).click();
    await expect(page.locator("#search-input")).toBeVisible();
    if (delayed) {
      const response = page.waitForResponse("**/api/health");
      release();
      await (await response).finished();
    }
    await expect(page.locator("#status")).toHaveText("Signed in as bea");
    await expect(tip).toBeHidden();
  });
}

test("a failed configuration lookup does not log out a signed-in owner", async ({ page }) => {
  await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
  await page.route("**/api/health", route => route.fulfill({ status: 503, json: { error: "Offline" } }));
  await page.goto("/");
  await expect(page.locator("#status")).toHaveText("Service settings unavailable");
  await expect(page.locator("#search-input")).toBeVisible();
  await expect(page.locator("#lidarr-setup-tip")).toBeHidden();
});
