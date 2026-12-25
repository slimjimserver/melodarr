import { devices, expect, test, type Page } from "@playwright/test";

const initial = { order: ["followed", "upcoming", "pending", "recent", "weekly", "requests", "discovery", "charts"], hidden: [] as string[] };
const album = { id: "fixture-album", name: "Third Light", artist: "Night Train", type: "Album", date: "2026-01-01" };
const recentAlbum = { ...album, id: "bda9a952-275a-483c-8bca-cb649f045717", name: "On Record" };
const recentPath = "/albums/" + recentAlbum.id;

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

async function home(page: Page, plexampUrl = "") {
  let layout = initial;
  await page.route("**/api/me/discover", route => route.fulfill({ json: {
    layout,
    pending: [{ ...album, requestStatus: "downloading", availability: "downloading", downloadStatus: { progress: 68 } }],
    recent: [
      { ...recentAlbum, addedAt: 1770000000, plexUrl: "https://app.plex.tv/desktop/#!/album", plexampUrl },
      { ...album, id: "", name: "Local Copy", addedAt: 1769990000, plexUrl: "https://app.plex.tv/desktop/#!/local", plexampUrl: "" },
    ],
  } }));
  await page.route(url => url.pathname === "/api/music/release-group/" + recentAlbum.id, route => route.fulfill({
    json: { ...recentAlbum, title: recentAlbum.name, releases: [] },
  }));
  await page.route("**/api/me/discover/layout", route => {
    expect(route.request().method()).toBe("PUT");
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
    layout = route.request().postDataJSON();
    return route.fulfill({ json: layout });
  });
  await page.route("**/api/me/upcoming-releases?*", route => route.fulfill({
    json: { items: [{ ...album, name: "On the Horizon", date: "2030-03-01", availability: "upcoming" }] },
  }));
  await page.route("**/api/discover", route => route.fulfill({ json: {
    feedVersion: 8, refreshedAt: 1769000000,
    sections: [{ id: "discovery", title: "Try something new", description: "Similar artists outside Lidarr", items: [album] }],
  } }));
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Customize", exact: true })).toBeEnabled();
}

test("the first followed release and its request action clear the bottom navigation", async ({ page }) => {
  const items = ["Third Light", "On Record", "The Long Way Home (Anniversary Edition, Live at the Station)"]
    .map((name, index) => ({ ...album, name, id: "album-" + index, availability: "missing" }));
  await page.route("**/api/me/new-releases?*", route => route.fulfill({ json: {
    items, total: items.length, followedCount: 1, page: 1, hasMore: false,
  } }));
  await home(page);
  const action = page.locator("#followed-release-list button").first();
  await expect(action).toHaveAccessibleDescription("Third Light");
  for (const { width, height, wide } of [
    { width: 320, height: 700 }, { width: 375, height: 812 }, { width: 1280, height: 800 },
    { width: 320, height: 700, wide: true },
  ]) {
    await page.setViewportSize({ width, height });
    if (wide) await page.addStyleTag({ content: 'body { font-family: Verdana, "DejaVu Sans", sans-serif; }' });
    await expect(action).toBeInViewport({ ratio: 1 });
    await expect.poll(() => action.evaluate(button => {
      const { left, width, bottom } = button.getBoundingClientRect();
      return button.contains(document.elementFromPoint(left + width / 2, bottom - 2));
    })).toBe(true);
  }
});

test("mobile Discover lines up actions and statuses within each shelf when titles wrap", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const albums = [album, { ...album, id: "long-title", name: "The Long Way Home (Live at the Station)" }];
  const plexUrl = "https://app.plex.tv/desktop/#!/album";
  await page.route("**/api/me/new-releases?*", route => route.fulfill({ json: {
    items: [{ ...albums[0], availability: "available", plexUrl }, { ...albums[1], availability: "missing" }],
    total: 2, followedCount: 1, page: 1, hasMore: false,
  } }));
  await page.route("**/api/me/upcoming-releases?*", route => route.fulfill({ json: {
    items: albums.map(item => ({ ...item, date: "2030-03-01", availability: "upcoming" })),
  } }));
  await page.route("**/api/me/discover", route => route.fulfill({ json: {
    layout: initial,
    pending: albums.map(item => ({ ...item, availability: "requested" })),
    recent: albums.map(item => ({ ...item, addedAt: 1770000000, plexUrl })),
  } }));
  await page.goto("/");
  for (const section of ["followed", "upcoming", "pending", "recent"]) {
    const actions = page.locator(`[data-section="${section}"] :is(.followed-release-action, .followed-release-state)`);
    await expect(actions).toHaveCount(2);
    const [first, second] = await actions.evaluateAll(elements =>
      elements.map(element => element.getBoundingClientRect().bottom));
    expect.soft(first, section).toBeCloseTo(second, 0);
  }
});

test("Discover shows pending albums, Plex additions and upcoming releases without early requests", async ({ page }) => {
  await home(page);
  await expect(page.getByRole("region", { name: "Upcoming releases" })).toContainText("On the Horizon");
  await expect(page.locator('[data-section="upcoming"] button')).toHaveCount(0);
  const pending = page.getByRole("region", { name: "Your pending requests" });
  await expect(pending).toContainText("Downloading 68%");
  await expect(pending.getByRole("link", { name: "View requests" })).toHaveAttribute("href", "/ada/requests?status=requested");
  const recent = page.getByRole("region", { name: "Recently added to Plex" });
  const web = recent.getByRole("link", { name: "Open in Plex · On Record · Night Train" });
  await expect(web).toHaveAttribute("href", /app.plex.tv/);
  await expect(web).toHaveText("Open in Plex");
  await expect(web).toHaveAttribute("target", "_blank");
  await expect(recent.getByRole("link", { name: "Open details for On Record" })).toHaveAttribute("href", recentPath);
  await expect(recent.getByText("Open in Plexamp")).toHaveCount(0);
  await expect(recent).toContainText("On Record");
  await page.locator("#logout").click();
  await expect(page.locator("#discover-sections")).not.toContainText("Third Light");
  await expect(page.locator("#discover-sections")).not.toContainText("On Record");
});

const plexampUrl = "https://listen.plex.tv/album/record?source=server-1&key=%2Flibrary%2Fmetadata%2F123";

for (const theme of ["midnight", "warm"]) {
  test(`Discover rows share player links, request labels and status colors in ${theme}`, async ({ page }) => {
    await page.addInitScript(theme => localStorage.setItem("melodarr-theme", theme), theme);
    const owned = { ...album, availability: "available", plexUrl: "https://app.plex.tv/desktop/#!/album", plexampUrl };
    const requested = { ...album, id: "requested", availability: "requested" };
    const items = [owned, requested, { ...album, id: "missing", availability: "missing" }];
    await page.route("**/api/me/discover", route => route.fulfill({ json: {
      layout: initial, pending: [requested], recent: [{ ...owned, addedAt: 1770000000 }],
    } }));
    await page.route("**/api/me/new-releases?*", route => route.fulfill({ json: {
      items, followedCount: 1, total: items.length, page: 1, hasMore: false,
    } }));
    await page.route("**/api/discover/albums-of-the-week", route => route.fulfill({ json: { items } }));
    await page.route("**/api/discover", route => route.fulfill({ json: {
      sections: [{ id: "discovery", title: "Try something new", items }],
      popularChart: { status: "ok" }, popularAlbums: items.map(item => ({ ...item, recentRelease: true })),
    } }));
    await page.route("**/api/request/release-group", route => {
      expect(route.request().postDataJSON()).toEqual({ mbid: "missing" });
      return route.fulfill({ json: { message: "Accepted" } });
    });
    await page.goto("/");
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const colors = await page.evaluate(() => {
      const probe = document.createElement("span");
      document.body.append(probe);
      probe.style.color = "var(--requested)";
      const requested = getComputedStyle(probe).color;
      probe.style.color = "var(--foreground-muted)";
      const neutral = getComputedStyle(probe).color;
      probe.remove();
      return { requested, neutral };
    });
    for (const selector of ["#followed-release-list", "#weekly-list", '[data-recommendation-row="discovery"]', ".popular-albums"]) {
      const row = page.locator(selector);
      await expect(row.getByRole("button", { name: "Request", exact: true })).toBeVisible();
      await expect(row.getByText("Open in Plex", { exact: true })).toHaveCSS("color", colors.neutral);
      await expect(row.getByText("Requested", { exact: true })).toHaveCSS("color", colors.requested);
    }
    await expect(page.locator('[data-section="recent"] .followed-release-action')).toHaveCSS("color", colors.neutral);
    await expect(page.locator('[data-section="pending"] .followed-release-state')).toHaveCSS("color", colors.requested);
    const action = page.locator('[data-recommendation-row="discovery"] button.followed-release-action');
    await action.click();
    await expect(action).toHaveText("Requested");
    await expect(action).toHaveCSS("color", colors.requested);
    await page.locator("#open-weekly").click();
    // Check both the existing status and the confirmation mirrored from another row.
    for (const id of ["requested", "missing"]) {
      const card = page.locator(`#weekly [data-item-id="${id}"]`);
      await expect(card.getByText("Requested", { exact: true })).toHaveCSS("color", colors.requested);
    }
    await expect(page.locator("#weekly").getByText("Open in Plex", { exact: true })).toHaveCSS("color", colors.neutral);
  });
}

test("desktop recent albums open Plex in a new tab even when Plexamp is available", async ({ page, context }) => {
  await home(page, plexampUrl);
  const recent = page.getByRole("region", { name: "Recently added to Plex" });
  const details = recent.getByRole("link", { name: "Open details for On Record" });
  const player = recent.getByRole("link", { name: "Open in Plex · On Record · Night Train" });
  await expect(details).toHaveAttribute("href", recentPath);
  await expect(details).not.toHaveAttribute("target");
  const webUrl = "https://app.plex.tv/desktop/#!/album";
  await expect(player).toHaveText("Open in Plex");
  await expect(player).toHaveAttribute("href", webUrl);
  await expect(player).toHaveAttribute("target", "_blank");
  const tops = await recent.locator(".followed-release-action").evaluateAll(actions =>
    actions.map(action => action.getBoundingClientRect().top));
  expect(tops).toHaveLength(2);
  expect(tops[0]).toBeCloseTo(tops[1], 0);
  await details.getByRole("heading").click();
  await expect(page).toHaveURL(recentPath);
  await expect(page.locator("#detail-title")).toHaveText("On Record");
  await page.goBack();
  await expect(recent).toBeVisible();
  await details.focus();
  await page.keyboard.press("Tab");
  await expect(player).toBeFocused();
  await context.route("https://app.plex.tv/**", route => route.fulfill({ contentType: "text/html", body: "Plex" }));
  const tab = page.waitForEvent("popup");
  await page.keyboard.press("Enter");
  await expect(await tab).toHaveURL(webUrl);
  await expect(page).toHaveURL("/");
});

test.describe("mobile recent albums", () => {
  test.use({ viewport: { width: 320, height: 750 }, userAgent: devices["iPhone 13"].userAgent, hasTouch: true });

  test("the artwork opens Melodarr and only the player button opens Plexamp", async ({ page }) => {
    await home(page, plexampUrl);
    const recent = page.getByRole("region", { name: "Recently added to Plex" });
    const card = recent.getByRole("article").filter({ hasText: "On Record" });
    const details = card.getByRole("link", { name: "Open details for On Record" });
    const action = card.getByRole("link", { name: "Open in Plexamp · On Record · Night Train" });
    await expect(card.getByRole("link")).toHaveCount(2);
    await expect(action).toHaveAttribute("href", plexampUrl);
    await expect(action).not.toHaveAttribute("target");
    await details.locator(".recommendation-art").tap();
    await expect(page).toHaveURL(recentPath);
    await expect(page.locator("#detail-title")).toHaveText("On Record");
    await page.goBack();
    // The whitespace between metadata and the button belongs to details too.
    // Read both edges in the same animation frame during back navigation.
    const bounds = await card.evaluate(element => {
      const link = element.querySelector(".recommendation-open")!.getBoundingClientRect();
      const button = element.querySelector(".followed-release-action")!.getBoundingClientRect();
      return { width: link.width, height: link.height, bottom: link.bottom, actionTop: button.top };
    });
    expect(bounds.actionTop).toBeCloseTo(bounds.bottom, 0);
    await details.tap({ position: { x: bounds.width / 2, y: bounds.height - 1 } });
    await expect(page).toHaveURL(recentPath);
    await page.goBack();
    await expect(action).toBeVisible();
    expect((await action.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    expect(await action.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await page.route("https://listen.plex.tv/**", route => route.fulfill({ contentType: "text/html", body: "Plexamp" }));
    await action.tap();
    await expect(page).toHaveURL(plexampUrl);
  });
});

test("an unmatched Plex album never opens a different album or the external player from its artwork", async ({ page }) => {
  await home(page);
  const card = page.getByRole("region", { name: "Recently added to Plex" })
    .getByRole("article").filter({ hasText: "Local Copy" });
  await expect(card).toContainText("No release-group match");
  const player = card.getByRole("link", { name: "Open in Plex · Local Copy · Night Train" });
  await expect(card.getByRole("link")).toHaveCount(1);
  await expect(player).toHaveAttribute("href", "https://app.plex.tv/desktop/#!/local");
  await card.locator(".recommendation-art").click();
  await expect(page).toHaveURL("/");
  expect(page.context().pages()).toHaveLength(1);
  await expect(card).toBeVisible();
});

test("listeners can hide, reorder and restore sections through Customize on a small screen", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 750 });
  await home(page);
  const row = page.locator('[data-recommendation-row="discovery"]');
  await expect(row).toBeVisible();
  await expect(row.getByRole("button", { name: /^Hide/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Customize", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Customize Discover" });
  for (const name of ["New from artists you follow", "Upcoming releases", "Your pending requests", "Recently added to Plex"]) {
    await expect(dialog.getByRole("checkbox", { name, exact: true })).toBeChecked();
    await expect(dialog.getByRole("button", { name: "Move " + name + " up" })).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Move " + name + " down" })).toBeVisible();
  }
  await expect(dialog.getByRole("checkbox", { name: "Try something new", exact: true })).toBeChecked();
  await dialog.getByRole("checkbox", { name: "Try something new" }).uncheck();
  await dialog.getByRole("button", { name: "Move Upcoming releases up" }).click();
  await dialog.getByRole("checkbox", { name: "Your pending requests" }).uncheck();
  await expect.poll(() => dialog.evaluate(d => d.scrollWidth <= d.clientWidth)).toBe(true);
  await dialog.getByRole("button", { name: "Save layout" }).click();
  await expect(dialog).toBeHidden();
  await expect(row).toBeHidden();
  await page.reload();
  await expect(page.locator("#discover-sections > :first-child")).toHaveAttribute("data-section", "upcoming");
  await expect(page.locator('[data-section="pending"]')).toBeHidden();
  await expect(row).toBeHidden();
  await page.getByRole("button", { name: "Customize", exact: true }).click();
  await dialog.getByRole("button", { name: "Reset" }).click();
  await dialog.getByRole("button", { name: "Save layout" }).click();
  await expect(row).toBeVisible();
  await expect(page.getByRole("region", { name: "Your pending requests" })).toBeVisible();
});

test("a failed layout save leaves the existing shelves intact", async ({ page }) => {
  await home(page);
  await page.route("**/api/me/discover/layout", route => route.fulfill({ status: 503, json: { error: "Try again shortly." } }));
  await page.locator("#customize-discover").click();
  await page.locator("#layout-sections").getByRole("checkbox", { name: "Recently added to Plex" }).uncheck();
  await page.locator("#layout-save").click();
  await expect(page.locator("#layout-error")).toContainText("Try again shortly");
  await page.locator("#layout-cancel").click();
  await expect(page.getByRole("region", { name: "Recently added to Plex" })).toBeVisible();
});

test("a listener can retry a failed layout read without saving over hidden sections", async ({ page }) => {
  let reads = 0;
  let writes = 0;
  await page.route("**/api/me/discover", route => {
    reads++;
    if (reads === 1) return route.fulfill({ status: 503, json: { error: "Retry" } });
    return route.fulfill({ json: { layout: { ...initial, hidden: ["weekly", "requests", "discovery", "charts"] }, pending: [], recent: [] } });
  });
  await page.route("**/api/me/discover/layout", route => { writes++; return route.fulfill({ json: {} }); });
  await page.goto("/");
  await expect(page.locator("#retry-discover")).toBeVisible();
  await expect(page.locator("#customize-discover")).toBeDisabled();
  await expect(page.locator("#search-input")).toBeEnabled();
  await page.locator("#retry-discover").click();
  await expect(page.locator("#customize-discover")).toBeEnabled();
  for (const key of ["weekly", "requests", "discovery", "charts"]) {
    await expect(page.locator('[data-section="' + key + '"]')).toBeHidden();
  }
  expect(writes).toBe(0);
});

test("the upcoming shelf notices the first completed catalog check even when the recent feed is hidden", async ({ page }) => {
  await page.clock.install();
  let reads = 0;
  await page.route("**/api/me/discover", route => route.fulfill({
    json: { layout: { ...initial, hidden: ["followed"] }, pending: [], recent: [] },
  }));
  await page.route("**/api/me/upcoming-releases?*", route => {
    reads++;
    return route.fulfill({ json: {
      items: reads === 1 ? [] : [{ ...album, name: "Future album", date: "2030-03-01", availability: "upcoming" }],
      pendingCount: reads === 1 ? 1 : 0, retryingCount: 0,
    } });
  });
  await page.goto("/");
  await expect.poll(() => reads).toBe(1);
  await page.locator('header [data-view="library"]').click();
  await page.clock.fastForward(16_000);
  expect(reads).toBe(1);
  await page.locator('header [data-view="discover"]').click();
  await expect(page.locator('[data-section="upcoming"]')).toContainText("Future album");
  await page.clock.fastForward(45_000);
  expect(reads).toBe(2);
});

test("track search uses exact recording states and one request for duplicate editions", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 760 });
  const statuses = ["ready", "downloading", "queued", "waiting_for_plex", "requested", "not_requested", "not_requested"];
  const results = statuses.map((status, index) => ({
    ...album, id: "edition-" + index, matchedTrack: "Song " + index,
    recordingMbid: "recording-" + Math.min(index, 5),
    recordingState: { status, downloadStatus: status === "downloading" ? { progress: 72 } : null },
  }));
  let calls = 0;
  await page.route("**/api/search?*", route => route.fulfill({ json: {
    type: "track", results: [...results, { ...album, matchedTrack: "Unknown availability" }],
  } }));
  await page.route("**/api/music/recording/*/request", route => {
    calls++;
    expect(route.request().method()).toBe("POST");
    expect(route.request().url()).toContain("/recording/recording-5/request");
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
    return route.fulfill({ status: 202, json: { status: "queued" } });
  });
  await page.goto("/");
  await page.locator("#search-type").selectOption("track");
  await page.locator("#search-input").fill("Song");
  await page.locator("#search-submit").click();
  const list = page.locator("#results");
  await expect(list.locator(".recording-status")).toHaveText(["In Plex", "Downloading 72%", "Queued", "Waiting for Plex", "Requested"]);
  await expect(list.getByRole("button", { name: "Request" })).toHaveCount(2);
  expect(calls).toBe(0);
  await list.getByRole("button", { name: "Request" }).first().click();
  await expect(list.locator('[data-recording="recording-5"]')).toHaveText(["Queued", "Queued"]);
  expect(calls).toBe(1);
  await expect(list.getByRole("link")).toHaveCount(8);
  expect(await list.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
});
