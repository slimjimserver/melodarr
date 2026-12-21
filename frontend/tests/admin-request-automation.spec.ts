import { expect, test, type Page } from "@playwright/test";

const automation = {
  id: "automation:1", source: "automation", kind: "release-group", mbid: "automation-album",
  name: "Popstar", artist_name: "Tinashe", release_type: "Album", release_date: "2026-08-21",
  created_at: 1790949093, availableInPlex: false, requestStatus: "downloading", downloadStatus: { progress: 57 },
  requester: { id: null, username: "Automation API", userType: "automation" },
};
const local = {
  id: 1, source: "user", kind: "artist", mbid: "local-artist", name: "Local Artist",
  created_at: 1790949000, availableInPlex: false,
  requester: { id: 2, username: "Local Listener", localUsername: "local-listener", userType: "local", role: "user" },
};
const plex = {
  id: 2, source: "user", kind: "release-group", mbid: "plex-album", name: "Plex Album",
  created_at: 1790948000, availableInPlex: true, requestStatus: "available", plexUrl: "https://app.plex.tv/album",
  requester: { id: 3, username: "Plex Listener", localUsername: "generated-plex-name", userType: "plex", role: "user", plexUsername: "Plex Listener" },
};

test.beforeEach(async ({ request }) => { await request.post("/__reset"); });

async function adminSession(page: Page) {
  await page.route("**/api/auth/me", route => route.fulfill({ json: { id: 1, username: "ada", role: "admin" } }));
}

async function requestHistory(page: Page, items: (typeof local | typeof automation | typeof plex)[]) {
  const reads: { page: number; query: string; kind: string; status?: string }[] = [];
  await page.route("**/api/admin/requests?*", route => {
    const params = new URL(route.request().url()).searchParams;
    const page = Number(params.get("page"));
    const query = params.get("q") || "";
    const kind = params.get("kind") || "all";
    const status = params.get("status");
    reads.push({ page, query, kind, ...(status ? { status } : {}) });
    const matches = items.filter(item => (kind === "all" || item.kind === kind)
      && (!status || item.availableInPlex === (status === "available"))
      && [item.name, item.requester.username].some(text => text.toLowerCase().includes(query.toLowerCase())));
    return route.fulfill({ json: {
      requests: matches.slice((page - 1) * 100, page * 100),
      pagination: { page, pageSize: 100, total: matches.length, totalPages: Math.ceil(matches.length / 100) },
    } });
  });
  return reads;
}

for (const width of [1440, 390]) {
  test(`automation requester renders and filters without a user link at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    await adminSession(page);
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    await requestHistory(page, [automation, local, plex]);
    await page.goto("/settings/requests");

    const rows = page.locator(".admin-request-item");
    await expect(rows).toHaveCount(3);
    const machine = rows.filter({ has: page.getByRole("link", { name: "Popstar", exact: true }) });
    await expect(machine.locator(".admin-request-requester strong")).toHaveText("Automation API");
    await expect(machine.locator(".admin-request-requester a")).toHaveCount(0);
    await expect(machine.locator(".admin-request-requester small")).toContainText("Automation");
    await expect(machine.locator(".user-avatar")).toHaveAttribute("aria-hidden", "true");
    await expect(machine.locator(".request-lifecycle")).toHaveText("Downloading 57%");
    await expect(machine.locator(".history-title")).toHaveAttribute("href", "/albums/automation-album");
    await expect(page.locator("#admin-requests-total")).toHaveText("3");
    await expect(page.locator("#admin-requests-artists")).toHaveText("1");
    await expect(page.locator("#admin-requests-releases")).toHaveText("2");
    await expect(rows.nth(1).locator(".admin-request-requester a")).toHaveAttribute("href", "/local-listener");
    await expect(rows.nth(2).locator(".admin-request-requester a")).toHaveAttribute("href", "/generated-plex-name");
    await expect(rows.nth(2).locator(".admin-request-plex")).toHaveAttribute("href", "https://app.plex.tv/album");

    const status = page.getByRole("combobox", { name: "Request status" });
    await expect(status.locator("option")).toHaveText(["All", "Requested", "Available"]);
    await page.locator("#admin-select-page").check();
    await status.selectOption("available");
    await expect(rows.locator(".history-title")).toHaveText(["Plex Album"]);
    await expect(page.locator("#admin-requests-total-label")).toHaveText("Matching requests");
    await expect(page.locator("#admin-delete-selected")).toBeDisabled();
    await status.selectOption("requested");
    await expect(rows.locator(".history-title")).toHaveText(["Popstar", "Local Artist"]);
    await status.selectOption("all");
    await expect(rows).toHaveCount(3);

    await page.locator("#admin-requests-search").fill("Automation API");
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("Popstar");
    await page.locator("#admin-requests-type").selectOption("artist");
    await expect(rows).toHaveCount(0);
    await expect(page.locator(".admin-request-empty")).toHaveText("No requests match the current filters.");
    await page.locator("#admin-requests-search").fill("");
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("Local Artist");
    await page.locator("#admin-requests-type").selectOption("all");
    await expect(rows).toHaveCount(3);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    expect(errors).toEqual([]);
    await page.screenshot({ path: testInfo.outputPath("admin-automation.png") });
  });
}

test("combined totals and pagination include automation on later pages", async ({ page }) => {
  await adminSession(page);
  const first = Array.from({ length: 100 }, (_, i) => ({ ...local, id: i + 1, mbid: `user-${i}`, name: `User Artist ${i}` }));
  const reads = await requestHistory(page, [...first, automation]);
  await page.goto("/settings/requests");
  await expect(page.locator(".admin-request-item")).toHaveCount(100);
  await expect(page.locator("#admin-requests-total")).toHaveText("101");
  await page.locator("#admin-requests-next").click();
  await expect(page.locator(".admin-request-item")).toHaveCount(1);
  await expect(page.locator(".admin-request-requester strong")).toHaveText("Automation API");
  await expect(page.locator("#admin-requests-message")).toHaveText("Showing 101–101 of 101 requests.");
  await expect(page.locator("#admin-requests-page")).toHaveText("Page 2 of 2");
  await expect(page.locator("#admin-requests-next")).toBeDisabled();
  await page.locator("#admin-requests-previous").click();
  await expect(page.locator(".admin-request-item")).toHaveCount(100);
  expect(reads.map(read => read.page)).toEqual([1, 2, 1]);

  await page.locator("#admin-requests-search").fill("Automation API");
  await expect(page.locator(".admin-request-requester strong")).toHaveText("Automation API");
  await expect(page.locator("#admin-requests-total-label")).toHaveText("Matching requests");
  await expect(page.locator("#admin-requests-total")).toHaveText("1");
  await expect(page.locator("#admin-requests-pagination")).toBeHidden();
  expect(reads.at(-1)).toEqual({ page: 1, query: "Automation API", kind: "all" });
});

test("filtered pagination retains search, type and status and resets on each change", async ({ page }) => {
  await adminSession(page);
  const artists = Array.from({ length: 102 }, (_, i) => ({
    ...local, id: i + 1, name: `R&B + Soul ${i}`, mbid: `artist-${i}`,
  }));
  const reads = await requestHistory(page, [local, ...artists, { ...plex, name: "R&B + Soul album" }]);
  await page.goto("/settings/requests");
  await expect(page.locator("#admin-requests-total")).toHaveText("104");
  const search = page.locator("#admin-requests-search");
  await search.fill("  R&B + Soul  ");
  await page.locator("#admin-requests-type").selectOption("artist");
  await page.locator("#admin-requests-status").selectOption("requested");
  await expect(page.locator("#admin-requests-total")).toHaveText("102");
  await page.locator("#admin-requests-next").click();
  await expect(page.locator("#admin-requests-message")).toHaveText("Showing 101–102 of 102 matching requests.");
  expect(reads.at(-1)).toEqual({ page: 2, query: "R&B + Soul", kind: "artist", status: "requested" });
  await page.locator("#refresh-admin-requests").click();
  await expect(page.locator(".admin-request-item")).toHaveCount(2);
  expect(reads.at(-1)).toEqual({ page: 2, query: "R&B + Soul", kind: "artist", status: "requested" });
  await page.locator("#admin-requests-status").selectOption("available");
  await expect(page.locator(".admin-request-empty")).toBeVisible();
  expect(reads.at(-1)).toEqual({ page: 1, query: "R&B + Soul", kind: "artist", status: "available" });
  await page.locator("#admin-requests-status").selectOption("all");
  await page.locator("#admin-requests-type").selectOption("release-group");
  await expect(page.locator(".admin-request-item")).toHaveCount(1);
  expect(reads.at(-1)).toEqual({ page: 1, query: "R&B + Soul", kind: "release-group" });
  await page.locator("#admin-requests-type").selectOption("all");
  await expect(page.locator("#admin-requests-total")).toHaveText("103");
  await page.locator("#admin-requests-next").click();
  await expect(page.locator(".admin-request-item")).toHaveCount(3);
  await search.fill("Local Artist");
  await search.press("Enter");
  await expect(page.locator(".admin-request-item")).toHaveCount(1);
  expect(reads.at(-1)).toEqual({ page: 1, query: "Local Artist", kind: "all" });
});

test("superseded searches are cancelled and filters clear on sign-out", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await requestHistory(page, [local, automation]);
  await page.goto("/settings/requests");
  await expect(page.locator("#admin-requests-total")).toHaveText("2");
  const search = page.locator("#admin-requests-search");
  let resume!: () => void;
  const gate = new Promise<void>(resolve => { resume = resolve; });
  await page.route("**/api/admin/requests?*q=slow", async route => {
    await gate;
    await route.fulfill({ json: { requests: [], pagination: { page: 1, pageSize: 100, total: 0, totalPages: 0 } } });
  });
  const slow = page.waitForRequest("**/api/admin/requests?*q=slow");
  await search.fill("slow");
  await slow;
  const cancelled = page.waitForEvent("requestfailed", { predicate: req => req.url().endsWith("q=slow") });
  await search.fill("Automation");
  await page.locator("#admin-requests-type").selectOption("release-group");
  await expect(page.locator("#admin-requests-total")).toHaveText("1");
  resume();
  await cancelled;
  await expect(page.locator(".admin-request-requester strong")).toHaveText("Automation API");
  await page.locator("#admin-requests-status").selectOption("requested");
  await page.locator("#logout").click();
  await expect(page.locator("#login-form")).toBeVisible();
  await expect(search).toHaveValue("");
  await expect(page.locator("#admin-requests-type")).toHaveValue("all");
  await expect(page.locator("#admin-requests-status")).toHaveValue("all");
  await expect(page.locator("#admin-requests-list")).toBeEmpty();
});
