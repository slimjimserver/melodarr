import { expect, test, type Page } from "@playwright/test";

const search = "**/api/search?*";
const request = "**/api/music/recording/take-1/request";
const track = {
  id: "album-1", name: "The First Edition", artist: "Various Artists",
  matchedTrack: "Ocean", matchedTrackArtist: "Daylight", recordingMbid: "take-1",
  recordingState: { status: "not_requested" },
};
const secondEdition = { ...track, id: "album-2", name: "The Second Edition" };
const actionName = "Request Ocean by Daylight";

function gate() {
  let release!: () => void;
  const wait = new Promise<void>(resolve => { release = resolve; });
  return { wait, release };
}

async function searchTracks(page: Page) {
  await page.goto("/");
  await page.locator("#search-type").selectOption("track");
  await page.locator("#search-input").fill("Ocean");
  await page.locator("#search-submit").click();
  await expect(page.locator("#results article").first()).toBeVisible();
}

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

test("mobile track actions and statuses stay beside the cover and release details", async ({ page }) => {
  const results = ["not_requested", "ready", "downloading", "waiting_for_plex"].map((status, index) => ({
    ...track, id: "edition-" + index, recordingMbid: "take-" + index,
    matchedTrack: "Ocean in the Morning", name: "The First Edition (Live at the Station)",
    type: "Album", date: "2020-07-26", recordingState: { status, downloadStatus: { progress: 72 } },
  }));
  await page.route(search, route => route.fulfill({ json: { type: "track", results } }));
  await searchTracks(page);
  const actions = page.locator("#results [data-recording] > *");
  await expect(actions).toHaveText(["Request", "In Plex", "Downloading 72%", "Waiting for Plex"]);
  for (const width of [300, 320, 375, 430, 540]) {
    await page.setViewportSize({ width, height: 800 });
    const misplaced = await actions.evaluateAll(elements => elements.filter(action => {
      const card = action.closest("article")!;
      const link = card.querySelector(".card-open")!.getBoundingClientRect();
      const box = action.getBoundingClientRect();
      const centerOffset = (link.top + link.height / 2) - (box.top + box.height / 2);
      return link.right > box.left || box.right > card.getBoundingClientRect().right
        || action.scrollWidth > action.clientWidth || Math.abs(centerOffset) > 2;
    }).map(action => action.textContent));
    expect(misplaced, `Misaligned track actions at ${width}px`).toEqual([]);
  }
});

test("the exact recording stays focused through a failed request and keyboard retry", async ({ page }) => {
  const failure = gate();
  let calls = 0;
  await page.route(search, route => route.fulfill({ json: { type: "track", results: [track, secondEdition] } }));
  await page.route(request, async route => {
    if (++calls === 1) {
      await failure.wait;
      return route.fulfill({ status: 503, json: { error: "Please retry this recording." } });
    }
    return route.fulfill({ status: 202, json: { status: "queued" } });
  });
  await searchTracks(page);
  const list = page.locator("#results");
  const buttons = list.getByRole("button", { name: actionName, exact: true });
  await expect(buttons).toHaveCount(2);
  await buttons.last().focus();
  await page.keyboard.press("Enter");
  await expect(buttons.last()).toBeFocused();
  await expect(buttons.first()).toBeDisabled();
  await expect(buttons.last()).toBeDisabled();
  await page.keyboard.press("Enter");
  await buttons.first().focus();
  await page.keyboard.press("Space");
  await expect(buttons.first()).toBeFocused();
  failure.release();
  await expect(page.getByRole("alert")).toContainText("Please retry this recording.");
  await expect(buttons.first()).toBeFocused();
  await expect(buttons.first()).toBeEnabled();
  await expect(buttons.last()).toBeEnabled();
  expect(calls).toBe(1);
  await buttons.last().focus();
  await page.keyboard.press("Enter");
  await expect(list.locator(".recording-status")).toHaveText(["Queued", "Queued"]);
  await expect(list.locator("article").last().getByRole("link")).toBeFocused();
  expect(calls).toBe(2);
});

test("a late request does not take focus or replace a newer playable result", async ({ page }) => {
  const response = gate();
  await page.route(search, route => {
    const query = new URL(route.request().url()).searchParams.get("q");
    const result = query === "Ocean" ? track : { ...secondEdition, recordingState: { status: "ready" } };
    return route.fulfill({ json: { type: "track", results: [result] } });
  });
  await page.route(request, async route => {
    await response.wait;
    await route.fulfill({ status: 202, json: { status: "queued" } });
  });
  await searchTracks(page);
  const started = page.waitForRequest(request);
  await page.getByRole("button", { name: actionName }).click();
  await started;
  const input = page.locator("#search-input");
  await input.fill("Ocean Daylight");
  await input.press("Enter");
  const badge = page.locator("#results .recording-status");
  await expect(badge).toHaveText("In Plex");
  await input.focus();
  response.release();
  await expect(page.locator("#toasts")).toContainText("Recording requested.");
  await expect(input).toBeFocused();
  await expect(badge).toHaveText("In Plex");
});

test("late catalog expansion and a newly revealed edition keep the accepted status", async ({ page }) => {
  const catalog = gate();
  await page.route(search, async route => {
    if (!new URL(route.request().url()).searchParams.has("musicbrainz")) {
      return route.fulfill({ json: { type: "track", source: "local", results: [track] } });
    }
    await catalog.wait;
    const other = Array.from({ length: 24 }, (_, i) => ({ id: "other-" + i, name: "Other " + i }));
    await route.fulfill({ json: { type: "track", results: [track, ...other, secondEdition] } });
  });
  await page.route(request, route => route.fulfill({ status: 202, json: { status: "queued" } }));
  await searchTracks(page);
  const list = page.locator("#results");
  const started = page.waitForRequest(req => req.url().includes("musicbrainz=1"));
  await page.locator("#search-musicbrainz").click();
  await started;
  await list.getByRole("button", { name: actionName }).click();
  await expect(list.locator(".recording-status")).toHaveText("Queued");
  catalog.release();
  await list.getByRole("button", { name: "Show 1 more" }).click();
  await expect(list.locator(".recording-status")).toHaveText(["Queued", "Queued"]);
  await expect(list.getByRole("button", { name: actionName })).toHaveCount(0);
});

test("sign-out cancels an in-flight request and a new listener can request the same recording", async ({ page }) => {
  const delayed = gate();
  let calls = 0;
  await page.route(search, route => route.fulfill({ json: { type: "track", results: [track] } }));
  await page.route(request, async route => {
    if (++calls === 1) {
      await delayed.wait;
      return route.fulfill({ status: 202, json: { status: "queued" } });
    }
    expect(route.request().headers()["x-csrf-token"]).toBe("csrf-bea");
    return route.fulfill({ json: { status: "ready", available: true } });
  });
  await searchTracks(page);
  const started = page.waitForRequest(request);
  const aborted = page.waitForEvent("requestfailed", item => item.url().includes("/take-1/request"));
  const action = page.getByRole("button", { name: actionName });
  await action.click();
  await started;
  await page.locator("#logout").click();
  await aborted;
  const login = page.locator("#login-form");
  await login.getByLabel("Username").fill("bea");
  await login.getByLabel("Password").fill("fixture-password");
  await login.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.locator("#search-type").selectOption("track");
  await page.locator("#search-input").fill("Ocean");
  await page.locator("#search-submit").click();
  await expect(action).toBeEnabled();
  delayed.release();
  await action.click();
  await expect(page.locator("#results .recording-status")).toHaveText("In Plex");
  expect(calls).toBe(2);
});
