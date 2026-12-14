import { expect, test } from "@playwright/test";

const statusPath = "**/api/settings/maintenance";

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

function status() {
  const now = 1_800_000_000;
  return {
    jobs: [
      { id: "plex-full", name: "Plex Full Library Scan", schedule: "Every 12 hours", lastSuccessfulAt: now - 500 },
      { id: "lidarr-library", name: "Lidarr Library Scan", failed: true, retryAt: now + 60, lastSuccessfulAt: now - 700 },
    ],
    metadataDatabaseBytes: 1024 * 1024,
    caches: [{ id: "artwork", name: "Artwork Files", entries: 20, expired: 0, valueBytes: 4096 }],
    health: {
      observedAt: now, configured: { plex: true, lidarr: true },
      databaseBytes: 1024 * 1024 * 12, artworkBytes: 4096, artworkLimitBytes: 1024 * 1024 * 8,
      workers: [{ id: "notifications", name: "Notification delivery", retrying: 1, retryAt: now + 5 }],
      providers: [
        { name: "MusicBrainz", status: 200, lastCheckedAt: now, lastMs: 187, averageMs: 205, samples: 6, failures: 1 },
        { name: "Plex", status: null, lastCheckedAt: null, lastMs: null, averageMs: null, samples: 0, failures: 0 },
      ],
      deliveries: [
        { channel: "email", kind: "request", status: "sent", attempts: 1, updatedAt: now - 10 },
        { channel: "web-push", kind: "availability", status: "pending", attempts: 2, updatedAt: now, retryAt: now + 5 },
      ],
    },
  };
}

test("health combines sync, job retries, timings, notifications and cache sizes on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.clock.install();
  await page.route(statusPath, route => route.fulfill({ json: status() }));
  await page.goto("/settings/jobs");
  const overview = page.locator("#health-overview");
  await expect(overview).toContainText("Synced");
  await expect(overview).toContainText("Scan failed");
  await expect(overview).toContainText("12 MB database");
  await expect(overview).toContainText("4.0 KB of 8.0 MB artwork");
  await expect(overview).toContainText("2 need attention");
  await expect(page.locator("#jobs-table")).toContainText("Failed");
  await expect(page.locator("#jobs-table")).toContainText("Retry in");
  await page.locator(".health-workers summary").click();
  await expect(page.locator("#health-workers")).toContainText("1 retrying");
  await expect(page.locator("#health-providers")).toContainText("187 ms");
  await expect(page.locator("#health-providers")).toContainText("No requests");
  await expect(page.locator("#health-deliveries")).toContainText("Email");
  await expect(page.locator("#health-deliveries")).toContainText("Sent");
  await expect(page.locator("#health-deliveries")).toContainText("Retry in");
  await page.clock.fastForward(6_000);
  await expect(page.locator("#health-workers")).toContainText("Retry due");
  await expect(page.locator("#health-deliveries")).toContainText("Retry due");
  await expect(page.locator("#cache-table")).toContainText("Flush cache");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("the Jobs page keeps manual actions and clears diagnostics on navigation", async ({ page }) => {
  let reads = 0;
  await page.route(statusPath, route => {
    reads++;
    return route.fulfill({ json: status() });
  });
  await page.route("**/api/settings/jobs/plex-full/run", async route => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-ada");
    await route.fulfill({ json: { message: "Scan queued." } });
  });
  await page.goto("/settings/jobs");
  const action = page.locator("#jobs-table tr").filter({ hasText: "Plex Full Library Scan" }).getByRole("button");
  await action.click();
  await expect(page.locator("#maintenance-message")).toHaveText("Scan queued.");
  await expect.poll(() => reads).toBeGreaterThan(1);
  await page.getByRole("tab", { name: "Services" }).click();
  await expect(page.locator("#health-providers")).toBeEmpty();
  await expect(page.locator("#health-deliveries")).toBeEmpty();
  await expect(page.locator("#jobs-table")).toBeEmpty();
});

test("standard users cannot load maintenance diagnostics directly", async ({ page }) => {
  let attempts = 0;
  await page.route("**/api/auth/me", route => route.fulfill({ json: { username: "other", role: "user" } }));
  await page.route(statusPath, route => {
    attempts++;
    return route.fulfill({ json: status() });
  });
  await page.goto("/settings/jobs");
  await expect(page).toHaveURL("/");
  await expect(page.locator("#health-overview")).toBeEmpty();
  expect(attempts).toBe(0);
});
