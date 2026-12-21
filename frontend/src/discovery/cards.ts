import { $, mobilePlexDestination } from "../ui";
import { createCarouselArtwork, loadArtworkWhenNear } from "./artwork";
import {
  artistDisplayName,
  createPlexIconLink,
  createServiceIconLink,
  detailPath,
  interceptInternalLink,
  plexampArtistUrl,
  releaseGroupDisplayTitle,
} from "./links";
import type { DetailActions, DetailKind } from "./details";
import { requestStatusLabel } from "./availability";
import type { ArtistIdentity, FollowedRelease, PlexArtist, ReleaseGroup } from "./catalog";

export interface ShelfRelease extends FollowedRelease {
  similarTo?: string;
  chartRank?: number;
  reason?: string;
}

export function createCards(actions: DetailActions, getLidarrExternalUrl: () => Promise<string>) {
  const { showDetail, addDetailPrefetch, openRequestDialog, requestReleaseGroup } = actions;

  function createCard(title: string, description: string, onClick?: () => void, coverArt = "", detailKind?: DetailKind, detailId = "") {
    const card = document.createElement("article");
    card.className = `artist-card${onClick ? " clickable" : ""}`;
    const fallbackAvatar = document.createElement("div");
    fallbackAvatar.className = "avatar";
    let artwork: HTMLElement = fallbackAvatar;
    if (coverArt) {
      const image = document.createElement("img");
      image.className = "cover-art";
      image.alt = "";
      image.loading = "lazy";
      image.decoding = "async";
      image.fetchPriority = "low";
      image.width = 44;
      image.height = 44;
      loadArtworkWhenNear(image, coverArt, fallbackAvatar);
      artwork = image;
    }
    const info = document.createElement("div");
    info.className = "artist-info";
    const heading = document.createElement("h2");
    heading.textContent = title;
    const text = document.createElement("p");
    text.textContent = description;
    info.append(heading, text);
    if (onClick && detailKind && detailId) {
      const openLink = document.createElement("a");
      openLink.className = "card-open";
      openLink.href = detailPath(detailKind, detailId);
      openLink.setAttribute("aria-label", `Open details for ${title}`);
      openLink.append(artwork, info);
      interceptInternalLink(openLink, onClick);
      addDetailPrefetch(openLink, detailKind, detailId);
      card.append(openLink);
    } else {
      card.append(artwork, info);
    }
    return card;
  }

  function createSearchArtistCard(artist: ArtistIdentity, description: string) {
    const card = createCard(artistDisplayName(artist), description, () => showDetail("artist", artist.id), artist.coverArt, "artist", artist.id);
    const requestButton = document.createElement("button");
    requestButton.className = "request";
    requestButton.type = "button";
    requestButton.textContent = "Request";
    requestButton.setAttribute("aria-label", `Request ${artistDisplayName(artist)}`);
    requestButton.addEventListener("click", (event) => {
      event.stopPropagation();
      openRequestDialog(artist, $("#search-message"));
    });
    card.append(requestButton);
    return card;
  }

  function createPlexArtistCard(artist: ArtistIdentity, description: string, plexArtist: PlexArtist) {
    const card = createCard(artistDisplayName(artist), description, () => showDetail("artist", artist.id), artist.coverArt, "artist", artist.id);
    const services = document.createElement("div");
    services.className = "card-service-icons";
    services.append(createPlexIconLink({ url: plexArtist.url, plexampUrl: plexampArtistUrl(plexArtist) }));
    card.append(services);
    getLidarrExternalUrl().then((externalUrl) => {
      if (!externalUrl) return;
      services.append(createServiceIconLink(
        `${externalUrl}/artist/${encodeURIComponent(artist.id)}`,
        "/icons/lidarr.svg",
        "Open in Lidarr",
        "service-icon-link",
      ));
    });
    return card;
  }

  function createReleaseCard(...args: Parameters<typeof createCard>) {
    const card = createCard(...args);
    card.classList.add("release-card");
    let content = card.querySelector<HTMLElement>(".card-open");
    if (!content) {
      content = document.createElement("div");
      content.append(...Array.from(card.childNodes));
      card.append(content);
    }
    content.classList.add("release-card-content");
    card.querySelector(".artist-info p")!.classList.add("release-group-metadata");
    return card;
  }

  function shelfReleaseLink(group: ReleaseGroup) {
    const title = releaseGroupDisplayTitle(group);
    const open = document.createElement("a");
    open.className = "recommendation-open";
    open.href = detailPath("release-group", group.id);
    open.setAttribute("aria-label", `Open details for ${title}`);
    open.title = [title, group.artist].filter(Boolean).join(" - ");
    interceptInternalLink(open, () => showDetail("release-group", group.id));
    addDetailPrefetch(open, "release-group", group.id);
    return open;
  }

  let followedCardId = 0;
  function followedReleaseCard(group: ShelfRelease) {
    const card = document.createElement("article");
    card.className = "recommendation-card followed-release-card";
    const title = document.createElement("h3");
    title.textContent = releaseGroupDisplayTitle(group);
    const artist = document.createElement("span");
    artist.textContent = group.artist;
    if (group.similarTo) artist.append(" · Similar to " + group.similarTo);
    const open = shelfReleaseLink(group);
    if (group.chartRank) {
      artist.append((group.artist ? " · #" : "#") + group.chartRank);
      if (group.reason) {
        open.title += "\n" + group.reason;
        open.setAttribute("aria-description", group.reason);
      }
    }
    const meta = document.createElement("span");
    meta.className = "followed-release-date";
    if (group.date) {
      const date = document.createElement("time");
      date.dateTime = group.date;
      // Midnight UTC keeps release days stable when a browser is west of Greenwich.
      const parsed = new Date(group.date);
      date.textContent = /^\d{4}-\d{2}-\d{2}$/.test(group.date) && !Number.isNaN(parsed.getTime())
        ? parsed.toLocaleDateString(undefined, { timeZone: "UTC", month: "short", day: "numeric", year: "numeric" })
        : group.date;
      meta.append(date, " · ");
    }
    meta.append(group.type);
    const info = document.createElement("div");
    info.className = "followed-release-info";
    info.append(title, artist, meta);
    open.append(createCarouselArtwork(group), info);
    card.append(open);
    if (group.plexUrl) {
      const destination = mobilePlexDestination(group.plexUrl, group.plexampUrl || "");
      const link = createServiceIconLink(destination.url, "/icons/plex.svg", destination.label,
        "outline followed-release-action", destination.openInNewTab);
      link.append(destination.label);
      card.append(link);
    } else if (group.availability === "missing" || group.availability === "partial") {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "outline followed-release-action";
      title.id = `followed-release-title-${++followedCardId}`;
      button.setAttribute("aria-describedby", title.id);
      button.textContent = group.availability === "partial" ? "Request missing tracks" : "Request";
      button.addEventListener("click", () => requestReleaseGroup({ id: group.id, button }));
      card.append(button);
    } else {
      const status = document.createElement("span");
      status.className = "followed-release-state";
      const labels: Record<string, string> = {
        downloading: requestStatusLabel(group), queued: "Queued", requested: "Requested",
        available: group.availableInPlex ? "In Plex" : "Available", upcoming: "Upcoming",
      };
      status.textContent = labels[group.availability] || "View details";
      card.append(status);
    }
    return card;
  }

  function createReleaseGroupCard(group: ReleaseGroup) {
    if (group.localOnly) {
      const card = createCard(releaseGroupDisplayTitle(group), String(group.date || ""));
      if (group.plexUrl) {
        card.append(createServiceIconLink(group.plexUrl, "/icons/plex.svg", "Open in Plex"));
      }
      return card;
    }
    const card = createReleaseCard(
      releaseGroupDisplayTitle(group),
      [group.date, ...(group.animeNames || []), ...(group.secondaryTypes || []), group.disambiguation]
        .filter(Boolean)
        .join(" · "),
      () => showDetail("release-group", group.id),
      group.coverArt,
      "release-group",
      group.id,
    );
    const metadata = card.querySelector<HTMLParagraphElement>(".artist-info p")!;
    metadata.classList.add("release-group-metadata");
    metadata.title = metadata.textContent || "";
    const groupRequest = document.createElement("button");
    groupRequest.className = "request release-group-request";
    groupRequest.type = "button";
    if (group.fullyAvailableInLidarr) {
      groupRequest.textContent = "Available";
      groupRequest.disabled = true;
      groupRequest.title = "This release group is fully available in Lidarr";
    } else if (["queued", "downloading"].includes(String(group.requestStatus || ""))) {
      groupRequest.textContent = requestStatusLabel(group);
      groupRequest.disabled = true;
    } else {
      groupRequest.textContent = group.availableInLidarr ? "Search missing" : "Request";
      groupRequest.addEventListener("click", (event) => {
        event.stopPropagation();
        requestReleaseGroup({ id: group.id, button: groupRequest });
      });
    }
    card.append(groupRequest);
    card.dataset.releaseGroupId = String(group.id);
    return card;
  }

  return { createCard, createSearchArtistCard, createPlexArtistCard, createReleaseCard, shelfReleaseLink, followedReleaseCard, createReleaseGroupCard };
}

export type Cards = ReturnType<typeof createCards>;
