import { expect, test, type Page } from "@playwright/test";

const artists = [
  { id: "first-artist", name: "Night Train", type: "Group" },
  { id: "second-artist", name: "Night Train Orchestra", type: "Group" },
];
const options = {
  rootFolders: [{ path: "/first" }, { path: "/other" }],
  tags: [{ id: 3, label: "Live" }, { id: 8, label: "Jazz" }],
};

test.beforeEach(async ({ page, request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
  await page.route("**/api/search?*", route => route.fulfill({ json: { type: "artist", results: artists } }));
  await page.route("**/api/lidarr/options", route => route.fulfill({ json: options }));
  await page.goto("/");
  await expect(page.locator("#customize-discover")).toBeEnabled();
  await page.locator("#search-input").fill("Night Train");
  await page.locator("#search-input").press("Enter");
  await expect(page.locator("#results .request")).toHaveCount(2);
});

async function openArtist(page: Page, index = 0) {
  await page.locator("#results .request").nth(index).click();
  const dialog = page.getByRole("dialog", { name: "Add to Lidarr " + artists[index].name, exact: true });
  await expect(dialog).toBeVisible();
  return dialog;
}

test("the preview follows the saved defaults and explicit changes", async ({ page }) => {
  await page.route("**/api/lidarr/options", route => route.fulfill({ json: {
    ...options, artistDefaults: { monitor: "missing", searchForMissingAlbums: false },
  } }));
  const dialog = await openArtist(page);
  await expect(dialog).toHaveAccessibleDescription("Lidarr will monitor missing albums. It won’t search for missing albums.");
  await dialog.locator("summary").click();
  const search = dialog.getByLabel("Search for missing albums");
  await search.selectOption("true");
  await expect(dialog).toHaveAccessibleDescription(/It will search for missing albums/);
  await search.selectOption("");
  await expect(dialog).toHaveAccessibleDescription(/It won’t search for missing albums/);
});

test("keyboard focus clears the actions on short and zoomed viewports", async ({ page }) => {
  for (const viewport of [{ width: 640, height: 400 }, { width: 384, height: 512 }]) {
    await page.setViewportSize(viewport);
    const dialog = await openArtist(page);
    await dialog.locator("summary").press("Space");
    for (const [key, id] of [
      ["Tab", "request-root-folder"], ["Tab", "request-search"],
      ["Tab", "request-tag-mode"], ["Shift+Tab", "request-search"],
    ]) {
      await page.keyboard.press(key);
      const field = dialog.locator("#" + id);
      await expect(field).toBeFocused();
      await expect.poll(() => field.evaluate(element => {
        const { left, width, top, bottom } = element.getBoundingClientRect();
        return [top + 2, bottom - 2].every(y => element.contains(document.elementFromPoint(left + width / 2, y)));
      })).toBe(true);
    }
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
});

test("only explicit choices override Lidarr defaults, independent of disclosure state", async ({ page }) => {
  const sent: unknown[] = [];
  await page.route("**/api/request", route => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { message: "Artist added" } });
  });
  const submit = async () => {
    await page.getByRole("button", { name: "Add artist", exact: true }).click();
    await expect(page.locator("#request-dialog")).toBeHidden();
  };

  await openArtist(page);
  await submit();
  const dialog = await openArtist(page);
  await dialog.locator("summary").click();
  await submit();
  await openArtist(page);
  await dialog.locator("summary").click();
  await dialog.getByLabel("Root folder").selectOption("/other");
  await dialog.getByLabel("Search for missing albums").selectOption("false");
  await dialog.getByRole("combobox", { name: "Tags", exact: true }).selectOption("none");
  await dialog.locator("summary").click();
  await submit();

  const second = await openArtist(page, 1);
  await expect(second.locator("details")).not.toHaveAttribute("open");
  await second.locator("summary").click();
  await expect(second.getByLabel("Root folder")).toHaveValue("");
  await expect(second.getByLabel("Search for missing albums")).toHaveValue("");
  await expect(second.getByRole("combobox", { name: "Tags", exact: true })).toHaveValue("");
  await second.getByLabel("Search for missing albums").selectOption("true");
  await second.getByRole("combobox", { name: "Tags", exact: true }).selectOption("custom");
  await second.getByLabel("Choose one or more tags").selectOption(["3", "8"]);
  await submit();

  expect(sent).toEqual([
    { mbid: "first-artist" },
    { mbid: "first-artist" },
    { mbid: "first-artist", rootFolderPath: "/other", searchForMissingAlbums: false, tags: [] },
    { mbid: "second-artist", searchForMissingAlbums: true, tags: [3, 8] },
  ]);
});

test("cancel discards edits and restores focus to the request button", async ({ page }) => {
  const dialog = await openArtist(page);
  await dialog.locator("summary").click();
  await dialog.getByLabel("Search for missing albums").selectOption("true");
  await page.keyboard.press("Escape");
  await expect(page.locator("#results .request").first()).toBeFocused();
  const next = await openArtist(page, 1);
  await expect(next.locator("details")).not.toHaveAttribute("open");
  await next.locator("summary").click();
  await expect(next.getByLabel("Search for missing albums")).toHaveValue("");
});

test("double submission sends once and a failure leaves the choices ready for retry", async ({ page }) => {
  const sent: unknown[] = [];
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/request", async route => {
    sent.push(route.request().postDataJSON());
    if (sent.length === 1) {
      await pending;
      return route.fulfill({ status: 503, json: { error: "Lidarr offline" } });
    }
    return route.fulfill({ json: { message: "Artist added" } });
  });
  const dialog = await openArtist(page);
  await dialog.locator("summary").click();
  await dialog.getByLabel("Root folder").selectOption("/other");
  await dialog.getByRole("button", { name: "Add artist" }).dblclick();
  await expect(dialog.getByRole("button", { name: "Adding artist…" })).toBeDisabled();
  await dialog.locator("form").evaluate((form: HTMLFormElement) => form.requestSubmit());
  release();
  await expect(dialog.getByRole("alert")).toHaveText("Lidarr offline");
  await expect(dialog.getByLabel("Root folder")).toHaveValue("/other");
  expect(sent).toEqual([{ mbid: "first-artist", rootFolderPath: "/other" }]);
  await dialog.getByRole("button", { name: "Add artist" }).click();
  await expect(dialog).toBeHidden();
  expect(sent).toEqual([sent[0], sent[0]]);
});

test("an earlier artist's response cannot dismiss the next dialog", async ({ page }) => {
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/request", async route => {
    await pending;
    return route.fulfill({ json: { message: "First artist added" } });
  });
  const first = await openArtist(page);
  const response = page.waitForResponse("**/api/request");
  await first.getByRole("button", { name: "Add artist" }).click();
  await page.keyboard.press("Escape");
  const next = await openArtist(page, 1);
  release();
  await (await response).finished();
  await next.locator("summary").click();
  await expect(next.getByLabel("Root folder")).toBeVisible();
  await expect(page.locator("#toasts")).not.toContainText("First artist added");
});

test("navigating away cancels a delayed options lookup", async ({ page }) => {
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/lidarr/options", async route => {
    await pending;
    return route.fulfill({ json: options });
  });
  const aborted = page.waitForEvent("requestfailed", req => req.url().endsWith("/api/lidarr/options"));
  await page.locator("#results .request").first().click();
  await expect(page.locator("#search-message")).toContainText("Loading Lidarr options");
  await page.locator("#open-following").click();
  release();
  await aborted;
  await expect(page).toHaveURL(/\/discover\/following$/);
  await expect(page.locator("#request-dialog")).toBeHidden();
  await expect(page.locator("#search-message")).not.toContainText("Loading Lidarr options");
});
