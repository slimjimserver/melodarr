import { devices, expect, test } from "@playwright/test";

const plex = {
  url: "https://app.plex.tv/desktop/#!/server/test/details?key=%2Flibrary%2Fmetadata%2F44",
  plexampUrl: "https://listen.plex.tv/album/one?source=test&key=%2Flibrary%2Fmetadata%2F44",
};
const album = { id: "album-1", name: "Golden Hour", artist: "Kacey Musgraves", type: "Album" };
const track = {
  ...album, matchedTrack: "Slow Burn", recordingMbid: "take-1",
  recordingState: { status: "ready", available: true },
};

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

for (const mobile of [true, false]) {
  test.describe(mobile ? "phone" : "desktop", () => {
    if (mobile) test.use({
      viewport: { width: 320, height: 800 }, userAgent: devices["iPhone 13"].userAgent, hasTouch: true,
    });

    for (const type of ["album", "track"]) {
      test(type + " search links to the Plex album beside the Melodarr details link", async ({ page }) => {
        const result = type === "track" ? track : album;
        const results = [
          { ...result, plex },
          { ...result, id: "album-2", plex: { url: plex.url } },
          { ...result, id: "album-3" },
        ];
        await page.route("**/api/search?*", route => route.fulfill({ json: { type, results } }));
        await page.goto("/");
        await page.selectOption("#search-type", type);
        await page.fill("#search-input", type === "track" ? track.matchedTrack : album.name);
        await page.locator("#search-submit").click();
        const cards = page.locator("#results article");
        await expect(cards.first().locator(".card-open")).toHaveAttribute("href", "/albums/album-1");
        const link = cards.first().locator(".service-icon-link");
        await expect(link).toHaveAccessibleName(mobile ? "Open in Plexamp" : "Open in Plex");
        await expect(link).toHaveAttribute("href", mobile ? plex.plexampUrl : plex.url);
        await expect(link.locator("img")).toHaveAttribute("src", "/icons/plex.svg");
        expect(await link.evaluate(icon => {
          const details = icon.closest("article")!.querySelector(".card-open")!.getBoundingClientRect();
          const box = icon.getBoundingClientRect();
          return box.width >= 44 && box.height >= 44 && box.left >= details.right
            && Math.abs((box.top + box.height / 2) - (details.top + details.height / 2)) < 2;
        })).toBe(true);
        const fallback = cards.nth(1).getByRole("link", { name: "Open in Plex", exact: true });
        await expect(fallback).toHaveAttribute("href", plex.url);
        await expect(fallback).toHaveAttribute("target", "_blank");
        await expect(cards.last().locator(".service-icon-link")).toHaveCount(0);
        if (type === "track") await expect(cards.last().locator(".recording-status")).toHaveText("In Plex");
        if (mobile) {
          await page.route("https://listen.plex.tv/**", route => route.fulfill({ body: "Album" }));
          await link.tap();
          await expect(page).toHaveURL(plex.plexampUrl);
        } else {
          await expect(link).toHaveAttribute("target", "_blank");
          await expect(link).toHaveAttribute("rel", "noreferrer");
        }
      });
    }
  });
}

test("a request that finds a Plex copy moves focus to its album link", async ({ page }) => {
  const results = [{ ...track, recordingState: { status: "not_requested" } }];
  await page.route("**/api/search?*", route => route.fulfill({ json: { type: "track", results } }));
  await page.route("**/api/music/recording/take-1/request", route =>
    route.fulfill({ json: { ...track.recordingState, plex } }));
  await page.goto("/");
  await page.selectOption("#search-type", "track");
  await page.fill("#search-input", track.matchedTrack);
  await page.locator("#search-submit").click();
  await page.locator("#results .request").press("Enter");
  const link = page.locator("#results").getByRole("link", { name: "Open in Plex" });
  await expect(link).toHaveAttribute("href", plex.url);
  await expect(link).toBeFocused();
});
