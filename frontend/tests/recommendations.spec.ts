import { expect, test, type Page } from "@playwright/test";
import { resolve } from "node:path";

const sections = [
  ["requests", "Similar to artists you follow"],
  ["discovery", "Try something new"],
];

async function fixture(page: Page) {
  await page.route("**/api/settings", (route) => route.fulfill({ json: { lidarr: {}, plex: {} } }));
  await page.route("**/api/discover", (route) => route.fulfill({ json: {
    feedVersion: 8, refreshedAt: 1788652800,
    sections: sections.map(([id, title]) => ({
      id, title, description: id === "requests"
        ? "Albums from the three closest matches for each artist you follow."
        : "Popular albums missing from your library.",
      items: Array.from({ length: 6 }, (_, i) => ({
        id: `${id}-${i}`, kind: "release-group", name: `${id} album ${i + 1}`,
        artist: `Artist ${i + 1}`, type: "Album", lane: id, date: "2024-09-04",
        availability: i === 1 ? "partial" : "missing",
        similarTo: id === "requests" ? "Favorite artist" : undefined,
      })),
    })),
    popularChart: { status: "ok" }, popularAlbums: [],
  } }));
  await page.route("**/api/request/release-group", (route) => route.fulfill({ json: {
    pending: true, message: "Album queued",
  } }));
}

async function signIn(page: Page, username = "ada") {
  await page.locator("#login-form").getByLabel("Username").fill(username);
  await page.locator("#login-form").getByLabel("Password").fill("fixture-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.locator("body")).toHaveClass(/authenticated/);
  await expect(page.locator(":is([data-section=requests], [data-section=discovery], [data-section=charts]) .followed-release-card")).toHaveCount(12);
}

test.beforeEach(async ({ request }) => { await request.post("/__reset"); });

test("Discover shows the follow rows and chart when the weekly selection is empty", async ({ page }) => {
  const requests: string[] = [];
  page.on("request", request => requests.push(new URL(request.url()).pathname));
  await fixture(page);
  await page.goto("/");
  await signIn(page);
  const results = page.locator("#discover-sections");
  await expect(results.locator("[data-recommendation-row]").getByRole("heading", { level: 2 })).toHaveText([...sections.map(([, title]) => title), "Popular albums right now"]);
  await expect(results).not.toContainText(/Recommended for you|Refresh picks|Last refreshed|Shape Your Recommendations|Because you requested|Your recommendation activity/);
  await expect(results.locator("#recommendations-message, #recommendation-preferences, #load-recommendations")).toHaveCount(0);
  await expect(results).not.toContainText(/More like this|Not interested|You follow Favorite artist/i);
  await expect(results.locator(".recommendation-reason, .recommendation-actions")).toHaveCount(0);
  for (const [id] of sections) {
    const card = results.locator(`[data-item-id="${id}-0"]`);
    await expect(card.locator("h3")).toHaveText(`${id} album 1`);
    await expect(card.locator(".followed-release-info > span").first()).toHaveText(
      id === "requests" ? "Artist 1 · Similar to Favorite artist" : "Artist 1",
    );
    await expect(card.locator("time")).toHaveAttribute("datetime", "2024-09-04");
    await expect(card.locator(".followed-release-date")).toHaveText("Sep 4, 2024 · Album");
    await expect(card.getByRole("button")).toHaveText("Request");
    await expect(card.getByRole("link")).toHaveAttribute("href", `/albums/${id}-0`);
  }
  await expect(results.locator("[data-section=requests] .followed-message")).toHaveCount(0);
  await expect(results.locator("[data-section=discovery] .followed-message")).toHaveCount(0);
  await expect(results.getByRole("button", { name: /^Hide/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Customize", exact: true }).click();
  await expect(page.getByRole("checkbox", { name: "Similar to artists you follow", exact: true })).toBeChecked();
  for (const name of ["Albums of the week", "Try something new", "Popular albums right now"]) {
    await expect(page.getByRole("checkbox", { name, exact: true })).toBeChecked();
  }
  await expect(page.locator("#layout-sections input")).toHaveCount(8);
  await expect(page.locator("#discover-layout")).not.toContainText("Recommended for you");
  await expect(page.locator("#discover-layout")).not.toContainText("Recommendation rows");
  await expect(page.locator("#discover-layout")).not.toContainText("More from artists you love");
  await page.keyboard.press("Escape");
  expect(requests.filter(url => url === "/api/discover")).toHaveLength(1);
  expect(requests.filter(url => /discover\/(activity|preferences|refresh|metrics|request-influence)|release-popularity|\/similar$/.test(url))).toEqual([]);
  await page.locator("[data-section=requests]").scrollIntoViewIfNeeded();
  await page.screenshot({ path: resolve(__dirname, "../../data/test-artifacts/playwright/homepage-desktop.jpg"), type: "jpeg", quality: 65 });
});

test("Discover keeps the daily shelves on revisit and refreshes both across midnight UTC", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.clock.install({ time: new Date("2026-12-27T23:55:00Z") });
  let reads = 0;
  await page.route("**/api/discover", route => {
    ++reads;
    return route.fulfill({ json: {
      sections: sections.map(([id, title]) => ({ id, title, items: [{
        id: id + reads, name: id + " day " + reads, artist: "An artist", date: "2026-12-20",
        type: "Album", kind: "release-group", availability: "missing",
      }] })),
      popularChart: { status: "ok" }, popularAlbums: [],
    } });
  });
  await page.goto("/");
  const go = (name: string) => page.getByRole("link", { name, exact: true }).click();
  const expectDay = async (n: number) => {
    for (const [lane] of sections) {
      await expect(page.locator('[data-section="' + lane + '"] h3')).toHaveText(lane + " day " + n);
    }
    expect(reads).toBe(n);
  };
  await expectDay(1);
  await go("Requests");
  await go("Discover");
  await expectDay(1);
  await go("Requests");
  await page.clock.fastForward(6 * 60_000);
  expect(reads).toBe(1);
  await go("Discover");
  await expectDay(2);
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expectDay(2);
  // Remaining on a visible shelf across the following midnight also updates once.
  await page.clock.fastForward(86_400_000);
  await expectDay(3);
});

test("personal recommendation shelves have no explanatory subtitles on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fixture(page);
  await page.goto("/");
  await signIn(page);
  const row = page.locator("[data-section=requests]");
  await expect(row.getByRole("heading", { name: "Similar to artists you follow" })).toBeVisible();
  await expect(row.locator(".followed-message")).toHaveCount(0);
  await expect(row.getByRole("link").first()).toBeVisible();
  const discovery = page.locator("[data-section=discovery]");
  await expect(discovery.getByRole("heading", { name: "Try something new" })).toBeVisible();
  await expect(discovery.locator(".followed-message")).toHaveCount(0);
  await expect(discovery.getByRole("link").first()).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("a stale Discover response cannot bring back the retired album row", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.route("**/api/discover", route => route.fulfill({ json: {
    feedVersion: 7,
    sections: ["familiar", "requests"].map(id => ({
      id, title: id === "familiar" ? "More from artists you love" : "Similar to artists you follow",
      items: [{ id, kind: "release-group", name: "Album", artist: "Artist", date: "2025", type: "Album", availability: "missing" }],
    })),
  } }));
  await page.goto("/");
  await expect(page.locator(":is([data-section=requests], [data-section=discovery], [data-section=charts]) h2")).toHaveText(["Similar to artists you follow"]);
  await expect(page.locator(":is([data-section=requests], [data-section=discovery], [data-section=charts]) article")).toHaveCount(1);
});

test("album search reveals cached candidates without another request", async ({ page }) => {
  let searchRequests = 0;
  await fixture(page);
  await page.route("**/api/search?*", async route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("type") !== "album") return route.fallback();
    searchRequests += 1;
    await route.fulfill({ json: {
      type: "album",
      candidateCount: 30,
      results: Array.from({ length: 30 }, (_, index) => ({
        id: `album-${index + 1}`,
        name: `The Odyssey ${index + 1}`,
        artist: "Fixture Composer",
        type: "Album",
        date: "2026",
      })),
    } });
  });
  await page.goto("/");
  await signIn(page);

  await page.locator("#search-type").selectOption("album");
  await page.locator("#search-input").fill("The Odyssey");
  await page.locator("#search-submit").click();

  await expect(page.locator("#results .artist-card")).toHaveCount(25);
  await expect(page.locator("#search-message")).toHaveText("Showing 25 of 30 matches");
  const requestsBeforeShowMore = searchRequests;
  await page.getByRole("button", { name: "Show 5 more" }).click();
  await expect(page.locator("#results .artist-card")).toHaveCount(30);
  await expect(page.locator("#search-message")).toHaveText("30 albums found");
  expect(searchRequests).toBe(requestsBeforeShowMore);
});

test("a local album hit offers an explicit MusicBrainz search and keeps the hit on failure", async ({ page }) => {
  const requests: string[] = [];
  let failDirectSearch = true;
  await fixture(page);
  await page.route("**/api/search?*", async route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("type") !== "album") return route.fallback();
    requests.push(url.searchParams.get("musicbrainz") || "local");
    if (url.searchParams.get("musicbrainz") === "1") {
      if (failDirectSearch) {
        failDirectSearch = false;
        return route.fulfill({ status: 502, json: { error: "MusicBrainz is unavailable." } });
      }
      return route.fulfill({ json: {
        type: "album", source: "musicbrainz", candidateCount: 1,
        results: [{ id: "other-album", name: "Parachutes", artist: "Other Artist", type: "Album" }],
      } });
    }
    return route.fulfill({ json: {
      type: "album", source: "local", candidateCount: 1,
      results: [{ id: "local-album", name: "Parachutes", artist: "Coldplay", type: "Album" }],
    } });
  });
  await page.goto("/");
  await signIn(page);

  await page.locator("#search-type").selectOption("album");
  await page.locator("#search-input").fill("Parachutes");
  await page.locator("#search-submit").click();
  const directSearch = page.getByRole("button", { name: "Search MusicBrainz for more albums" });
  await expect(page.locator("#results")).toContainText("Coldplay");
  await expect(directSearch).toBeVisible();
  await directSearch.click();
  await expect(page.locator("#search-message")).toContainText("MusicBrainz is unavailable");
  await expect(page.locator("#results")).toContainText("Coldplay");
  await expect(directSearch).toBeEnabled();
  await directSearch.click();
  await expect(page.locator("#results")).toContainText("Other Artist");
  await expect(page.locator("#results")).not.toContainText("Coldplay");
  await expect(directSearch).toBeHidden();
  expect(requests.filter(request => request === "local").length).toBeGreaterThanOrEqual(1);
  expect(requests.slice(-2)).toEqual(["1", "1"]);
});

test("a local track hit offers an explicit MusicBrainz search and keeps the hit on failure", async ({ page }) => {
  const requests: string[] = [];
  let failDirectSearch = true;
  await fixture(page);
  await page.route("**/api/search?*", async route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("type") !== "track") return route.fallback();
    requests.push(url.searchParams.get("musicbrainz") || "local");
    if (url.searchParams.get("musicbrainz") === "1") {
      if (failDirectSearch) {
        failDirectSearch = false;
        return route.fulfill({ status: 502, json: { error: "MusicBrainz is unavailable." } });
      }
      return route.fulfill({ json: {
        type: "track", source: "musicbrainz", candidateCount: 1,
        results: [{
          id: "other-track-group", name: "Live Hits", artist: "Various Artists",
          matchedTrack: "Yellow (Live)", matchedTrackArtist: "Coldplay", type: "Album",
        }],
      } });
    }
    return route.fulfill({ json: {
      type: "track", source: "local", candidateCount: 1,
      results: [{
        id: "local-track-group", name: "Parachutes", artist: "Coldplay",
        matchedTrack: "Yellow", type: "Album",
      }],
    } });
  });
  await page.goto("/");
  await signIn(page);

  await page.locator("#search-type").selectOption("track");
  await page.locator("#search-input").fill("Yellow Coldplay");
  await page.locator("#search-submit").click();
  const directSearch = page.getByRole("button", { name: "Search MusicBrainz for more tracks" });
  await expect(page.locator("#results").getByRole("heading", { name: "Yellow", exact: true })).toBeVisible();
  await expect(page.locator("#results")).toContainText("Coldplay · Parachutes · Album");
  await expect(directSearch).toBeVisible();
  await directSearch.click();
  await expect(page.locator("#search-message")).toContainText("MusicBrainz is unavailable");
  await expect(page.locator("#results")).toContainText("Parachutes");
  await expect(directSearch).toBeEnabled();
  await directSearch.click();
  await expect(page.locator("#results").getByRole("heading", { name: "Yellow (Live)" })).toBeVisible();
  await expect(page.locator("#results")).toContainText("Coldplay · Live Hits · Album");
  await expect(page.locator("#results").getByRole("link", {
    name: "Yellow (Live) · Coldplay · Live Hits · Album",
  })).toHaveAttribute("href", "/albums/other-track-group");
  await expect(page.locator("#results")).not.toContainText("Parachutes");
  await expect(directSearch).toBeHidden();
  expect(requests.filter(request => request === "local").length).toBeGreaterThanOrEqual(1);
  expect(requests.slice(-2)).toEqual(["1", "1"]);
});

test("mobile release cards fit the screen and show the match beside the artist", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fixture(page);
  await page.goto("/");
  await signIn(page);
  const row = page.locator('[data-recommendation-row="requests"]');
  await row.scrollIntoViewIfNeeded();
  await expect(row.locator(".followed-release-info > span").first()).toHaveText("Artist 1 · Similar to Favorite artist");
  const dimensions = await page.evaluate(() => ({ width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth }));
  expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width);
  await page.screenshot({ path: resolve(__dirname, "../../data/test-artifacts/playwright/homepage-mobile.jpg"), type: "jpeg", quality: 75 });
});

test("album requests use the existing request flow", async ({ page }) => {
  await fixture(page);
  await page.goto("/");
  await signIn(page);
  const card = page.locator('[data-item-id="requests-0"]');
  const sent = page.waitForRequest("**/api/request/release-group");
  await card.getByRole("button", { name: "Request", exact: true }).click();
  expect((await sent).postDataJSON().mbid).toBe("requests-0");
  await expect(card.getByRole("button", { name: "Queued", exact: true })).toBeDisabled();
});

test("a partially available similar album requests only its missing tracks", async ({ page }) => {
  await fixture(page);
  await page.goto("/");
  await signIn(page);
  const card = page.locator('[data-item-id="requests-1"]');
  const sent = page.waitForRequest("**/api/request/release-group");
  await card.getByRole("button", { name: "Request missing tracks", exact: true }).click();
  expect((await sent).postDataJSON()).toEqual({ mbid: "requests-1" });
  await expect(card.getByRole("button", { name: "Queued", exact: true })).toBeDisabled();
});

for (const width of [1440, 390]) {
  test(`chart buttons align with wrapped album titles at ${width}px`, async ({ page, request }) => {
    await page.setViewportSize({ width, height: 960 });
    await request.post("/api/auth/login", { data: { username: "ada" } });
    await fixture(page);
    const release = {
      kind: "release-group", artist: "Artist", date: "2026-09-04", type: "Album", availability: "missing",
    };
    const albums = Array.from({ length: 8 }, (_, index) => ({
      ...release, id: `chart-${index}`, recentRelease: true, chartRank: index + 5,
      name: index === 0 ? "everything i said i am. / everything she said she is." : `Album ${index}`,
      artist: index === 7 ? "An artist with an especially long name and several collaborators" : "Artist",
      availability: index === 6 ? "partial" : "unknown",
      reason: `#${index + 5} on Apple Music’s US Top 100 albums`,
    }));
    await page.route("**/api/discover", route => route.fulfill({ json: {
      sections: [{ id: "discovery", title: "Try something new",
        items: [{ ...release, id: "other", name: "Another album" }] }],
      popularChart: { status: "ok" }, popularAlbums: albums,
    } }));
    await page.goto("/");
    const chart = page.locator(".popular-albums");
    const cards = chart.locator("article");
    await expect(cards).toHaveCount(8);
    await chart.scrollIntoViewIfNeeded();
    await page.evaluate(() => document.fonts.ready);
    const buttonPositions = () => cards.locator("button").evaluateAll(buttons =>
      buttons.map(button => Math.round(button.getBoundingClientRect().bottom)));
    const positions = await buttonPositions();
    expect(positions).toHaveLength(8);
    expect(positions).toEqual(Array(8).fill(positions[0]));
    await expect(cards.first().getByRole("button", { name: "Request", exact: true })).toBeVisible();
    await expect(cards.first().locator("h3")).toHaveText(albums[0].name);
    await expect(cards.first().locator("time")).toHaveText("Sep 4, 2026");
    await expect(cards.first().getByRole("link")).toHaveAttribute("href", "/albums/chart-0");
    await chart.screenshot({ path: resolve(__dirname, "../../data/test-artifacts/playwright/chart-" + width + ".png") });
    await chart.getByRole("link", { name: "View all" }).click();
    await expect(page).toHaveURL("/discover/popular-albums");
    await expect(page.locator("#popular article")).toHaveCount(8);
    const sent = page.waitForRequest("**/api/request/release-group");
    await cards.nth(6).getByRole("button", { name: "Request missing tracks" }).click();
    expect((await sent).postDataJSON()).toEqual({ mbid: "chart-6" });
    await expect(cards.nth(6).getByRole("button", { name: "Queued" })).toBeDisabled();
  });
}

test("popular albums keep chart ranks, filter recent releases, and request matched albums", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 844 });
  await fixture(page);
  await page.route("**/api/discover", (route) => route.fulfill({ json: {
    feedVersion: 8, refreshedAt: 1788652800, sections: [],
    popularChart: { updated: "Sun, 6 Sep 2026 16:00:00 +0000", status: "ok" },
    popularAlbums: [
      { id: "old-chart", kind: "release-group", name: "An older hit", artist: "Artist", chartRank: 1, recentRelease: false, reason: "#1 on Apple Music’s US Top 100 albums" },
      { id: "new-chart", kind: "release-group", name: "A new hit", artist: "Artist", chartRank: 8, recentRelease: true, reason: "#8 on Apple Music’s US Top 100 albums" },
    ],
  } }));
  await page.goto("/");
  await page.locator("#login-form").getByLabel("Username").fill("ada");
  await page.locator("#login-form").getByLabel("Password").fill("fixture-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Popular albums right now" })).toBeVisible();
  await expect(page.getByText("A new hit", { exact: true })).toBeVisible();
  await expect(page.getByText("An older hit", { exact: true })).toBeVisible();
  await expect(page.locator(".popular-albums-source")).toHaveText("Apple Music · 2 albums");
  await page.getByLabel("Popular album selection").selectOption("recent");
  await expect(page.getByText("An older hit", { exact: true })).toHaveCount(0);
  await expect(page.locator(".popular-albums-source")).toHaveText("Apple Music · 1 album");
  const match = page.locator('[data-item-id="new-chart"]');
  await expect(match.getByText("Artist · #8", { exact: true })).toBeVisible();
  await expect(match.getByRole("link")).toHaveAccessibleDescription("#8 on Apple Music’s US Top 100 albums");
  await page.getByLabel("Popular album selection").selectOption("all");
  await expect(page.getByText("An older hit", { exact: true })).toBeVisible();
  const dimensions = await page.evaluate(() => ({ width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth }));
  expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width);
  await page.getByRole("heading", { name: "Popular albums right now" }).scrollIntoViewIfNeeded();
  await page.locator(".popular-albums").screenshot({ path: resolve(__dirname, "../../data/test-artifacts/playwright/popular-albums-mobile.jpg"), type: "jpeg", quality: 65 });
  const request = page.waitForRequest("**/api/request/release-group");
  await match.getByRole("button", { name: "Request", exact: true }).click();
  expect((await request).postDataJSON().mbid).toBe("new-chart");
  await expect(page.locator(".popular-albums")).not.toContainText(/Not interested|More like this/);
});

test.describe("mobile touch and high-density artwork", () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 3 });

  test("a vertical swipe in the card gap scrolls the page while a horizontal swipe scrolls the row", async ({ page }) => {
    await fixture(page);
    await page.goto("/");
    await signIn(page);
    const card = page.locator('[data-item-id="requests-0"]');
    await card.evaluate((element) => {
      const info = element.querySelector(".followed-release-info")!.getBoundingClientRect();
      const request = element.querySelector(".followed-release-action")!.getBoundingClientRect();
      window.scrollBy({ top: (info.bottom + request.top) / 2 - window.innerHeight / 2, behavior: "instant" });
    });
    const point = await card.evaluate((element) => {
      const info = element.querySelector(".followed-release-info")!.getBoundingClientRect();
      const request = element.querySelector(".followed-release-action")!.getBoundingClientRect();
      return { x: info.left + info.width / 2, y: (info.bottom + request.top) / 2 };
    });
    const client = await page.context().newCDPSession(page);
    const before = await page.evaluate(() => window.scrollY);
    const swipe = async (dx: number, dy: number) => {
      await client.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: point.x, y: point.y }] });
      for (let step = 1; step <= 12; step++) {
        await client.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: point.x + dx * step / 12, y: point.y + dy * step / 12 }] });
        // Space the native events like a finger moving across successive frames.
        await page.waitForTimeout(16);
      }
      await client.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    };
    await swipe(0, -180);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(before + 50);
    // Bring the same gap back into the viewport for a horizontal gesture.
    await card.evaluate((element) => {
      const info = element.querySelector(".followed-release-info")!.getBoundingClientRect();
      const request = element.querySelector(".followed-release-action")!.getBoundingClientRect();
      window.scrollBy({ top: (info.bottom + request.top) / 2 - window.innerHeight / 2, behavior: "instant" });
    });
    const row = card.locator("..");
    const scrollBefore = await row.evaluate((element) => element.scrollLeft);
    await swipe(-80, 0);
    await expect.poll(() => row.evaluate((element) => element.scrollLeft)).toBeGreaterThan(scrollBefore + 30);
  });

  test("cached thumbnail URLs upgrade to large artwork on a retina phone", async ({ page }) => {
    await fixture(page);
    await page.route("**/api/discover", (route) => route.fulfill({ json: {
      feedVersion: 8, refreshedAt: 1788652800,
      sections: [{ id: "discovery", title: "Try something new", items: [{
        id: "retina-album", name: "Retina Album", kind: "release-group", artist: "Artist", availability: "missing", date: "2020", type: "Album",
        coverArt: "/api/artwork/release-group/retina-album?size=thumb",
      }] }],
    } }));
    await page.route("**/api/artwork/**", (route) => route.fulfill({ contentType: "image/svg+xml", body: '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="640"><rect width="640" height="640" fill="#746acb"/></svg>' }));
    await page.goto("/");
    await page.locator("#login-form").getByLabel("Username").fill("ada");
    await page.locator("#login-form").getByLabel("Password").fill("fixture-password");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    const art = page.locator('[data-item-id="retina-album"] .recommendation-art > img');
    await art.scrollIntoViewIfNeeded();
    await expect(art).toHaveAttribute("src", /size=large/);
    await expect(page.getByRole("link", { name: /Listen|Find listening options/ })).toHaveCount(0);
  });
});


test("Japan selector switches chart ranks, preserves filters, and requests the Japanese match on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 844 });
  await fixture(page);
  const payload = {
    feedVersion: 8, refreshedAt: 1788652800, sections: [], popularChart: { status: "ok" },
    popularCharts: { us: { status: "ok" }, jp: { status: "ok" } },
    popularAlbumsByCountry: {
      us: [{ id: "us-hit", kind: "release-group", name: "US hit", artist: "Artist", recentRelease: true }],
      jp: [
        { id: "jp-old", kind: "release-group", name: "Japanese classic", artist: "Artist", recentRelease: false },
        { id: "jp-new", kind: "release-group", name: "光", artist: "宇多田ヒカル", recentRelease: true,
          chartRank: 12, reason: "#12 on Apple Music’s Japan Top 100 albums" },
      ],
    },
  };
  await page.route("**/api/discover", route => route.fulfill({ json: payload }));
  await page.goto("/");
  await page.locator("#login-form").getByLabel("Username").fill("ada");
  await page.locator("#login-form").getByLabel("Password").fill("fixture-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByText("US hit", { exact: true })).toBeVisible();
  await page.getByLabel("Chart country").selectOption("jp");
  await expect(page.getByText("US hit", { exact: true })).toHaveCount(0);
  await expect(page.getByText("光", { exact: true })).toBeVisible();
  const match = page.locator('[data-item-id="jp-new"]');
  await expect(match.getByText("宇多田ヒカル · #12", { exact: true })).toBeVisible();
  await expect(match.getByRole("link")).toHaveAccessibleDescription("#12 on Apple Music’s Japan Top 100 albums");
  await expect(page.getByText("Japanese classic", { exact: true })).toBeVisible();
  await page.getByLabel("Popular album selection").selectOption("recent");
  await expect(page.getByText("Japanese classic", { exact: true })).toHaveCount(0);
  await page.getByLabel("Popular album selection").selectOption("all");
  await expect(page.getByText("Japanese classic", { exact: true })).toBeVisible();
  await page.getByLabel("Chart country").selectOption("us");
  await page.getByLabel("Chart country").selectOption("jp");
  await expect(page.getByLabel("Popular album selection")).toHaveValue("all");
  // Background feed refreshes must not switch the country back to the US.
  await page.evaluate(() => window.dispatchEvent(new Event("melodarr-recommendations-changed")));
  await expect(page.getByLabel("Chart country")).toHaveValue("jp");
  await expect(page.getByText("光", { exact: true })).toBeVisible();
  const dimensions = await page.evaluate(() => ({ width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth }));
  expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width);
  await page.locator(".popular-albums").screenshot({ path: resolve(__dirname, "../../data/test-artifacts/playwright/japan-chart-mobile.jpg"), type: "jpeg", quality: 65 });
  const request = page.waitForRequest("**/api/request/release-group");
  await match.getByRole("button", { name: "Request", exact: true }).click();
  expect((await request).postDataJSON().mbid).toBe("jp-new");
  await expect(page.locator(".popular-albums")).not.toContainText(/Not interested|More like this/);
});

test("an unavailable Japan chart does not display the US albums", async ({ page }) => {
  await fixture(page);
  await page.route("**/api/discover", route => route.fulfill({ json: {
    feedVersion: 8, refreshedAt: 1788652800, sections: [], popularChart: { status: "ok" },
    popularCharts: { us: { status: "ok" }, jp: { status: "unavailable" } },
    popularAlbumsByCountry: { jp: [], us: [{ id: "us-hit", name: "US hit", kind: "release-group", recentRelease: true }] },
  } }));
  await page.goto("/");
  await page.locator("#login-form").getByLabel("Username").fill("ada");
  await page.locator("#login-form").getByLabel("Password").fill("fixture-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.getByLabel("Chart country").selectOption("jp");
  await expect(page.getByText(/The album chart couldn.t be loaded/)).toBeVisible();
  await expect(page.getByText("US hit", { exact: true })).toHaveCount(0);
  await page.getByLabel("Chart country").selectOption("us");
  await expect(page.getByText("US hit", { exact: true })).toBeVisible();
});


test("chart polling fills the chart without rebuilding personal cards", async ({ page }) => {
  await fixture(page);
  await page.clock.install();
  let discoverReads = 0;
  await page.route("**/api/discover", route => {
    discoverReads++;
    return route.fulfill({ json: {
      feedVersion: 8, refreshedAt: 1788652800,
      sections: [{ id: "discovery", title: "Try something new", items: [{ id: "personal", name: "Personal album", artist: "Artist", kind: "release-group" }] }],
      popularChart: { status: "refreshing", pending: true },
      popularCharts: { us: { status: "refreshing", pending: true }, jp: { status: "refreshing", pending: true } },
      popularAlbumsByCountry: { us: [], jp: [] },
    } });
  });
  await page.route("**/api/discover/charts", route => route.fulfill({ json: {
    popularChart: { status: "ok" }, popularCharts: { us: { status: "ok" }, jp: { status: "ok" } },
    popularAlbumsByCountry: { us: [{ id: "chart-new", name: "Fresh chart album", kind: "release-group", recentRelease: true }], jp: [] },
  } }));
  await page.goto("/");
  await page.locator("#login-form").getByLabel("Username").fill("ada");
  await page.locator("#login-form").getByLabel("Password").fill("fixture-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByText("Personal album", { exact: true })).toBeVisible();
  await page.locator('[data-item-id="personal"]').evaluate(element => element.setAttribute("data-preserved", "true"));
  await page.clock.fastForward(15_001);
  await expect(page.getByText("Fresh chart album", { exact: true })).toBeVisible();
  await expect(page.locator('[data-item-id="personal"]')).toHaveAttribute("data-preserved", "true");
  expect(discoverReads).toBe(1);
});

test("charts stay usable as the first follow-based picks arrive automatically", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.clock.install();
  let reads = 0;
  await page.route("**/api/discover", route => route.fulfill({ json: {
    pending: ++reads < 3,
    sections: reads < 2 ? [] : [{ id: "discovery", title: "Try something new", items: [
      { id: "new", name: reads < 3 ? "First preview" : "New pick", artist: "Followed artist",
        kind: "release-group", type: "Album", availability: "missing", date: "2021" },
    ] }],
    popularChart: { status: "ok" }, popularCharts: { us: { status: "ok" }, jp: { status: "ok" } },
    popularAlbumsByCountry: { us: [{ id: "chart", name: "Chart before personal", kind: "release-group", recentRelease: true }], jp: [] },
  } }));
  await page.goto("/");
  await expect(page.getByText("Chart before personal", { exact: true })).toBeVisible();
  await expect(page.locator("[data-recommendation-row]").getByRole("heading", { level: 2 })).toHaveText(["Popular albums right now"]);
  await page.getByLabel("Chart country").selectOption("jp");
  await page.clock.fastForward(15_001);
  await expect(page.getByText("First preview", { exact: true })).toBeVisible();
  await page.clock.fastForward(15_001);
  await expect(page.getByText("New pick", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Chart country")).toHaveValue("jp");
  await page.clock.fastForward(15_001);
  expect(reads).toBe(3);
});

for (const theme of ["midnight", "warm"]) {
  for (const width of [1440, 320]) {
    test(`request history sections toggle independently in ${theme} at ${width}px`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 1200 });
      await page.addInitScript(theme => localStorage.setItem("melodarr-theme", theme), theme);
      await fixture(page);
      const retiredCalls: string[] = [];
      page.on("request", request => {
        const path = new URL(request.url()).pathname;
        if (/\/api\/discover\/(request-influence|activity|preferences|metrics|refresh)/.test(path)) retiredCalls.push(path);
      });
      await page.route("**/api/account/profile?*", route => {
        const currentPage = Number(new URL(route.request().url()).searchParams.get("page"));
        return route.fulfill({ json: {
          requests: {
            artist: [
              { id: 1, mbid: "fixture-artist", name: "Fixture Artist", created_at: 1789171200 },
              { id: 2, mbid: "second-artist", name: "Second Artist", created_at: 1788652800 },
            ],
            "release-group": [{ id: 41, mbid: "fixture-album", name: "Fixture Album", artist_name: "Fixture Artist",
              release_type: "Album", release_date: "2026-09-01", created_at: 1789171200, requestStatus: "available",
              availableInPlex: true, plexUrl: "https://app.plex.tv/desktop/#!/server/fixture/details?key=album" }],
          },
          pagination: { page: currentPage, pageSize: 100, total: 103, totalPages: 2 },
        } });
      });
      await page.goto("/");
      await signIn(page);
      await page.goto("/ada/requests");
      const artists = page.locator(".request-history-section").filter({ has: page.getByRole("heading", { name: "Artists", exact: true }) });
      const releases = page.locator(".request-history-section").filter({ has: page.getByRole("heading", { name: "Release groups", exact: true }) });
      const artistHeader = artists.locator("summary");
      const releaseHeader = releases.locator("summary");
      await expect(page.locator(".request-history-section")).toHaveCount(2);
      await expect(artistHeader).toBeVisible();
      await expect(releaseHeader).toBeVisible();
      await expect(artists).not.toHaveAttribute("open");
      await expect(releases).toHaveAttribute("open");
      await expect(artists.locator(".history-item").first()).toBeHidden();
      await expect(releases.locator(".history-item")).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const headerBox = (await artistHeader.boundingBox())!;
      expect(Math.round(headerBox.height)).toBeGreaterThanOrEqual(44);
      expect(headerBox.width).toBeGreaterThanOrEqual(200);
      await page.screenshot({ path: testInfo.outputPath("requests-initial.png") });

      // The far edge of the header is clickable, beyond the heading text.
      await artistHeader.click({ position: { x: headerBox.width - 8, y: headerBox.height / 2 } });
      await expect(artists).toHaveAttribute("open");
      await expect(releases).toHaveAttribute("open");
      await expect(artists.locator(".history-title")).toHaveText(["Fixture Artist", "Second Artist"]);
      await expect(artists.locator("time").first()).toHaveAttribute("datetime", "2026-09-12T00:00:00.000Z");
      await expect(releases.locator(".history-meta")).toHaveText("Fixture Artist · Album · 2026-09-01");
      await expect(releases.locator(".request-lifecycle")).toHaveText("Available");
      await expect(releases.locator(".history-plex")).toHaveAttribute("href", /app\.plex\.tv/);
      await page.screenshot({ path: testInfo.outputPath("requests-expanded.png") });

      await expect(page.locator("#account-content")).not.toContainText(/Use for recommendations|taste profile/i);
      await expect(page.locator(".history-item input[type=checkbox]")).toHaveCount(0);
      await releaseHeader.focus();
      await page.keyboard.press("Space");
      await expect(releases).not.toHaveAttribute("open");
      await expect(artists).toHaveAttribute("open");
      await artistHeader.focus();
      await page.keyboard.press("Enter");
      await expect(artists).not.toHaveAttribute("open");
      await expect(releases).not.toHaveAttribute("open");
      await expect(artists.locator(".history-item").first()).toBeHidden();
      await expect(releases.locator(".history-item")).toBeHidden();
      await page.keyboard.press("Enter");
      await expect(artists).toHaveAttribute("open");
      await expect(releases).not.toHaveAttribute("open");
      await page.keyboard.press("Tab");
      await expect(artists.getByRole("link", { name: "Fixture Artist", exact: true })).toBeFocused();
      await releaseHeader.click();
      await expect(releases).toHaveAttribute("open");
      await expect(artists).toHaveAttribute("open");
      expect(retiredCalls).toEqual([]);
      const dimensions = await page.evaluate(() => ({ width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth }));
      expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width);

      const pagination = page.getByRole("navigation", { name: "Request history pages" });
      await pagination.getByRole("button", { name: "Next", exact: true }).click();
      await expect(page).toHaveURL(/\/ada\/requests\?page=2$/);
      await expect(pagination).toContainText("Page 2 of 2");
      await pagination.getByRole("button", { name: "Previous", exact: true }).click();
      await expect(page).toHaveURL(/\/ada\/requests$/);
      await artistHeader.click();
      await artists.getByRole("link", { name: "Fixture Artist", exact: true }).click();
      await expect(page).toHaveURL(/\/artists\/fixture-artist$/);
      await page.goBack();
      await releases.getByRole("link", { name: "Fixture Album", exact: true }).click();
      await expect(page).toHaveURL(/\/albums\/fixture-album$/);
    });
  }
}

test("empty request history sections remain expandable", async ({ page }) => {
  await fixture(page);
  await page.goto("/");
  await signIn(page);
  await page.goto("/ada/requests");
  const groups = page.locator(".request-history-section");
  await expect(groups).toHaveCount(2);
  await expect(groups.first().getByText("No requests yet.")).toBeHidden();
  await expect(groups.last().getByText("No requests yet.")).toBeVisible();
  await groups.first().locator("summary").click();
  await expect(groups.first().getByText("No requests yet.")).toBeVisible();
});

for (const width of [1440, 320]) {
  test(`profile request cards keep Plex actions aligned and remain compact at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1200 });
    await fixture(page);
    await page.route("**/api/account/profile?*", route => route.fulfill({ json: {
      user: { id: 1, username: "ada", localUsername: "ada", role: "admin", userType: "local" },
      requests: {
        artist: ["Myke Towers", "Prince Royce", "Bad Bunny"].map((name, i) => ({
          id: i + 1, mbid: `artist-${i}`, name, created_at: 1789171200,
          availableInPlex: true, plexUrl: "https://app.plex.tv/desktop/#!/server/fixture/details?key=artist",
        })),
        "release-group": [{ id: 41, mbid: "album", name: "A very long album title that still leaves room for the Plex button",
          artist_name: "Favorite artist", release_type: "Album", release_date: "2026-09-01", created_at: 1789171200,
          requestStatus: "available", availableInPlex: true, plexUrl: "https://app.plex.tv/desktop/#!/server/fixture/details?key=album" }],
      }, pagination: { page: 1, pageSize: 100, total: 4, totalPages: 1 },
    } }));
    await page.goto("/");
    await signIn(page);
    await page.goto("/ada/requests");
    await expect(page.locator(".history-item")).toHaveCount(4);
    await page.locator(".request-history-section > summary").filter({ hasText: "Artists" }).click();
    await page.evaluate(() => document.documentElement.removeAttribute("data-theme"));
    const first = page.locator(".history-item").first();
    const geometry = await first.evaluate(card => {
      const box = card.getBoundingClientRect();
      const main = card.querySelector(".history-main")!.getBoundingClientRect();
      const plex = card.querySelector(".history-plex")!.getBoundingClientRect();
      const remove = card.querySelector(".request-delete")!.getBoundingClientRect();
      return { height: box.height, mainTop: main.top, mainBottom: main.bottom, plexTop: plex.top, plexBottom: plex.bottom, plexRight: plex.right, removeLeft: remove.left };
    });
    expect(geometry.height).toBeLessThan(width === 320 ? 120 : 105);
    expect(geometry.plexTop).toBeGreaterThanOrEqual(geometry.mainTop);
    expect(geometry.plexBottom).toBeLessThanOrEqual(geometry.mainBottom);
    expect(geometry.plexRight).toBeLessThanOrEqual(geometry.removeLeft);
    await expect(first.locator(".request-delete")).toBeVisible();
    await expect(page.locator(".history-item").last().locator(".request-lifecycle")).toHaveText("Available");
    expect(await page.locator(".history-item").last().locator(".history-plex").getAttribute("href")).toContain("app.plex.tv");
    await expect(page.locator("#request-taste-help")).toHaveCount(0);
    const dimensions = await page.evaluate(() => ({ width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth }));
    expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width);
    await first.scrollIntoViewIfNeeded();
    await page.screenshot({ path: resolve(__dirname, `../../data/test-artifacts/playwright/requests-fixed-${width}.jpg`), type: "jpeg", quality: 65 });
  });
}

test("popular full chart shares its shelf and grid, retains rank and availability, and restores navigation", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await fixture(page);
  const albums = Array.from({ length: 100 }, (_, index) => ({
    id: index === 99 ? "fixture-album" : "popular-" + index,
    name: "Chart album " + (index + 1), artist: "Artist", type: "Album", kind: "release-group",
    date: "2026-09-04", chartRank: index + 1, recentRelease: index % 2 === 0,
    availability: ["available", "available", "requested", "missing", "partial", "downloading"][index] || "missing",
    ...(index === 0 ? { availableInPlex: true, plexUrl: "https://app.plex.tv/album" } : {}),
    ...(index === 5 ? { requestStatus: "downloading", downloadStatus: { progress: 76 } } : {}),
  }));
  const data = { sections: [], popularChart: { status: "ok" }, popularAlbums: albums,
    popularCharts: { us: { status: "ok" }, jp: { status: "ok" } },
    popularAlbumsByCountry: { us: albums, jp: [{ ...albums[0], id: "jp-chart", name: "Japan chart album" }] } };
  let reads = 0;
  await page.route("**/api/discover", route => { reads++; return route.fulfill({ json: data }); });
  await page.route("**/api/discover/charts", route => route.fulfill({ json: data }));
  await page.setViewportSize({ width: 1280, height: 760 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  const shelf = page.locator(".popular-albums");
  const list = page.locator("#popular-list");
  const cards = list.locator("article");
  await expect(cards.locator("h3")).toHaveText(albums.map(item => item.name));
  await expect(cards.first().getByRole("link", { name: /Open in Plex/ })).toBeVisible();
  await expect(cards.nth(1)).toContainText("Available");
  await expect(cards.nth(2)).toContainText("Requested");
  await expect(cards.nth(3).getByRole("button", { name: "Request", exact: true })).toBeEnabled();
  await expect(cards.nth(4)).toContainText("Request missing tracks");
  await expect(cards.nth(5)).toContainText("Downloading 76%");
  await expect(page.locator("#popular-previous")).toBeDisabled();
  await page.locator("#popular-next").click();
  await expect.poll(() => list.evaluate(el => el.scrollLeft)).toBeGreaterThan(100);
  await list.press("End");
  await expect(cards.last()).toBeInViewport();
  const left = await list.evaluate(el => el.scrollLeft);
  await shelf.getByRole("link", { name: "View all" }).click();
  await expect(page).toHaveURL("/discover/popular-albums");
  const grid = page.locator("#popular");
  await expect(grid.locator("article h3")).toHaveText(albums.map(item => item.name));
  expect(reads).toBe(1);
  await cards.last().locator(".recommendation-open").click();
  await expect(page).toHaveURL("/albums/fixture-album");
  await page.getByRole("button", { name: /Back to Popular albums right now/ }).click();
  await expect(page).toHaveURL("/discover/popular-albums");
  await expect(cards.last()).toBeInViewport();
  await grid.getByRole("link", { name: "Back to Discover" }).click();
  await expect(page).toHaveURL("/");
  await expect.poll(() => list.evaluate(el => el.scrollLeft)).toBeCloseTo(left, 0);
  await page.getByLabel("Chart country").selectOption("jp");
  await expect(cards.locator("h3")).toHaveText(["Japan chart album"]);
  await shelf.getByRole("link", { name: "View all" }).click();
  await expect(page.getByLabel("Chart country")).toHaveValue("jp");
  await expect(grid.locator("article h3")).toHaveText(["Japan chart album"]);
  await page.getByLabel("Chart country").selectOption("us");
  await page.setViewportSize({ width: 360, height: 740 });
  const [a, b, c] = await cards.evaluateAll(nodes => nodes.slice(0, 3).map(el => el.getBoundingClientRect().top));
  expect(a).toBe(b);
  expect(c).toBeGreaterThan(b);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await page.reload();
  await expect(grid.locator("article")).toHaveCount(100);
  await page.locator("#logout").click();
  await expect(grid.locator("article")).toHaveCount(0);
});

test("all eight Discover rows can be independently sorted, hidden, and restored through Customize", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await fixture(page);
  let layout = { order: ["followed", "upcoming", "pending", "recent", "weekly", "requests", "discovery", "charts"], hidden: [] as string[] };
  await page.route("**/api/me/discover", route => route.fulfill({ json: { layout, pending: [], recent: [] } }));
  await page.route("**/api/me/discover/layout", route => {
    expect(route.request().method()).toBe("PUT");
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
    layout = route.request().postDataJSON();
    return route.fulfill({ json: layout });
  });
  await page.route("**/api/discover/albums-of-the-week", route => route.fulfill({ json: {
    items: [{ id: "weekly-album", name: "Weekly album", artist: "Artist", type: "Album", availability: "missing" }],
  } }));
  await page.goto("/");
  const rows = ["weekly", "requests", "discovery", "charts"];
  const names = ["Albums of the week", "Similar to artists you follow", "Try something new", "Popular albums right now"];
  for (const key of rows) await expect(page.locator('[data-recommendation-row="' + key + '"]')).toBeVisible();
  await expect(page.locator("[data-recommendation-row]").getByRole("button", { name: /^Hide/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Customize", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Customize Discover" });
  const editor = dialog.locator("#layout-sections");
  await expect(editor.getByRole("checkbox")).toHaveCount(8);
  await expect(dialog.getByRole("checkbox", { name: "Recommended for you" })).toHaveCount(0);
  for (const name of names) {
    await expect(dialog.getByRole("button", { name: "Move " + name + " up" })).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Move " + name + " down" })).toBeVisible();
  }
  // Move the chart to the very top and weekly above pending. The original
  // personal-row grouping no longer limits any of these moves.
  for (let i = 0; i < 7; i++) await dialog.getByRole("button", { name: "Move Popular albums right now up" }).click();
  for (let i = 0; i < 2; i++) await dialog.getByRole("button", { name: "Move Albums of the week up" }).click();
  const expectedOrder = ["charts", "followed", "upcoming", "weekly", "pending", "recent", "requests", "discovery"];
  for (const name of names) await dialog.getByRole("checkbox", { name, exact: true }).uncheck();
  await dialog.getByRole("button", { name: "Save layout" }).click();
  for (const key of rows) await expect(page.locator('[data-recommendation-row="' + key + '"]')).toBeHidden();
  expect(layout.order).toEqual(expectedOrder);
  expect(await page.locator("#discover-sections > [data-section]").evaluateAll(elements => elements.map(el => (el as HTMLElement).dataset.section))).toEqual(expectedOrder);
  await page.reload();
  for (const key of rows) await expect(page.locator('[data-recommendation-row="' + key + '"]')).toBeHidden();
  expect(await page.locator("#discover-sections > [data-section]").evaluateAll(elements => elements.map(el => (el as HTMLElement).dataset.section))).toEqual(expectedOrder);
  await page.getByRole("button", { name: "Customize", exact: true }).click();
  for (const name of names) {
    const checkbox = dialog.getByRole("checkbox", { name, exact: true });
    await expect(checkbox).not.toBeChecked();
    await checkbox.check();
  }
  await dialog.getByRole("button", { name: "Save layout" }).click();
  for (const key of rows) await expect(page.locator('[data-recommendation-row="' + key + '"]')).toBeVisible();
});

for (const width of [320, 390, 1280]) {
  test("weekly and popular View all align at " + width + "px", async ({ page, request }) => {
    await request.post("/api/auth/login", { data: { username: "ada" } });
    await fixture(page);
    const albums = Array.from({ length: 88 }, (_, i) => ({
      id: "album-" + i, name: "Album " + (i + 1), artist: "Artist", kind: "release-group",
      type: "Album", availability: "missing", recentRelease: true,
    }));
    await page.route("**/api/discover/albums-of-the-week", route => route.fulfill({ json: { items: albums } }));
    await page.route("**/api/discover", route => route.fulfill({ json: {
      sections: [], popularChart: { status: "ok", updated: "2026-12-24" }, popularAlbums: albums,
    } }));
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/");
    const weekly = page.locator("#weekly-shelf");
    const popular = page.locator(".popular-albums");
    const source = popular.locator(".popular-albums-source");
    await expect(source).toHaveText("Apple Music · 88 albums");
    await expect(source.locator("img")).toHaveAttribute("src", "/icons/apple-music.svg");
    await expect(source.locator("img")).toHaveAttribute("alt", "");
    await expect.poll(() => source.locator("img").evaluate(img => (img as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
    expect((await source.locator("img").boundingBox())!.width).toBe(17);
    for (const shelf of [weekly, popular]) {
      const title = shelf.getByRole("heading", { level: 2 });
      const all = shelf.getByRole("link", { name: "View all" });
      await expect(title).toBeVisible();
      await expect(all).toBeVisible();
      const [t, a, next] = await Promise.all([title.boundingBox(), all.boundingBox(),
        shelf.getByRole("button", { name: "Next albums" }).boundingBox()]);
      expect(a!.x).toBeGreaterThanOrEqual(t!.x + t!.width - 1);
      expect(a!.y).toBeLessThan(t!.y + t!.height);
      expect(a!.y + a!.height).toBeGreaterThan(t!.y);
      if (width <= 540) {
        expect(next!.y).toBeGreaterThanOrEqual(a!.y + a!.height - 1);
        expect(Math.abs((next!.x + next!.width) - (a!.x + a!.width))).toBeLessThanOrEqual(1);
      }
    }
    const weeklyLink = (await weekly.getByRole("link", { name: "View all" }).boundingBox())!;
    const popularLink = (await popular.getByRole("link", { name: "View all" }).boundingBox())!;
    expect(weeklyLink.x + weeklyLink.width).toBeCloseTo(popularLink.x + popularLink.width, 0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await popular.getByRole("link", { name: "View all" }).click();
    await expect(page.locator("#popular .popular-albums-source")).toHaveText("Apple Music · 88 albums");
    await expect(page.locator("#popular .popular-albums-source")).toBeVisible();
    await expect(page.locator("#open-popular")).toBeHidden();
  });
}
