import { $, mobilePlexDestination } from "../ui";
import { addPlexAvailability, createServiceIconLink, updateDetailPlexLink } from "./links";
import type { DetailView, WatchableDetail } from "./details";
import type { DiscoveryClient } from "./client";
import type { ArtistDetail, MusicAvailability, ReleaseGroup } from "./catalog";
import type { AnimeDetail } from "./anime-types";

interface AvailabilityResponse extends MusicAvailability {
  releaseGroups?: Record<string, MusicAvailability>;
  settled?: boolean;
  ownRequestId?: number | null;
}

type DetailAvailabilityWatcher = WatchableDetail & {
  id: string;
  generation: number;
  timer?: ReturnType<typeof setTimeout>;
};

export function artistReleaseGroups(data: ArtistDetail) {
  const groups = Object.values(data.sections || {}).flat();
  return [...new Map([
    ...groups,
    ...(data.animeReleaseGroups || []),
    ...(data.trackSearchGroups || []),
    ...(data.summaryReleaseGroups || []),
  ]
    .map((group) => [String(group.id), group])).values()];
}

export function incompleteArtistReleaseGroups(data: ArtistDetail) {
  return artistReleaseGroups(data).filter(
    (group) => (group.availableInLidarr && !group.fullyAvailableInLidarr)
      || ["queued", "downloading"].includes(String(group.requestStatus || "")),
  );
}

export function animeReleaseGroups(data: AnimeDetail) {
  const groups = new Map<string, ReleaseGroup[]>();
  (data.themes || []).forEach((theme) => {
    const mapping = theme.mapping || {};
    const candidates = [
      ...(mapping.releaseGroups || []),
      ...(mapping.candidates || []),
      ...(mapping.recordingCandidates || []).flatMap(
        (recording) => recording.releaseGroups || [],
      ),
    ];
    candidates.forEach((group) => {
      if (!group?.id) return;
      const id = String(group.id);
      if (!groups.has(id)) groups.set(id, []);
      groups.get(id)!.push(group);
    });
  });
  return groups;
}

// Use the same presentation for loaded statuses and live request confirmations.
export function setReleaseLabel(element: HTMLElement, label: string) {
  element.textContent = label;
  element.classList.toggle("release-requested", label === "Requested");
}

export function requestStatusLabel(data: MusicAvailability) {
  if (data.fullyAvailableInLidarr) return "Available";
  if (data.requestStatus === "downloading") {
    return `Downloading ${Number(data.downloadStatus?.progress || 0)}%`;
  }
  return "Queued";
}

export function renderDownloadStatus(data: MusicAvailability) {
  const results = $("#detail-results");
  results.querySelector(".download-status")?.remove();
  if (data.requestStatus !== "downloading") return;
  const status = data.downloadStatus || {};
  const progress = Math.max(0, Math.min(100, Number(status.progress || 0)));
  const block = document.createElement("section");
  block.className = "download-status";
  block.setAttribute("aria-label", `Download progress ${progress}%`);
  block.setAttribute("aria-live", "polite");
  const copy = document.createElement("div");
  const label = document.createElement("strong");
  label.textContent = `Downloading ${progress}%`;
  const detail = [
    status.status,
    status.trackedDownloadStatus,
    status.timeLeft ? `ETA ${status.timeLeft}` : "",
    status.estimatedCompletionTime ? `Finishes ${status.estimatedCompletionTime}` : "",
  ]
    .filter(Boolean).map(String).join(" · ");
  copy.append(label);
  if (detail) {
    const small = document.createElement("small");
    small.textContent = detail;
    copy.append(small);
  }
  const meter = document.createElement("div");
  meter.className = "download-meter";
  meter.setAttribute("role", "progressbar");
  meter.setAttribute("aria-valuemin", "0");
  meter.setAttribute("aria-valuemax", "100");
  meter.setAttribute("aria-valuenow", String(progress));
  const fill = document.createElement("span");
  fill.style.width = `${progress}%`;
  meter.append(fill);
  block.append(copy, meter);
  results.querySelector(".detail-availability-action")?.before(block);
}

export function applyArtistReleaseGroupAvailability(
  data: ArtistDetail,
  updates: Record<string, MusicAvailability>,
) {
  const groups = new Map(
    artistReleaseGroups(data).map((group) => [String(group.id), group]),
  );
  Object.entries(updates || {}).forEach(([id, status]) => {
    const group = groups.get(id);
    if (!group) return;
    group.availableInPlex = Boolean(
      group.availableInPlex || status.availableInPlex,
    );
    group.availableInLidarr = Boolean(
      group.availableInLidarr || status.availableInLidarr,
    );
    group.fullyAvailableInLidarr = Boolean(
      group.fullyAvailableInLidarr || status.fullyAvailableInLidarr,
    );
    group.requestStatus = status.requestStatus;
    group.downloadStatus = status.downloadStatus;
    if (status.availableInLidarr) group.availabilityPending = false;
  });

  $("#detail-results").querySelectorAll<HTMLElement>("[data-release-group-id]")
    .forEach((card) => {
      const group = groups.get(String(card.dataset.releaseGroupId));
      const button = card.querySelector<HTMLButtonElement>(
        ".release-group-request",
      );
      if (!group || !button) return;
      if (group.fullyAvailableInLidarr) {
        setReleaseLabel(button, "Available");
        button.disabled = true;
        button.title = "This release group is fully available in Lidarr";
      } else if (["queued", "downloading"].includes(String(group.requestStatus || ""))) {
        setReleaseLabel(button, requestStatusLabel(group));
        button.disabled = true;
        button.title = "This release group is being requested from Lidarr";
      } else if (group.availabilityPending) {
        setReleaseLabel(button, "Requested");
        button.disabled = true;
      } else if (group.availableInLidarr && !group.availabilityPending) {
        setReleaseLabel(button, "Search missing");
        button.disabled = false;
        button.title = "";
      }
    });
}

export function applyAnimeReleaseGroupAvailability(data: AnimeDetail, updates: Record<string, MusicAvailability>) {
  const groups = animeReleaseGroups(data);
  Object.entries(updates || {}).forEach(([id, status]) => {
    (groups.get(id) || []).forEach((group) => {
      group.availableInPlex = Boolean(group.availableInPlex || status.availableInPlex);
      group.availableInLidarr = Boolean(group.availableInLidarr || status.availableInLidarr);
      group.fullyAvailableInLidarr = Boolean(
        group.fullyAvailableInLidarr || status.fullyAvailableInLidarr,
      );
      group.requestStatus = status.requestStatus;
      group.downloadStatus = status.downloadStatus;
      if (status.availableInLidarr) group.availabilityPending = false;
      if (status.plexReleases?.length) group.plexReleases = status.plexReleases;
    });
  });
  $("#detail-results").querySelectorAll<HTMLElement>(
    ".anime-release-candidate[data-release-group-id]",
  ).forEach((card) => {
    const candidate = groups.get(String(card.dataset.releaseGroupId))?.[0];
    const button = card.querySelector<HTMLButtonElement>(".release-group-request");
    if (!candidate || !button) return;
    updateAnimeCandidateAction(button, candidate);
    const link = animeCandidatePlexLink(candidate);
    const existing = card.querySelector<HTMLAnchorElement>(".anime-candidate-plex");
    if (link && !existing) card.append(link);
    else if (link && existing && link.href !== existing.href) existing.replaceWith(link);
  });
}

export function animeCandidatePlexLink(candidate: MusicAvailability) {
  if (!candidate.availableInPlex) return null;
  const plexRelease = (candidate.plexReleases || [])
    .find((release) => release.url || release.plexampUrl);
  const destination = mobilePlexDestination(
    String(candidate.plexUrl || plexRelease?.url || ""),
    String(candidate.plexampUrl || plexRelease?.plexampUrl || ""),
  );
  if (!destination.url) return null;
  return createServiceIconLink(
    destination.url,
    "/icons/plex.svg",
    destination.label,
    "service-icon-link anime-candidate-plex",
    destination.openInNewTab,
  );
}

export function updateAnimeCandidateAction(button: HTMLButtonElement, candidate: MusicAvailability) {
  button.disabled = Boolean(candidate.fullyAvailableInLidarr || candidate.availabilityPending)
    || ["queued", "downloading"].includes(String(candidate.requestStatus || ""));
  setReleaseLabel(button, candidate.fullyAvailableInLidarr ? "Available"
    : ["queued", "downloading"].includes(String(candidate.requestStatus || ""))
      ? requestStatusLabel(candidate)
      : candidate.availabilityPending ? "Requested"
      : candidate.availableInLidarr ? "Search missing" : "Request");
}

export function createAvailability(
  view: DetailView,
  { getJson }: DiscoveryClient,
  updateAlbumRequest: (requestId: number | null) => void,
) {
  let detailAvailabilityWatcher: DetailAvailabilityWatcher | undefined;

  function stopDetailAvailability() {
    if (detailAvailabilityWatcher?.timer) {
      clearTimeout(detailAvailabilityWatcher.timer);
    }
    detailAvailabilityWatcher = undefined;
  }

  function applyDetailAvailability(
    watcher: DetailAvailabilityWatcher,
    availability: AvailabilityResponse,
  ) {
    if (watcher.kind === "anime") {
      applyAnimeReleaseGroupAvailability(watcher.data, availability.releaseGroups || {});
      return;
    }
    const { ownRequestId, ...libraryAvailability } = availability;
    Object.assign(watcher.data, libraryAvailability);
    if (watcher.kind === "release-group") updateAlbumRequest(ownRequestId ?? null);
    updateDetailPlexLink(watcher.kind, watcher.data);
    const action = $("#detail-results")
      .querySelector<HTMLButtonElement>(".detail-availability-action");

    if (watcher.kind === "artist") {
      if (action && watcher.data.availableInLidarr) {
        action.textContent = "In Lidarr";
        action.disabled = true;
        action.title = "This artist is already in Lidarr";
      }
      applyArtistReleaseGroupAvailability(
        watcher.data,
        availability.releaseGroups || {},
      );
      return;
    }

    if (action) {
      if (watcher.data.fullyAvailableInLidarr) {
        setReleaseLabel(action, "Available");
        action.disabled = true;
        action.title = "This release group is fully available in Lidarr";
      } else if (["queued", "downloading"].includes(String(watcher.data.requestStatus || ""))) {
        setReleaseLabel(action, requestStatusLabel(watcher.data));
        action.disabled = true;
        action.title = "This release group is being requested from Lidarr";
      } else if (watcher.data.availableInLidarr) {
        setReleaseLabel(action, "Search missing");
        action.disabled = false;
      }
    }
    renderDownloadStatus(watcher.data);

    const ownedReleaseIds = new Set(
      (watcher.data.ownedReleaseIds || []).map(String),
    );
    (watcher.data.releases || []).forEach((release) => {
      release.availableInPlex = ownedReleaseIds.has(String(release.id));
    });
    $("#detail-results").querySelectorAll<HTMLElement>("[data-release-id]")
      .forEach((card) => {
        const available = ownedReleaseIds.has(String(card.dataset.releaseId));
        const badge = card.querySelector(".plex-availability");
        if (available) addPlexAvailability(card, "This edition is in Plex");
        else badge?.remove();
      });
  }

  function scheduleDetailAvailability(
    watcher: DetailAvailabilityWatcher,
    delay = 15_000,
  ) {
    if (
      detailAvailabilityWatcher !== watcher
      || watcher.generation !== view.generation
      || document.visibilityState === "hidden"
    ) return;
    watcher.timer = setTimeout(() => pollDetailAvailability(watcher), delay);
  }

  async function pollDetailAvailability(watcher: DetailAvailabilityWatcher) {
    watcher.timer = undefined;
    if (
      detailAvailabilityWatcher !== watcher
      || watcher.generation !== view.generation
      || view.currentDetail?.kind !== watcher.kind
      || view.currentDetail.id !== watcher.id
      || !$("#detail").classList.contains("active")
    ) return;
    if (document.visibilityState === "hidden") return;

    try {
      const availabilityUrl = new URL(
        watcher.kind === "anime"
          ? "/api/music/release-groups/availability"
          : `/api/music/${watcher.kind}/${encodeURIComponent(watcher.id)}/availability`,
        window.location.origin,
      );
      if (watcher.kind === "artist") {
        incompleteArtistReleaseGroups(watcher.data)
          .slice(0, 50)
          .forEach((group) => {
            availabilityUrl.searchParams.append(
              "releaseGroup",
              String(group.id),
            );
          });
      }
      const groupIds = watcher.kind === "anime"
        ? [...animeReleaseGroups(watcher.data).keys()]
        : [];
      const urls: string[] = [];
      if (watcher.kind === "anime") {
        for (let index = 0; index < groupIds.length; index += 50) {
          const url = new URL(availabilityUrl);
          groupIds.slice(index, index + 50).forEach(
            id => url.searchParams.append("releaseGroup", id),
          );
          urls.push(`${url.pathname}${url.search}`);
        }
      } else {
        urls.push(`${availabilityUrl.pathname}${availabilityUrl.search}`);
      }
      const responses = await Promise.all(urls.map(url => getJson<AvailabilityResponse>(
        url, 30_000, view.signal,
      )));
      const availability: AvailabilityResponse = watcher.kind === "anime"
        ? { releaseGroups: Object.assign({}, ...responses.map(response => response.releaseGroups || {})) }
        : responses[0];
      if (
        detailAvailabilityWatcher !== watcher
        || watcher.generation !== view.generation
        || view.currentDetail?.kind !== watcher.kind
        || view.currentDetail.id !== watcher.id
      ) return;
      applyDetailAvailability(watcher, availability);
      if (
        watcher.kind !== "anime" && availability.settled
        && (
          watcher.kind !== "artist"
          || !incompleteArtistReleaseGroups(watcher.data).length
        )
      ) {
        stopDetailAvailability();
      } else {
        scheduleDetailAvailability(watcher);
      }
    } catch {
      if (
        detailAvailabilityWatcher === watcher
        && watcher.generation === view.generation
      ) {
        scheduleDetailAvailability(watcher, 30_000);
      }
    }
  }

  function startDetailAvailability(
    detail: WatchableDetail,
    delay = 5_000,
  ) {
    stopDetailAvailability();
    const watcher: DetailAvailabilityWatcher = {
      ...detail,
      id: detail.kind === "anime" ? String(detail.data.slug || view.currentDetail?.id || "") : String(detail.data.id),
      generation: view.generation,
    };
    detailAvailabilityWatcher = watcher;
    scheduleDetailAvailability(watcher, delay);
  }

  document.addEventListener("visibilitychange", () => {
    const watcher = detailAvailabilityWatcher;
    if (
      document.visibilityState === "visible"
      && watcher
      && !watcher.timer
    ) {
      scheduleDetailAvailability(watcher, 0);
    }
  });

  return { startDetailAvailability, stopDetailAvailability };
}

export type Availability = ReturnType<typeof createAvailability>;
