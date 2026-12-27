import { expect, test, type Page } from "@playwright/test";

const opening = { id: 10, type: "OP", sequence: 1, song: { title: "Dawn", artists: ["Test Artist"] } };
const ending = { id: 20, type: "ED", sequence: 1, song: { title: "Dusk", artists: ["Test Artist"] } };
const series = { slug: "sky", name: "Sky Series" };
const anime = { id: 5, name: "Blue Sky", slug: "blue-sky", format: "TV", series: [series], year: 2025 };
const releases = Array.from({ length: 5 }, (_, i) => ({
  id: "11111111-2222-3333-4444-55555555555" + i, title: "Soundtrack " + i, artist: "Test Artist",
}));

async function setup(page: Page, role = "admin") {
  await page.route("**/api/auth/me", route => route.fulfill({
    json: { id: 1, username: "ada", role, csrfToken: "fixture" },
  }));
  await page.route("**/api/anime/blue-sky", route => route.fulfill({ json: {
    ...anime, synopsis: "This synopsis should be omitted",
    themes: [
      { ...opening, mapping: { state: "ambiguous", releaseGroups: releases, recommendedReleaseGroupId: releases[4].id } },
      { ...ending, mapping: { state: "unmatched" } },
    ],
  } }));
}

test("anime search orders formats stably and opens related titles through the series", async ({ page }) => {
  await setup(page);
  await page.route("**/api/search?*", route => route.fulfill({ json: {
    type: "anime", results: [
      { name: "Special", format: "Special", slug: "special" },
      { name: "Film", format: "Movie", slug: "film" },
      anime,
      { name: "Prequel", format: "OVA", slug: "prequel" },
      { name: "Sequel", format: "TV", slug: "sequel" },
    ],
  } }));
  await page.route("**/api/series/sky", route => route.fulfill({ json: { ...series, anime: [anime] } }));
  await page.goto("/");
  await page.locator("#search-type").selectOption("anime");
  const input = page.getByRole("textbox", { name: "Search anime titles" });
  await input.fill("Sky");
  await input.press("Enter");
  await expect(page.locator("#results h2")).toHaveText(["Blue Sky", "Sequel", "Film", "Prequel", "Special"]);
  await page.locator("#results").getByRole("link", { name: /Blue Sky/ }).click();
  await expect(page).toHaveURL(/\/anime\/blue-sky$/);
  await expect(page.locator("#detail-subtitle")).toContainText("2025");
  await expect(page.locator("#detail")).not.toContainText("This synopsis");
  await page.getByRole("link", { name: "Sky Series" }).click();
  await expect(page).toHaveURL(/\/series\/sky$/);
  await expect(page.locator("#detail-title")).toHaveText("Sky Series");
  await page.locator(".anime-series-card").click();
  await expect(page.locator("#detail-title")).toHaveText("Blue Sky");
});

for (const type of ["track", "anime"]) {
  test(type + " search expands the last page without refetching or duplicating cards", async ({ page }) => {
    await setup(page);
    let searches = 0;
    await page.route("**/api/search?*", route => {
      searches++;
      const results = Array.from({ length: 27 }, (_, i) => ({
        id: type === "anime" ? i + 1 : String(i + 1), name: "Result " + (i + 1),
      }));
      return route.fulfill({ json: { type, results } });
    });
    await page.goto("/");
    await page.locator("#search-type").selectOption(type);
    await page.locator("#search-input").fill("Result");
    await page.locator("#search-input").press("Enter");
    await expect(page.locator("#results h2")).toHaveCount(25);
    await expect(page.locator("#search-message")).toHaveText("Showing 25 of 27 matches");
    await page.getByRole("button", { name: "Show 2 more" }).click();
    await expect(page.locator("#results h2")).toHaveCount(27);
    const last = page.locator("#results a").last();
    await expect(last).toHaveAttribute("href", type === "anime" ? "/anime/27" : "/albums/27");
    await expect(page.getByRole("button", { name: /Show \d+ more/ })).toHaveCount(0);
    expect(searches).toBe(1);
  });
}

test("mobile theme links open the right section and keep the recommended release in the first three", async ({ page }) => {
  await setup(page);
  await page.setViewportSize({ width: 360, height: 760 });
  await page.goto("/anime/blue-sky#theme-20");
  await expect(page.locator("#theme-20")).toBeInViewport();
  await expect(page.locator("#theme-20")).toContainText("Dusk");
  await page.goto("/anime/blue-sky");
  await page.reload();
  const cards = page.locator("#theme-10 .anime-release-candidate");
  await expect(cards).toHaveCount(3);
  await expect(cards.first()).toContainText("Soundtrack 4");
  await page.getByRole("button", { name: "Show all 5" }).click();
  await expect(cards).toHaveCount(5);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole("button", { name: "Show fewer" }).click();
  await expect(cards).toHaveCount(3);
});

test("a recommended single can be requested without confirming a recording or mapping", async ({ page }) => {
  await setup(page);
  const single = { ...releases[0], title: "Dawn", type: "Single" };
  const album = { ...releases[1], type: "Album" };
  await page.route("**/api/anime/blue-sky", route => route.fulfill({ json: {
    ...anime, themes: [
      { ...opening, song: { ...opening.song, id: 144 }, mapping: {
        state: "ambiguous", reason: "multiple-exact-recordings", matchMethod: "recording-search",
        recommendedReleaseGroupId: single.id, releaseGroups: [single, album],
        recordingCandidates: [{ releaseGroups: [album] }, { releaseGroups: [single] }],
      } },
      { ...ending, mapping: { state: "ambiguous", reason: "missing-artist", releaseGroups: [album] } },
    ],
  } }));
  const writes: string[] = [];
  page.on("request", request => {
    if (request.method() !== "GET" && /\/api\/(anime|request)\//.test(request.url())) {
      writes.push(new URL(request.url()).pathname);
    }
  });
  await page.route("**/api/request/release-group", route => route.fulfill({ json: { pending: true, message: "Accepted" } }));
  await page.goto("/anime/blue-sky");
  const theme = page.locator("#theme-10");
  const cards = theme.locator(".anime-release-candidate");
  await expect(cards).toHaveCount(2);
  await expect(cards.first()).toContainText("Single");
  await expect(cards.first().locator(".anime-recommended")).toBeVisible();
  await expect(theme.locator(".anime-recording-link")).toHaveCount(0);
  await expect(page.locator("#theme-20 .anime-recommended")).toHaveCount(0);
  const submitted = page.waitForRequest("**/api/request/release-group");
  await cards.first().getByRole("button", { name: "Request", exact: true }).click();
  expect((await submitted).postDataJSON()).toMatchObject({
    mbid: single.id, animeSlug: anime.slug, themeId: "10", songId: "144",
  });
  await expect(cards.first().getByRole("button", { name: "Queued" })).toBeDisabled();
  expect(writes).toEqual(["/api/request/release-group"]);
});

test("only management mode offers confirmation and uses the chosen release group", async ({ page }) => {
  await setup(page);
  await page.route("**/api/anime/blue-sky/themes/10/mapping", route => route.fulfill({ json: {
    mapping: { state: "resolved", mappingSource: "local", releaseGroups: [releases[4]] },
  } }));
  await page.goto("/anime/blue-sky");
  const confirm = page.getByRole("button", { name: "Confirm this release" });
  await expect(page.locator("#theme-10")).toContainText("Choose a release");
  await expect(confirm).toHaveCount(0);
  await page.getByRole("button", { name: "Manage mappings" }).click();
  const save = page.waitForRequest("**/api/anime/blue-sky/themes/10/mapping");
  await confirm.first().click();
  const request = await save;
  expect(request.method()).toBe("PUT");
  expect(request.postDataJSON()).toEqual({ confirmAutomatic: true, releaseGroup: releases[4].id });
  await expect(page.locator("#theme-10")).toContainText("Local registry");
});

test("listeners see a song-specific MusicBrainz lookup and a proposal form", async ({ page }) => {
  await setup(page, "user");
  await page.goto("/anime/blue-sky");
  const theme = page.locator("#theme-10");
  await theme.getByText("Suggest a mapping").click();
  await expect(page.getByRole("button", { name: "Manage mappings" })).toHaveCount(0);
  await expect(theme.getByRole("button", { name: "Submit for admin review" })).toBeVisible();
  const lookup = theme.getByRole("link", { name: "Search MusicBrainz" });
  const url = new URL((await lookup.getAttribute("href"))!);
  expect(url.origin).toBe("https://musicbrainz.org");
  expect(url.searchParams.get("type")).toBe("release_group");
  expect(url.searchParams.get("query")).toBe("Dawn Test Artist");
});

test("progressive mapping polls for the visible theme and merges by ID", async ({ page }) => {
  await setup(page);
  await page.route("**/api/anime/blue-sky", route => route.fulfill({ json: {
    ...anime, themes: [opening, { ...ending, mapping: { state: "unmatched" } }],
  } }));
  await page.route("**/api/anime/blue-sky/resolve", route => route.fulfill({ json: { polling: true } }));
  await page.route("**/api/anime/blue-sky/resolution*", route => route.fulfill({ json: {
    polling: false, mappings: { 10: { state: "resolved", releaseGroups: [releases[2]] } },
  } }));
  const resolve = page.waitForRequest("**/api/anime/blue-sky/resolve");
  await page.goto("/anime/blue-sky");
  expect((await resolve).postDataJSON().themeIds.map(String)).toEqual(["10"]);
  await expect(page.locator("#theme-10")).toContainText("Soundtrack 2");
  await page.getByRole("link", { name: "Endings" }).click();
  await expect(page.locator("#theme-20")).toContainText("No MusicBrainz match");
});
