import { expect, test } from "@playwright/test";

const album = {
  id: 8, kind: "release-group", mbid: "group", name: "Waiting album", created_at: 1770000000,
  artist_name: "Fixture artist", requestStatus: "available", availableInPlex: false,
  progress: {
    stage: "plex", steps: ["requested", "lidarr", "plex", "available"],
    detail: "Lidarr has all the tracks. Plex still needs to scan and match this release.",
    diagnostics: { plex: "No match", library: "Monitored", tracks: "12 of 12 imported" },
  },
};

test.beforeEach(async ({ request }) => { await request.post("/__reset"); });

for (const width of [320, 1440]) {
  test(`listener opens album and artist progress without administrator details at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 950 });
    await page.route("**/api/auth/me", route => route.fulfill({ json: { id: 2, username: "listener", role: "user" } }));
    const artist = {
      id: 5, name: "Fixture artist", kind: "artist", mbid: "artist", created_at: 1770000010,
      progress: { stage: "lidarr", steps: ["requested", "lidarr", "available"], detail: "Lidarr tracks this artist." },
    };
    let reads = 0;
    await page.route("**/api/account/profile?*", route => {
      reads++;
      return route.fulfill({ json: { requests: { artist: [artist], "release-group": [album] } } });
    });
    await page.goto("/listener/requests");
    const open = page.getByRole("button", { name: "Request progress for Waiting album, Waiting for Plex" });
    await expect(open).toHaveAttribute("aria-expanded", "false");
    await open.focus();
    await page.keyboard.press("Enter");
    await expect(open).toBeFocused();
    const panel = page.locator(".request-progress:visible");
    await expect(panel.locator("li")).toHaveText(["Requested", "Added to Lidarr", "Waiting for Plex", "Available"]);
    await expect(panel.locator("[aria-current=step]")).toHaveText("Waiting for Plex");
    await expect(panel).toContainText("Plex still needs to scan");
    await expect(page.locator(".request-progress dl")).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await open.press("Space");
    await expect(panel).toHaveCount(0);
    await page.locator(".request-history-section").first().locator("summary").click();
    await page.getByRole("button", { name: /Request progress for Fixture artist/ }).click();
    await expect(panel.locator("li")).toHaveText(["Requested", "Added to Lidarr", "Available"]);
    expect(reads).toBe(1);
  });
}

test("an admin can inspect the job and next retry for an automation request", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  const item = {
    ...album, id: "automation:2", source: "automation", requestStatus: "queued",
    requester: { id: null, username: "Automation API", userType: "automation" },
    progress: {
      stage: "lidarr", steps: ["requested", "lidarr", "searching", "downloading", "plex", "available"],
      detail: "Melodarr will retry automatically.",
      diagnostics: { plex: "No match", library: "Monitored", command: "Album refresh", attempts: 3, retryAt: 1800000000 },
    },
  };
  await page.route("**/api/admin/requests?*", route => route.fulfill({
    json: { requests: [item], pagination: { page: 1, pageSize: 100, total: 1, totalPages: 1 } },
  }));
  await page.goto("/settings/requests");
  await page.getByRole("button", { name: /Request progress for Waiting album/ }).click();
  const panel = page.locator(".admin-request-item .request-progress");
  await expect(panel.locator("li")).toHaveCount(6);
  await expect(panel.locator("[aria-current=step]")).toHaveText("Added to Lidarr");
  await expect(panel).toContainText("retry automatically");
  const info = panel.locator("dl");
  await expect(info).toContainText("Album refresh");
  await expect(info).toContainText("Attempts3");
  await expect(info).toContainText("Next retry");
  await expect(info).not.toContainText("Invalid Date");
});
