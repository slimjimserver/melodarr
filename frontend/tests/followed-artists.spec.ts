import { devices, expect, test, type Page } from "@playwright/test";

const artist = { id: "fixture-artist", name: "Fixture Artist" };
const releases = [
  ["Missing album", "missing"], ["Owned EP", "available"], ["Current download", "downloading"],
  ["Partial album", "partial"], ["Queued release", "queued"], ["Requested release", "requested"],
  ["New song", "missing", "Single"],
].map(([name, availability, type], i) => ({
  id: `group-${i}`, name, artist: artist.name, artistId: artist.id,
  date: `2026-12-${String(11 - i).padStart(2, "0")}`, type: type || (i === 1 ? "EP" : "Album"), availability,
  requestStatus: availability === "missing" ? null : availability,
  availableInLidarr: i === 0, downloadStatus: availability === "downloading" ? { progress: 36 } : null,
  plexUrl: i === 1 ? "https://app.plex.tv/desktop/#!/details?key=123" : "",
  plexampUrl: i === 1 ? "plexamp://play/?key=123" : "",
}));

async function signIn(page: Page, username: string) {
  await page.locator("#login-form").getByLabel("Username").fill(username);
  await page.locator("#login-form").getByLabel("Password").fill("fixture-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.locator("body")).toHaveClass(/authenticated/);
}

async function catalog(page: Page, requested: string[]) {
  let following = false;
  const mutations: string[] = [];
  await page.route("**/api/me/followed-artists/fixture-artist", async route => {
    const method = route.request().method();
    if (method !== "GET") {
      expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
      mutations.push(method);
      following = method === "PUT";
    }
    await route.fulfill({ json: { following } });
  });
  await page.route("**/api/me/followed-artists?*", route => route.fulfill({ json: {
    items: following ? [artist] : [], page: 1, limit: 12, total: following ? 1 : 0, hasMore: false,
  } }));
  await page.route("**/api/me/new-releases?*", route => {
    const params = new URL(route.request().url()).searchParams;
    const page = Number(params.get("page")), limit = Number(params.get("limit"));
    const total = following ? releases.length : 0;
    return route.fulfill({ json: {
      items: following ? releases.slice((page - 1) * limit, page * limit) : [],
      page, limit, total, hasMore: page * limit < total, followedCount: Number(following),
      pendingCount: 0, retryingCount: 0,
    } });
  });
  await page.route("**/api/discover", route => route.fulfill({ json: {
    feedVersion: 8, sections: !following ? [] : [{
      id: "requests", title: "Similar to artists you follow", items: [
        { id: "older", kind: "release-group", name: "Related album", artist: "Related Artist", similarTo: artist.name, type: "Album", date: "2020", availability: "missing" },
        ...(requested.includes(releases[0].id) ? [] : [releases[0]]),
      ],
    }],
  } }));
  return mutations;
}

test.beforeEach(async ({ request }) => { await request.post("/__reset"); });

for (const mobile of [false, true]) {
  test.describe(mobile ? "Mobile artist follows" : "Desktop artist follows", () => {
    if (mobile) test.use({ viewport: { width: 390, height: 844 }, userAgent: devices["iPhone 13"].userAgent });

    test("follow an artist, use release actions and unfollow from Discover", async ({ page, request }) => {
      await request.post("/api/auth/login", { data: { username: "ada" } });
      const requested: string[] = [];
      const mutations = await catalog(page, requested);
      await page.route("**/api/request/release-group", route => {
        requested.push(route.request().postDataJSON().mbid);
        return route.fulfill({ json: { pending: true, message: "Album queued" } });
      });
      await page.goto("/artists/fixture-artist");
      const follow = page.locator(".artist-follow");
      await expect(follow).toHaveText("Follow artist");
      await follow.click();
      await expect(follow).toHaveAttribute("aria-pressed", "true");
      expect(mutations).toEqual(["PUT"]);
      await page.locator('[data-view="discover"]:visible').first().click();
      const shelf = page.getByRole("region", { name: "New from artists you follow" });
      const card = (name: string) => shelf.locator("article").filter({ has: page.getByRole("heading", { name, exact: true }) });
      const carousel = shelf.locator("#followed-release-list");
      const previous = shelf.getByRole("button", { name: "Previous releases" });
      const next = shelf.getByRole("button", { name: "Next releases" });
      await expect(carousel.locator("article")).toHaveCount(releases.length);
      await expect(page.locator("[data-section=requests]")).toContainText("Related album");
      await expect(previous).toBeDisabled();
      await expect(next).toBeEnabled();
      const geometry = await carousel.locator("article").evaluateAll(cards =>
        cards.map(card => card.getBoundingClientRect().top));
      expect(new Set(geometry).size).toBe(1);
      await expect(shelf.locator("#followed-release-message")).toBeEmpty();
      await expect(shelf.locator("#followed-release-message")).toBeHidden();
      await next.click();
      await expect.poll(() => carousel.evaluate(row => row.scrollLeft)).toBeGreaterThan(5);
      await previous.click();
      await expect(previous).toBeDisabled();
      await expect(card("Owned EP").locator("time")).toHaveAttribute("datetime", "2026-12-10");
      await expect(card("Owned EP")).toContainText("EP");
      await expect(card("Owned EP").getByRole("link", { name: mobile ? "Open in Plexamp" : "Open in Plex", exact: true }))
        .toHaveAttribute("href", mobile ? releases[1].plexampUrl : releases[1].plexUrl);
      await expect(card("Current download")).toContainText("Downloading 36%");
      await expect(card("Requested release")).toContainText("Requested");
      await expect(card("Queued release")).toContainText("Queued");
      await expect(page.locator("[data-section=requests]")).toContainText("Missing album");
      await card("Missing album").getByRole("button", { name: "Request", exact: true }).click();
      await expect(card("Missing album").getByRole("button", { name: "Queued", exact: true })).toBeDisabled();
      await expect(page.locator("[data-section=requests]")).toContainText("Related album");
      await expect(page.locator("[data-section=requests]")).not.toContainText("Missing album");
      await card("Partial album").getByRole("button", { name: "Request missing tracks" }).click();
      await carousel.press("End");
      const single = card("New song");
      await expect(single.getByRole("link", { name: "Open details for New song" })).toBeFocused();
      await expect(single).toBeInViewport({ ratio: 0.95 });
      await expect(single).toContainText("Single");
      await expect(next).toBeDisabled();
      await single.getByRole("button", { name: "Request" }).click();
      expect(requested).toEqual(["group-0", "group-3", "group-6"]);
      await carousel.press("Home");
      await page.keyboard.press("ArrowRight");
      await expect(card("Owned EP").getByRole("link", { name: "Open details for Owned EP" })).toBeFocused();
      await shelf.getByRole("button", { name: "Manage follows (1)" }).click();
      await expect(shelf.getByRole("link", { name: "Fixture Artist", exact: true })).toHaveAttribute("href", "/artists/fixture-artist");
      await shelf.getByRole("button", { name: "Unfollow Fixture Artist" }).click();
      await expect(shelf.locator("article")).toHaveCount(0);
      await expect(next).toBeHidden();
      await expect(page.locator(":is([data-section=requests], [data-section=discovery], [data-section=charts]) .discover-shelf")).toHaveCount(0);
      expect(mutations).toEqual(["PUT", "DELETE"]);
      await shelf.getByRole("button", { name: "Find an artist" }).click();
      await expect(page.locator("#search-input")).toBeFocused();
      await expect(page.locator("#search-type")).toHaveValue("artist");
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    });
  });
}

test("scrolling near the end adds older releases without replacing the current cards", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  const items = Array.from({ length: 29 }, (_, index) => ({
    ...releases[6], id: `single-${index}`, name: `Single ${index + 1}`,
  }));
  const requests: number[] = [];
  await page.route("**/api/me/new-releases?*", route => {
    const params = new URL(route.request().url()).searchParams;
    const page = Number(params.get("page")), limit = Number(params.get("limit"));
    requests.push(page);
    return route.fulfill({ json: {
      items: items.slice((page - 1) * limit, page * limit), page, limit, hasMore: page * limit < items.length,
      total: items.length, followedCount: 1, pendingCount: 0, retryingCount: 0,
    } });
  });
  await page.goto("/");
  const carousel = page.locator("#followed-release-list");
  await expect(carousel.locator("article")).toHaveCount(24);
  await carousel.press("End");
  await expect(carousel.locator("article")).toHaveCount(29);
  await expect(carousel.getByRole("link", { name: "Open details for Single 24" })).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(carousel.getByRole("link", { name: "Open details for Single 25" })).toBeFocused();
  await expect(carousel.getByRole("heading", { name: "Single 1", exact: true })).not.toBeInViewport();
  expect(requests).toEqual([1, 2]);
});

const availabilityRoute = "**/api/music/release-groups/availability?*";

async function pagedFeed(page: Page, items: typeof releases) {
  const reads: number[] = [];
  await page.clock.install();
  await page.route("**/api/me/new-releases?*", route => {
    const params = new URL(route.request().url()).searchParams;
    const page = Number(params.get("page")), limit = Number(params.get("limit"));
    reads.push(page);
    return route.fulfill({ json: {
      items: items.slice((page - 1) * limit, page * limit), page, limit, hasMore: page * limit < items.length,
      total: items.length, followedCount: 1, pendingCount: 0, retryingCount: 0,
    } });
  });
  await page.goto("/");
  const row = page.locator("#followed-release-list");
  for (let offset = 0; offset < items.length; offset += 24) {
    if (offset) await row.press("End");
    await expect(row.locator("article")).toHaveCount(Math.min(offset + 24, items.length));
  }
  return { row, reads };
}

test("three loaded pages poll only the queued release, keep focus and stop when it reaches Plex", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  const items = Array.from({ length: 52 }, (_, i) => ({
    ...(i === 47 ? releases[4] : releases[0]), id: "album-" + i, name: "Album " + i,
  }));
  const batches: string[][] = [];
  await page.route(availabilityRoute, route => {
    const params = new URL(route.request().url()).searchParams;
    expect(params.get("followed")).toBe("1");
    batches.push(params.getAll("releaseGroup"));
    return route.fulfill({ json: { releaseGroups: {
      "album-47": batches.length === 1
        ? { availability: "downloading", requestStatus: "downloading", downloadStatus: { progress: 72 } }
        : { availability: "available", availableInPlex: true, plexUrl: releases[1].plexUrl },
    } } });
  });
  const { row, reads } = await pagedFeed(page, items);
  const card = row.locator('[data-followed-release="album-47"]');
  const link = card.getByRole("link", { name: "Open details for Album 47" });
  // Finish the carousel's keyboard scroll before measuring its snapped position.
  await card.evaluate(element => element.scrollIntoView({ behavior: "instant", block: "nearest", inline: "start" }));
  await link.focus();
  const position = await row.evaluate(element => element.scrollLeft);
  await page.clock.fastForward(15_100);
  await expect(card).toContainText("Downloading 72%");
  await expect(link).toBeFocused();
  await page.clock.fastForward(15_100);
  await expect(card.getByRole("link", { name: "Open in Plex", exact: true })).toHaveAttribute("href", releases[1].plexUrl);
  await expect(link).toBeFocused();
  expect(await row.evaluate(element => element.scrollLeft)).toBe(position);
  await page.clock.fastForward(60_000);
  expect(batches).toEqual([["album-47"], ["album-47"]]);
  expect(reads).toEqual([1, 2, 3]);
});

test("availability batches stay within 50 and restore partial and missing release actions", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  const items = Array.from({ length: 51 }, (_, i) => ({ ...releases[4], id: "album-" + i }));
  const batches: string[][] = [];
  await page.route(availabilityRoute, route => {
    const ids = new URL(route.request().url()).searchParams.getAll("releaseGroup");
    batches.push(ids);
    return route.fulfill({ json: { releaseGroups: Object.fromEntries(ids.map(id => [
      id, { availability: id === "album-50" ? "partial" : "missing", requestStatus: null },
    ])) } });
  });
  const { row, reads } = await pagedFeed(page, items);
  await page.clock.fastForward(15_100);
  await expect(row.getByRole("button", { name: "Request missing tracks" })).toBeEnabled();
  await expect(row.getByRole("button", { name: "Request", exact: true })).toHaveCount(50);
  expect(batches.map(batch => batch.length)).toEqual([50, 1]);
  expect(batches.flat()).toEqual(items.map(item => item.id));
  expect(reads).toEqual([1, 2, 3]);
});

test("a newly requested album retries transient status failures and pauses away from Discover", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.route("**/api/request/release-group", route => route.fulfill({ json: { pending: true, message: "Queued" } }));
  const batches: string[][] = [];
  await page.route(availabilityRoute, route => {
    batches.push(new URL(route.request().url()).searchParams.getAll("releaseGroup"));
    if (batches.length === 1) return route.fulfill({ status: 503, json: { error: "Offline" } });
    return route.fulfill({ json: { releaseGroups: { "group-0": { availability: "available", fullyAvailableInLidarr: true } } } });
  });
  const { row, reads } = await pagedFeed(page, [releases[0], releases[1]]);
  await row.getByRole("button", { name: "Request", exact: true }).click();
  await expect(row).toContainText("Queued");
  const first = page.waitForResponse(availabilityRoute);
  await page.clock.fastForward(15_100);
  await first;
  await expect(row).toContainText("Queued");
  await page.locator('[data-view="library"]:visible').first().click();
  await page.clock.fastForward(30_000);
  expect(batches).toHaveLength(1);
  await page.locator('[data-view="discover"]:visible').first().click();
  await expect(row).toContainText("Available");
  expect(batches).toEqual([["group-0"], ["group-0"]]);
  expect(reads).toEqual([1]);
});

test("an expired release reconciles the catalog once", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  const items = [releases[4], releases[0]];
  await page.route(availabilityRoute, route => {
    items.shift();
    return route.fulfill({ json: { releaseGroups: {} } });
  });
  const { row, reads } = await pagedFeed(page, items);
  await page.clock.fastForward(15_100);
  await expect(row.locator("article")).toHaveCount(1);
  await expect(row).toContainText("Missing album");
  await page.clock.fastForward(60_000);
  expect(reads).toEqual([1, 1]);
});

test("a failed catalog reconciliation retries and keeps polling the remaining download", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  const items = [releases[4], releases[2]];
  const batches: string[][] = [];
  await page.route(availabilityRoute, route => {
    batches.push(new URL(route.request().url()).searchParams.getAll("releaseGroup"));
    return route.fulfill({ json: { releaseGroups: {
      "group-2": { availability: batches.length === 1 ? "downloading" : "available" },
    } } });
  });
  const { row, reads } = await pagedFeed(page, items);
  items.shift();
  await page.route("**/api/me/new-releases?*", route =>
    route.fulfill({ status: 503, json: { error: "Offline" } }), { times: 1 });
  await page.clock.fastForward(15_100);
  await expect(page.locator("#followed-release-message")).toContainText("Try again");
  await expect(row.locator("article")).toHaveCount(2);
  await page.clock.fastForward(15_100);
  await expect(row.locator("article")).toHaveCount(1);
  await page.clock.fastForward(15_100);
  await expect(row).toContainText("Available");
  expect(batches).toEqual([["group-4", "group-2"], ["group-2"]]);
  expect(reads).toEqual([1, 1]);
});

test("returning before a detail request finishes still refreshes its Discover card", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  let finish!: () => void;
  const wait = new Promise<void>(resolve => { finish = resolve; });
  await page.route("**/api/request/release-group", async route => {
    await wait;
    await route.fulfill({ json: { pending: true, message: "Album queued" } });
  });
  await page.route(availabilityRoute, route => route.fulfill({ json: { releaseGroups: {
    "fixture-album": { availability: "queued", requestStatus: "queued" },
  } } }));
  const { row, reads } = await pagedFeed(page, [{ ...releases[0], id: "fixture-album" }]);
  await row.getByRole("link", { name: "Open details for Missing album" }).click();
  const started = page.waitForRequest("**/api/request/release-group");
  await page.getByRole("button", { name: "Request release group", exact: true }).click();
  await started;
  await page.locator("#back-to-search").click();
  await expect(row).toBeVisible();
  finish();
  await expect(row).toContainText("Queued");
  expect(reads).toEqual([1]);
});

test("sign-out cancels an old availability request even when the next listener has the same release", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  let release!: () => void;
  const wait = new Promise<void>(resolve => { release = resolve; });
  await page.route(availabilityRoute, async route => {
    await wait;
    await route.fulfill({ json: { releaseGroups: { "group-4": { availability: "available" } } } });
  });
  const { row } = await pagedFeed(page, [releases[4]]);
  const started = page.waitForRequest(availabilityRoute);
  const aborted = page.waitForEvent("requestfailed", req => req.url().includes("/release-groups/availability?"));
  await page.clock.fastForward(15_100);
  await started;
  await page.locator("#logout").click();
  await aborted;
  await signIn(page, "bea");
  release();
  await expect(row).toContainText("Queued");
  await expect(row).not.toContainText("Available");
});

test("retry a failed feed and surface background refresh state", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  let unavailable = true;
  await page.route("**/api/me/new-releases?*", route => unavailable
    ? route.fulfill({ status: 503, json: { error: "Unavailable" } })
    : route.fulfill({ json: { items: [], page: 1, limit: 6, total: 0, hasMore: false,
      followedCount: 2, pendingCount: 1, retryingCount: 1 } }));
  await page.goto("/");
  const shelf = page.locator("#followed-releases");
  await expect(shelf.getByRole("button", { name: "Try again" })).toBeVisible();
  unavailable = false;
  await shelf.getByRole("button", { name: "Try again" }).click();
  await expect(shelf).toContainText("Checking the latest releases");
  await expect(shelf).toContainText("temporarily unavailable");
  await expect(shelf.getByRole("button", { name: "Manage follows (2)" })).toBeVisible();
});

test("pending catalog refresh resumes on return to Discover and keeps the current release in focus", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.clock.install();
  let ready = false;
  await page.route("**/api/me/new-releases?*", route => route.fulfill({ json: {
    items: ready ? [releases[0], releases[1]] : [releases[0]], page: 1, limit: 6,
    total: ready ? 2 : 1, hasMore: false, followedCount: 2, pendingCount: ready ? 0 : 1, retryingCount: 0,
  } }));
  await page.goto("/");
  await expect(page.locator("#followed-release-message")).toContainText("Checking the latest releases");
  await page.locator('[data-view="library"]:visible').first().click();
  await page.locator('[data-view="discover"]:visible').first().click();
  const row = page.locator("#followed-release-list");
  const album = row.getByRole("link", { name: "Open details for Missing album" });
  await album.focus();
  ready = true;
  await page.clock.fastForward(15_100);
  await expect(row.getByRole("link", { name: "Open details for Owned EP" })).toBeVisible();
  await expect(album).toBeFocused();
});

test("a catalog completed between pages refreshes from the start and pauses additional reads away from Discover", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.clock.install();
  const items = Array.from({ length: 29 }, (_, i) => ({ ...releases[0], id: "album-" + i }));
  const reads: number[] = [];
  let finish!: () => void;
  const wait = new Promise<void>(resolve => { finish = resolve; });
  await page.route("**/api/me/new-releases?*", async route => {
    const params = new URL(route.request().url()).searchParams;
    const page = Number(params.get("page")), limit = Number(params.get("limit"));
    reads.push(page);
    if (reads.length === 3) await wait;
    await route.fulfill({ json: {
      items: items.slice((page - 1) * limit, page * limit), page, limit, hasMore: page * limit < items.length,
      total: items.length, followedCount: 2, pendingCount: Number(reads.length === 1), retryingCount: 0,
    } });
  });
  await page.goto("/");
  const row = page.locator("#followed-release-list");
  await expect(row.locator("article")).toHaveCount(24);
  items.unshift(releases[1]);
  await row.press("End");
  // The shifted boundary repeats one album. The initial catalog deadline must survive the append.
  await expect(row.locator("article")).toHaveCount(29);
  await page.clock.fastForward(15_100);
  await expect.poll(() => reads).toEqual([1, 2, 1]);
  await page.locator('[data-view="library"]:visible').first().click();
  finish();
  await expect(row).not.toHaveAttribute("aria-busy", "true");
  expect(reads).toEqual([1, 2, 1]);
  await page.locator('[data-view="discover"]:visible').first().click();
  await expect(row.locator("article")).toHaveCount(30);
  await expect(row.locator("article").first()).toContainText("Owned EP");
  expect(reads).toEqual([1, 2, 1, 1, 2]);
});

test("failed follow reads and writes can be retried without showing a false success", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  let failReads = true, failWrites = true;
  await page.route("**/api/me/followed-artists/fixture-artist", route => {
    const writing = route.request().method() === "PUT";
    if (writing ? failWrites : failReads) return route.fulfill({ status: 503, json: { error: "Artist temporarily unavailable" } });
    return route.fulfill({ json: { following: writing } });
  });
  await page.goto("/artists/fixture-artist");
  const follow = page.locator(".artist-follow");
  await expect(follow).toHaveText("Retry follow status");
  failReads = false;
  await follow.click();
  await expect(follow).toHaveText("Follow artist");
  await follow.click();
  await expect(page.getByText("Artist temporarily unavailable", { exact: true })).toBeVisible();
  await expect(follow).toHaveAttribute("aria-pressed", "false");
  failWrites = false;
  await follow.click();
  await expect(follow).toHaveText("Following");
  await expect(follow).toHaveAttribute("aria-pressed", "true");
});

test("removing the only artist on the last management page returns to the previous page", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  const artists = Array.from({ length: 13 }, (_, i) => ({
    id: `artist-${i}`, name: `Artist ${i + 1}`, status: i === 12 ? "retrying" : "ready",
  }));
  await page.route("**/api/me/followed-artists?*", route => {
    const params = new URL(route.request().url()).searchParams;
    const page = Number(params.get("page")), limit = Number(params.get("limit"));
    return route.fulfill({ json: { items: artists.slice((page - 1) * limit, page * limit),
      page, limit, total: artists.length, hasMore: page * limit < artists.length } });
  });
  await page.route("**/api/me/followed-artists/artist-12", route => {
    expect(route.request().method()).toBe("DELETE");
    artists.pop();
    return route.fulfill({ json: { following: false } });
  });
  await page.route("**/api/me/new-releases?*", route => route.fulfill({ json: {
    items: [], page: 1, limit: 6, total: 0, hasMore: false, followedCount: artists.length,
    pendingCount: 0, retryingCount: Number(artists.length === 13),
  } }));
  await page.goto("/");
  await page.getByRole("button", { name: "Manage follows (13)" }).click();
  const list = page.locator("#followed-artists");
  await expect(list.getByRole("listitem")).toHaveCount(12);
  await list.getByRole("button", { name: "Next" }).click();
  await expect(list).toContainText("Catalog refresh will retry");
  await list.getByRole("button", { name: "Unfollow Artist 13" }).click();
  await expect(list.getByRole("listitem")).toHaveCount(12);
  await expect(list.getByRole("button", { name: "Next" })).toHaveCount(0);
  await expect(list.getByRole("heading", { name: "Artists you follow" })).toBeFocused();
  await expect(page.getByRole("button", { name: "Manage follows (12)" })).toBeVisible();
});

test("signing out while the feed loads cannot reveal the previous user's releases", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  let oldAccount = true;
  let release!: () => void;
  const delayed = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/me/new-releases?*", async route => {
    const old = oldAccount;
    if (old) await delayed;
    await route.fulfill({ json: { items: old ? releases : [], page: 1, limit: 6,
      total: old ? releases.length : 0, hasMore: false, followedCount: Number(old), pendingCount: 0, retryingCount: 0 } });
  });
  const started = page.waitForRequest("**/api/me/new-releases?*");
  await page.goto("/");
  await started;
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  oldAccount = false;
  await signIn(page, "bea");
  await expect(page.locator("#followed-releases")).toContainText("Follow artists to see new releases.");
  release();
  await expect(page.locator("#followed-release-list article")).toHaveCount(0);
});
