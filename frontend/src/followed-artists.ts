import { showToast } from "./ui";
import type { DiscoverySession } from "./discovery/client";
import type { FollowedRelease, MusicAvailability } from "./discovery/catalog";

type Artist = { id: string; name: string };
type FollowedArtist = Artist & { status: "ready" | "pending" | "retrying" };
type Page<T> = { items: T[]; page: number; limit: number; total: number; hasMore: boolean };
type ReleaseFeed = Page<FollowedRelease> & { followedCount: number; pendingCount: number; retryingCount: number };
type ReleaseStatus = MusicAvailability & Pick<FollowedRelease, "availability">;
type AvailabilityBatch = { releaseGroups: Record<string, ReleaseStatus> };
const refreshInterval = 15_000;
const catalogRetryInterval = 300_000;
const availabilityBatchSize = 50;

function button(label: string, action: () => void, className = "outline") {
  const control = document.createElement("button");
  control.type = "button";
  control.className = className;
  control.textContent = label;
  control.addEventListener("click", action);
  return control;
}

function pageControls(data: Page<unknown>, label: string, load: (page: number) => void) {
  const nav = document.createElement("nav");
  nav.className = "followed-pagination";
  nav.setAttribute("aria-label", label);
  if (data.page === 1 && !data.hasMore) return nav;
  const previous = button("Previous", () => load(data.page - 1));
  const next = button("Next", () => load(data.page + 1));
  previous.disabled = data.page === 1;
  next.disabled = !data.hasMore;
  const count = document.createElement("span");
  count.textContent = `Page ${data.page} of ${Math.ceil(data.total / data.limit)}`;
  nav.append(previous, count, next);
  return nav;
}

export function createArtistFollows(sessionContext: DiscoverySession, options: {
  releaseCard: (release: FollowedRelease) => HTMLElement;
  artistLink: (artist: Artist) => HTMLAnchorElement;
  findArtists: () => void;
  changed: () => void;
}) {
  const { api } = sessionContext;
  const panel = document.querySelector<HTMLElement>("#followed-releases")!;
  const title = document.querySelector<HTMLElement>("#followed-releases-title")!;
  const message = document.querySelector<HTMLElement>("#followed-release-message")!;
  const releases = document.querySelector<HTMLElement>("#followed-release-list")!;
  const controls = document.querySelector<HTMLElement>("#followed-release-controls")!;
  const previous = document.querySelector<HTMLButtonElement>("#followed-previous")!;
  const next = document.querySelector<HTMLButtonElement>("#followed-next")!;
  const manage = document.querySelector<HTMLButtonElement>("#manage-follows")!;
  const artists = document.querySelector<HTMLElement>("#followed-artists")!;
  let session = new AbortController();
  let feedVersion = 0, artistVersion = 0;
  let artistPage = 1;
  let feedPages: ReleaseFeed[] = [];
  let feedLoadedAt = 0;
  let loading = false;
  let catalogDue = Infinity;
  let availabilityDue = Infinity;
  let availabilityRequest: AbortController | undefined;
  const requestedIds = new Set<string>();
  let releaseCards = new Map<string, { node: HTMLElement; signature: string }>();
  let poll: ReturnType<typeof setTimeout> | undefined;
  const mutations = new Map<string, Promise<{ following: boolean }>>();
  const artistPath = (id: string) => `/api/me/followed-artists/${encodeURIComponent(id)}`;
  const visible = () => Boolean(sessionContext.currentUser && !document.hidden
    && !panel.parentElement?.hidden && document.querySelector("#discover.active"));

  function stopPolling() {
    clearTimeout(poll);
    availabilityRequest?.abort();
    availabilityRequest = undefined;
  }

  function reset() {
    session.abort();
    session = new AbortController();
    mutations.clear();
    stopPolling();
    feedVersion++;
    artistVersion++;
    feedLoadedAt = 0;
    loading = false;
    catalogDue = availabilityDue = Infinity;
    requestedIds.clear();
    feedPages = [];
    releaseCards.clear();
    artistPage = 1;
    panel.hidden = artists.hidden = manage.hidden = releases.hidden = controls.hidden = true;
    manage.setAttribute("aria-expanded", "false");
    message.replaceChildren();
    releases.replaceChildren();
    releases.removeAttribute("aria-busy");
    artists.replaceChildren();
    artists.removeAttribute("aria-busy");
  }

  function schedulePoll() {
    clearTimeout(poll);
    const due = Math.min(catalogDue, availabilityDue);
    if (!Number.isFinite(due) || !visible() || loading || availabilityRequest) return;
    poll = setTimeout(() => {
      if (!visible()) return;
      if (Date.now() >= catalogDue) void loadFeed();
      else void refreshAvailability();
    }, Math.max(0, due - Date.now()));
  }

  function pendingIds() {
    const ids = new Set<string>();
    for (const page of feedPages) {
      for (const release of page.items) {
        if (release.availability === "queued" || release.availability === "downloading" || requestedIds.has(release.id)) {
          ids.add(release.id);
        }
      }
    }
    return [...ids];
  }

  async function refreshAvailability() {
    const ids = pendingIds();
    const controller = new AbortController();
    availabilityRequest = controller;
    const updates = new Map<string, ReleaseStatus>();
    let catalogChanged = false;
    try {
      for (let index = 0; index < ids.length; index += availabilityBatchSize) {
        const batch = ids.slice(index, index + availabilityBatchSize);
        const params = new URLSearchParams({ followed: "1" });
        for (const id of batch) params.append("releaseGroup", id);
        try {
          const { releaseGroups } = await api<AvailabilityBatch>(
            `/api/music/release-groups/availability?${params}`, { signal: controller.signal },
          );
          if (controller.signal.aborted) return;
          for (const id of batch) {
            // A release may have aged out of the feed or its artist was unfollowed elsewhere.
            if (!releaseGroups[id]) catalogChanged = true;
            else updates.set(id, releaseGroups[id]);
          }
        } catch {
          // Keep existing cards on a transient error and retry only the unsettled IDs.
          if (controller.signal.aborted) return;
        }
      }
      if (catalogChanged) {
        availabilityDue = Infinity;
        void loadFeed();
        return;
      }
      if (updates.size) {
        const items = feedPages.flatMap(page => page.items);
        renderReleases(items, updates);
        for (const id of updates.keys()) requestedIds.delete(id);
      }
    } finally {
      if (controller === availabilityRequest) {
        availabilityRequest = undefined;
        availabilityDue = pendingIds().length ? Date.now() + refreshInterval : Infinity;
        schedulePoll();
      }
    }
  }

  function updateControls() {
    const end = releases.scrollWidth - releases.clientWidth;
    const hasMore = feedPages.at(-1)?.hasMore;
    controls.hidden = releases.hidden || (end <= 1 && !hasMore);
    previous.disabled = releases.scrollLeft <= 1;
    next.disabled = releases.scrollLeft >= end - 1 && (!hasMore || loading);
  }

  function move(direction: number) {
    const first = releases.firstElementChild;
    if (!first) return;
    const step = first.getBoundingClientRect().width + parseFloat(getComputedStyle(releases).columnGap);
    const count = Math.max(1, Math.floor(releases.clientWidth / step));
    releases.scrollBy({ left: direction * step * count });
  }

  previous.addEventListener("click", () => move(-1));
  next.addEventListener("click", async () => {
    if (releases.scrollLeft + releases.clientWidth >= releases.scrollWidth - 1) await loadFeed(true);
    move(1);
  });
  releases.addEventListener("scroll", () => {
    updateControls();
    if (releases.scrollLeft + releases.clientWidth * 2 >= releases.scrollWidth && feedPages.at(-1)?.hasMore) {
      void loadFeed(true);
    }
  }, { passive: true });
  new ResizeObserver(updateControls).observe(releases);
  releases.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const current = (event.target as HTMLElement).closest("article");
    let target: Element | null | undefined;
    if (event.key === "ArrowRight") target = current ? current.nextElementSibling : releases.firstElementChild;
    else if (event.key === "ArrowLeft") target = current?.previousElementSibling;
    else if (event.key === "Home") target = releases.firstElementChild;
    else if (event.key === "End") target = releases.lastElementChild;
    else return;
    event.preventDefault();
    target?.querySelector<HTMLElement>(".recommendation-open")?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "nearest", inline: "nearest" });
  });

  async function loadFeed(append = false) {
    if (!visible() || loading || (append && !feedPages.at(-1)?.hasMore)) return;
    const version = ++feedVersion;
    stopPolling();
    loading = true;
    panel.hidden = false;
    releases.setAttribute("aria-busy", "true");
    if (!feedLoadedAt) message.textContent = "Loading new releases…";
    try {
      const signal = session.signal;
      const readPage = (page: number) => api<ReleaseFeed>(`/api/me/new-releases?page=${page}&limit=24`, { signal });
      const data = await readPage(append ? feedPages.length + 1 : 1);
      if (version !== feedVersion) return;
      const updated = append ? [...feedPages, data] : [data];
      // Keep the scroll position on refresh, and only fetch later pages the listener has reached.
      while (!append && updated.length < feedPages.length && updated.at(-1)?.hasMore) {
        if (!visible()) {
          // Discard partial refreshes and resume from page one on return.
          catalogDue = 0;
          return;
        }
        updated.push(await readPage(updated.length + 1));
        if (version !== feedVersion) return;
      }
      feedPages = updated;
      const items = feedPages.flatMap(batch => batch.items);
      feedLoadedAt = Date.now();
      manage.hidden = !data.followedCount;
      manage.textContent = `Manage follows (${data.followedCount})`;
      if (!data.followedCount) {
        artists.hidden = true;
        manage.setAttribute("aria-expanded", "false");
      }
      message.replaceChildren();
      if (!data.followedCount) {
        message.append("Follow an artist to see their new albums, EPs, and singles here. ",
          button("Find an artist", options.findArtists, "followed-text-action"));
      } else if (items.length) {
        message.textContent = "Albums, EPs, and singles released in the past 90 days.";
      } else if (!data.pendingCount && !data.retryingCount) {
        message.textContent = "Your artists have no albums, EPs, or singles from the past 90 days.";
      }
      if (data.pendingCount) message.append(" Checking the latest releases for your artists…");
      if (data.retryingCount) message.append(" Some artist catalogs are temporarily unavailable. Melodarr will check again.");
      releases.hidden = items.length === 0;
      renderReleases(items);
      for (const id of requestedIds) if (!releaseCards.has(id)) requestedIds.delete(id);
      const catalogDelay = data.pendingCount ? refreshInterval : (data.retryingCount ? catalogRetryInterval : Infinity);
      // A catalog may finish between pages, shifting new albums onto page one.
      catalogDue = Math.min(append ? catalogDue : Infinity, feedLoadedAt + catalogDelay);
      availabilityDue = pendingIds().length
        ? Math.min(append ? availabilityDue : Infinity, feedLoadedAt + refreshInterval) : Infinity;
    } catch (error) {
      if (version !== feedVersion || error.name === "AbortError") return;
      if (!append) catalogDue = feedPages.length ? Date.now() + refreshInterval : Infinity;
      message.replaceChildren("New releases couldn’t be loaded. ",
        button("Try again", () => void loadFeed(append), "followed-text-action"));
    } finally {
      if (version === feedVersion) {
        releases.removeAttribute("aria-busy");
        loading = false;
        updateControls();
        schedulePoll();
      }
    }
  }

  function renderReleases(items: FollowedRelease[], updates?: Map<string, ReleaseStatus>) {
    const active = document.activeElement;
    const focusedId = active?.closest<HTMLElement>("[data-followed-release]")?.dataset.followedRelease;
    const updated = new Map<string, { node: HTMLElement; signature: string }>();
    for (const item of items) {
      const previous = releaseCards.get(item.id);
      const status = updates?.get(item.id);
      if (updates && previous && !status) {
        updated.set(item.id, previous);
        continue;
      }
      if (status) Object.assign(item, status);
      const signature = JSON.stringify(item);
      // A completed request may have changed the button while its data stayed the same.
      const requested = status && requestedIds.has(item.id);
      const row = !requested && previous?.signature === signature ? previous : { node: options.releaseCard(item), signature };
      row.node.dataset.followedRelease = item.id;
      updated.set(item.id, row);
    }
    // Retain unchanged controls, also while an album request is still being sent.
    for (const [id, row] of releaseCards) {
      const replacement = updated.get(id);
      if (!replacement) row.node.remove();
      else if (replacement !== row) row.node.replaceWith(replacement.node);
    }
    let index = 0;
    for (const { node } of updated.values()) {
      const existing = releases.children.item(index++);
      if (existing !== node) releases.insertBefore(node, existing);
    }
    releaseCards = updated;
    if (focusedId && active !== document.activeElement) {
      const card = updated.get(focusedId)?.node;
      const action = active?.classList.contains("followed-release-action") && card?.querySelector<HTMLElement>(".followed-release-action");
      (action || card?.querySelector<HTMLElement>(".recommendation-open") || title).focus({ preventScroll: true });
    }
  }

  function setFollow(artist: Artist, following: boolean) {
    const existing = mutations.get(artist.id);
    if (existing) return existing;
    const signal = session.signal;
    const update = api<{ following: boolean }>(artistPath(artist.id), following ? {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: artist.name }), signal,
    } : { method: "DELETE", signal }).then(state => {
      if (!signal.aborted) {
        stopPolling();
        catalogDue = availabilityDue = Infinity;
        requestedIds.clear();
        feedVersion++;
        feedLoadedAt = 0;
        loading = false;
        feedPages = [];
        releases.scrollLeft = 0;
        options.changed();
        void loadFeed();
      }
      return state;
    }).finally(() => {
      if (mutations.get(artist.id) === update) mutations.delete(artist.id);
    });
    mutations.set(artist.id, update);
    return update;
  }

  function artistButton(artist: Artist) {
    const signal = session.signal;
    let following: boolean | undefined;
    const control = button("Follow artist", async () => {
      if (following === undefined) { await read(); return; }
      control.disabled = true;
      try {
        const state = await setFollow(artist, !following);
        if (signal.aborted) return;
        display(state.following);
        showToast(state.following ? `Following ${artist.name}.` : `Unfollowed ${artist.name}.`);
      } catch (error) {
        if (!signal.aborted) showToast(error.message, true);
      } finally {
        control.disabled = false;
      }
    }, "secondary-action artist-follow");
    function display(value: boolean) {
      following = value;
      control.textContent = following ? "Following" : "Follow artist";
      control.setAttribute("aria-pressed", String(following));
      control.title = following ? `Unfollow ${artist.name}` : `See new releases from ${artist.name} in Discover`;
    }
    async function read() {
      control.disabled = true;
      control.setAttribute("aria-busy", "true");
      try {
        const state = await (mutations.get(artist.id)
          || api<{ following: boolean }>(artistPath(artist.id), { signal }));
        if (!signal.aborted) display(state.following);
      } catch {
        if (!signal.aborted) control.textContent = "Retry follow status";
      } finally {
        control.disabled = false;
        control.removeAttribute("aria-busy");
      }
    }
    void read();
    return control;
  }

  async function loadArtists(page = artistPage, focus = false) {
    const version = ++artistVersion;
    const signal = session.signal;
    artists.setAttribute("aria-busy", "true");
    if (!artists.childElementCount) artists.textContent = "Loading artists…";
    try {
      const data = await api<Page<FollowedArtist>>(`/api/me/followed-artists?page=${page}&limit=12`, { signal });
      if (version !== artistVersion || artists.hidden) return;
      if (!data.items.length && data.page > 1) {
        void loadArtists(Math.max(1, Math.ceil(data.total / data.limit)), focus);
        return;
      }
      artistPage = data.page;
      const heading = document.createElement("h3");
      heading.textContent = "Artists you follow";
      heading.tabIndex = -1;
      const list = document.createElement("ul");
      for (const artist of data.items) {
        const row = document.createElement("li");
        const remove = button("Unfollow", async () => {
          remove.disabled = true;
          try {
            await setFollow(artist, false);
            if (signal.aborted) return;
            showToast(`Unfollowed ${artist.name}.`);
            if (data.total === 1) title.focus({ preventScroll: true });
            await loadArtists(artistPage, true);
          } catch (error) {
            if (!signal.aborted) showToast(error.message, true);
            remove.disabled = false;
          }
        });
        remove.setAttribute("aria-label", `Unfollow ${artist.name}`);
        const identity = document.createElement("div");
        identity.append(options.artistLink(artist));
        if (artist.status === "pending" || artist.status === "retrying") {
          const status = document.createElement("small");
          status.textContent = artist.status === "pending" ? "Checking for releases…" : "Catalog refresh will retry";
          identity.append(status);
        }
        row.append(identity, remove);
        list.append(row);
      }
      artists.replaceChildren(heading, list, pageControls(data, "Followed artist pages", next => void loadArtists(next, true)));
      if (focus && data.items.length) heading.focus({ preventScroll: true });
    } catch (error) {
      if (version !== artistVersion || error.name === "AbortError") return;
      artists.replaceChildren("Followed artists couldn’t be loaded. ",
        button("Try again", () => void loadArtists(page, focus), "followed-text-action"));
    } finally {
      if (version === artistVersion) artists.removeAttribute("aria-busy");
    }
  }

  manage.addEventListener("click", () => {
    artists.hidden = !artists.hidden;
    manage.setAttribute("aria-expanded", String(!artists.hidden));
    if (!artists.hidden) void loadArtists();
  });
  function onView() {
    if (!visible()) { stopPolling(); return; }
    if (loading) return;
    if (Date.now() - feedLoadedAt >= catalogRetryInterval || !feedLoadedAt) {
      void loadFeed();
      if (!artists.hidden) void loadArtists();
    } else schedulePoll();
  }
  function requestChanged(id: string, fromDetail: boolean) {
    if (!releaseCards.has(id)) return;
    stopPolling();
    requestedIds.add(id);
    // The shelf button updates immediately, while requests from a detail page
    // need to refresh that card when the listener returns to Discover.
    availabilityDue = Math.min(availabilityDue, fromDetail || !visible() ? 0 : Date.now() + refreshInterval);
    schedulePoll();
  }
  document.addEventListener("visibilitychange", onView);
  return { artistButton, onView, reset, requestChanged };
}
