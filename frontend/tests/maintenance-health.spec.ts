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
      { id: "followed-releases", name: "Followed Artist Releases", artists: 12, queued: 2 },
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

test("the anime job shows a live artist queue without starting requests or another worker", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.clock.install();
  const unexpected: string[] = [];
  page.on("request", request => {
    if (/\/api\/(anime\/|request\/|music\/artist\/|settings\/jobs\/)/.test(request.url())) unexpected.push(request.url());
  });
  let artists = [
    { mbid: "aina", name: "AiNA THE END", state: "matching", pendingThemes: 5 },
    { mbid: "ali", name: "ALI", state: "queued", pendingThemes: 1 },
    { mbid: "guest", name: "Guest", state: "retrying", pendingThemes: 0, retryAt: 1_800_000_120 },
  ];
  await page.route(statusPath, route => {
    const data = status();
    const worker = {
      id: "anime-artists", name: "Anime theme matching", artists,
      running: artists.some(artist => artist.state === "matching"), queued: artists.length,
    };
    return route.fulfill({ json: { ...data, health: { ...data.health, workers: [...data.health.workers, worker] } } });
  });
  await page.goto("/settings/jobs");
  await page.locator(".health-workers summary").click();
  const job = page.locator("#health-workers tr").filter({ hasText: "Anime theme matching" });
  await expect(job).toContainText("3 artists");
  await expect(job).toContainText("Running");
  await expect(page.locator("#health-updated")).toContainText("Refreshes every 10 seconds");
  const main = page.locator("#jobs-table");
  const followed = main.locator("tr").filter({ hasText: "Followed Artist Releases" });
  await expect(followed).toContainText("2 queued");
  await expect(main.getByRole("button", { name: "Run now" })).toHaveCount(3);
  await expect(main.getByRole("button", { name: "View queue" })).toHaveCount(0);
  await expect(page.locator("#cache-table")).toContainText("Artwork Files");
  await expect(page.locator("#jobs-table")).not.toContainText("Anime theme matching");
  await expect(job.getByRole("button", { name: "Run now" })).toHaveCount(0);
  await job.getByRole("button", { name: "View queue" }).click();
  const queue = page.getByRole("region", { name: "Anime theme queue" });
  await expect(queue.getByRole("link")).toHaveText(["AiNA THE END", "ALI", "Guest"]);
  await expect(queue.getByRole("link", { name: "AiNA THE END" })).toHaveAttribute("href", "/artists/aina");
  await expect(queue).toContainText("Matching themes… 5 remaining");
  await expect(queue).toContainText("1 theme queued");
  await expect(queue).toContainText("Retry in");
  await page.locator(".health-workers summary").click();
  await expect(queue).not.toBeVisible();
  await page.locator(".health-workers summary").click();
  await expect(queue).toBeVisible();
  await job.getByRole("button", { name: "Hide queue" }).focus();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  artists = [artists[1]];
  await page.clock.fastForward(10_000);
  await expect(job).toContainText("1 check queued");
  await expect(queue.getByRole("link")).toHaveText(["ALI"]);
  await expect(job.getByRole("button", { name: "Hide queue" })).toBeFocused();
  artists = [];
  await page.clock.fastForward(10_000);
  await expect(job).toContainText("Idle");
  await expect(followed.getByRole("button", { name: "Run now" })).toBeEnabled();
  await expect(queue).toContainText("No artists in the queue.");
  await job.getByRole("button", { name: "Hide queue" }).click();
  await expect(queue).not.toBeVisible();
  await page.getByRole("tab", { name: "Services" }).click();
  await expect(page.locator("#anime-match-queue ul")).toBeEmpty();
  expect(unexpected).toEqual([]);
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

test("Lidarr retry details remove only the confirmed queue item on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  const items = [
    { id: 14572, name: "Creep", stage: "Monitor album", lastError: "Lidarr can’t find the queued album.",
      attempts: 12, nextAttemptAt: 1_800_000_060, canRemove: true },
    { id: 20001, name: "Other album", stage: "Refresh album", lastError: "Lidarr timed out.",
      attempts: 2, nextAttemptAt: 1_800_000_120, canRemove: true },
  ];
  const deletes: string[] = [];
  let reads = 0;
  let runs = 0;
  await page.route("**/api/settings/jobs/**/run", route => {
    runs++;
    return route.fulfill({ json: { message: "Job queued." } });
  });
  await page.route(statusPath, route => route.fulfill({ json: {
    ...status(), jobs: [...status().jobs, { id: "lidarr-followups", name: "Lidarr Search Follow-Ups", retrying: items.length }],
  } }));
  await page.route(statusPath + "/lidarr-followups", route => {
    reads++;
    expect(route.request().method()).toBe("GET");
    return route.fulfill({ json: { items, total: items.length } });
  });
  await page.route(statusPath + "/lidarr-followups/*", async route => {
    const request = route.request();
    expect(request.method()).toBe("DELETE");
    expect(request.headers()["x-csrf-token"]).toBe("csrf-ada");
    deletes.push(new URL(request.url()).pathname.split("/").at(-1)!);
    items.shift();
    await route.fulfill({ json: { message: "Follow-up removed." } });
  });
  await page.goto("/settings/jobs");
  await expect(page.locator("#health-workers")).toContainText("1 retrying");
  await page.getByRole("button", { name: "2 retrying", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Lidarr Search Follow-Ups" });
  await expect(dialog).toBeVisible();
  for (const value of ["Creep", "Monitor album", "Lidarr can’t find the queued album.", "Retry attempts", "12", "Next retry"]) {
    await expect(dialog).toContainText(value);
  }
  const trigger = dialog.getByRole("button", { name: "Remove from queue: Creep" });
  await trigger.click();
  await expect(dialog).toContainText("Your request history and Plex library stay unchanged.");
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(trigger).toBeFocused();
  expect(deletes).toEqual([]);
  await trigger.click();
  await dialog.getByRole("button", { name: "Remove from queue", exact: true }).click();
  await expect(dialog.getByRole("status")).toHaveText("Follow-up removed.");
  await expect(dialog).not.toContainText("Creep");
  await expect(dialog).toContainText("Other album");
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.locator("#jobs-table").getByRole("button", { name: "1 retrying", exact: true })).toBeFocused();
  await expect(page.locator("#jobs-table")).toContainText("Lidarr Library Scan");
  await expect(page.locator("#health-workers")).toContainText("1 retrying");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(deletes).toEqual(["14572"]);
  expect(reads).toBe(2);
  expect(runs).toBe(0);
});

test("a retry that became busy refreshes details without removing the item", async ({ page }) => {
  let attempts = 0;
  await page.route(statusPath, route => route.fulfill({ json: {
    ...status(), jobs: [{ id: "lidarr-followups", name: "Lidarr Search Follow-Ups", retrying: 1 }],
  } }));
  await page.route(statusPath + "/lidarr-followups", route => route.fulfill({ json: {
    items: [{ id: 14572, name: "Creep", stage: "Monitor album", lastError: "Lidarr is unavailable.",
      attempts: 4, nextAttemptAt: 1_800_000_060, canRemove: attempts === 0 }], total: 1,
  } }));
  await page.route(statusPath + "/lidarr-followups/14572", route => {
    attempts++;
    return route.fulfill({ status: 409, json: { error: "The follow-up is processing. Try again after it retries." } });
  });
  await page.goto("/settings/jobs");
  await page.locator("#jobs-table").getByRole("button", { name: "1 retrying", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Lidarr Search Follow-Ups" });
  await dialog.getByRole("button", { name: "Remove from queue: Creep" }).click();
  await dialog.getByRole("button", { name: "Remove from queue", exact: true }).click();
  await expect(dialog.getByRole("alert")).toHaveText("The follow-up is processing. Try again after it retries.");
  await expect(dialog.getByRole("button", { name: "Retry in progress: Creep" })).toBeDisabled();
  expect(attempts).toBe(1);
});

test("a follow-up already removed elsewhere clears the stale retry count", async ({ page }) => {
  let exists = true;
  await page.route(statusPath, route => route.fulfill({ json: {
    ...status(), jobs: [{ id: "lidarr-followups", name: "Lidarr Search Follow-Ups", retrying: Number(exists) }],
  } }));
  await page.route(statusPath + "/lidarr-followups", route => route.fulfill({ json: {
    items: exists ? [{ id: 14572, name: "Creep", stage: "Monitor album",
      lastError: "Lidarr cannot find the album.", attempts: 4, nextAttemptAt: 1_800_000_060, canRemove: true }] : [],
    total: Number(exists),
  } }));
  await page.route(statusPath + "/lidarr-followups/14572", route => {
    exists = false;
    return route.fulfill({ status: 404, json: { error: "Lidarr follow-up not found." } });
  });
  await page.goto("/settings/jobs");
  const job = page.locator("#jobs-table");
  await job.getByRole("button", { name: "1 retrying", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Lidarr Search Follow-Ups" });
  await dialog.getByRole("button", { name: "Remove from queue: Creep" }).click();
  await dialog.getByRole("button", { name: "Remove from queue", exact: true }).click();
  await expect(dialog.getByRole("alert")).toHaveText("Lidarr follow-up not found.");
  await expect(dialog.getByRole("status")).toHaveText("No Lidarr follow-ups are retrying.");
  await expect(job).toContainText("Idle");
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.getByRole("tab", { name: "Jobs & Cache" })).toBeFocused();
});
