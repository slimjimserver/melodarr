import { $ } from "../ui";
import type { DiscoverySession } from "./client";
import type { FollowedRelease } from "./catalog";
import type { Cards } from "./cards";
import { createCarouselArtwork } from "./artwork";
import { createLayout, type Layout } from "./layout";
import { createServiceIconLink } from "./links";

interface RecentAlbum {
  id: string;
  name: string;
  artist: string;
  type: string;
  addedAt: number;
  coverArt: string;
  plexUrl: string;
  plexampUrl: string;
}
interface HomeData {
  layout: Layout;
  recent: RecentAlbum[];
  pending: FollowedRelease[];
}

function recentCard(album: RecentAlbum, shelfReleaseLink: Cards["shelfReleaseLink"]) {
  const card = document.createElement("article");
  card.className = "recommendation-card followed-release-card";
  const content = album.id ? shelfReleaseLink(album) : document.createElement("div");
  content.className = "recommendation-open";
  const info = document.createElement("div");
  info.className = "followed-release-info";
  const title = document.createElement("h3");
  title.textContent = album.name;
  const artist = document.createElement("span");
  artist.textContent = album.artist;
  const date = document.createElement("time");
  date.className = "followed-release-date";
  date.textContent = "Added " + new Date(album.addedAt * 1000).toLocaleDateString(undefined,
    { month: "short", day: "numeric", year: "numeric" });
  info.append(title, artist, date);
  if (!album.id) {
    const unmatched = document.createElement("span");
    unmatched.textContent = "No release-group match";
    info.append(unmatched);
  }
  content.append(createCarouselArtwork(album), info);
  card.append(content);

  const url = album.plexampUrl || album.plexUrl;
  if (url) {
    const label = album.plexampUrl ? "Open in Plexamp" : "Open in Plex";
    const action = createServiceIconLink(url, "/icons/plex.svg", label, "outline followed-release-action", !album.plexampUrl);
    action.setAttribute("aria-label", [label, album.name, album.artist].filter(Boolean).join(" · "));
    action.append(label);
    card.append(action);
  }
  return card;
}

export function releaseShelf(key: string, title: string, cards: HTMLElement[], link?: HTMLAnchorElement) {
  const section = document.createElement("section");
  section.className = "followed-releases discover-shelf";
  section.setAttribute("aria-labelledby", key + "-title");
  const heading = document.createElement("div");
  heading.className = "followed-heading";
  const name = document.createElement("h2");
  name.id = key + "-title";
  name.textContent = title;
  heading.append(name);
  if (link) heading.append(link);
  const list = document.createElement("div");
  list.className = "recommendation-carousel followed-release-list";
  list.tabIndex = 0;
  list.setAttribute("role", "group");
  list.setAttribute("aria-label", title);
  list.append(...cards);
  section.append(heading, list);
  return section;
}

function shelf(key: string, title: string, cards: HTMLElement[], link?: HTMLAnchorElement) {
  const host = $<HTMLElement>('[data-section="' + key + '"]');
  if (!cards.length) {
    host.replaceChildren();
    return;
  }
  const section = releaseShelf(key, title, cards, link);
  const previous = host.querySelector(".recommendation-carousel");
  const offset = previous?.scrollLeft ?? 0;
  host.replaceChildren(section);
  section.querySelector(".recommendation-carousel")!.scrollLeft = offset;
}

export function createDiscoverHome(
  session: DiscoverySession,
  cards: Pick<Cards, "followedReleaseCard" | "shelfReleaseLink">,
  layoutChanged: () => void,
) {
  const visible = () => session.active && !document.hidden && document.querySelector("#discover.active");
  let homeRequest: AbortController | undefined;
  let upcomingRequest: AbortController | undefined;
  let homeTime = 0, upcomingDue = 0;
  let retryUpcoming: ReturnType<typeof setTimeout> | undefined;
  const retry = $<HTMLButtonElement>("#retry-discover");
  const layout = createLayout(session, () => {
    layoutChanged();
    refresh(true);
  });

  async function loadUpcoming() {
    if (layout.hidden("upcoming") || upcomingRequest || !visible()) return;
    clearTimeout(retryUpcoming);
    if (Date.now() < upcomingDue) {
      if (retryUpcoming !== undefined) retryUpcoming = setTimeout(loadUpcoming, upcomingDue - Date.now());
      return;
    }
    const controller = new AbortController();
    upcomingRequest = controller;
    try {
      const data = await session.api<{ items: FollowedRelease[]; pendingCount: number; retryingCount: number }>("/api/me/upcoming-releases?limit=12", {
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      shelf("upcoming", "Upcoming releases", data.items.map(cards.followedReleaseCard));
      upcomingDue = Date.now() + (data.pendingCount ? 15_000 : 300_000);
      retryUpcoming = data.pendingCount || data.retryingCount
        ? setTimeout(loadUpcoming, upcomingDue - Date.now()) : undefined;
    } catch {
      // Keep a previous successful list during a temporary catalog failure.
      if (!controller.signal.aborted) {
        upcomingDue = Date.now() + 60_000;
        retryUpcoming = setTimeout(loadUpcoming, 60_000);
      }
    } finally {
      if (upcomingRequest === controller) upcomingRequest = undefined;
    }
  }

  async function loadHome() {
    if (homeRequest || Date.now() - homeTime < 60_000) return;
    const controller = new AbortController();
    homeRequest = controller;
    retry.disabled = true;
    try {
      const data = await session.api<HomeData>("/api/me/discover", { signal: controller.signal });
      if (controller.signal.aborted || !session.currentUser) return;
      layout.apply(data.layout);
      retry.hidden = true;
      const history = document.createElement("a");
      history.href = "/" + encodeURIComponent(session.currentUser.username) + "/requests?status=requested";
      history.textContent = "View requests";
      shelf("pending", "Your pending requests", data.pending.map(cards.followedReleaseCard), history);
      shelf("recent", "Recently added to Plex", data.recent.map(album => recentCard(album, cards.shelfReleaseLink)));
      homeTime = Date.now();
      layoutChanged();
      if (visible()) void loadUpcoming();
    } catch {
      if (!controller.signal.aborted) {
        // Never overwrite a listener's layout with defaults after a failed read.
        retry.hidden = false;
      }
    } finally {
      if (homeRequest === controller) {
        homeRequest = undefined;
        retry.disabled = false;
      }
    }
  }

  function onView() {
    if (!visible()) {
      clearTimeout(retryUpcoming);
      return;
    }
    if (Date.now() - homeTime >= 60_000) void loadHome();
    else void loadUpcoming();
  }

  function refresh(follows = false) {
    homeRequest?.abort();
    homeRequest = undefined;
    homeTime = 0;
    if (follows) {
      clearTimeout(retryUpcoming);
      retryUpcoming = undefined;
      upcomingRequest?.abort();
      upcomingRequest = undefined;
      upcomingDue = 0;
    }
    onView();
  }

  function reset() {
    homeRequest?.abort();
    upcomingRequest?.abort();
    homeRequest = upcomingRequest = undefined;
    clearTimeout(retryUpcoming);
    retryUpcoming = undefined;
    retry.hidden = true;
    homeTime = upcomingDue = 0;
    layout.reset();
    for (const key of ["pending", "recent", "upcoming"]) $('[data-section="' + key + '"]').replaceChildren();
  }
  retry.addEventListener("click", () => refresh());
  document.addEventListener("visibilitychange", onView);
  return { onView, refresh, reset, layout };
}
