import { expect, test, type Page } from "@playwright/test";

const sections = ["followed", "upcoming", "pending", "recent", "weekly", "requests", "discovery", "charts"];
const albums = (key: string, count = 12) => Array.from({ length: count }, (_, index) => ({
  id: `${key}-${index}`, name: `${key} album ${index + 1}`, artist: "Fixture Artist",
  type: "Album", date: "2026-12-01", kind: "release-group", availability: "missing",
  coverArt: "/icons/melodarr.svg", recentRelease: true, chartRank: index + 1,
}));

async function fixture(page: Page, count = 12) {
  await page.route("**/api/me/discover", route => route.fulfill({ json: {
    layout: { order: sections, hidden: [] },
    pending: albums("pending", count).map(item => ({ ...item, availability: "requested" })),
    recent: albums("recent", count).map(item => ({ ...item, addedAt: 1797000000, plexUrl: "https://app.plex.tv/album" })),
  } }));
  await page.route("**/api/me/new-releases?*", route => route.fulfill({ json: {
    items: albums("followed", count), total: count, followedCount: 1, page: 1, hasMore: false,
  } }));
  await page.route("**/api/me/upcoming-releases?*", route => route.fulfill({ json: {
    items: albums("upcoming", count).map(item => ({ ...item, date: "2030-01-01", availability: "upcoming" })),
  } }));
  await page.route("**/api/discover/albums-of-the-week", route => route.fulfill({ json: { items: albums("weekly", count) } }));
  await page.route("**/api/discover", route => route.fulfill({ json: {
    sections: [
      { id: "requests", title: "Similar to artists you follow", items: albums("requests", count) },
      { id: "discovery", title: "Try something new", items: albums("discovery", count) },
    ],
    popularChart: { status: "ok" }, popularAlbums: albums("charts", count),
  } }));
  await page.goto("/");
}

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

test.use({ viewport: { width: 1280, height: 800 }, launchOptions: { ignoreDefaultArgs: ["--hide-scrollbars"] } });
test.describe("desktop Discover scrollbars", () => {
  for (const theme of ["midnight", "warm"]) {
    test(`every overflowing shelf has a visible draggable scrollbar in ${theme}`, async ({ page }) => {
      await page.addInitScript(theme => localStorage.setItem("melodarr-theme", theme), theme);
      await page.emulateMedia({ reducedMotion: "reduce" });
      await fixture(page);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      for (const section of sections) {
        const shelf = page.locator(`[data-section="${section}"] .recommendation-carousel`);
        await expect(shelf.locator("article")).toHaveCount(12);
        await shelf.scrollIntoViewIfNeeded();
        const geometry = await shelf.evaluate(el => {
          const thumb = getComputedStyle(el, "::-webkit-scrollbar-thumb");
          const track = getComputedStyle(el, "::-webkit-scrollbar-track");
          const rect = el.getBoundingClientRect();
          return {
            width: el.clientWidth, scrollWidth: el.scrollWidth, barHeight: el.offsetHeight - el.clientHeight,
            barStyle: getComputedStyle(el).scrollbarColor,
            thumbColor: thumb.backgroundColor, trackColor: track.backgroundColor,
            left: rect.left, bottom: rect.bottom,
          };
        });
        expect(geometry.scrollWidth, section).toBeGreaterThan(geometry.width);
        expect(geometry.barStyle, section).toBe("auto");
        expect(geometry.barHeight, section).toBeGreaterThanOrEqual(10);
        expect(geometry.thumbColor, section).not.toBe(geometry.trackColor);
        expect(geometry.trackColor, section).not.toBe("rgba(0, 0, 0, 0)");
        const thumbWidth = geometry.width * geometry.width / geometry.scrollWidth;
        const x = geometry.left + thumbWidth / 2;
        const y = geometry.bottom - geometry.barHeight / 2;
        await page.mouse.move(x, y);
        await page.mouse.down();
        await page.mouse.move(x + Math.min(180, (geometry.width - thumbWidth) / 2), y, { steps: 8 });
        await page.mouse.up();
        await expect.poll(() => shelf.evaluate(el => el.scrollLeft), { message: section }).toBeGreaterThan(10);
      }
    });
  }

  test("short shelves do not display a scrollbar", async ({ page }) => {
    await fixture(page, 1);
    for (const section of sections) {
      const shelf = page.locator(`[data-section="${section}"] .recommendation-carousel`);
      await expect(shelf.locator("article")).toHaveCount(1);
      await shelf.scrollIntoViewIfNeeded();
      expect(await shelf.evaluate(el => el.scrollWidth - el.clientWidth), section).toBeLessThanOrEqual(1);
      expect(await shelf.evaluate(el => el.offsetHeight - el.clientHeight), section).toBe(0);
    }
  });
});

test("rapid desktop scrollbar reversals follow the thumb without snapping after release", async ({ page }) => {
  await fixture(page, 48);
  for (const section of sections) {
    const shelf = page.locator(`[data-section="${section}"] .recommendation-carousel`);
    await expect(shelf.locator("article")).toHaveCount(48);
    await shelf.scrollIntoViewIfNeeded();
    const geometry = await shelf.evaluate(el => {
      const bounds = el.getBoundingClientRect();
      const thumb = el.clientWidth * el.clientWidth / el.scrollWidth;
      return {
        start: bounds.left + thumb / 2,
        y: bounds.bottom - (el.offsetHeight - el.clientHeight) / 2,
        travel: el.clientWidth - thumb,
        end: el.scrollWidth - el.clientWidth,
        snap: getComputedStyle(el).scrollSnapType,
        behavior: getComputedStyle(el).scrollBehavior,
      };
    });
    expect(geometry.travel, section).toBeGreaterThan(0);
    await page.mouse.move(geometry.start, geometry.y);
    await page.mouse.down();
    try {
      for (const fraction of [.85, .12, .9, .21, .75, .33]) {
        await page.mouse.move(geometry.start + geometry.travel * fraction, geometry.y, { steps: 2 });
        // Native scrollbars must follow the held pointer rather than animating toward
        // a previously snapped album. The tolerance covers integer scrollbar geometry.
        await expect.poll(async () => Math.abs(await shelf.evaluate(el => el.scrollLeft) - geometry.end * fraction), {
          message: section + " at " + fraction,
        }).toBeLessThan(geometry.end * .022 + 8);
      }
    } finally {
      await page.mouse.up();
    }
    const releasedAt = await shelf.evaluate(el => el.scrollLeft);
    // Allow any post-release smooth/snap animation to finish.
    await page.waitForTimeout(350);
    expect(Math.abs(await shelf.evaluate(el => el.scrollLeft) - releasedAt), section).toBeLessThanOrEqual(2);
    expect(geometry.snap, section).toBe("none");
    expect(geometry.behavior, section).toBe("auto");
  }
});

test("carousel controls coalesce a burst of scroll events into one frame of layout reads", async ({ page }) => {
  await fixture(page, 48);
  for (const section of ["followed", "weekly", "charts"]) {
    const shelf = page.locator(`[data-section="${section}"] .recommendation-carousel`);
    await expect(shelf.locator("article")).toHaveCount(48);
    await shelf.scrollIntoViewIfNeeded();
    const reads = await shelf.evaluate(async el => {
      const native = Object.getOwnPropertyDescriptor(Element.prototype, "scrollWidth")!.get!;
      let geometryReads = 0;
      Object.defineProperty(el, "scrollWidth", {
        configurable: true, get() { geometryReads++; return native.call(this); },
      });
      try {
        for (let i = 0; i < 60; i++) el.dispatchEvent(new Event("scroll"));
        await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
        return geometryReads;
      } finally {
        Reflect.deleteProperty(el, "scrollWidth");
      }
    });
    expect(reads, section).toBeLessThanOrEqual(3);
  }
});
