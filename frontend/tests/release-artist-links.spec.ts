import { expect, test } from "@playwright/test";

const group = {
  id: "1e63494b-40cc-4844-bd82-f422a488fabc", title: "Fire Away (Frost Children remix)",
  type: "Single", date: "2026-08-19", releases: [],
};
const credits = [
  { id: "11111111-1111-4111-8111-111111111111", name: "Madeon" },
  { id: "22222222-2222-4222-8222-222222222222", name: "Slayyyter" },
  { id: "33333333-3333-4333-8333-333333333333", name: "Frost Children" },
];
const display = credits.map(credit => credit.name).join(" · ");
const endpoint = new RegExp(`/api/music/release-group/${group.id}(?:\\?.*)?$`);
test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

test.beforeEach(async ({ request }) => {
  await request.post("/__reset");
  await request.post("/api/auth/login", { data: { username: "ada" } });
});

test("each release credit opens its own discography after MusicBrainz enriches the album", async ({ page }) => {
  for (const artist of credits) {
    await page.route(new RegExp(`/api/music/artist/${artist.id}(?:\\?.*)?$`), route => route.fulfill({
      json: { ...artist, sections: { Single: [group] } },
    }));
  }
  let finish!: () => void;
  const enrichment = new Promise<void>(resolve => { finish = resolve; });
  await page.route(endpoint, async route => {
    const query = new URL(route.request().url()).searchParams;
    if (query.has("prefetch")) return route.fulfill({ status: 204 });
    if (query.has("complete")) {
      await enrichment;
      return route.fulfill({ json: { ...group, artist: display, artistId: credits[0].id, artistCredits: credits } });
    }
    return route.fulfill({ json: {
      ...group, provisional: true, artist: credits[0].name, artistId: credits[0].id, artistCredits: [credits[0]],
    } });
  });

  const origin = credits[2];
  await page.goto(`/artists/${origin.id}`);
  await page.getByRole("link", { name: `Open details for ${group.title}`, exact: true }).tap();
  const subtitle = page.locator("#detail-subtitle");
  const links = subtitle.getByRole("link");
  await expect(links).toHaveText([credits[0].name]);
  await expect(links).toHaveAttribute("href", `/artists/${credits[0].id}`);
  await expect(page.locator("#detail-message")).toContainText("Loading MusicBrainz releases");
  finish();
  await expect(links).toHaveText(credits.map(credit => credit.name));
  await expect(page.locator("#detail-message")).toBeEmpty();
  await expect(page.locator("#detail-message")).toBeHidden();
  await expect(subtitle).toHaveText(`${display} · Single · 2026-08-19`);
  for (const artist of credits) {
    const link = subtitle.getByRole("link", { name: artist.name, exact: true });
    await expect(link).toHaveAttribute("href", `/artists/${artist.id}`);
    await link.tap();
    await expect(page).toHaveURL(`/artists/${artist.id}`);
    await expect(page.locator("#detail-title")).toHaveText(artist.name);
    await page.getByRole("button", { name: /Back to album/ }).tap();
    await expect(page).toHaveURL(`/albums/${group.id}`);
  }
  await page.getByRole("button", { name: /Back to artist/ }).tap();
  await expect(page.locator("#detail-title")).toHaveText(origin.name);
});

test("unresolved artists remain readable and credit names are never split", async ({ page }) => {
  const artist = { ...credits[0], name: "One · Act" };
  await page.route(endpoint, route => route.fulfill({ json: {
    ...group, artist: "One · Act · Unmatched", artistId: artist.id,
    artistCredits: [artist, { id: "", name: "Unmatched" }],
  } }));
  await page.goto(`/albums/${group.id}`);
  const subtitle = page.locator("#detail-subtitle");
  await expect(subtitle).toHaveText("One · Act · Unmatched · Single · 2026-08-19");
  await expect(subtitle.getByRole("link")).toHaveText([artist.name]);
  await expect(subtitle.getByRole("link")).toHaveAttribute("href", `/artists/${artist.id}`);
});

test("a legacy flat credit does not send all names to the primary artist", async ({ page }) => {
  await page.route(endpoint, route => route.fulfill({ json: { ...group, artist: display, artistId: credits[0].id } }));
  await page.goto(`/albums/${group.id}`);
  const subtitle = page.locator("#detail-subtitle");
  await expect(subtitle).toHaveText(`${display} · Single · 2026-08-19`);
  await expect(subtitle.getByRole("link")).toHaveCount(0);
});
