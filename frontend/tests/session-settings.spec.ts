import { expect, test, type Page } from "@playwright/test";

const admin = { id: 1, username: "ada", role: "admin", csrfToken: "fixture" };

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
});

async function signedIn(page: Page, role = "admin") {
  await page.route("**/api/auth/me", route => route.fulfill({ json: { ...admin, role } }));
}

for (const firstAccount of [true, false]) {
  test(firstAccount ? "owner can skip Plex during setup" : "registration consumes the invite and removes it from history", async ({ page }) => {
    await page.route("**/api/auth/status*", route => route.fulfill({
      json: { firstAccount, invitationValid: !firstAccount },
    }));
    await page.route("**/api/auth/register", route => route.fulfill({ json: admin }));
    await page.goto(firstAccount ? "/" : "/?invite=one-time-token");
    if (firstAccount) {
      await expect(page).toHaveURL(/\/setup$/);
      await page.getByRole("button", { name: "Create local administrator" }).click();
    } else {
      await expect(page.getByRole("heading", { name: "Create account" })).toBeVisible();
    }
    const form = page.locator(firstAccount ? "#setup-local-form" : "#register-form");
    await form.getByLabel("Username").fill("ada");
    await form.getByLabel("Password").fill("fixture-password");
    const registration = page.waitForRequest("**/api/auth/register");
    await form.getByRole("button").click();
    expect((await registration).postDataJSON()).toEqual({
      username: "ada", password: "fixture-password",
      ...(firstAccount ? {} : { invitationToken: "one-time-token" }),
    });
    await expect(page.locator("#search-input")).toBeVisible();
    await expect(page).toHaveURL("/");
  });
}

test("expired invitation falls back to login and sign-out clears previous errors on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 680 });
  await page.goto("/?invite=expired");
  await expect(page.locator("#auth-intro")).toContainText("invalid, expired");
  const form = page.locator("#login-form");
  await form.getByLabel("Username").fill("ada");
  await form.getByLabel("Password").fill("fixture-password");
  await page.route("**/api/auth/login", route => route.fulfill({
    status: 401, json: { error: "Try again" },
  }), { times: 1 });
  await form.getByRole("button").click();
  await expect(form).toContainText("Try again");
  await form.getByRole("button").click();
  const logout = page.getByRole("button", { name: "Sign out" });
  await expect(logout).toBeInViewport();
  await logout.click();
  await expect(form).toBeVisible();
  await expect(form.locator(".form-message")).toBeEmpty();
  await expect(form.getByLabel("Password")).toHaveValue("");
  await expect(page).toHaveURL("/");
});

test("failed sign-out preserves the active session and lets the user retry", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.route("**/api/auth/logout", route => route.fulfill({
    status: 503, json: { error: "Temporarily unavailable" },
  }), { times: 1 });
  await page.goto("/library");
  const logout = page.locator("#logout");
  await logout.click();
  await expect(page.getByRole("alert")).toContainText("sign out");
  await expect(page.locator("#library")).toBeVisible();
  expect((await request.get("/api/auth/me")).status()).toBe(200);
  await logout.click();
  await expect(page.locator("#login-form")).toBeVisible();
  expect((await request.get("/api/auth/me")).status()).toBe(401);
});

test("sign-out clears saved and unsaved administrator credentials", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/settings", async route => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...await response.json(), melodarr: { apiKey: "fixture-key" } } });
  });
  await page.goto("/settings");
  const key = page.locator('#melodarr-settings input[name="apiKey"]');
  await expect(key).toHaveValue("fixture-key");
  await page.getByRole("button", { name: "Show API key" }).click();
  const unsaved = page.locator('#lastfm-settings input[name="apiKey"]');
  await unsaved.fill("draft-key");
  await page.locator("#logout").click();
  await expect(page.locator("#login-form")).toBeVisible();
  await expect(key).toHaveValue("");
  await expect(key).toHaveAttribute("type", "password");
  await expect(unsaved).toHaveValue("");
});

test("account and service pages avoid repeated headings and keep important guidance", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.goto("/ada/settings/general");
  await expect(page.getByRole("heading", { name: "General", exact: true })).toHaveCount(1);
  await expect(page.getByText("Leave blank to keep your current password.")).toBeVisible();
  await page.goto("/settings");
  await expect(page.locator(".settings-hero")).toContainText("Service credentials are stored locally.");
  await expect(page.locator(".service-intro").filter({ has: page.getByRole("heading", { name: "Melodarr", exact: true }) }).locator("p")).toHaveCount(0);
  await expect(page.getByText("Keep 1100 ms for musicbrainz.org; a local server can usually use 0 ms.")).toBeVisible();
});

test("closing the Plex login popup lets the user try again", async ({ page }) => {
  await page.route("**/api/auth/status", route => route.fulfill({ json: { plexConfigured: true } }));
  await page.route("**/api/auth/plex/start", route => route.fulfill({ json: {
    authorizationUrl: "/health", flowToken: "test-token",
  } }));
  await page.route("**/api/auth/plex/poll", route => route.fulfill({ json: { pending: true } }));
  await page.goto("/");
  await expect(page.locator("#auth-intro")).toBeEmpty();
  await expect(page.locator("#auth-intro")).toBeHidden();
  const button = page.getByRole("button", { name: "Sign in with Plex" });
  await expect(button).toHaveText("Sign in with Plex");
  const popup = page.waitForEvent("popup");
  const poll = page.waitForRequest("**/api/auth/plex/poll");
  await button.click();
  expect((await poll).postDataJSON()).toEqual({ flowToken: "test-token" });
  await (await popup).close();
  await expect(page.locator("#plex-login-option")).toContainText("Plex sign-in was closed.");
  await expect(button).toBeEnabled();
  await expect(page.locator("#login-form")).toBeVisible();
});

test("an invitation stays selected for manual copy without Clipboard access", async ({ page }) => {
  await signedIn(page);
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", { value: undefined });
    document.execCommand = () => false;
  });
  await page.route("**/api/account/invitations", route => route.fulfill({ json: {
    path: "/register?invite=one-use", expiresAt: 2000000000,
  } }));
  await page.goto("/ada/settings/invitations");
  await page.getByRole("button", { name: "Create invitation link" }).click();
  const link = page.getByLabel("Invitation link");
  await expect(link).toHaveValue(new URL("/register?invite=one-use", page.url()).href);
  await page.getByRole("button", { name: "Copy link" }).click();
  await expect(page.getByText("Copy the selected invitation link.")).toBeVisible();
  expect(await link.evaluate((input: HTMLInputElement) =>
    input.selectionStart === 0 && input.selectionEnd === input.value.length)).toBe(true);
  await page.locator("#logout").click();
  await expect(page.locator("#login-form")).toBeVisible();
  await expect(page.locator("#account-content")).toBeEmpty();
});

test("sign-out clears the admin Users list and ignores a pending deletion", async ({ page }) => {
  await signedIn(page);
  const user = {
    id: 2, role: "user", userType: "plex", username: "listener", plexEmail: "listener@example.test",
  };
  await page.route("**/api/admin/users", route => route.fulfill({ json: { users: [user] } }));
  let complete!: () => void;
  const pending = new Promise<void>(resolve => { complete = resolve; });
  await page.route("**/api/admin/users/2", async route => {
    await pending;
    await route.fulfill({ json: {} });
  });
  await page.goto("/settings/users");
  const table = page.locator("#users-table");
  await expect(table).toContainText(user.plexEmail);
  await page.locator("#users-search").fill(user.plexEmail);
  const deletion = page.waitForRequest("**/api/admin/users/2");
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Delete listener" }).click();
  expect((await deletion).method()).toBe("DELETE");
  await page.locator("#logout").click();
  const login = page.locator("#login-form");
  await expect(login).toBeVisible();
  const response = page.waitForResponse("**/api/admin/users/2");
  complete();
  await (await response).finished();
  await page.route("**/api/auth/login", route => route.fulfill({ json: {
    id: 3, role: "user", username: "other", csrfToken: "fixture-other",
  } }));
  await login.getByLabel("Username").fill("other");
  await login.getByLabel("Password").fill("fixture-password");
  await login.getByRole("button", { name: "Sign in" }).click();
  await expect(page.locator("#account-menu")).toHaveAttribute("href", "/other");
  await expect(table).toBeEmpty();
  await expect(page.locator("#users-search")).toHaveValue("");
  await expect(page.locator("#users-total")).toHaveText("0");
  await expect(page.locator("#users-message")).toBeEmpty();
  await expect(page.locator("#toasts")).not.toContainText("Deleted listener");
});

test("admin Edit follows the canonical username and Home stays in the same document", async ({ page }) => {
  await signedIn(page);
  const user = {
    id: 2, role: "user", userType: "plex", username: "bea", localUsername: "bea",
    plexUsername: "listener", requestCount: 0, joinedAt: 1700000000,
  };
  await page.route("**/api/admin/users", route => route.fulfill({ json: { users: [user] } }));
  await page.route("**/api/account/profile?*", route => route.fulfill({ json: { user } }));
  await page.goto("/settings/users");
  const documents: string[] = [];
  page.on("request", request => { if (request.isNavigationRequest()) documents.push(request.url()); });
  const edit = page.getByRole("link", { name: "Edit settings for bea" });
  await expect(edit).toHaveAttribute("href", "/bea");
  await edit.click();
  await expect(page).toHaveURL(/\/bea$/);
  await expect(page.locator(".profile-summary h2")).toHaveText("listener");
  await expect(page.locator('#account-menu')).toHaveAttribute("href", "/ada");
  await page.getByRole("link", { name: "Melodarr home" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.locator("#search-input")).toBeVisible();
  expect(documents).toEqual([]);
});

test("the theme switch changes the palette and keeps it through a reload", async ({ page }) => {
  await signedIn(page);
  await page.goto("/");
  const color = () => page.locator("body").evaluate(element => getComputedStyle(element).color);
  const midnight = await color();
  await page.getByRole("button", { name: "Switch to Warm theme" }).click();
  await expect.poll(color).not.toBe(midnight);
  await page.reload();
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#f6f0e7");
  await page.getByRole("button", { name: "Switch to Midnight theme" }).click();
  await expect.poll(color).toBe(midnight);
});

test("a listener can open Library but cannot reach Jobs through a bookmark", async ({ page }) => {
  await signedIn(page, "user");
  const adminCalls: string[] = [];
  page.on("request", request => {
    if (request.url().includes("/api/settings")) adminCalls.push(request.url());
  });
  await page.goto("/settings/jobs");
  await expect(page.locator("#search-input")).toBeVisible();
  await expect(page).toHaveURL("/");
  await expect(page.locator("#settings-tab-jobs")).toBeHidden();
  await page.getByRole("link", { name: "Your library" }).click();
  await expect(page).toHaveURL(/\/library$/);
  await expect(page.locator("#library")).toBeVisible();
  expect(adminCalls).toEqual([]);
});

test("environment-managed keys can be revealed and hidden but cannot be regenerated", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/settings", async route => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...await response.json(), melodarr: {
      apiKey: "fixture-key", apiKeyManagedByEnvironment: true,
    } } });
  });
  await page.goto("/settings");
  const key = page.locator('#melodarr-settings input[name="apiKey"]');
  await expect(key).toHaveValue("fixture-key");
  await expect(key).toHaveAttribute("type", "password");
  await expect(page.getByRole("button", { name: "Regenerate API key" })).toBeDisabled();
  await page.getByRole("button", { name: "Show API key" }).click();
  await expect(key).toHaveAttribute("type", "text");
  await page.getByRole("button", { name: "Hide API key" }).click();
  await expect(key).toHaveAttribute("type", "password");
  await expect(page.locator('#musicbrainz-settings input[name="baseUrl"]')).toHaveValue("https://musicbrainz.org/ws/2");
});

test("a self-hosted MusicBrainz connection can be tested without changing saved settings", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/settings/musicbrainz/test", route => route.fulfill({ json: {
    message: "Connection succeeded", latencyMs: 8,
  } }));
  await page.goto("/settings");
  const form = page.locator("#musicbrainz-settings");
  const url = form.locator('[name="baseUrl"]');
  await expect(url).toHaveValue("https://musicbrainz.org/ws/2");
  await url.fill("http://catalog.test:5000/ws/2/");
  await form.getByLabel(/Request interval/).fill("0");
  const request = page.waitForRequest("**/api/settings/musicbrainz/test");
  await form.getByRole("button", { name: "Test connection" }).click();
  expect((await request).postDataJSON()).toEqual({
    baseUrl: "http://catalog.test:5000/ws/2/", userAgent: "Melodarr fixture", requestIntervalMs: 0,
  });
  await expect(form).toContainText("Connection succeeded (8 ms)");
  await expect(form.getByRole("button", { name: "Save MusicBrainz settings" })).toBeEnabled();
});

test("global notification settings save independently from email and Web Push", async ({ page }) => {
  await signedIn(page);
  await page.setViewportSize({ width: 360, height: 750 });
  await page.goto("/settings/notifications");
  await expect(page.getByRole("tab", { name: "Notifications" })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator("#settings-services")).toBeHidden();
  const panel = page.locator("#settings-notifications");
  await expect(panel.getByRole("button", { name: /^Save/ })).toHaveCount(3);
  await expect(page.locator("#notification-state")).not.toHaveText("Loading…");
  await panel.getByLabel("Enable Notifications Globally").check();
  await panel.getByLabel(/Notification Delay/).fill("15");
  const save = page.waitForRequest("**/api/settings/notifications/global");
  await panel.getByRole("button", { name: "Save Global Settings" }).click();
  expect((await save).postDataJSON()).toEqual({ enabled: true, delaySeconds: "15" });
  await expect(panel).toContainText("Global notification settings saved");
  expect(await panel.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
});

test("notification forms stay disabled after a failed read until the settings load", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/settings/notifications", route => route.fulfill({
    status: 503, json: { error: "Could not load saved settings" },
  }), { times: 1 });
  await page.goto("/settings/notifications");
  await expect(page.locator("#notification-state")).toContainText("Could not load saved settings");
  const panel = page.locator("#settings-notifications");
  await expect(panel.getByLabel("Password")).toBeDisabled();
  await expect(panel.locator(".notification-save:enabled")).toHaveCount(0);
  await page.locator("#settings-tab-notifications").click();
  await expect(panel.getByLabel("Password")).toBeEnabled();
  await panel.getByLabel("Password").fill("fixture-password");
  const request = page.waitForRequest("**/api/settings/notifications/email");
  await panel.getByRole("button", { name: "Save Email Settings" }).click();
  const save = await request;
  expect(save.method()).toBe("PUT");
  expect(save.postDataJSON().password).toBe("fixture-password");
  await expect(page).toHaveURL(/\/settings\/notifications$/);
});

for (const role of ["admin", "user"]) {
  test(role + " notification preferences save the selected events and permitted fields", async ({ page }) => {
    await signedIn(page, role);
    await page.route("**/api/account/notifications", route => route.fulfill({
      json: { enabled: true, requestedAvailable: false, notificationEmail: "plex@example.test", notificationEmailSource: "plex" },
    }));
    await page.goto("/ada/settings/notifications");
    const form = page.locator(".notification-preferences");
    const music = form.getByRole("combobox");
    await expect(music).toHaveValue("none");
    const requests = form.getByLabel(/New music requests/);
    if (role === "admin") await requests.check();
    else await expect(requests).toHaveCount(0);
    await form.getByLabel(/New releases from followed artists/).check();
    await expect(form.getByRole("button", { name: "Enable this device" })).toBeDisabled();
    for (const mode of ["requested", "all", "none"]) {
      await music.selectOption(mode);
      const saved = page.waitForRequest(request => request.method() === "PUT" && request.url().endsWith("/api/account/notifications"));
      await form.getByRole("button", { name: "Save notification preferences" }).click();
      const body = (await saved).postDataJSON();
      expect(body).toMatchObject({
        enabled: true, notificationEmail: "", followedReleases: true,
        requestedAvailable: mode === "requested", allNewMusic: mode === "all",
      });
      if (role === "admin") expect(body.adminRequestNotifications).toBe(true);
      else expect(body).not.toHaveProperty("adminRequestNotifications");
      await expect(form).toContainText("Notification preferences saved");
    }
  });
}
