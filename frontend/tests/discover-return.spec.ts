import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

for (const browserBack of [true, false]) {
  test(`${browserBack ? "Browser Back" : "Back to search"} restores the exact track after a nested detail visit`, async ({ page }) => {
    await page.setViewportSize({ width: browserBack ? 1280 : 375, height: 800 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    // Different tracks can all lead to the same album. An href alone isn't unique.
    const tracks = Array.from({ length: 34 }, (_, index) => ({
      id: "fixture-album", name: "Fixture Album", matchedTrack: `Track ${index + 1}`,
    }));
    await page.route("**/api/search?*", route => route.fulfill({ json: { type: "track", results: tracks } }));
    await page.goto("/");
    await expect(page.locator("#customize-discover")).toBeEnabled();
    await page.selectOption("#search-type", "track");
    await page.fill("#search-input", "Fixture tracks");
    await page.press("#search-input", "Enter");
    await page.locator("#results .search-show-more").click();
    const results = page.locator("#results a.card-open");
    const origin = results.nth(28);
    await origin.evaluate(link => {
      link.scrollIntoView({ block: "center" });
      // Chromium can adjust the scroll again while Playwright brings the link
      // into view. Capture the actual departure position before the app navigates.
      link.addEventListener("click", () => {
        link.setAttribute("data-scroll-at-open", String(window.scrollY));
      }, { capture: true, once: true });
    });
    if (browserBack) await origin.press("Enter");
    else await origin.click();
    const scroll = Number(await origin.getAttribute("data-scroll-at-open"));
    expect(scroll).toBeGreaterThan(400);
    await expect(page).toHaveURL("/albums/fixture-album");
    await page.locator("#detail-results .card-open").click();
    await expect(page).toHaveURL("/releases/fixture-release");
    const back = async () => {
      if (browserBack) await page.goBack();
      else await page.locator("#back-to-search").click();
    };
    await back();
    await expect(page).toHaveURL("/albums/fixture-album");
    await back();
    await expect(page).toHaveURL("/");
    await expect(page.locator("#search-input")).toHaveValue("Fixture tracks");
    await expect(results).toHaveCount(34);
    await expect(origin).toBeFocused();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(scroll);
    await page.keyboard.press("Tab");
    await expect(results.nth(29)).toBeFocused();
  });
}

test("the artist name and Request action have separate space at 320px", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await page.route("**/api/search?*", route => route.fulfill({ json: {
    type: "artist", results: [{ id: "fixture-artist", name: "BROCKHAMPTON", type: "Group" }],
  } }));
  await page.goto("/");
  await expect(page.locator("#customize-discover")).toBeEnabled();
  await page.fill("#search-input", "BROCKHAMPTON");
  await page.press("#search-input", "Enter");
  const request = page.getByRole("button", { name: "Request BROCKHAMPTON" });
  await expect(request).toBeInViewport();
  const name = page.locator("#results h2");
  await expect(name).toHaveText("BROCKHAMPTON");
  for (const wide of [false, true]) {
    if (wide) await page.addStyleTag({ content: 'body { font-family: Verdana, "DejaVu Sans", sans-serif; }' });
    const text = await name.evaluate(element => {
      const range = document.createRange();
      range.selectNodeContents(element);
      return { right: range.getBoundingClientRect().right, lines: range.getClientRects().length };
    });
    expect(text.lines).toBe(1);
    expect(text.right).toBeLessThan(await request.evaluate(button => button.getBoundingClientRect().left));
  }
});

test("clearing a pending search ends the busy state immediately", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/search?*", async route => {
    await gate;
    await route.fulfill({ json: { type: "artist", results: [] } });
  });
  await page.goto("/");
  await expect(page.locator("#customize-discover")).toBeEnabled();
  const input = page.locator("#search-input");
  const results = page.locator("#results");
  await input.fill("Night Train");
  await input.press("Enter");
  await expect(results).toHaveAttribute("aria-busy", "true");
  await input.clear();
  release();
  await expect(results).not.toHaveAttribute("aria-busy");
  await expect(results).toBeEmpty();
  await expect(page.locator("#search-message")).toBeEmpty();
  await expect(page.locator("#search-submit")).toBeDisabled();
});
