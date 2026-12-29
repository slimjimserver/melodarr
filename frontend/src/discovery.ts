import type { AnimeThemeLink, AppView } from "./types";
import {
  $,
  isMobileDevice,
  isPlainPrimaryClick,
  mobilePlexDestination,
  requiredDescendant,
  resetPageScroll,
  showToast,
  skeletonBlock,
} from "./ui";
import { loadDetailCover, resetDetailCover } from "./discovery/artwork";
import {
  addPlexAvailability,
  artistDisplayName,
  createServiceIconLink,
  detailPath,
  detailPlexLinks,
  interceptInternalLink,
  releaseGroupDisplayTitle,
} from "./discovery/links";
import type { DetailActionContext, DetailKind, DetailOrigin, DetailReference, DetailView, LoadedDetail } from "./discovery/details";
import type { DiscoverySession } from "./discovery/client";
import { createDiscoveryClient } from "./discovery/client";
import { createCards } from "./discovery/cards";
import {
  animeReleaseGroups,
  applyAnimeReleaseGroupAvailability,
  applyArtistReleaseGroupAvailability,
  artistReleaseGroups,
  createAvailability,
  renderDownloadStatus,
  requestStatusLabel,
  setReleaseLabel,
} from "./discovery/availability";
import { setupSearch } from "./discovery/search";
import { createRecommendations } from "./discovery/recommendations";
import { createArtistPage } from "./discovery/artist";
import { createArtistRequestDialog } from "./discovery/artist-request";
import { createAnimePages, releaseAnimeRequestContext } from "./discovery/anime";
import { createArtistFollows } from "./followed-artists";
import { createFollowing } from "./following";
import { createDiscoverHome } from "./discovery/home";
import { createWeeklyAlbums } from "./discovery/weekly";
import type { ArtistDetail, ArtistIdentity, ReleaseGroupDetail } from "./discovery/catalog";

export function setupDiscovery(session: DiscoverySession) {
  const { api } = session;
  const client = createDiscoveryClient(session);
  const { getJson, getDetail, postJson } = client;

  type DetailRequest = {
    prefetch: boolean;
    settled: boolean;
    promise: Promise<LoadedDetail>;
    expiresAt: number;
    lastAccessedAt: number;
  };
  type RevalidationStatus = { status: string; polling?: boolean; lastRefreshAt?: number };
  type ArtistRevalidation = {
    artistId: string;
    baselineRefreshAt: number;
    expiresAt: number;
    generation: number;
    timer?: ReturnType<typeof setTimeout>;
  };

  let currentDetail: DetailReference | null = null;
  let loadedDetail: LoadedDetail | undefined;
  const detailHistory: DetailReference[] = [];
  let detailOrigin: DetailOrigin = { view: "discover", scrollY: 0 };
  let lidarrExternalUrl: string | undefined;
  let lidarrExternalUrlRequest: Promise<string> | undefined;
  let lidarrExternalUrlVersion = 0;

  const detailRequests = new Map<string, DetailRequest>();
  const detailUpgrades = new Map<string, Promise<LoadedDetail>>();
  const detailPrefetchTimers = new Set<ReturnType<typeof setTimeout>>();
  let detailSessionGeneration = 0;
  let detailNavigationGeneration = 0;
  let detailSessionAbort = new AbortController();
  let artistRevalidation: ArtistRevalidation | undefined;

  const detailCacheMaxEntries = 32;
  const detailPrefetchTtl = 2 * 60 * 1000;
  const detailOpenedTtl = 15 * 60 * 1000;

  const view: DetailView = {
    get currentDetail() { return currentDetail; },
    get currentAnime() { return loadedDetail?.kind === "anime" ? loadedDetail.data : undefined; },
    get generation() { return detailSessionGeneration; },
    get signal() { return detailSessionAbort.signal; },
    captureDetailActionContext,
    isCurrentDetailAction,
  };
  const artistRequest = createArtistRequestDialog(client, view, artistId => {
    if (currentDetail?.kind === "artist" && currentDetail.id === artistId && loadedDetail?.kind === "artist") {
      startDetailAvailability(loadedDetail, 0);
    }
  });
  const actions = { showDetail, addDetailPrefetch, openRequestDialog: artistRequest.openRequestDialog, requestReleaseGroup };
  const cards = createCards(actions, getLidarrExternalUrl);
  const { createCard, followedReleaseCard } = cards;
  const home = createDiscoverHome(session, cards, syncSections);
  const weekly = createWeeklyAlbums(session, client, cards, home.layout);
  const { resetSearch, findArtists, resetTrackActions } = setupSearch(client, actions, cards, () => home.refresh());
  const recommendations = createRecommendations(client, actions, cards);
  const { loadRecommendations, resetRecommendations } = recommendations;
  const availability = createAvailability(view, client, updateAlbumRequestDelete);
  const { startDetailAvailability, stopDetailAvailability } = availability;
  const anime = createAnimePages(session, view, client, actions, cards, detailNavigationState, invalidateAssociations);
  const { createReleaseAnimeThemes, renderAnimeDetail, renderAnimeSeriesDetail, startAnimeResolution, stopAnimeResolution } = anime;
  const artist = createArtistPage(view, client, cards, availability, recommendations, anime);
  const { renderDiscography } = artist;
  function artistLink(artist: ArtistIdentity) {
    const link = document.createElement("a");
    link.className = "artist-detail-link";
    link.href = detailPath("artist", artist.id);
    link.textContent = artist.name;
    interceptInternalLink(link, () => showDetail("artist", artist.id));
    return link;
  }
  const artistFollows = createArtistFollows(session, {
    releaseCard: followedReleaseCard, artistLink, findArtists,
    changed: () => {
      recommendationDay = undefined;
      home.refresh(true);
      syncSections();
    },
  });
  const returnToDiscover = () => window.dispatchEvent(new Event("melodarr-return-discover"));
  const following = createFollowing(session, {
    releaseCard: followedReleaseCard, artistLink,
    findArtists: () => { returnToDiscover(); findArtists(); },
  });
  interceptInternalLink($("#following .following-back"), returnToDiscover);
  interceptInternalLink($("#weekly .following-back"), () => {
    if (history.state?.fromDiscover) history.back();
    else returnToDiscover();
  });
  interceptInternalLink($("#popular .following-back"), () => {
    if (history.state?.fromDiscover) history.back();
    else returnToDiscover();
  });
  let recommendationDay: number | undefined;
  let rolloverTimer: number | undefined;
  const utcDay = () => Math.floor(Date.now() / 86_400_000);

  function syncSections() {
    window.clearTimeout(rolloverTimer);
    weekly.onView();
    recommendations.onView(home.layout.hidden("charts"));
    if ($("#popular").classList.contains("active") && session.active) {
      if (recommendationDay === undefined) { recommendationDay = utcDay(); void loadRecommendations(); }
      return;
    }
    if (!home.layout.ready()) return;
    artistFollows.onView();
    if (["requests", "discovery", "charts"].every(key => home.layout.hidden(key))) {
      if (recommendationDay !== undefined) resetRecommendations();
      recommendationDay = undefined;
    } else if (session.active && !document.hidden && $("#discover").classList.contains("active")) {
      const day = utcDay();
      const personalVisible = ["requests", "discovery"].some(key => !home.layout.hidden(key));
      if (personalVisible) {
        // One local timer, not a poll. Hidden/suspended tabs catch up when reopened.
        rolloverTimer = window.setTimeout(syncSections, (day + 1) * 86_400_000 - Date.now() + 1);
      }
      // If only charts are visible, leave their existing polling cadence alone.
      if (day === recommendationDay || (recommendationDay !== undefined && !personalVisible)) return;
      const rollover = recommendationDay !== undefined;
      recommendationDay = day;
      void loadRecommendations(rollover);
    }
  }

  function sectionsOnView() {
    following.onView();
    home.onView();
    syncSections();
  }

  function invalidateAssociations(affectedReleaseGroupIds: string[]) {
    affectedReleaseGroupIds.forEach((id) => {
      detailRequests.delete(`release-group:${String(id)}`);
    });
    // Artist summaries embed these release-to-anime associations too.
    for (const key of detailRequests.keys()) {
      if (key.startsWith("artist:")) detailRequests.delete(key);
    }
  }

  async function getLidarrExternalUrl() {
    if (session.currentUser?.role !== "admin") return "";
    if (lidarrExternalUrl !== undefined) return lidarrExternalUrl;
    if (lidarrExternalUrlRequest) return lidarrExternalUrlRequest;

    const requestVersion = lidarrExternalUrlVersion;
    const request = getJson<{ lidarr: { externalUrl?: string } }>(
      "/api/settings", 30_000, detailSessionAbort.signal,
    )
      .then((settings) => {
        const externalUrl = String(settings.lidarr.externalUrl || "");
        if (requestVersion !== lidarrExternalUrlVersion) return "";
        lidarrExternalUrl = externalUrl;
        return externalUrl;
      })
      .catch(() => "");
    lidarrExternalUrlRequest = request;
    request.finally(() => {
      if (lidarrExternalUrlRequest === request) {
        lidarrExternalUrlRequest = undefined;
      }
    });
    return request;
  }

  function captureDetailActionContext(): DetailActionContext {
    const detail = currentDetail && $("#detail").classList.contains("active")
      ? { ...currentDetail }
      : undefined;
    return {
      sessionGeneration: detailSessionGeneration,
      navigationGeneration: detailNavigationGeneration,
      detail,
    };
  }

  function isCurrentDetailAction(context: DetailActionContext) {
    if (context.sessionGeneration !== detailSessionGeneration) return false;
    if (!context.detail) return true;
    return (
      context.navigationGeneration === detailNavigationGeneration
      && $("#detail").classList.contains("active")
      && currentDetail?.kind === context.detail.kind
      && currentDetail.id === context.detail.id
    );
  }

  function invalidateDetailNavigation() {
    detailNavigationGeneration += 1;
    artistRequest.reset();
  }

  function showView(id: AppView) {
    if (id !== "detail") {
      invalidateDetailNavigation();
      stopArtistRevalidation();
      stopDetailAvailability();
      stopAnimeResolution();
      loadedDetail = undefined;
    }
    document.querySelectorAll(".view, .nav-link").forEach((element) => element.classList.remove("active"));
    $(`#${id}`).classList.add("active");
    const origin = id === "detail" ? detailOrigin.view : id;
    const currentNavigationView = origin === "following" || origin === "weekly" || origin === "popular" ? "discover" : origin;
    document.querySelectorAll<HTMLElement>("[data-view]").forEach((button) => {
      const isCurrent = button.dataset.view === currentNavigationView;
      button.classList.toggle("active", isCurrent);
      if (isCurrent) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    resetPageScroll();
    $("#main-content").focus();
    sectionsOnView();
  }

  function detailNavigationState(kind: DetailKind, id: string) {
    return {
      kind,
      id,
      detailOrigin,
      detailHistory: [...detailHistory],
    };
  }

  function pruneDetailRequests(now = Date.now()) {
    detailRequests.forEach((entry, key) => {
      if (entry.settled && entry.expiresAt <= now) detailRequests.delete(key);
    });

    const settledEntries = [...detailRequests.entries()]
      .filter(([, entry]) => entry.settled)
      .sort((left, right) => left[1].lastAccessedAt - right[1].lastAccessedAt);
    settledEntries
      .slice(0, Math.max(0, settledEntries.length - detailCacheMaxEntries))
      .forEach(([key]) => detailRequests.delete(key));
  }

  function storeSettledDetail(
    key: string,
    data: LoadedDetail,
    prefetch = false,
    generation = detailSessionGeneration,
  ) {
    if (generation !== detailSessionGeneration) return false;
    const now = Date.now();
    detailRequests.set(key, {
      prefetch,
      settled: true,
      promise: Promise.resolve(data),
      expiresAt: now + (prefetch ? detailPrefetchTtl : detailOpenedTtl),
      lastAccessedAt: now,
    });
    pruneDetailRequests(now);
    return true;
  }

  function loadDetail(kind: DetailKind, id: string, prefetch = false): Promise<LoadedDetail> {
    const key = `${kind}:${id}`;
    const now = Date.now();
    pruneDetailRequests(now);
    const existing = detailRequests.get(key);
    if (existing && (prefetch || !existing.prefetch || existing.settled)) {
      existing.lastAccessedAt = now;
      if (!prefetch) {
        existing.prefetch = false;
        if (existing.settled) existing.expiresAt = now + detailOpenedTtl;
      }
      return existing.promise;
    }

    const entry = {
      prefetch,
      settled: false,
      expiresAt: Number.POSITIVE_INFINITY,
      lastAccessedAt: now,
    } as DetailRequest;
    const generation = detailSessionGeneration;
    const query = prefetch ? "?prefetch=1" : "";
    const timeout = prefetch ? 30_000 : kind === "artist" ? 120_000 : 60_000;
    const endpoint = kind === "anime" || kind === "series"
      ? `/api/${kind}/${encodeURIComponent(id)}`
      : `/api/music/${kind}/${encodeURIComponent(id)}`;
    entry.promise = getDetail(
      kind,
      `${endpoint}${query}`,
      timeout,
      detailSessionAbort.signal,
    )
      .then((data) => {
        if (generation !== detailSessionGeneration) {
          const error = new Error("This detail request belongs to a previous session.");
          error.name = "AbortError";
          throw error;
        }
        entry.settled = true;
        const settledAt = Date.now();
        entry.expiresAt = settledAt + (entry.prefetch ? detailPrefetchTtl : detailOpenedTtl);
        entry.lastAccessedAt = settledAt;
        pruneDetailRequests(settledAt);
        return data;
      })
        .catch((error) => {
          if (detailRequests.get(key) === entry) detailRequests.delete(key);
          throw error;
        });
    detailRequests.set(key, entry);
    return entry.promise!;
  }

  function addDetailPrefetch(element: Element, kind: DetailKind, id: string) {
    let timer: ReturnType<typeof setTimeout>;
    element.addEventListener("pointerenter", () => {
      timer = setTimeout(() => {
        detailPrefetchTimers.delete(timer);
        loadDetail(kind, id, true).catch(() => {});
      }, 200);
      detailPrefetchTimers.add(timer);
    });
    element.addEventListener("pointerleave", () => {
      clearTimeout(timer);
      detailPrefetchTimers.delete(timer);
    });
    element.addEventListener("focus", () => loadDetail(kind, id, true).catch(() => {}));
  }

  function upgradeProvisionalDetail(kind: "artist" | "release-group", id: string) {
    const key = `${kind}:${id}`;
    if (detailUpgrades.has(key)) return;
    const generation = detailSessionGeneration;
    const upgrade = getDetail(
      kind,
      `/api/music/${kind}/${encodeURIComponent(id)}?complete=1`,
      120_000,
      detailSessionAbort.signal,
    );
    detailUpgrades.set(key, upgrade);
    upgrade
      .then((data) => {
        if (!storeSettledDetail(key, data, false, generation)) return;
        if (currentDetail?.kind !== kind || currentDetail.id !== id) return;
        renderDetail(data);
      })
      .catch((error) => {
        if (generation !== detailSessionGeneration) return;
        if (currentDetail?.kind !== kind || currentDetail.id !== id) return;
        $("#detail-message").textContent = error.name === "AbortError"
          ? "MusicBrainz timed out. Showing Lidarr metadata."
          : `Showing Lidarr metadata. MusicBrainz: ${error.message}`;
      })
      .finally(() => {
        if (detailUpgrades.get(key) === upgrade) detailUpgrades.delete(key);
      });
  }

  function stopArtistRevalidation() {
    if (artistRevalidation?.timer) clearTimeout(artistRevalidation.timer);
    artistRevalidation = undefined;
  }

  function scheduleArtistRevalidationPoll(watcher: ArtistRevalidation) {
    if (Date.now() >= watcher.expiresAt) {
      if (artistRevalidation === watcher) artistRevalidation = undefined;
      if (currentDetail?.kind === "artist" && currentDetail.id === watcher.artistId) {
        $("#detail-message").textContent = "Showing cached discography. Refresh continues in the background.";
      }
      return;
    }
    watcher.timer = setTimeout(() => pollArtistRevalidation(watcher), 1_500);
  }

  async function reloadRevalidatedArtist(watcher: ArtistRevalidation, refreshedAt: number) {
    const key = `artist:${watcher.artistId}`;
    detailRequests.delete(key);
    try {
      const data = await getDetail(
        "artist",
        `/api/music/artist/${encodeURIComponent(watcher.artistId)}`
          + `?complete=1&revision=${encodeURIComponent(refreshedAt)}`,
        120_000,
        detailSessionAbort.signal,
      );
      if (!storeSettledDetail(key, data, false, watcher.generation)) return;
      if (currentDetail?.kind !== "artist" || currentDetail.id !== watcher.artistId) return;
      renderDetail(data);
    } catch (error) {
      if (watcher.generation !== detailSessionGeneration) return;
      if (currentDetail?.kind === "artist" && currentDetail.id === watcher.artistId) {
        $("#detail-message").textContent = `Showing cached discography: ${error.message}`;
      }
    }
  }

  async function pollArtistRevalidation(watcher: ArtistRevalidation) {
    if (
      artistRevalidation !== watcher
      || watcher.generation !== detailSessionGeneration
      || currentDetail?.kind !== "artist"
      || currentDetail.id !== watcher.artistId
    ) return;
    try {
      const state = await getJson<RevalidationStatus>(
        `/api/music/artist/${encodeURIComponent(watcher.artistId)}/revalidation`,
        30_000,
        detailSessionAbort.signal,
      );
      if (artistRevalidation !== watcher || watcher.generation !== detailSessionGeneration) return;
      if (state.status === "refreshing") {
        $("#detail-message").textContent = "Updating discography from MusicBrainz…";
      }
      if (state.polling) {
        scheduleArtistRevalidationPoll(watcher);
        return;
      }
      artistRevalidation = undefined;
      const refreshedAt = Number(state.lastRefreshAt || 0);
      if (state.status === "refreshed" && refreshedAt > watcher.baselineRefreshAt) {
        await reloadRevalidatedArtist(watcher, refreshedAt);
      } else if (
        state.status === "failed"
        && currentDetail?.kind === "artist"
        && currentDetail.id === watcher.artistId
      ) {
        $("#detail-message").textContent = "Showing cached discography. Refresh will retry.";
      }
    } catch {
      if (artistRevalidation === watcher) artistRevalidation = undefined;
    }
  }

  async function startArtistRevalidation(data: ArtistDetail) {
    if (
      data.provisional
      || data.metadataSource !== "MusicBrainz"
      || currentDetail?.kind !== "artist"
      || currentDetail.id !== data.id
      || artistRevalidation?.artistId === data.id
    ) return;
    const generation = detailSessionGeneration;
    try {
      const state = await postJson<RevalidationStatus>(
        `/api/music/artist/${encodeURIComponent(data.id)}/revalidate`,
        {},
        detailSessionAbort.signal,
      );
      if (
        !state.polling
        || generation !== detailSessionGeneration
        || currentDetail?.kind !== "artist"
        || currentDetail.id !== data.id
      ) return;
      const watcher: ArtistRevalidation = {
        artistId: data.id,
        baselineRefreshAt: Number(state.lastRefreshAt || 0),
        expiresAt: Date.now() + 5 * 60 * 1000,
        generation,
      };
      artistRevalidation = watcher;
      scheduleArtistRevalidationPoll(watcher);
    } catch {
      // Opportunistic freshness checks must never disrupt a cached page.
    }
  }

  // Capture the actual result before its click handler switches views. Touch
  // may not focus the link, and several track matches can share an album URL.
  let resultSerial = 0;
  let openingResultId: string | undefined;
  $("#results").addEventListener("click", event => {
    if (!isPlainPrimaryClick(event) || !(event.target instanceof Element)) return;
    const link = event.target.closest("a.card-open");
    if (!link) return;
    link.id ||= `search-result-${++resultSerial}`;
    openingResultId = link.id;
  }, { capture: true });

  function showDetail(kind: DetailKind, id: string, addToHistory = true, updateHistory = true) {
    invalidateDetailNavigation();
    stopArtistRevalidation();
    stopDetailAvailability();
    stopAnimeResolution();
    loadedDetail = undefined;
    const activeView = document.querySelector<HTMLElement>(".view.active")?.id;
    if (addToHistory && currentDetail && activeView === "detail") {
      detailHistory.push(currentDetail);
    } else if (addToHistory) {
      detailHistory.length = 0;
      detailOrigin = {
        view: activeView === "library" || activeView === "following" || activeView === "weekly" || activeView === "popular" ? activeView : "discover",
        scrollY: window.scrollY,
        searchResultId: openingResultId,
      };
      openingResultId = undefined;
    }
    currentDetail = { kind, id };
    const generation = detailSessionGeneration;
    if (updateHistory) {
      window.history.pushState(
        detailNavigationState(kind, id),
        "",
        detailPath(kind, id),
      );
    }
    const previous = detailHistory.at(-1);
    const previousLabel = previous?.kind === "artist"
      ? "artist"
      : previous?.kind === "release-group"
        ? "album"
        : previous?.kind === "anime"
          ? "anime"
          : previous?.kind === "series" ? "series" : "release";
    $("#back-to-search").textContent = previous
      ? `← Back to ${previousLabel}`
      : detailOrigin.view === "following" ? "← Back to Following"
      : detailOrigin.view === "weekly" ? "← Back to Albums of the week"
      : detailOrigin.view === "popular" ? "← Back to Popular albums right now"
      : detailOrigin.view === "library" ? "← Back to library" : "← Back to search";
    showView("detail");
    const detailResults = $("#detail-results");
    detailResults.setAttribute("aria-busy", "true");
    detailResults.replaceChildren(skeletonBlock("skeleton-card", kind === "release" ? 6 : 4));
    $("#detail-title").textContent = "";
    $("#detail-eyebrow").textContent = "";
    $("#detail-subtitle").textContent = "";
    $("#detail-cover").classList.toggle("anime-cover", kind === "anime");
    resetDetailCover(kind !== "release" && kind !== "series");
    $("#detail-message").textContent = kind === "artist"
      ? "Loading artist and discography…"
      : kind === "release-group"
        ? "Loading album and release information…"
        : kind === "anime"
          ? "Loading anime themes…"
          : kind === "series" ? "Loading related anime…" : "Loading release…";

    loadDetail(kind, id)
      .then((data) => {
        if (generation !== detailSessionGeneration) return;
        if (currentDetail?.kind !== kind || currentDetail?.id !== id) return;
        renderDetail(data);
        if ((data.kind === "artist" || data.kind === "release-group") && data.data.provisional) {
          $("#detail-message").textContent = kind === "artist"
            ? "Showing Lidarr catalog. Loading MusicBrainz discography…"
            : "Showing Lidarr metadata. Loading MusicBrainz releases…";
          upgradeProvisionalDetail(data.kind, id);
        }
      })
      .catch((error) => {
        if (generation !== detailSessionGeneration) return;
        if (currentDetail?.kind !== kind || currentDetail?.id !== id) return;
        const provider = kind === "anime" || kind === "series" ? "AnimeThemes" : "MusicBrainz";
        $("#detail-message").textContent = error.name === "AbortError"
          ? `${provider} timed out. Try again.`
          : `Could not load page: ${error.message}`;
        const retry = document.createElement("button");
        retry.className = "outline";
        retry.type = "button";
        retry.textContent = kind === "artist" ? "Retry discography" : "Retry";
        retry.addEventListener("click", () => showDetail(kind, id, false, false));
        detailResults.replaceChildren(retry);
      })
      .finally(() => {
        if (
          generation === detailSessionGeneration
          && currentDetail?.kind === kind
          && currentDetail?.id === id
        ) {
          detailResults.removeAttribute("aria-busy");
        }
      });
  }

  function addExternalLinks(container: Element, kind: DetailKind, id: string, spotify?: string, deezerUrl = "", plexUrl = "", plexampUrl = "") {
    const links = document.createElement("div");
    links.className = "external-icons";
    const destinations = [
      ["/icons/musicbrainz.svg", `https://musicbrainz.org/${kind}/${id}`, "Open on MusicBrainz"],
    ];

    destinations.forEach(([icon, url, label]) => links.append(
      createServiceIconLink(url, icon, label, "external-link-musicbrainz"),
    ));
    if (spotify) {
      const mobile = isMobileDevice();
      links.append(createServiceIconLink(
        spotify,
        "/icons/spotify.svg",
        mobile ? "Open in Spotify" : "Open on Spotify",
        "external-link-spotify",
        !mobile,
      ));
    }
    if (kind === "artist" && deezerUrl) {
      links.append(createServiceIconLink(
        deezerUrl,
        "/icons/deezer.svg",
        "Open on Deezer",
        "external-link-deezer",
      ));
    }
    if (plexUrl) {
      const destination = mobilePlexDestination(plexUrl, plexampUrl);
      links.append(createServiceIconLink(
        destination.url,
        "/icons/plex.svg",
        destination.label,
        "external-link-plex",
        destination.openInNewTab,
      ));
    }
    container.append(links);
    getLidarrExternalUrl().then((externalUrl) => {
      if (!externalUrl) return;
      const resource = kind === "artist" ? "artist" : "album";
      const bell = links.querySelector(".album-detail-controls, .notification-mute");
      links.insertBefore(createServiceIconLink(
        `${externalUrl}/${resource}/${encodeURIComponent(id)}`,
        "/icons/lidarr.svg",
        "Open in Lidarr",
        "external-link-lidarr",
      ), bell);
    });
    return links;
  }

  function createMeta(kind: "artist" | "release-group", data: ArtistDetail | ReleaseGroupDetail) {
    const meta = document.createElement("div");
    meta.className = "artist-meta";
    const id = document.createElement("strong");
    id.textContent = `MusicBrainz ID: ${data.id}`;
    meta.append(id);
    const plexLinks = detailPlexLinks(kind, data);
    addExternalLinks(
      meta,
      kind,
      data.id,
      data.spotify,
      data.deezer,
      plexLinks.url,
      plexLinks.plexampUrl,
    );
    return meta;
  }

  async function requestReleaseGroup(releaseGroup: {
    id: string;
    button: HTMLButtonElement;
    animeContext?: AnimeThemeLink;
  }) {
    const action = captureDetailActionContext();
    const button = releaseGroup.button;
    const peerButtons = [...$("#detail-results").querySelectorAll<HTMLElement>("[data-release-group-id]")]
      .filter(card => card.dataset.releaseGroupId === releaseGroup.id)
      .map(card => card.querySelector<HTMLButtonElement>(".release-group-request"))
      .filter((peer): peer is HTMLButtonElement => Boolean(peer && peer !== button));
    const weeklyCards = $("#weekly-list").querySelectorAll<HTMLElement>(`[data-item-id="${CSS.escape(releaseGroup.id)}"]`);
    const popularCards = document.querySelectorAll<HTMLElement>('#popular-list [data-item-id="' + CSS.escape(releaseGroup.id) + '"]');
    [...weeklyCards, ...popularCards].forEach(card => {
      const peer = card.querySelector("button");
      if (peer && peer !== button && !peerButtons.includes(peer)) peerButtons.push(peer);
    });
    const buttons = [button, ...peerButtons];
    const previous = buttons.map(target => ({ target, label: target.textContent, disabled: target.disabled }));
    buttons.forEach(target => {
      target.disabled = true;
      setReleaseLabel(target, "Sending to Lidarr…");
    });
    try {
      const result = await postJson<{ message: string; alreadyExists?: boolean; pending?: boolean }>("/api/request/release-group", {
        mbid: releaseGroup.id,
        ...(releaseGroup.animeContext || {}),
      }, detailSessionAbort.signal);
      // A listener can return to Discover before the detail request completes.
      if (action.sessionGeneration !== detailSessionGeneration) return;
      artistFollows.requestChanged(releaseGroup.id, Boolean(action.detail));
      const confirmation = result.alreadyExists ? "Available" : result.pending ? "Queued" : "Requested";
      buttons.forEach(target => setReleaseLabel(target, confirmation));
      if (weeklyCards.length) weekly.invalidate();
      if (popularCards.length) recommendations.invalidateChart(releaseGroup.id);
      // The same album may also appear in New from artists you follow.
      // Keep the clicked card's confirmation and refresh any duplicate pick.
      const picks = Array.from(document.querySelectorAll<HTMLElement>('#discover-sections > :is([data-section="requests"], [data-section="discovery"], [data-section="charts"])'));
      if (!picks.some(row => row.contains(button)) && picks.some(row => row.querySelector(`[data-item-id="${CSS.escape(releaseGroup.id)}"]`))) {
        recommendationDay = undefined;
        syncSections();
      }
      home.refresh();
      if (!isCurrentDetailAction(action)) return;
      showToast(result.message);
      if (
        currentDetail?.kind === "release-group"
        && currentDetail.id === releaseGroup.id
        && loadedDetail?.kind === "release-group"
      ) {
        startDetailAvailability(loadedDetail, 0);
      } else if (
        currentDetail?.kind === "artist"
        && loadedDetail?.kind === "artist"
      ) {
        const group = artistReleaseGroups(loadedDetail.data)
          .find((item) => String(item.id) === releaseGroup.id);
        if (group) {
          // Keep the just-requested state stable until the Lidarr library
          // snapshot observes it, then transition to Search missing/Available.
          group.availableInLidarr = true;
          group.availabilityPending = !result.alreadyExists;
          group.fullyAvailableInLidarr = Boolean(result.alreadyExists);
          group.requestStatus = result.pending ? "queued" : "requested";
          applyArtistReleaseGroupAvailability(loadedDetail.data, {});
          startDetailAvailability(loadedDetail, 0);
        }
      } else if (currentDetail?.kind === "anime" && loadedDetail?.kind === "anime") {
        const groups = animeReleaseGroups(loadedDetail.data).get(releaseGroup.id) || [];
        groups.forEach((group) => {
          group.availableInLidarr = true;
          group.availabilityPending = !result.alreadyExists;
          group.fullyAvailableInLidarr = Boolean(result.alreadyExists);
          group.requestStatus = result.pending ? "queued" : "requested";
        });
        applyAnimeReleaseGroupAvailability(loadedDetail.data, {});
        startDetailAvailability(loadedDetail, 0);
      }
    } catch (error) {
      // The shared shelf may still be mounted after navigating away from details.
      if (action.sessionGeneration !== detailSessionGeneration || error.name === "AbortError") return;
      if (isCurrentDetailAction(action)) showToast(error.message, true);
      previous.forEach(({ target, label, disabled }) => {
        setReleaseLabel(target, label);
        target.disabled = disabled;
      });
    }
  }

  function addMuteButton(container: HTMLElement, kind: "artist" | "release-group", mbid: string) {
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(mbid)) return;
    const action = captureDetailActionContext();
    const bell = document.createElement("button");
    bell.type = "button"; bell.className = "notification-mute"; bell.dataset.notificationMute = "true";
    bell.title = "Mute availability notifications"; bell.setAttribute("aria-label", bell.title); bell.setAttribute("aria-pressed", "false");
    const icon = document.createElement("img"); icon.alt = ""; icon.width = 24; icon.height = 24; icon.decoding = "async"; bell.append(icon);
    bell.disabled = true; container.append(bell);
    const label = (muted: boolean) => { icon.src = muted ? "/icons/bell-snooze.svg" : "/icons/bell-alert.svg"; bell.setAttribute("aria-pressed", String(muted)); bell.dataset.muted = String(muted); };
    api<{ muted: boolean }>(`/api/account/notifications/mutes/${kind}/${encodeURIComponent(mbid)}`, {
      signal: detailSessionAbort.signal,
    })
      .then((state) => {
        if (!isCurrentDetailAction(action)) return;
        label(state.muted);
        bell.disabled = false;
      })
      .catch(() => {
        if (isCurrentDetailAction(action)) bell.remove();
      });
    bell.addEventListener("click", async (event) => {
      event.preventDefault(); event.stopPropagation();
      const action = captureDetailActionContext();
      const muted = bell.dataset.muted !== "true"; bell.disabled = true;
      try {
        const state = await api<{ muted: boolean }>(`/api/account/notifications/mutes/${kind}/${encodeURIComponent(mbid)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ muted }),
          signal: detailSessionAbort.signal,
        });
        if (!isCurrentDetailAction(action)) return;
        label(state.muted);
      }
      catch { /* Keep the last known state; the account page exposes details. */ }
      finally {
        if (isCurrentDetailAction(action)) bell.disabled = false;
      }
    });
  }

  function updateAlbumRequestDelete(requestId: number | null) {
    if (loadedDetail?.kind !== "release-group" || currentDetail?.kind !== "release-group"
      || !$("#detail").classList.contains("active")) return;
    const controls = $("#detail-results").querySelector<HTMLElement>(".album-detail-controls");
    if (!controls) return;
    const existing = controls.querySelector<HTMLButtonElement>(".album-request-delete");
    if (requestId === null || !Number.isSafeInteger(requestId) || requestId <= 0) {
      existing?.remove();
      return;
    }
    if (existing?.dataset.requestId === String(requestId)) return;
    const action = captureDetailActionContext();
    const { data } = loadedDetail;
    const label = [releaseGroupDisplayTitle(data), data.artist, data.type].filter(Boolean).join(" · ");
    const button = session.deleteRequestButton({ id: requestId, label }, () => {
      if (!isCurrentDetailAction(action) || loadedDetail?.kind !== "release-group") return;
      // Deleting history doesn't cancel acquisition or remove files. Refresh
      // the live private request ID and retain the album page and its state.
      updateAlbumRequestDelete(null);
      const bell = $("#detail-results").querySelector<HTMLButtonElement>(".notification-mute:not(:disabled)");
      (bell || $("#back-to-search")).focus({ preventScroll: true });
      startDetailAvailability(loadedDetail, 0);
    });
    button.classList.add("album-request-delete");
    button.dataset.requestId = String(requestId);
    if (existing) existing.replaceWith(button);
    else controls.prepend(button);
  }

  function renderDetail(detail: LoadedDetail) {
    const { kind, data } = detail;
    const results = $("#detail-results");
    loadedDetail = detail;
    results.replaceChildren();
    $("#detail-message").textContent = "";

    if (kind === "anime") {
      renderAnimeDetail(data);
      startAnimeResolution(data);
      startDetailAvailability(detail);
      return;
    }

    if (kind === "series") {
      renderAnimeSeriesDetail(data);
      return;
    }

    if (kind === "artist") {
      $("#detail-eyebrow").textContent = "ARTIST DISCOGRAPHY";
      $("#detail-title").textContent = artistDisplayName(data);
      if (data.coverArtLarge) {
        loadDetailCover(data.coverArtLarge, `Artist image for ${data.name}`);
      } else {
        resetDetailCover();
      }
      $("#detail-subtitle").textContent = data.libraryOnly
        ? "Albums in your libraries"
        : [data.country, data.disambiguation].filter(Boolean).join(" · ");
      const meta = createMeta("artist", data);
      addMuteButton(requiredDescendant<HTMLElement>(meta, ".external-icons"), "artist", String(data.id));
      const facts = [data.type, data.gender, data.area, data.lifeSpan?.begin].filter(Boolean).join(" · ");
      if (facts) meta.append(document.createElement("br"), facts);
      results.append(meta);
      const requestButton = document.createElement("button");
      requestButton.className = "request-artist detail-availability-action";
      if (data.availableInLidarr) {
        requestButton.textContent = "In Lidarr";
        requestButton.disabled = true;
        requestButton.title = "This artist is already in Lidarr";
      } else {
        requestButton.textContent = "Add artist to Lidarr";
        requestButton.addEventListener("click", () => artistRequest.openRequestDialog(data));
      }
      const refreshButton = document.createElement("button");
      refreshButton.className = "secondary-action refresh-discography";
      refreshButton.type = "button";
      const refreshLabel = data.libraryOnly ? "Refresh library albums" : "Refresh discography";
      refreshButton.textContent = refreshLabel;
      refreshButton.addEventListener("click", async () => {
        refreshButton.disabled = true;
        refreshButton.textContent = "Refreshing…";
        $("#detail-message").textContent = data.libraryOnly
          ? "Refreshing albums from your libraries…"
          : "Refreshing from MusicBrainz…";
        const action = captureDetailActionContext();
        try {
          const refreshed = await postJson<ArtistDetail>(
            `/api/music/artist/${encodeURIComponent(data.id)}/refresh`,
            {},
            detailSessionAbort.signal,
          );
          const updated = { kind: "artist", data: refreshed } as const;
          if (!storeSettledDetail(`artist:${data.id}`, updated, false, action.sessionGeneration)) return;
          if (!isCurrentDetailAction(action)) return;
          if (currentDetail?.kind === "artist" && currentDetail?.id === data.id) {
            renderDetail(updated);
            $("#detail-message").textContent = refreshed.libraryOnly
              ? "Library albums refreshed."
              : "Discography refreshed from MusicBrainz.";
          }
        } catch (error) {
          if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
          $("#detail-message").textContent = error.message;
          refreshButton.disabled = false;
          refreshButton.textContent = refreshLabel;
        }
      });
      const actions = document.createElement("div");
      actions.className = "detail-actions";
      if (!data.libraryOnly) actions.append(artistFollows.artistButton({ id: data.id, name: data.name }), requestButton);
      actions.append(refreshButton);
      results.append(actions);

      results.append(renderDiscography(data));
      startArtistRevalidation(data);
      startDetailAvailability(detail);
      return;
    }

    if (kind === "release-group") {
      $("#detail-eyebrow").textContent = "ALBUM RELEASES";
      $("#detail-title").textContent = releaseGroupDisplayTitle(data);
      if (data.coverArtLarge) {
        loadDetailCover(data.coverArtLarge, `Cover art for ${data.title}`);
      } else {
        resetDetailCover();
      }
      const subtitle = $("#detail-subtitle");
      subtitle.replaceChildren();
      if (data.artistCredits?.length) {
        data.artistCredits.forEach((credit, index) => {
          if (index) subtitle.append(" · ");
          subtitle.append(credit.id ? artistLink(credit) : credit.name);
        });
      } else {
        // A flattened credit can represent several people, even with a primary artistId.
        subtitle.append(data.artist || "");
      }
      [data.type, data.date].filter(Boolean).forEach((value) => subtitle.append(` · ${value}`));
      const meta = createMeta("release-group", data);
      const controls = document.createElement("div");
      controls.className = "album-detail-controls";
      requiredDescendant<HTMLElement>(meta, ".external-icons").append(controls);
      addMuteButton(controls, "release-group", String(data.id));
      results.append(meta);
      const animeThemes = data.animeThemes || [];
      if (animeThemes.length) results.append(createReleaseAnimeThemes(animeThemes));
      const requestButton = document.createElement("button");
      requestButton.className = "request-artist detail-availability-action";
      if (data.fullyAvailableInLidarr) {
        requestButton.textContent = "Available";
        requestButton.disabled = true;
        requestButton.title = "This release group is fully available in Lidarr";
      } else if (["queued", "downloading"].includes(String(data.requestStatus || ""))) {
        requestButton.textContent = requestStatusLabel(data);
        requestButton.disabled = true;
        requestButton.title = "This release group is being requested from Lidarr";
      } else {
        requestButton.textContent = data.availableInLidarr
          ? "Search missing"
          : data.type === "Album" ? "Request album" : "Request release group";
        requestButton.addEventListener("click", () => requestReleaseGroup({
          id: data.id,
          button: requestButton,
          animeContext: releaseAnimeRequestContext(data),
        }));
      }
      const actions = document.createElement("div");
      actions.className = "detail-actions";
      actions.append(requestButton);
      results.append(actions);
      renderDownloadStatus(data);
      data.releases.forEach((release) => {
        const card = createCard(
          releaseGroupDisplayTitle(release),
          [release.date, release.country, release.format, release.trackCount ? `${release.trackCount} tracks` : "", release.status, release.disambiguation].filter(Boolean).join(" · "),
          () => showDetail("release", release.id),
          release.coverArt,
          "release",
          release.id,
        );
        card.dataset.releaseId = String(release.id);
        if (release.availableInPlex) addPlexAvailability(card, "This edition is in Plex");
        results.append(card);
      });
      // The first private request lookup should be immediate, even for an
      // album whose library availability was already settled.
      startDetailAvailability(detail, 0);
      return;
    }

    $("#detail-eyebrow").textContent = "RELEASE TRACKLIST";
    $("#detail-title").textContent = data.title;
    $("#detail-subtitle").textContent = [data.artist, data.date, data.country].filter(Boolean).join(" · ");
    data.tracks.forEach((track) => {
      const title = String(track.title || "Untitled");
      const romanizedTitle = String(track.romanizedTitle || "").trim();
      const displayTitle = romanizedTitle ? `${title} (${romanizedTitle})` : title;
      results.append(createCard(`${track.number}. ${displayTitle}`, track.artist || ""));
    });
  }

  function invalidateAuthenticatedDetailState() {
    detailSessionGeneration += 1;
    invalidateDetailNavigation();
    detailSessionAbort.abort();
    detailSessionAbort = new AbortController();
    detailPrefetchTimers.forEach((timer) => clearTimeout(timer));
    detailPrefetchTimers.clear();
    detailRequests.clear();
    detailUpgrades.clear();
    stopArtistRevalidation();
    stopDetailAvailability();
    stopAnimeResolution();
    anime.clearUi();
    artist.resetSort();
    currentDetail = null;
    loadedDetail = undefined;
    detailHistory.length = 0;
    detailOrigin = { view: "discover", scrollY: 0 };
    lidarrExternalUrlVersion += 1;
    lidarrExternalUrl = undefined;
    lidarrExternalUrlRequest = undefined;
    resetDetailCover();
    $("#detail-results").replaceChildren();
    $("#detail-results").removeAttribute("aria-busy");
    $("#detail-title").textContent = "";
    $("#detail-eyebrow").textContent = "";
    $("#detail-subtitle").textContent = "";
    $("#detail-message").textContent = "";
  }

  window.addEventListener("melodarr-authenticated", () => {
    invalidateAuthenticatedDetailState();
    home.reset();
    weekly.reset();
    following.reset();
    artistFollows.reset();
    recommendationDay = undefined;
    if (!window.location.pathname.startsWith("/discover/")) sectionsOnView();
  });
  window.addEventListener("melodarr-view-changed", sectionsOnView);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) window.clearTimeout(rolloverTimer);
    else if ($("#discover").classList.contains("active")) syncSections();
  });
  window.addEventListener("melodarr-requests-deleted", () => {
    recommendationDay = undefined;
    weekly.invalidate();
    recommendations.invalidateChart();
    home.refresh();
  });
  window.addEventListener("melodarr-recommendations-changed", () => {
    recommendationDay = undefined;
    syncSections();
  });
  window.addEventListener("melodarr-lidarr-settings-changed", () => {
    lidarrExternalUrlVersion += 1;
    lidarrExternalUrl = undefined;
    lidarrExternalUrlRequest = undefined;
  });
  window.addEventListener("melodarr-signed-out", () => {
    window.clearTimeout(rolloverTimer);
    home.reset();
    weekly.reset();
    following.reset();
    resetTrackActions();
    artistFollows.reset();
    resetRecommendations();
    resetSearch();
    invalidateAuthenticatedDetailState();
  });

  function restoreOrigin(origin: DetailOrigin) {
    window.requestAnimationFrame(() => {
      if (!session.active || !$(`#${origin.view}`).classList.contains("active")) return;
      if (origin.searchResultId) {
        const link = document.getElementById(origin.searchResultId);
        if (!link?.matches("#results a.card-open")) return;
        link.focus({ preventScroll: true });
      }
      window.scrollTo({ top: origin.scrollY, left: 0, behavior: "auto" });
    });
  }

  $("#back-to-search").addEventListener("click", () => {
    const previous = detailHistory.pop();
    if (previous) {
      // This is an in-app back action, not a new navigation. Replacing the
      // current detail URL prevents old album pages from being re-added to
      // the trail and replayed by repeated clicks.
      showDetail(previous.kind, previous.id, false, false);
      window.history.replaceState(
        detailNavigationState(previous.kind, previous.id),
        "",
        detailPath(previous.kind, previous.id),
      );
    } else {
      currentDetail = null;
      const origin = detailOrigin;
      showView(origin.view);
      window.history.replaceState(
        { view: origin.view },
        "",
        origin.view === "following" ? "/discover/following" : origin.view === "weekly" ? "/discover/albums-of-the-week" : origin.view === "popular" ? "/discover/popular-albums"
          : origin.view === "library" ? "/library" : "/",
      );
      restoreOrigin(origin);
    }
  });

  window.addEventListener("melodarr-home", () => {
    invalidateDetailNavigation();
    currentDetail = null;
    loadedDetail = undefined;
    stopDetailAvailability();
    detailHistory.length = 0;
    resetSearch();
    // Recommendation cards remain current through their own refresh events.
    // Keeping them mounted avoids refetching every thumbnail on navigation.
  });

  function showDetailFromLocation() {
    const match = window.location.pathname.match(/^\/(artists|albums|releases|anime|series)\/([^/]+)\/?$/);
    if (!match) return false;
    const routes: Record<string, DetailKind> = {
      artists: "artist",
      albums: "release-group",
      releases: "release",
      anime: "anime",
      series: "series",
    };
    const kind = routes[match[1]];
    const stateOrigin = window.history.state?.detailOrigin as DetailOrigin | undefined;
    detailOrigin = stateOrigin?.view === "library" || stateOrigin?.view === "following" || stateOrigin?.view === "weekly" || stateOrigin?.view === "popular"
      ? { view: stateOrigin.view, scrollY: Number(stateOrigin.scrollY) || 0 }
      : { view: "discover", scrollY: Number(stateOrigin?.scrollY) || 0, searchResultId: stateOrigin?.searchResultId };
    const stateHistory = window.history.state?.detailHistory;
    detailHistory.length = 0;
    if (Array.isArray(stateHistory)) {
      stateHistory.forEach((entry: DetailReference) => {
        if (
          ["artist", "release-group", "release", "anime", "series"].includes(entry?.kind)
          && typeof entry.id === "string"
        ) {
          detailHistory.push(entry);
        }
      });
    }
    showDetail(kind, decodeURIComponent(match[2]), false, false);
    return true;
  }

  window.addEventListener("popstate", () => {
    if (session.active && showDetailFromLocation()) return;
    if (currentDetail && (detailOrigin.view === "weekly" || detailOrigin.view === "popular" || detailOrigin.searchResultId)) {
      restoreOrigin(detailOrigin);
    }
    invalidateDetailNavigation();
    currentDetail = null;
    loadedDetail = undefined;
    stopDetailAvailability();
    stopAnimeResolution();
    detailHistory.length = 0;
  });
  window.addEventListener("melodarr-open-detail", (event) => {
    const detail = (event as CustomEvent<{ kind: DetailKind; id: string }>).detail;
    if (detail?.kind && detail?.id) showDetail(detail.kind, detail.id);
  });
  // Initial bookmarks are restored by applyCurrentUser's popstate after authentication.
  window.addEventListener("melodarr-restore-detail", showDetailFromLocation);

  const backToTop = $("#back-to-top");
  backToTop.addEventListener("click", () => window.scrollTo({
    top: 0,
    behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
  }));
  window.addEventListener("scroll", () => {
    backToTop.classList.toggle("visible", window.scrollY > 400);
  }, { passive: true });

}
