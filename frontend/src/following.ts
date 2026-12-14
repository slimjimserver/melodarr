import type { FollowedRelease } from "./discovery/catalog";
import type { DiscoverySession } from "./discovery/client";

type Artist = { id: string; name: string; status: "ready" | "pending" | "retrying" };
type Page<T> = { items: T[]; page: number; limit: number; total: number; hasMore: boolean };
type Releases = Page<FollowedRelease> & { followedCount: number; pendingCount: number; retryingCount: number };
type Feed = "recent" | "upcoming" | "artists";

const routes: Record<Feed, string> = {
  recent: "/api/me/new-releases",
  upcoming: "/api/me/upcoming-releases",
  artists: "/api/me/followed-artists",
};

export function createFollowing(session: DiscoverySession, options: {
  releaseCard: (release: FollowedRelease) => HTMLElement;
  artistLink: (artist: Artist) => HTMLAnchorElement;
  findArtists: () => void;
}) {
  const root = document.querySelector<HTMLElement>("#following")!;
  root.innerHTML = `
    <a class="following-back" href="/">← Discover</a>
    <div class="following-heading">
      <h1>Following</h1>
      <button type="button" class="outline following-find">Find artists</button>
    </div>
    <div class="following-tabs" role="group" aria-label="Browse follows">
      <button type="button" data-feed="recent">New releases</button>
      <button type="button" data-feed="upcoming">Upcoming</button>
      <button type="button" data-feed="artists">Artists</button>
    </div>
    <form class="following-filters" role="search" aria-label="Filter follows">
      <input type="search" autocomplete="off" maxlength="200" />
      <select aria-label="Release type">
        <option value="">All types</option>
        <option value="Album">Albums</option>
        <option value="EP">EPs</option>
        <option value="Single">Singles</option>
      </select>
    </form>
    <p class="following-summary" role="status" tabindex="-1"></p>
    <button type="button" class="following-retry outline" hidden>Try again</button>
    <div class="following-results"></div>
    <nav class="following-pages" aria-label="Following pages" hidden>
      <button type="button" class="outline following-previous">Previous</button>
      <span></span>
      <button type="button" class="outline following-next">Next</button>
    </nav>`;
  const tabs = root.querySelectorAll<HTMLButtonElement>("[data-feed]");
  const form = root.querySelector("form")!;
  const search = form.querySelector("input")!;
  const kind = form.querySelector("select")!;
  const summary = root.querySelector<HTMLElement>(".following-summary")!;
  const retry = root.querySelector<HTMLButtonElement>(".following-retry")!;
  const results = root.querySelector<HTMLElement>(".following-results")!;
  const pages = root.querySelector("nav")!;
  const previous = pages.querySelector<HTMLButtonElement>(".following-previous")!;
  const next = pages.querySelector<HTMLButtonElement>(".following-next")!;
  let feed: Feed = "recent";
  let page = 1;
  let active = false;
  let controller: AbortController | undefined;
  let debounce: ReturnType<typeof setTimeout> | undefined;

  function cancel() {
    clearTimeout(debounce);
    controller?.abort();
    controller = undefined;
    results.removeAttribute("aria-busy");
  }

  function configure() {
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.feed === feed));
    kind.hidden = feed === "artists";
    search.placeholder = kind.hidden ? "Filter by artist" : "Filter by artist or title";
    search.setAttribute("aria-label", search.placeholder);
  }

  function reset() {
    cancel();
    active = false;
    feed = "recent";
    page = 1;
    form.reset();
    configure();
    summary.textContent = "";
    results.replaceChildren();
    retry.hidden = pages.hidden = true;
  }

  function artistRow(artist: Artist) {
    const row = document.createElement("li");
    row.append(options.artistLink(artist));
    if (artist.status !== "ready") {
      const state = document.createElement("small");
      state.textContent = artist.status === "pending" ? "Checking for releases…" : "Catalog check will retry";
      row.append(state);
    }
    return row;
  }

  function describe(data: Releases | Page<Artist>) {
    if (feed !== "artists" && "followedCount" in data && !data.followedCount) {
      return "Follow an artist to see their releases here.";
    }
    if (data.total === 0 && (search.value.trim() || (!kind.hidden && kind.value))) {
      return feed === "artists" ? "No artists match your filter." : "No releases match these filters.";
    }
    if (feed === "artists") {
      return data.total ? `${data.total} ${data.total === 1 ? "artist" : "artists"}` : "You haven’t followed any artists yet.";
    }
    const count = `${data.total} ${data.total === 1 ? "release" : "releases"}`;
    if (feed === "upcoming") return data.total ? `${count} · Soonest first` : "No upcoming releases announced.";
    return data.total ? `${count} in the past 90 days` : "No releases in the past 90 days.";
  }

  async function load(target = 1, focus = false) {
    cancel();
    const user = session.currentUser;
    if (!user || !active) return;
    page = target;
    controller = new AbortController();
    const { signal } = controller;
    const params = new URLSearchParams({ page: String(page), limit: "24" });
    if (!kind.hidden && kind.value) params.set("type", kind.value);
    if (search.value.trim()) params.set("q", search.value.trim());
    retry.hidden = pages.hidden = true;
    results.setAttribute("aria-busy", "true");
    results.replaceChildren();
    summary.textContent = "Loading…";
    try {
      const url = `${routes[feed]}?${params}`;
      const data = feed === "artists"
        ? { ...await session.api<Page<Artist>>(url, { signal }), artists: true as const }
        : { ...await session.api<Releases>(url, { signal }), artists: false as const };
      if (signal.aborted || session.currentUser !== user) return;
      // Unfollowing on a detail page can remove the last page while away.
      const lastPage = Math.max(1, Math.ceil(data.total / data.limit));
      if (page > lastPage) {
        void load(lastPage, focus);
        return;
      }
      summary.textContent = describe(data);
      if (!data.artists) {
        if (data.pendingCount) summary.append(" Checking new follows…");
        if (data.retryingCount) summary.append(" Some catalog checks will retry.");
        const grid = document.createElement("div");
        grid.className = "following-grid followed-release-list";
        grid.append(...data.items.map(options.releaseCard));
        results.replaceChildren(grid);
      } else {
        const list = document.createElement("ul");
        list.className = "following-artists";
        list.append(...data.items.map(artistRow));
        results.replaceChildren(list);
      }
      pages.hidden = lastPage <= 1;
      previous.disabled = page === 1;
      next.disabled = !data.hasMore;
      pages.querySelector("span")!.textContent = `Page ${page} of ${lastPage}`;
      if (focus) summary.focus();
    } catch {
      if (signal.aborted || session.currentUser !== user) return;
      results.replaceChildren();
      summary.textContent = "Your follows couldn’t be loaded.";
      retry.hidden = false;
      if (focus) retry.focus();
    } finally {
      if (!signal.aborted) results.removeAttribute("aria-busy");
    }
  }

  root.querySelector(".following-find")!.addEventListener("click", options.findArtists);
  for (const tab of tabs) {
    tab.addEventListener("click", () => {
      if (feed === tab.dataset.feed) return;
      feed = tab.dataset.feed as Feed;
      configure();
      void load();
    });
  }
  form.addEventListener("submit", event => {
    event.preventDefault();
    void load();
  });
  search.addEventListener("input", () => {
    cancel();
    page = 1;
    pages.hidden = retry.hidden = true;
    debounce = setTimeout(() => void load(), 240);
  });
  kind.addEventListener("change", () => void load());
  retry.addEventListener("click", () => void load(page, true));
  previous.addEventListener("click", () => void load(page - 1, true));
  next.addEventListener("click", () => void load(page + 1, true));
  function onView() {
    const visible = Boolean(session.currentUser && root.classList.contains("active"));
    if (active === visible) return;
    active = visible;
    if (active) void load(page);
    else cancel();
  }

  configure();
  return { onView, reset };
}
