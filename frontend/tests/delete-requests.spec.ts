import { expect, test, type Page } from "@playwright/test";

const single = {
  id: 41, kind: "release-group", mbid: "single", name: "Slow Burn", artist_name: "Kacey Musgraves",
  release_type: "Single", created_at: 1789171200, requestStatus: "requested",
};
const album = { ...single, name: "Golden Hour", id: 42, mbid: "album", release_type: "Album" };
const listener = { id: 2, username: "bea", role: "user", userType: "local", csrfToken: "csrf-bea" };
const admin = { ...listener, id: 1, username: "ada", role: "admin", csrfToken: "csrf-ada" };
const dialog = (page: Page) => page.getByRole("dialog");

test.beforeEach(async ({ request }) => { await request.post("/__reset"); });

async function personal(page: Page, viewer = listener) {
  const items = [single, album];
  await page.route("**/api/auth/me", route => route.fulfill({ json: viewer }));
  await page.route("**/api/account/profile?*", route => route.fulfill({ json: {
    user: listener, requests: { "release-group": items, artist: [] },
    pagination: { page: 1, pageSize: 100, total: items.length, totalPages: Number(items.length > 0) },
  } }));
  await page.goto("/bea/requests?q=Kacey&status=requested");
  return items;
}

test("a listener can cancel, retry and remove just their single without losing filters", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 820 });
  const items = await personal(page);
  let calls = 0;
  await page.route("**/api/requests/41", route => {
    expect(route.request().method()).toBe("DELETE");
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-bea");
    if (++calls === 1) return route.fulfill({ status: 503, json: { error: "Please retry." } });
    items.shift();
    return route.fulfill({ json: { deleted: 1 } });
  });
  const remove = page.getByRole("button", { name: /Delete request for Slow Burn/ });
  await remove.press("Enter");
  await expect(dialog(page)).toContainText("Slow Burn");
  await expect(dialog(page)).toHaveAccessibleDescription("This will remove the request from Melodarr.");
  await expect(dialog(page).getByRole("button", { name: "Cancel" })).toBeFocused();
  await expect(dialog(page).getByRole("button", { name: "Cancel" })).toHaveCSS("outline-style", "solid");
  await page.keyboard.press("Escape");
  await expect(remove).toBeFocused();
  expect(calls).toBe(0);
  await remove.click();
  const confirm = dialog(page).getByRole("button", { name: "Delete request" });
  await confirm.click();
  await expect(dialog(page).getByRole("alert")).toHaveText("Please retry.");
  await expect(page.locator(".history-item")).toHaveCount(2);
  await confirm.click();
  await expect(dialog(page)).toHaveCount(0);
  await expect(page.locator(".history-item")).toHaveCount(1);
  await expect(page.getByRole("link", { name: "Golden Hour" })).toBeFocused();
  await expect(page).toHaveURL(/bea\/requests\?q=Kacey&status=requested/);
  await expect(page.locator(".request-pagination")).toContainText("of 1");
  await expect(page.locator("#admin-requests-selection")).toBeHidden();
  expect(calls).toBe(2);
});

test("admins can remove a request in another listener's history", async ({ page }) => {
  const items = await personal(page, admin);
  await page.route("**/api/requests/42", route => {
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
    items.pop();
    return route.fulfill({ json: { deleted: 1 } });
  });
  await expect(page.locator(".request-taste-toggle")).toHaveCount(0);
  await page.getByRole("button", { name: /Delete request for Golden Hour/ }).click();
  await expect(dialog(page)).toContainText("bea");
  await dialog(page).getByRole("button", { name: "Delete request" }).click();
  await expect(page.locator(".history-title")).toHaveText(["Slow Burn"]);
});

test("returning to Discover refreshes the pending shelf immediately after deletion", async ({ page }) => {
  await page.route("**/api/auth/me", route => route.fulfill({ json: listener }));
  let deleted = false;
  await page.route("**/api/me/discover", route => route.fulfill({ json: {
    layout: { order: ["followed", "upcoming", "pending", "recent", "weekly", "requests", "discovery", "charts"], hidden: [] },
    pending: deleted ? [] : [{
      id: single.mbid, name: single.name, artist: single.artist_name, type: "Single", date: "", availability: "requested",
    }],
    recent: [],
  } }));
  await page.route("**/api/account/profile?*", route => route.fulfill({ json: {
    user: listener, requests: { "release-group": deleted ? [] : [single] },
    pagination: { page: 1, total: deleted ? 0 : 1, totalPages: deleted ? 0 : 1 },
  } }));
  await page.route("**/api/requests/41", route => {
    deleted = true;
    return route.fulfill({ json: { deleted: 1 } });
  });
  await page.goto("/");
  const pending = page.locator('[data-section="pending"]');
  await expect(pending).toContainText("Slow Burn");
  await page.locator('.header-nav [data-primary-account="requests"]').click();
  await page.locator(".request-delete").click();
  await dialog(page).getByRole("button", { name: "Delete request" }).click();
  await expect(page.locator(".request-pagination")).toContainText("No requests");
  await page.locator(".header-nav").getByRole("link", { name: "Discover" }).click();
  await expect(pending).toBeEmpty();
});

test("deleting the only automation entry on the last page returns to the previous page", async ({ page }) => {
  await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
  let deleted = false;
  await page.route("**/api/admin/requests?*", route => {
    const current = Number(new URL(route.request().url()).searchParams.get("page"));
    const last = {
      ...single, id: "automation:41", requester: { username: "Automation API", userType: "automation" },
    };
    const requests = current === 3 ? (deleted ? [] : [last]) : [{ ...album, requester: listener }];
    return route.fulfill({ json: {
      requests, pagination: { total: deleted ? 200 : 201, page: current, pageSize: 100, totalPages: deleted ? 2 : 3 },
    } });
  });
  await page.route("**/api/admin/requests/delete", route => {
    expect(route.request().postDataJSON()).toEqual({ ids: ["automation:41"] });
    deleted = true;
    return route.fulfill({ json: { deleted: 1 } });
  });
  await page.goto("/settings/requests");
  await page.getByLabel("Select page").check();
  await page.locator("#admin-requests-next").click();
  await expect(page.getByLabel("Select page")).not.toBeChecked();
  await page.locator("#admin-requests-next").click();
  await expect(page.locator("#admin-requests-page")).toHaveText("Page 3 of 3");
  await page.getByRole("button", { name: /Delete request for Slow Burn/ }).click();
  await dialog(page).getByRole("button", { name: "Delete request" }).click();
  await expect(page.locator("#admin-requests-page")).toHaveText("Page 2 of 2");
  await expect(page.locator(".admin-request-item .history-title")).toHaveText("Golden Hour");
});

for (const width of [320, 1280]) {
  test(`admin bulk selection only includes checked requests on the current page at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 960 });
    await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
    const machine = { username: "Automation API", userType: "automation" };
    const items = [
      { ...single, requester: listener },
      { ...album, requester: admin },
      { ...single, id: "automation:41", name: "Opening Theme", requester: machine },
    ];
    await page.route("**/api/admin/requests?*", route => {
      const query = new URL(route.request().url()).searchParams.get("q") || "";
      const requests = items.filter(item => item.name.includes(query));
      return route.fulfill({ json: {
        requests, pagination: { total: requests.length, page: 1, pageSize: 100, totalPages: 1 },
      } });
    });
    let calls = 0;
    await page.route("**/api/admin/requests/delete", route => {
      calls++;
      expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
      expect(route.request().postDataJSON()).toEqual({ ids: [41, "automation:41"] });
      items.pop();
      items.shift();
      return route.fulfill({ json: { deleted: 2 } });
    });
    await page.goto("/settings/requests");
    const selectPage = page.getByLabel("Select page");
    const bulk = page.getByRole("button", { name: /Delete selected/ });
    await selectPage.check();
    await expect(bulk).toHaveText("Delete selected (3)");
    await page.locator("#admin-requests-search").fill("Golden");
    await expect(page.locator(".admin-request-item")).toHaveCount(1);
    await expect(bulk).toBeDisabled();
    await page.locator("#admin-requests-search").fill("");
    await expect(page.locator(".admin-request-item")).toHaveCount(3);
    await page.getByLabel(/Select request for Slow Burn/).check();
    await page.getByLabel(/Select request for Opening Theme/).check();
    await expect(selectPage).toHaveJSProperty("indeterminate", true);
    await bulk.click();
    await expect(dialog(page).getByRole("heading")).toHaveText("Delete 2 requests?");
    await expect(dialog(page)).toHaveAccessibleDescription("This will remove the selected requests from Melodarr.");
    await expect(dialog(page)).toContainText("Automation API");
    await expect(dialog(page)).not.toContainText("Golden Hour");
    await dialog(page).getByRole("button", { name: "Cancel" }).click();
    expect(calls).toBe(0);
    await bulk.click();
    await dialog(page).getByRole("button", { name: "Delete 2 requests" }).click();
    await expect(page.locator(".admin-request-item .history-title")).toHaveText(["Golden Hour"]);
    await expect(bulk).toBeDisabled();
    await expect(page.locator("#admin-requests-total")).toHaveText("1");
    expect(calls).toBe(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}

test.describe("touch request management", () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 430, height: 932 } });

  test("cancel keeps the selection without touch outlines and Tab restores keyboard focus styling", async ({ page }) => {
    await page.route("**/api/auth/me", route => route.fulfill({ json: admin }));
    const requests = Array.from({ length: 100 }, (_, id) => ({ ...single, id: id + 1, requester: listener }));
    await page.route("**/api/admin/requests?*", route => route.fulfill({ json: {
      requests, pagination: { total: requests.length, page: 1, pageSize: 100, totalPages: 1 },
    } }));
    await page.goto("/settings/requests");
    const panel = page.locator("#settings-requests");
    const button = page.locator("#admin-delete-selected");
    const cancel = dialog(page).getByRole("button", { name: "Cancel" });
    const row = page.locator(".admin-request-item").first();
    await page.locator("#admin-select-page").tap();
    await expect(button).toHaveText("Delete selected (100)");
    await expect(row).toHaveCSS("box-shadow", "none");
    await button.tap();
    await expect(cancel).toBeFocused();
    await expect(cancel).toHaveCSS("outline-style", "none");
    await cancel.tap();
    await expect(dialog(page)).toHaveCount(0);
    // On iOS, closing the dialog restores focus to the entire tab panel.
    await panel.focus();
    await expect(panel).toHaveCSS("outline-style", "none");
    await expect(page.locator(".admin-request-check input:checked")).toHaveCount(100);
    await button.tap();
    await page.keyboard.press("Tab");
    const confirm = dialog(page).getByRole("button", { name: "Delete 100 requests" });
    await expect(confirm).toBeFocused();
    await expect(confirm).toHaveCSS("outline-style", "solid");
  });
});

const albumDetail = {
  id: "22d05a74-fe32-4779-aa7a-4e262c66e1c9",
  title: "FIRST DROP", artist: "halca", type: "Single", date: "2020-08-23", releases: [],
};
const albumPath = "/albums/" + albumDetail.id;
const albumAvailabilityPath = "**/api/music/release-group/" + albumDetail.id + "/availability";

async function mockAlbumDetail(page: Page, viewer = listener) {
  await page.route("**/api/auth/me", route => route.fulfill({ json: viewer }));
  await page.route("**/api/music/release-group/" + albumDetail.id, route => route.fulfill({
    json: { ...albumDetail, availableInLidarr: true, requestStatus: "requested" },
  }));
  await page.route("**/api/account/notifications/mutes/release-group/" + albumDetail.id, route => route.fulfill({
    json: { muted: false },
  }));
}

for (const [width, theme] of [[320, "midnight"], [1280, "midnight"], [320, "warm"], [1280, "warm"]] as const) {
  test(`album request deletion is immediately left of the bell at ${width}px in ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 850 });
    await page.addInitScript(value => localStorage.setItem("melodarr-theme", value), theme);
    await mockAlbumDetail(page, admin);
    await page.route("**/api/settings", route => route.fulfill({ json: { lidarr: { externalUrl: "https://lidarr.example" } } }));
    let ownRequestId: number | null = 41;
    let deletes = 0;
    await page.route(albumAvailabilityPath, route => route.fulfill({ json: {
      ownRequestId, settled: true, availableInLidarr: true, availableInPlex: true,
      fullyAvailableInLidarr: true, requestStatus: "available",
      plexReleases: [{ url: "https://app.plex.tv/album/fixture" }],
    } }));
    await page.route("**/api/requests/41", route => {
      deletes++;
      expect(route.request().method()).toBe("DELETE");
      expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
      if (deletes === 1) return route.fulfill({ status: 503, json: { error: "Try later" } });
      ownRequestId = null;
      return route.fulfill({ json: { deleted: 1 } });
    });
    await page.goto(albumPath);
    const remove = page.getByRole("button", { name: /Delete request for FIRST DROP/ });
    const bell = page.getByRole("button", { name: "Mute availability notifications" });
    await expect(remove).toBeVisible();
    await expect(bell).toBeEnabled();
    await expect(page.locator(".external-link-plex")).toBeVisible();
    await expect(page.locator(".external-link-lidarr")).toBeVisible();
    const [left, right] = await Promise.all([remove.boundingBox(), bell.boundingBox()]);
    expect(left).not.toBeNull();
    expect(right).not.toBeNull();
    await expect(remove).toHaveCSS("width", "44px");
    await expect(remove).toHaveCSS("height", "44px");
    // getBoundingClientRect may round by a fraction of a CSS pixel.
    expect(left!.width).toBeGreaterThanOrEqual(43.99);
    expect(left!.height).toBeGreaterThanOrEqual(43.99);
    expect(Math.abs(left!.y - right!.y)).toBeLessThan(2);
    expect(right!.x - (left!.x + left!.width)).toBeGreaterThanOrEqual(0);
    expect(right!.x - (left!.x + left!.width)).toBeLessThanOrEqual(12);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await remove.click();
    await expect(dialog(page)).toContainText("FIRST DROP");
    await expect(dialog(page)).toHaveAccessibleDescription("This will remove the request from Melodarr.");
    await dialog(page).getByRole("button", { name: "Cancel" }).click();
    await expect(remove).toBeFocused();
    expect(deletes).toBe(0);
    await remove.click();
    await dialog(page).getByRole("button", { name: "Delete request" }).click();
    await expect(dialog(page).getByRole("alert")).toHaveText("Try later");
    await dialog(page).getByRole("button", { name: "Delete request" }).click();
    await expect(remove).toHaveCount(0);
    await expect(bell).toBeFocused();
    await expect(page).toHaveURL(albumPath);
    await expect(page.locator("#detail-title")).toHaveText("FIRST DROP");
    await expect(page.getByRole("button", { name: "Available", exact: true })).toBeDisabled();
    expect(deletes).toBe(2);
  });
}

test("album request icon is not shown for library availability without a private request", async ({ page }) => {
  await mockAlbumDetail(page);
  await page.route(albumAvailabilityPath, route => route.fulfill({ json: {
    ownRequestId: null, settled: true, availableInLidarr: true, fullyAvailableInLidarr: true,
  } }));
  await page.goto(albumPath);
  await expect(page.getByRole("button", { name: "Available", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: /Delete request for/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Mute availability notifications" })).toBeVisible();
});

test("album request icon appears after requesting and uses the new exact request ID", async ({ page }) => {
  await mockAlbumDetail(page);
  let ownRequestId: number | null = null;
  await page.route("**/api/music/release-group/" + albumDetail.id, route => route.fulfill({ json: albumDetail }));
  await page.route(albumAvailabilityPath, route => route.fulfill({ json: {
    ownRequestId, settled: true, availableInLidarr: ownRequestId !== null,
    requestStatus: ownRequestId === null ? null : "queued",
  } }));
  await page.route("**/api/request/release-group", route => {
    expect(route.request().postDataJSON().mbid).toBe(albumDetail.id);
    ownRequestId = 72;
    return route.fulfill({ json: { message: "Requested", pending: true } });
  });
  await page.route("**/api/requests/72", route => {
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-bea");
    ownRequestId = null;
    return route.fulfill({ json: { deleted: 1 } });
  });
  await page.goto(albumPath);
  await expect(page.getByRole("button", { name: /Delete request for/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Request release group", exact: true }).click();
  const remove = page.getByRole("button", { name: /Delete request for FIRST DROP/ });
  await expect(remove).toBeVisible();
  await remove.click();
  await dialog(page).getByRole("button", { name: "Delete request" }).click();
  await expect(remove).toHaveCount(0);
  await expect(page).toHaveURL(albumPath);
});
