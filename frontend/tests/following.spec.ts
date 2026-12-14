import { expect, test } from "@playwright/test";

const path = "/discover/following";
const recent = "**/api/me/new-releases?*";
const upcoming = "**/api/me/upcoming-releases?*";
const artist = { id: "fixture-artist", name: "Fixture Artist", status: "ready" };
const album = {
  id: "fixture-album", name: "New album", artist: artist.name, artistId: artist.id,
  date: "2026-12-11", type: "Album", availability: "missing",
};
const future = { ...album, name: "Future EP", date: "2027-03", type: "EP", availability: "upcoming" };

function feed(items: typeof album[], page = 1, total = items.length) {
  return {
    items, page, limit: 24, total, hasMore: page * 24 < total,
    followedCount: 1, pendingCount: 0, retryingCount: 0,
  };
}

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

test("Following opens on a phone, filters upcoming releases and retains the filters through a detail visit", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.route(recent, route => route.fulfill({ json: feed([album]) }));
  await page.route(upcoming, route => {
    const params = new URL(route.request().url()).searchParams;
    const match = params.get("q") === "Fixture Artist" && params.get("type") === "EP";
    return route.fulfill({ json: feed(match ? [future] : []) });
  });
  await page.goto("/");
  await page.getByRole("link", { name: "Following", exact: true }).click();
  await expect(page).toHaveURL(/\/discover\/following$/);
  const view = page.locator("#following");
  await expect(view.getByRole("button", { name: "Request", exact: true })).toBeEnabled();
  await view.getByRole("button", { name: "Upcoming" }).click();
  await view.getByLabel("Release type").selectOption("EP");
  await expect(view.getByRole("status")).toHaveText("No releases match these filters.");
  await view.getByRole("searchbox").fill("Fixture Artist");
  const card = view.locator("article");
  await expect(card).toContainText("2027-03");
  await expect(card).toContainText("Upcoming");
  await expect(card.getByRole("button")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await card.getByRole("link").click();
  await expect(page).toHaveURL(/\/albums\/fixture-album$/);
  await page.locator("#back-to-search").click();
  await expect(page).toHaveURL(/\/discover\/following$/);
  await expect(view.getByLabel("Release type")).toHaveValue("EP");
  await expect(view.getByRole("searchbox")).toHaveValue("Fixture Artist");
  await expect(card).toContainText(future.name);
  await view.getByRole("button", { name: "Find artists" }).click();
  await expect(page.locator("#search-input")).toBeFocused();
  await expect(page.locator("#search-type")).toHaveValue("artist");
});

test("a Following bookmark pages filtered results and recovers if an unfollow removes the last page", async ({ page }) => {
  let removed = false;
  const reads: string[] = [];
  await page.route(recent, route => {
    const params = new URL(route.request().url()).searchParams;
    const number = Number(params.get("page"));
    const type = params.get("type");
    reads.push([number, type].join("/"));
    const total = removed ? 1 : 25;
    const items = number === 1 ? [album] : removed ? [] : [{ ...album, name: "Older album" }];
    return route.fulfill({ json: feed(items, number, total) });
  });
  await page.goto(path);
  const view = page.locator("#following");
  const status = view.getByRole("status");
  await expect(status).toContainText("25 releases");
  await view.getByLabel("Release type").selectOption("Album");
  await expect.poll(() => reads.at(-1)).toBe("1/Album");
  await view.getByRole("button", { name: "Next", exact: true }).click();
  await expect(view.locator("article")).toContainText("Older album");
  await expect(status).toBeFocused();
  await view.locator("article a").click();
  await expect(page).toHaveURL(/\/albums\/fixture-album$/);
  removed = true;
  await page.goBack();
  await expect(status).toContainText("1 release in the past 90 days");
  await expect(view.locator("article")).toContainText(album.name);
  await expect(view.getByRole("navigation")).toHaveCount(0);
  expect(reads.slice(-2)).toEqual(["2/Album", "1/Album"]);
});

test("artist search omits release types, retries errors and links to the followed artist", async ({ page }) => {
  let failed = false;
  await page.route("**/api/me/followed-artists?*", route => {
    const params = new URL(route.request().url()).searchParams;
    expect(params.has("type")).toBe(false);
    if (!failed) {
      failed = true;
      return route.fulfill({ status: 503, json: { error: "Unavailable" } });
    }
    const items = params.get("q") === "Fixture" ? [artist] : [];
    return route.fulfill({ json: { items, total: items.length, limit: 24, page: 1, hasMore: false } });
  });
  await page.goto(path);
  const view = page.locator("#following");
  await view.getByLabel("Release type").selectOption("Single");
  await view.getByRole("button", { name: "Artists", exact: true }).click();
  await expect(view.getByLabel("Release type")).toBeHidden();
  await view.getByRole("button", { name: "Try again" }).click();
  await expect(view.getByRole("status")).toContainText("haven’t followed");
  await view.getByRole("searchbox").fill("Fixture");
  const link = view.getByRole("link", { name: artist.name });
  await expect(link).toHaveAttribute("href", "/artists/fixture-artist");
  await link.click();
  await expect(page).toHaveURL(/\/artists\/fixture-artist$/);
  await page.locator("#back-to-search").click();
  await expect(link).toBeVisible();
  await view.locator(".following-back").click();
  await expect(page.locator("#discover")).toHaveClass(/active/);
});

test("signing out aborts a filtered request and clears the last listener’s results", async ({ page }) => {
  let finish!: () => void;
  const waiting = new Promise<void>(resolve => { finish = resolve; });
  await page.route(recent, async route => {
    const params = new URL(route.request().url()).searchParams;
    if (params.has("q")) await waiting;
    await route.fulfill({ json: feed([{ ...album, name: "Private result" }]) });
  });
  await page.goto(path);
  const view = page.locator("#following");
  await expect(view).toContainText("Private result");
  const requested = page.waitForRequest(req => req.url().includes("q=private"));
  const aborted = page.waitForEvent("requestfailed", req => req.url().includes("q=private"));
  await view.getByRole("searchbox").fill("private");
  await requested;
  await page.locator("#logout").click();
  await aborted;
  finish();
  await expect(view.locator("input")).toHaveValue("");
  await expect(view.locator("article")).toHaveCount(0);
});
