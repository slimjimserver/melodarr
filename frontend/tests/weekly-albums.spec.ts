import { expect, test, type Page } from "@playwright/test";

const path = "/discover/albums-of-the-week";
const items = Array.from({ length: 100 }, (_, index) => ({
  id: index === 99 ? "fixture-album" : "group-" + index,
  name: "Selection " + (index + 1), artist: "Artist " + (index + 1), type: "Album",
  date: "2026-12-01", coverArt: "/icons/melodarr.svg?cover=" + index,
  availability: ["available", "available", "requested", "missing", "partial", "downloading"][index] || "missing",
  ...(index === 0 ? { availableInPlex: true, plexUrl: "https://app.plex.tv/album" } : {}),
  ...(index === 3 ? { availableInLidarr: true, requestStatus: null } : {}),
  ...(index === 5 ? { requestStatus: "downloading", downloadStatus: { progress: 76 } } : {}),
}));

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

async function fixture(page: Page) {
  const reads: string[] = [];
  const writes: string[] = [];
  await page.route("**/api" + path, route => {
    reads.push(route.request().method());
    return route.fulfill({ json: { items: items.map(item =>
      writes.includes(item.id) ? { ...item, availability: "queued" } : item) } });
  });
  await page.route("**/api/request/release-group", route => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
    const body = route.request().postDataJSON();
    expect(body).toEqual({ mbid: "group-3" });
    writes.push(body.mbid);
    return route.fulfill({ json: { message: "Queued album", pending: true } });
  });
  return { reads, writes };
}

test("the full ordered shelf and grid share availability, requests, position and album details", async ({ page }) => {
  const { reads, writes } = await fixture(page);
  const external: string[] = [];
  page.on("request", request => {
    if (/deezer\.com/.test(request.url())) external.push(request.url());
  });
  await page.setViewportSize({ width: 1280, height: 760 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  const shelf = page.locator("#weekly-shelf");
  const list = page.locator("#weekly-list");
  const cards = list.locator("article");
  await expect(shelf).toBeVisible();
  await expect(cards.locator("h3")).toHaveText(items.map(item => item.name));
  await expect(cards.first().getByRole("link", { name: /Open in Plex/ })).toHaveAttribute("href", "https://app.plex.tv/album");
  await expect(cards.nth(1)).toContainText("Available");
  await expect(cards.nth(2)).toContainText("Requested");
  await expect(cards.nth(3).getByRole("button", { name: "Request", exact: true })).toBeEnabled();
  await expect(cards.nth(4)).toContainText("Request missing tracks");
  await expect(cards.nth(5)).toContainText("Downloading 76%");
  await expect(page.locator("#weekly-previous")).toBeDisabled();
  await page.locator("#weekly-next").click();
  await expect.poll(() => list.evaluate(el => el.scrollLeft)).toBeGreaterThan(100);
  await list.press("End");
  await expect(cards.last()).toBeInViewport();
  await expect(page.locator("#weekly-next")).toBeDisabled();
  const left = await list.evaluate(el => el.scrollLeft);
  const all = shelf.getByRole("link", { name: "View all" });
  await expect(all).toHaveAttribute("href", path);
  await all.click();
  await expect(page).toHaveURL(path);
  const grid = page.locator("#weekly");
  await expect(grid.locator("article h3")).toHaveText(items.map(item => item.name));
  expect(reads).toEqual(["GET"]);
  expect(writes).toEqual([]);
  await cards.nth(3).getByRole("button", { name: "Request", exact: true }).click();
  await expect(cards.nth(3)).toContainText("Queued");
  await expect(cards.nth(3).getByRole("button")).toHaveCount(0);
  await cards.last().locator(".recommendation-open").click();
  await expect(page).toHaveURL("/albums/fixture-album");
  await page.getByRole("button", { name: /Back to Albums of the week/ }).click();
  await expect(page).toHaveURL(path);
  await expect(cards.last()).toBeInViewport();
  await grid.getByRole("link", { name: "Back to Discover" }).click();
  await expect(page).toHaveURL("/");
  await expect(shelf).toBeVisible();
  await expect.poll(() => list.evaluate(el => el.scrollLeft)).toBeCloseTo(left, 0);
  await expect(cards.last()).toBeInViewport();
  await expect(cards.nth(3)).toContainText("Queued");
  expect(writes).toEqual(["group-3"]);
  expect(external).toEqual([]);
});

test("touch scrolling and browser history keep the carousel usable on a phone", async ({ page, context }) => {
  await fixture(page);
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto("/");
  const list = page.locator("#weekly-list");
  await expect(list).toBeVisible();
  await list.scrollIntoViewIfNeeded();
  const client = await context.newCDPSession(page);
  const box = (await list.boundingBox())!;
  const y = Math.round(box.y + 60);
  for (const x of [300, 250, 210, 160, 100, 50]) {
    await client.send("Input.dispatchTouchEvent", { type: x === 300 ? "touchStart" : "touchMove", touchPoints: [{ x, y }] });
  }
  await client.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await expect.poll(() => list.evaluate(el => el.scrollLeft)).toBeGreaterThan(100);
  await page.locator("#open-weekly").click();
  await expect(page.locator("#weekly article")).toHaveCount(100);
  const [a, b, c] = await list.locator("article").evaluateAll(nodes => nodes.slice(0, 3).map(el => el.getBoundingClientRect().top));
  expect(a).toBe(b);
  expect(c).toBeGreaterThan(b);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await page.goBack();
  await expect(page.locator("#weekly-shelf")).toBeVisible();
  await expect.poll(() => list.evaluate(el => el.scrollLeft)).toBeGreaterThan(100);
  await page.goForward();
  await expect(page.locator("#weekly article")).toHaveCount(100);
  await page.reload();
  await expect(page.locator("#weekly .weekly-source")).toContainText("100 albums");
  await page.locator("#logout").click();
  await expect(list.locator("article")).toHaveCount(0);
});

test("album details share the shelf's Requested color until the release becomes available", async ({ page }) => {
  await page.route("**/api" + path, route => route.fulfill({ json: { items: [items[2], items[99]] } }));
  await page.route("**/api/request/release-group", route => route.fulfill({ json: { message: "Accepted" } }));
  let available!: () => void;
  const update = new Promise<void>(resolve => { available = resolve; });
  await page.route("**/api/music/release-group/fixture-album/availability", async route => {
    await update;
    await route.fulfill({ json: { fullyAvailableInLidarr: true, settled: true } });
  });
  await page.goto("/");
  const color = await page.locator("#weekly-list .followed-release-state").evaluate(el => getComputedStyle(el).color);
  await page.locator("#weekly-list .recommendation-open").last().click();
  const action = page.locator("#detail .detail-availability-action");
  await action.click();
  await expect(action).toHaveText("Requested");
  await expect(action).toHaveCSS("color", color);
  available();
  await expect(action).toHaveText("Available");
  await expect(action).not.toHaveCSS("color", color);
});

test("a failed request after leaving details unlocks every matching edition", async ({ page }) => {
  const album = items[99];
  await page.route("**/api" + path, route => route.fulfill({ json: {
    items: [album, { ...album, name: "Deluxe edition" }],
  } }));
  let fail!: () => void;
  const pending = new Promise<void>(resolve => { fail = resolve; });
  await page.route("**/api/request/release-group", async route => {
    await pending;
    await route.fulfill({ status: 503, json: { error: "Try again" } });
  });
  await page.goto("/");
  await page.locator("#open-weekly").click();
  await page.locator("#weekly-list .recommendation-open").first().click();
  await page.locator("#detail .detail-availability-action").click();
  await page.goBack();
  const buttons = page.locator("#weekly-list button");
  await expect(buttons).toHaveText(["Sending to Lidarr…", "Sending to Lidarr…"]);
  await page.getByRole("link", { name: "Back to Discover" }).click();
  await expect(page.locator("#weekly-shelf")).toBeVisible();
  fail();
  await expect(buttons).toHaveText(["Request", "Request"]);
  await expect(buttons.first()).toBeEnabled();
  await expect(buttons.last()).toBeEnabled();
});

test("pending selection retries independently, and hiding the row skips the request", async ({ page }) => {
  let reads = 0;
  await page.route("**/api" + path, route => route.fulfill({ json: ++reads === 1
    ? { items: [], pending: true } : { items: items.slice(0, 3), stale: true } }));
  await page.clock.install();
  await page.goto("/");
  await expect.poll(() => reads).toBe(1);
  await page.clock.fastForward(16_000);
  await expect(page.locator("#weekly-shelf .weekly-source")).toContainText("3 albums · Last saved selection");
  await page.route("**/api/me/discover", route => route.fulfill({ json: {
    layout: { order: ["followed", "upcoming", "pending", "recent", "weekly", "requests", "discovery", "charts"], hidden: ["weekly"] },
    pending: [], recent: [],
  } }));
  await page.reload();
  await page.locator("#customize-discover").click();
  await expect(page.getByRole("checkbox", { name: "Albums of the week" })).not.toBeChecked();
  expect(reads).toBe(2);
});
