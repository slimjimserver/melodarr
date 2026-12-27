import { $, isPlainPrimaryClick, mobilePlexDestination } from "../ui";
import type { DetailKind } from "./details";
import type { ArtistIdentity, MusicAvailability, PlexArtist, PlexLink, ReleaseTitle } from "./catalog";

export function interceptInternalLink(link: HTMLAnchorElement, navigate: () => void) {
  link.addEventListener("click", (event) => {
    if (!isPlainPrimaryClick(event)) return;
    event.preventDefault();
    navigate();
  });
}

export function artistDisplayName(artist: ArtistIdentity) {
  const name = String(artist.name || "Unknown artist");
  const romanizedName = String(artist.romanizedName || "").trim();
  return romanizedName ? `${name} (${romanizedName})` : name;
}

export function releaseGroupDisplayTitle(group: ReleaseTitle) {
  const title = String(group.title || group.name || "Untitled release");
  const romanizedTitle = String(group.romanizedTitle || "").trim();
  return romanizedTitle ? `${title} (${romanizedTitle})` : title;
}

export function addPlexAvailability(element: HTMLElement, label = "Available in Plex") {
  if (element.querySelector(".plex-availability")) return;
  const badge = document.createElement("span");
  badge.className = "plex-availability";
  badge.textContent = label;
  element.append(badge);
}

export function detailPath(kind: DetailKind, id: string) {
  const route: Record<DetailKind, string> = {
    artist: "artists",
    "release-group": "albums",
    release: "releases",
    anime: "anime",
    series: "series",
  };
  return `/${route[kind]}/${encodeURIComponent(id)}`;
}

export function createServiceIconLink(url: string, icon: string, label: string, className = "", openInNewTab = true) {
  const link = document.createElement("a");
  link.className = className;
  link.href = url;
  link.title = label;
  link.setAttribute("aria-label", label);
  if (openInNewTab) {
    link.target = "_blank";
    link.rel = "noreferrer";
  }
  link.addEventListener("click", (event) => event.stopPropagation());
  const image = document.createElement("img");
  image.src = icon;
  image.alt = "";
  image.width = 24;
  image.height = 24;
  image.decoding = "async";
  link.append(image);
  return link;
}

export function createPlexIconLink({ url, plexampUrl }: PlexLink) {
  const destination = mobilePlexDestination(url, plexampUrl || "");
  return createServiceIconLink(destination.url, "/icons/plex.svg", destination.label,
    "service-icon-link", destination.openInNewTab);
}

export function createShelfPlexLink(plexUrl: string, plexampUrl = "") {
  const destination = mobilePlexDestination(plexUrl, plexampUrl);
  const link = createServiceIconLink(destination.url, "/icons/plex.svg", destination.label,
    "outline followed-release-action", destination.openInNewTab);
  link.append(destination.label);
  return link;
}

export function plexampArtistUrl(plexArtist: PlexArtist) {
  if (plexArtist.plexampUrl) return plexArtist.plexampUrl;
  const plexGuid = [plexArtist.plexGuid, ...(plexArtist.guids || [])]
    .find((guid) => /^plex:\/\/artist\//i.test(String(guid || "")));
  const guidMatch = String(plexGuid || "").match(/^plex:\/\/artist\/(.+)$/i);
  const webMatch = String(plexArtist.url || "").match(/#!\/server\/([^/]+)\/details\?(.+)$/);
  if (!guidMatch || !webMatch) return "";
  const key = new URLSearchParams(webMatch[2]).get("key") || plexArtist.key;
  if (!key) return "";
  const url = new URL(`https://listen.plex.tv/artist/${encodeURIComponent(guidMatch[1])}`);
  url.searchParams.set("source", webMatch[1]);
  url.searchParams.set("key", key);
  return url.href;
}

export function detailPlexLinks(kind: "artist" | "release-group", data: MusicAvailability) {
  const plexRelease = kind === "release-group"
    ? (data.plexReleases || []).find((release) => release.url)
    : undefined;
  return {
    url: data.availableInPlex
      ? String(kind === "artist" ? data.plexUrl || "" : plexRelease?.url || "")
      : "",
    plexampUrl: data.availableInPlex
      ? String(
        kind === "artist"
          ? data.plexampUrl || ""
          : plexRelease?.plexampUrl || "",
      )
      : "",
  };
}

export function updateDetailPlexLink(kind: "artist" | "release-group", data: MusicAvailability) {
  const links = $("#detail-results").querySelector(".artist-meta .external-icons");
  if (!links) return;
  const existing = links.querySelector(".external-link-plex");
  const destinationUrls = detailPlexLinks(kind, data);
  if (!destinationUrls.url) {
    existing?.remove();
    return;
  }
  const destination = mobilePlexDestination(
    destinationUrls.url,
    destinationUrls.plexampUrl,
  );
  const updated = createServiceIconLink(
    destination.url,
    "/icons/plex.svg",
    destination.label,
    "external-link-plex",
    destination.openInNewTab,
  );
  if (existing) {
    existing.replaceWith(updated);
    return;
  }
  const nextLink = links.querySelector(".external-link-lidarr, .album-detail-controls, .notification-mute");
  links.insertBefore(updated, nextLink);
}
