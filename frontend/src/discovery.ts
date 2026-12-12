import { createArtistFollows } from "./followed-artists";

(() => {
  type DetailKind = "artist" | "release-group" | "release" | "anime" | "series";
  type DetailReference = { kind: DetailKind; id: string };
  type DetailActionContext = {
    sessionGeneration: number;
    navigationGeneration: number;
    detail?: DetailReference;
  };
  type DetailOrigin = { view: "discover" | "library"; scrollY: number };
  type ArtworkItem = { image: HTMLImageElement; source: string; fallback: HTMLElement };
  type ArtworkJob = { guard: ReturnType<typeof setTimeout> };
  type DetailRequest = {
    prefetch: boolean;
    settled: boolean;
    promise: Promise<JsonObject>;
    expiresAt: number;
    lastAccessedAt: number;
  };
  type ArtistRevalidation = {
    artistId: string;
    baselineRefreshAt: number;
    expiresAt: number;
    generation: number;
    timer?: ReturnType<typeof setTimeout>;
  };
  type DetailAvailabilityWatcher = {
    kind: "artist" | "release-group" | "anime";
    id: string;
    data: JsonObject;
    generation: number;
    timer?: ReturnType<typeof setTimeout>;
  };
  type AnimeResolutionWatcher = {
    slug: string;
    data: JsonObject;
    attempts: number;
    maxAttempts: number;
    generation: number;
    requestedThemeIds: Set<string>;
    observer?: IntersectionObserver;
    timer?: ReturnType<typeof setTimeout>;
  };
  type AnimeDetailUiState = {
    initialized: boolean;
    manageMappings: boolean;
    openSections: Set<string>;
  };

  const $ = <T extends Element = AppElement>(selector: string): T => {
    const element = document.querySelector<T>(selector);
    if (!element) throw new Error(`Required element not found: ${selector}`);
    return element;
  };
  function isPlainPrimaryClick(event: MouseEvent) {
    return (
      event.button === 0
      && !event.metaKey
      && !event.ctrlKey
      && !event.shiftKey
      && !event.altKey
      && !event.defaultPrevented
    );
  }

  function interceptInternalLink(link: HTMLAnchorElement, navigate: () => void) {
    link.addEventListener("click", (event) => {
      if (!isPlainPrimaryClick(event)) return;
      event.preventDefault();
      navigate();
    });
  }

  let currentDetail: DetailReference | null = null;
  let currentDetailData: JsonObject | undefined;
  const detailHistory: DetailReference[] = [];
  let detailOrigin: DetailOrigin = { view: "discover", scrollY: 0 };
  let requestedArtist: JsonObject | undefined;
  let requestedArtistAction: DetailActionContext | undefined;
  let lidarrExternalUrl: string | undefined;
  let lidarrExternalUrlRequest: Promise<string> | undefined;
  let lidarrExternalUrlVersion = 0;
  let chartPoll: ReturnType<typeof setTimeout> | undefined;
  let tasteAbort: AbortController | undefined;
  let recommendationPoll: ReturnType<typeof setTimeout> | undefined;
  let recommendationRequestVersion = 0;
  let recommendationAbort: AbortController | undefined;
  let recommendationRefreshedAt = 0;
  let recommendationWaitingAfter: number | undefined;
  let recommendationChartCountry = "us";
  let recommendationChartFilter = "recent";
  let recommendationObserver: IntersectionObserver | undefined;
  const recommendationFeedback = new Map<string, string>();
  const recommendationVisibilityTimers = new Map<Element, ReturnType<typeof setTimeout>>();
  const artistFollows = createArtistFollows({
    releaseCard: followedReleaseCard,
    artistLink: (artist) => {
      const link = document.createElement("a");
      link.className = "artist-detail-link";
      link.href = detailPath("artist", artist.id);
      link.textContent = artist.name;
      interceptInternalLink(link, () => showDetail("artist", artist.id));
      return link;
    },
    findArtists: () => {
      if (searchType.value !== "artist") {
        searchType.value = "artist";
        searchType.dispatchEvent(new Event("change"));
      }
      searchInput.focus();
      searchInput.select();
    },
  });

  function clearRecommendationObservers() {
    recommendationObserver?.disconnect();
    recommendationObserver = undefined;
    recommendationVisibilityTimers.forEach(clearTimeout);
    recommendationVisibilityTimers.clear();
  }

  function stopRecommendationTracking(card: Element) {
    recommendationObserver?.unobserve(card);
    clearTimeout(recommendationVisibilityTimers.get(card));
    recommendationVisibilityTimers.delete(card);
  }

  function recommendationActivity(item: JsonObject, action: string) {
    return postJson("/api/discover/activity", {
      events: [{ id: item.id, kind: item.kind, action }],
    }, recommendationAbort?.signal);
  }

  function observeRecommendations() {
    const version = recommendationRequestVersion;
    recommendationObserver = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        clearTimeout(recommendationVisibilityTimers.get(entry.target));
        if (!entry.isIntersecting || entry.intersectionRatio < 0.5) return;
        recommendationVisibilityTimers.set(entry.target, setTimeout(() => {
          if (document.hidden || version !== recommendationRequestVersion) return;
          const card = entry.target as HTMLElement;
          recommendationObserver?.unobserve(card);
          recommendationVisibilityTimers.delete(card);
          recommendationActivity({ id: card.dataset.itemId, kind: card.dataset.itemKind }, "impression")
            .catch(() => { /* Measurement must not interrupt browsing. */ });
        }, 1000));
      });
    }, { threshold: 0.5 });
    document.querySelectorAll("[data-personal-recommendation]").forEach((card) => recommendationObserver?.observe(card));
  }

  function recommendationOutcomes() {
    const details = document.createElement("details");
    details.className = "recommendation-outcomes";
    const summary = document.createElement("summary");
    summary.textContent = "Your recommendation activity";
    const text = document.createElement("p");
    text.className = "field-help";
    details.append(summary, text);
    details.addEventListener("toggle", async () => {
      if (!details.open) return;
      const version = recommendationRequestVersion;
      text.textContent = "Loading your activity…";
      try {
        const data = await getJson("/api/discover/metrics", 30_000, recommendationAbort?.signal);
        if (version !== recommendationRequestVersion) return;
        text.textContent = `In the last 30 days: ${data.shown} suggestions seen, ${data.opened} opened, `
          + `${data.requested} requested within 7 days of seeing them. `
          + (data.played === null ? "Plex listening outcomes are not available yet. " : `${data.played} played in Plex after requesting. `)
          + "These counts show what followed a suggestion, not whether it caused the request. Only your activity is included.";
      } catch (error) {
        if (version === recommendationRequestVersion && error.name !== "AbortError") text.textContent = "Your activity couldn’t be loaded. Open this section to try again.";
      }
    });
    return details;
  }
  let searchRequestVersion = 0;
  let searchDebounce: ReturnType<typeof setTimeout>;
  let searchAbort: AbortController | undefined;
  const detailRequests = new Map<string, DetailRequest>();
  const detailUpgrades = new Map<string, Promise<JsonObject>>();
  const detailPrefetchTimers = new Set<ReturnType<typeof setTimeout>>();
  let detailSessionGeneration = 0;
  let detailNavigationGeneration = 0;
  let detailSessionAbort = new AbortController();
  let artistRevalidation: ArtistRevalidation | undefined;
  let artistReleaseSort: "newest" | "deezer" = "newest";
  let detailAvailabilityWatcher: DetailAvailabilityWatcher | undefined;
  let animeResolutionWatcher: AnimeResolutionWatcher | undefined;
  const animeDetailUi = new Map<string, AnimeDetailUiState>();
  const detailCacheMaxEntries = 32;
  const detailPrefetchTtl = 2 * 60 * 1000;
  const detailOpenedTtl = 15 * 60 * 1000;
  const artworkQueue: ArtworkItem[] = [];
  const deferredArtwork = new WeakMap<Element, Omit<ArtworkItem, "image">>();
  const activeArtworkLoads = new Map<HTMLImageElement, ArtworkJob>();
  // Melodarr now serves downscaled variants rather than the provider's
  // full-size originals, so more covers can be in flight without a single view
  // occupying every web-request thread.
  const maxArtworkRequests = 6;

  function discardDetachedArtwork() {
    for (let index = artworkQueue.length - 1; index >= 0; index -= 1) {
      if (!artworkQueue[index].image.isConnected) artworkQueue.splice(index, 1);
    }
    activeArtworkLoads.forEach((job, image) => {
      if (image.isConnected) return;
      clearTimeout(job.guard);
      activeArtworkLoads.delete(image);
      image.removeAttribute("src");
    });
  }

  function pumpArtworkQueue() {
    discardDetachedArtwork();
    while (activeArtworkLoads.size < maxArtworkRequests && artworkQueue.length) {
      const { image, source, fallback } = artworkQueue.shift()!;
      if (!image.isConnected) continue;
      const job = {} as ArtworkJob;
      const finished = () => {
        if (activeArtworkLoads.get(image) !== job) return;
        clearTimeout(job.guard);
        activeArtworkLoads.delete(image);
        pumpArtworkQueue();
      };
      job.guard = setTimeout(finished, 45_000);
      activeArtworkLoads.set(image, job);
      image.addEventListener("load", finished, { once: true });
      image.addEventListener("error", () => {
        if (fallback && image.isConnected) image.replaceWith(fallback);
        finished();
      }, { once: true });
      // The queue already controls when an image starts, so native lazy
      // loading must not defer it again after a view is hidden and restored.
      image.loading = "eager";
      image.src = source;
    }
  }

  const artworkObserver = "IntersectionObserver" in window
    ? new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          artworkObserver?.unobserve(entry.target);
          const artwork = deferredArtwork.get(entry.target);
          deferredArtwork.delete(entry.target);
          if (artwork) {
            artworkQueue.push({ image: entry.target as HTMLImageElement, ...artwork });
            pumpArtworkQueue();
          }
        });
      }, { rootMargin: "300px" })
    : null;

  function loadArtworkWhenNear(image: HTMLImageElement, source: string, fallback: HTMLElement) {
    deferredArtwork.set(image, { source, fallback });
    if (artworkObserver) {
      artworkObserver.observe(image);
    } else {
      setTimeout(() => {
        artworkQueue.push({ image, source, fallback });
        pumpArtworkQueue();
      }, 0);
    }
  }

  new MutationObserver((records) => {
    if (!records.some((record) => record.removedNodes.length)) return;
    artworkObserver && records.forEach((record) => record.removedNodes.forEach((node) => {
      if (!(node instanceof Element)) return;
      if (node.matches("img") && !node.isConnected) {
        artworkObserver.unobserve(node);
        deferredArtwork.delete(node);
      }
      node.querySelectorAll("img").forEach((image) => {
        if (image.isConnected) return;
        artworkObserver.unobserve(image);
        deferredArtwork.delete(image);
      });
    }));
    pumpArtworkQueue();
  }).observe(document.body, { childList: true, subtree: true });

  async function getJson(
    url: string,
    timeoutMilliseconds = 30_000,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMilliseconds);
    const abort = () => controller.abort();
    // A superseded typeahead query aborts through the caller's signal, while
    // the timeout above still bounds every request.
    if (signal?.aborted) abort();
    else signal?.addEventListener("abort", abort, { once: true });

    try {
      const response = await fetch(url, { signal: controller.signal });
      handleAuthenticationFailure(response);
      if (response.status === 204) {
        const error = new Error("Requested detail is not cached.");
        error.name = "CacheMissError";
        throw error;
      }
      const body = await response.json() as JsonObject;
      if (!response.ok) throw new Error(body.error || "MusicBrainz couldn’t complete that request just now.");
      return body;
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener("abort", abort);
    }
  }

  async function getLidarrExternalUrl() {
    if (currentUser?.role !== "admin") return "";
    if (lidarrExternalUrl !== undefined) return lidarrExternalUrl;
    if (lidarrExternalUrlRequest) return lidarrExternalUrlRequest;

    const requestVersion = lidarrExternalUrlVersion;
    const request = getJson("/api/settings")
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

  function postJson(url: string, body: JsonObject, signal?: AbortSignal): Promise<JsonObject> {
    return api(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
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
    requestedArtist = undefined;
    requestedArtistAction = undefined;
  }

  function showView(id: AppView) {
    if (id !== "detail") {
      invalidateDetailNavigation();
      stopArtistRevalidation();
      stopDetailAvailability();
      stopAnimeResolution();
      currentDetailData = undefined;
    }
    document.querySelectorAll(".view, .nav-link").forEach((element) => element.classList.remove("active"));
    $(`#${id}`).classList.add("active");
    const currentNavigationView = id === "detail" ? detailOrigin.view : id;
    document.querySelectorAll<HTMLElement>("[data-view]").forEach((button) => {
      const isCurrent = button.dataset.view === currentNavigationView;
      button.classList.toggle("active", isCurrent);
      if (isCurrent) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    resetPageScroll();
    $("#main-content").focus();
    artistFollows.onView();
  }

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

  function artistDisplayName(artist: JsonObject) {
    const name = String(artist.name || "Unknown artist");
    const romanizedName = String(artist.romanizedName || "").trim();
    return romanizedName ? `${name} (${romanizedName})` : name;
  }

  function releaseGroupDisplayTitle(group: JsonObject) {
    const title = String(group.title || group.name || "Untitled release");
    const romanizedTitle = String(group.romanizedTitle || "").trim();
    return romanizedTitle ? `${title} (${romanizedTitle})` : title;
  }

  function addPlexAvailability(element: HTMLElement, label = "Available in Plex") {
    if (element.querySelector(".plex-availability")) return;
    const badge = document.createElement("span");
    badge.className = "plex-availability";
    badge.textContent = label;
    element.append(badge);
  }

  function detailPath(kind: DetailKind, id: string) {
    const route: Record<DetailKind, string> = {
      artist: "artists",
      "release-group": "albums",
      release: "releases",
      anime: "anime",
      series: "series",
    };
    return `/${route[kind]}/${encodeURIComponent(id)}`;
  }

  function detailNavigationState(kind: DetailKind, id: string) {
    return {
      kind,
      id,
      detailOrigin,
      detailHistory: [...detailHistory],
    };
  }

  function resetDetailCover(showSkeleton = false) {
    const cover = $("#detail-cover");
    const image = $("#detail-cover-image");
    image.onload = null;
    image.onerror = null;
    image.hidden = true;
    image.removeAttribute("src");
    image.alt = "";
    cover.hidden = !showSkeleton;
    cover.classList.toggle("skeleton", showSkeleton);
  }

  function loadDetailCover(source: string, alt: string) {
    const cover = $("#detail-cover");
    const image = $("#detail-cover-image");
    resetDetailCover(true);
    image.fetchPriority = "high";
    image.onload = () => {
      image.hidden = false;
      cover.classList.remove("skeleton");
    };
    image.onerror = () => resetDetailCover();
    image.alt = alt;
    image.src = source;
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
    data: JsonObject,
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

  function loadDetail(kind: DetailKind, id: string, prefetch = false): Promise<JsonObject> {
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
    entry.promise = getJson(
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
    const upgrade = getJson(
      `/api/music/${kind}/${encodeURIComponent(id)}?complete=1`,
      120_000,
      detailSessionAbort.signal,
    );
    detailUpgrades.set(key, upgrade);
    upgrade
      .then((data) => {
        if (!storeSettledDetail(key, data, false, generation)) return;
        if (currentDetail?.kind !== kind || currentDetail.id !== id) return;
        renderDetail(kind, data);
        $("#detail-message").textContent = kind === "artist"
          ? "Complete discography loaded from MusicBrainz."
          : "Complete release information loaded from MusicBrainz.";
      })
      .catch((error) => {
        if (generation !== detailSessionGeneration) return;
        if (currentDetail?.kind !== kind || currentDetail.id !== id) return;
        $("#detail-message").textContent = error.name === "AbortError"
          ? "The Lidarr metadata is shown. MusicBrainz is still taking too long to complete this page."
          : `The Lidarr metadata is shown. MusicBrainz enrichment failed: ${error.message}`;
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
        $("#detail-message").textContent = "The cached discography remains available while its background update continues.";
      }
      return;
    }
    watcher.timer = setTimeout(() => pollArtistRevalidation(watcher), 1_500);
  }

  async function reloadRevalidatedArtist(watcher: ArtistRevalidation, refreshedAt: number) {
    const key = `artist:${watcher.artistId}`;
    detailRequests.delete(key);
    try {
      const data = await getJson(
        `/api/music/artist/${encodeURIComponent(watcher.artistId)}`
          + `?complete=1&revision=${encodeURIComponent(refreshedAt)}`,
        120_000,
        detailSessionAbort.signal,
      );
      if (!storeSettledDetail(key, data, false, watcher.generation)) return;
      if (currentDetail?.kind !== "artist" || currentDetail.id !== watcher.artistId) return;
      renderDetail("artist", data);
      $("#detail-message").textContent = "Discography and artist metadata updated from MusicBrainz.";
    } catch (error) {
      if (watcher.generation !== detailSessionGeneration) return;
      if (currentDetail?.kind === "artist" && currentDetail.id === watcher.artistId) {
        $("#detail-message").textContent = `The cached discography is still shown: ${error.message}`;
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
      const state = await getJson(
        `/api/music/artist/${encodeURIComponent(watcher.artistId)}/revalidation`,
        30_000,
        detailSessionAbort.signal,
      );
      if (artistRevalidation !== watcher || watcher.generation !== detailSessionGeneration) return;
      if (state.status === "refreshing") {
        $("#detail-message").textContent = "MusicBrainz found a discography change; updating metadata…";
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
        $("#detail-message").textContent = "The cached discography is shown; its background update will retry later.";
      }
    } catch {
      if (artistRevalidation === watcher) artistRevalidation = undefined;
    }
  }

  async function startArtistRevalidation(data: JsonObject) {
    if (
      data.provisional
      || data.metadataSource !== "MusicBrainz"
      || currentDetail?.kind !== "artist"
      || currentDetail.id !== data.id
      || artistRevalidation?.artistId === data.id
    ) return;
    const generation = detailSessionGeneration;
    try {
      const state = await postJson(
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

  function showDetail(kind: DetailKind, id: string, addToHistory = true, updateHistory = true) {
    invalidateDetailNavigation();
    stopArtistRevalidation();
    stopDetailAvailability();
    stopAnimeResolution();
    currentDetailData = undefined;
    const activeView = document.querySelector<HTMLElement>(".view.active")?.id;
    if (addToHistory && currentDetail && activeView === "detail") {
      detailHistory.push(currentDetail);
    } else if (addToHistory) {
      detailHistory.length = 0;
      detailOrigin = {
        view: activeView === "library" ? "library" : "discover",
        scrollY: window.scrollY,
      };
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
        renderDetail(kind, data);
        if ((kind === "artist" || kind === "release-group") && data.provisional) {
          $("#detail-message").textContent = kind === "artist"
            ? "Showing Lidarr's catalog while MusicBrainz completes the discography…"
            : "Showing Lidarr's album metadata while MusicBrainz loads every release…";
          upgradeProvisionalDetail(kind, id);
        }
      })
      .catch((error) => {
        if (generation !== detailSessionGeneration) return;
        if (currentDetail?.kind !== kind || currentDetail?.id !== id) return;
        const provider = kind === "anime" || kind === "series" ? "AnimeThemes" : "MusicBrainz";
        $("#detail-message").textContent = error.name === "AbortError"
          ? `${provider} is taking a little longer than usual. Please try again in a moment.`
          : `We couldn’t load this page just now. ${error.message}`;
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

  function createServiceIconLink(url: string, icon: string, label: string, className = "", openInNewTab = true) {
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

  function plexampArtistUrl(plexArtist: JsonObject) {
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
      const bell = links.querySelector(".notification-mute");
      links.insertBefore(createServiceIconLink(
        `${externalUrl}/${resource}/${encodeURIComponent(id)}`,
        "/icons/lidarr.svg",
        "Open in Lidarr",
        "external-link-lidarr",
      ), bell);
    });
    return links;
  }

  function detailPlexLinks(kind: "artist" | "release-group", data: JsonObject) {
    const plexRelease = kind === "release-group"
      ? (data.plexReleases || []).find((release: JsonObject) => release.url)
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

  function updateDetailPlexLink(kind: "artist" | "release-group", data: JsonObject) {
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
    const nextLink = links.querySelector(".external-link-lidarr, .notification-mute");
    links.insertBefore(updated, nextLink);
  }

  function createMeta(kind: DetailKind, data: JsonObject) {
    const meta = document.createElement("div");
    meta.className = "artist-meta";
    const id = document.createElement("strong");
    id.textContent = `MusicBrainz ID: ${data.id}`;
    meta.append(id);
    const plexLinks = kind === "artist" || kind === "release-group"
      ? detailPlexLinks(kind, data)
      : { url: "", plexampUrl: "" };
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

  function stopDetailAvailability() {
    if (detailAvailabilityWatcher?.timer) {
      clearTimeout(detailAvailabilityWatcher.timer);
    }
    detailAvailabilityWatcher = undefined;
  }

  function artistReleaseGroups(data: JsonObject) {
    const groups = (Object.values(data.sections || {}) as JsonObject[][]).flat();
    return [...new Map([
      ...groups,
      ...(data.animeReleaseGroups || []),
      ...(data.trackSearchGroups || []),
      ...(data.summaryReleaseGroups || []),
    ]
      .map((group: JsonObject) => [String(group.id), group])).values()];
  }

  function incompleteArtistReleaseGroups(data: JsonObject) {
    return artistReleaseGroups(data).filter(
      (group) => (group.availableInLidarr && !group.fullyAvailableInLidarr)
        || ["queued", "downloading"].includes(String(group.requestStatus || "")),
    );
  }

  function animeReleaseGroups(data: JsonObject) {
    const groups = new Map<string, JsonObject[]>();
    (data.themes || []).forEach((theme: JsonObject) => {
      const mapping = theme.mapping || {};
      const candidates = [
        ...(mapping.releaseGroups || []),
        ...(mapping.candidates || []),
        ...(mapping.recordingCandidates || []).flatMap(
          (recording: JsonObject) => recording.releaseGroups || [],
        ),
      ];
      candidates.forEach((group: JsonObject) => {
        if (!group?.id) return;
        const id = String(group.id);
        if (!groups.has(id)) groups.set(id, []);
        groups.get(id)!.push(group);
      });
    });
    return groups;
  }

  function requestStatusLabel(data: JsonObject) {
    if (data.fullyAvailableInLidarr) return "Available";
    if (data.requestStatus === "downloading") {
      return `Downloading ${Number(data.downloadStatus?.progress || 0)}%`;
    }
    return "Queued";
  }

  function renderDownloadStatus(data: JsonObject) {
    const results = $("#detail-results");
    results.querySelector(".download-status")?.remove();
    if (data.requestStatus !== "downloading") return;
    const status = data.downloadStatus as JsonObject || {};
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

  function applyArtistReleaseGroupAvailability(
    data: JsonObject,
    updates: JsonObject,
  ) {
    const groups = new Map(
      artistReleaseGroups(data).map((group) => [String(group.id), group]),
    );
    Object.entries(updates || {}).forEach(([id, status]: [string, JsonObject]) => {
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
          button.textContent = "Available";
          button.disabled = true;
          button.title = "This release group is fully available in Lidarr";
        } else if (["queued", "downloading"].includes(String(group.requestStatus || ""))) {
          button.textContent = requestStatusLabel(group);
          button.disabled = true;
          button.title = "This release group is being requested from Lidarr";
        } else if (group.availabilityPending) {
          button.textContent = "Requested";
          button.disabled = true;
        } else if (group.availableInLidarr && !group.availabilityPending) {
          button.textContent = "Search missing";
          button.disabled = false;
          button.title = "";
        }
      });
  }

  function applyAnimeReleaseGroupAvailability(data: JsonObject, updates: JsonObject) {
    const groups = animeReleaseGroups(data);
    Object.entries(updates || {}).forEach(([id, status]: [string, JsonObject]) => {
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

  function applyDetailAvailability(
    watcher: DetailAvailabilityWatcher,
    availability: JsonObject,
  ) {
    if (watcher.kind === "anime") {
      applyAnimeReleaseGroupAvailability(watcher.data, availability.releaseGroups || {});
      return;
    }
    Object.assign(watcher.data, availability);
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
        action.textContent = "Available";
        action.disabled = true;
        action.title = "This release group is fully available in Lidarr";
      } else if (["queued", "downloading"].includes(String(watcher.data.requestStatus || ""))) {
        action.textContent = requestStatusLabel(watcher.data);
        action.disabled = true;
        action.title = "This release group is being requested from Lidarr";
      } else if (watcher.data.availableInLidarr) {
        action.textContent = "Search missing";
        action.disabled = false;
      }
    }
    renderDownloadStatus(watcher.data);

    const ownedReleaseIds = new Set(
      (watcher.data.ownedReleaseIds || []).map(String),
    );
    (watcher.data.releases || []).forEach((release: JsonObject) => {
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
      || watcher.generation !== detailSessionGeneration
      || document.visibilityState === "hidden"
    ) return;
    watcher.timer = setTimeout(() => pollDetailAvailability(watcher), delay);
  }

  async function pollDetailAvailability(watcher: DetailAvailabilityWatcher) {
    watcher.timer = undefined;
    if (
      detailAvailabilityWatcher !== watcher
      || watcher.generation !== detailSessionGeneration
      || currentDetail?.kind !== watcher.kind
      || currentDetail.id !== watcher.id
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
      const responses = await Promise.all(urls.map(url => getJson(
        url, 30_000, detailSessionAbort.signal,
      )));
      const availability = watcher.kind === "anime"
        ? { releaseGroups: Object.assign({}, ...responses.map(response => response.releaseGroups || {})) }
        : responses[0];
      if (
        detailAvailabilityWatcher !== watcher
        || watcher.generation !== detailSessionGeneration
        || currentDetail?.kind !== watcher.kind
        || currentDetail.id !== watcher.id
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
        && watcher.generation === detailSessionGeneration
      ) {
        scheduleDetailAvailability(watcher, 30_000);
      }
    }
  }

  function startDetailAvailability(
    kind: DetailKind,
    data: JsonObject,
    delay = 5_000,
  ) {
    stopDetailAvailability();
    if (kind !== "artist" && kind !== "release-group" && kind !== "anime") return;
    const watcher: DetailAvailabilityWatcher = {
      kind,
      id: kind === "anime" ? String(data.slug || currentDetail?.id || "") : String(data.id),
      data,
      generation: detailSessionGeneration,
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

  function fillRequestSelect(select: HTMLSelectElement, options: JsonObject[], labelKey: string, valueKey: string) {
    select.replaceChildren();
    options.forEach((option) => select.add(new Option(option[labelKey], option[valueKey])));
  }

  async function openRequestDialog(artist: JsonObject, messageElement: Element = $("#detail-message")) {
    const action = captureDetailActionContext();
    requestedArtist = artist;
    requestedArtistAction = action;
    $("#dialog-artist").textContent = artist.name;
    $("#request-message").textContent = "";

    try {
      const options = await getJson("/api/lidarr/options", 30_000, detailSessionAbort.signal);
      if (!isCurrentDetailAction(action)) return;
      fillRequestSelect($("#request-root-folder"), options.rootFolders, "path", "path");
      fillRequestSelect($("#request-tags"), options.tags, "label", "id");
      $("#request-dialog").showModal();
    } catch (error) {
      if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
      messageElement.textContent = error.message;
    }
  }

  async function requestReleaseGroup(releaseGroup: {
    id: string;
    button: HTMLButtonElement;
    animeContext?: JsonObject;
  }) {
    const action = captureDetailActionContext();
    const button = releaseGroup.button;
    const previousLabel = button.textContent;
    const peerButtons = [...$("#detail-results").querySelectorAll<HTMLElement>("[data-release-group-id]")]
      .filter(card => card.dataset.releaseGroupId === releaseGroup.id)
      .map(card => card.querySelector<HTMLButtonElement>(".release-group-request"))
      .filter((peer): peer is HTMLButtonElement => Boolean(peer && peer !== button));
    const previousPeers = peerButtons.map(peer => ({ peer, label: peer.textContent, disabled: peer.disabled }));
    peerButtons.forEach(peer => { peer.disabled = true; peer.textContent = "Sending to Lidarr…"; });
    button.disabled = true;
    button.textContent = "Sending to Lidarr…";
    try {
      const result = await postJson("/api/request/release-group", {
        mbid: releaseGroup.id,
        ...(releaseGroup.animeContext || {}),
      }, detailSessionAbort.signal);
      if (!isCurrentDetailAction(action)) return;
      showToast(result.message);
      button.textContent = result.alreadyExists
        ? "Available"
        : (result.pending ? "Queued" : "Requested");
      artistFollows.requestChanged();
      if (
        currentDetail?.kind === "release-group"
        && currentDetail.id === releaseGroup.id
        && currentDetailData
      ) {
        startDetailAvailability("release-group", currentDetailData, 0);
      } else if (
        currentDetail?.kind === "artist"
        && currentDetailData
      ) {
        const group = artistReleaseGroups(currentDetailData)
          .find((item) => String(item.id) === releaseGroup.id);
        if (group) {
          // Keep the just-requested state stable until the Lidarr library
          // snapshot observes it, then transition to Search missing/Available.
          group.availableInLidarr = true;
          group.availabilityPending = !result.alreadyExists;
          group.fullyAvailableInLidarr = Boolean(result.alreadyExists);
          group.requestStatus = result.pending ? "queued" : "requested";
          applyArtistReleaseGroupAvailability(currentDetailData, {});
          startDetailAvailability("artist", currentDetailData, 0);
        }
      } else if (currentDetail?.kind === "anime" && currentDetailData) {
        const groups = animeReleaseGroups(currentDetailData).get(releaseGroup.id) || [];
        groups.forEach((group) => {
          group.availableInLidarr = true;
          group.availabilityPending = !result.alreadyExists;
          group.fullyAvailableInLidarr = Boolean(result.alreadyExists);
          group.requestStatus = result.pending ? "queued" : "requested";
        });
        applyAnimeReleaseGroupAvailability(currentDetailData, {});
        startDetailAvailability("anime", currentDetailData, 0);
      }
    } catch (error) {
      if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
      showToast(error.message, true);
      button.textContent = previousLabel;
      button.disabled = false;
      previousPeers.forEach(({ peer, label, disabled }) => { peer.textContent = label; peer.disabled = disabled; });
    }
  }

  function createSearchArtistCard(artist: JsonObject, description: string) {
    const card = createCard(artistDisplayName(artist), description, () => showDetail("artist", artist.id), artist.coverArt, "artist", artist.id);
    const requestButton = document.createElement("button");
    requestButton.className = "request";
    requestButton.type = "button";
    requestButton.textContent = "Request";
    requestButton.addEventListener("click", (event) => {
      event.stopPropagation();
      openRequestDialog(artist, $("#search-message"));
    });
    card.append(requestButton);
    return card;
  }

  function createPlexArtistCard(artist: JsonObject, description: string, plexArtist: JsonObject) {
    const card = createCard(artistDisplayName(artist), description, () => showDetail("artist", artist.id), artist.coverArt, "artist", artist.id);
    const services = document.createElement("div");
    services.className = "card-service-icons";
    const destination = mobilePlexDestination(plexArtist.url, plexampArtistUrl(plexArtist));
    services.append(createServiceIconLink(
      destination.url,
      "/icons/plex.svg",
      destination.label,
      "service-icon-link",
      destination.openInNewTab,
    ));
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

  function createCarouselArtwork(item: JsonObject) {
    const artwork = document.createElement("div");
    artwork.className = "recommendation-art";
    const fallback = document.createElement("div");
    fallback.className = "recommendation-fallback";
    if (item.coverArt) {
      const image = document.createElement("img");
      image.alt = "";
      image.loading = "lazy";
      image.decoding = "async";
      image.fetchPriority = "low";
      image.width = 154;
      image.height = 154;
      const artworkUrl = new URL(item.coverArt, window.location.origin);
      if (artworkUrl.origin === window.location.origin && /^\/api\/artwork\/(artist|release-group)\//.test(artworkUrl.pathname)) {
        artworkUrl.searchParams.set("size", window.devicePixelRatio >= 2 ? "large" : "card");
      }
      loadArtworkWhenNear(image, artworkUrl.href, fallback);
      artwork.append(image);
    } else {
      artwork.append(fallback);
    }
    return artwork;
  }

  function createRecommendationCarouselCard(
    item: JsonObject,
    kind: "artist" | "release-group",
    messageElement: Element = $("#recommendations-message"),
  ) {
    const card = document.createElement("article");
    card.className = "recommendation-card";
    const artwork = createCarouselArtwork(item);
    const personalized = Boolean(item.personalized);
    if (personalized) {
      card.dataset.personalRecommendation = "true";
      card.dataset.itemId = item.id;
      card.dataset.itemKind = kind;
    }
    const sourceName = item.recommendationSource || "Recommendation";
    const source = document.createElement("span");
    source.className = "recommendation-source";
    source.title = sourceName;
    source.setAttribute("aria-label", sourceName);
    const sourceIcons = [];
    if (/listenbrainz/i.test(sourceName)) {
      sourceIcons.push(["/icons/listenbrainz.svg", ""]);
    }
    if (/last\.fm/i.test(sourceName)) {
      sourceIcons.push(["/icons/last-fm.svg", ""]);
    }
    if (/plex/i.test(sourceName)) {
      sourceIcons.unshift(["/icons/plex.svg", ""]);
    }
    sourceIcons.forEach(([iconPath, alt]) => {
      const icon = document.createElement("img");
      icon.src = iconPath;
      icon.alt = alt;
      icon.width = 13;
      icon.height = 13;
      source.append(icon);
    });
    const sourceLabel = document.createElement("span");
    sourceLabel.className = "recommendation-source-label";
    sourceLabel.textContent = sourceName;
    source.append(sourceLabel);
    const info = document.createElement("div");
    info.className = "recommendation-info";
    const title = document.createElement("strong");
    title.textContent = item.name;
    const subtitle = document.createElement("span");
    subtitle.textContent = kind === "artist" ? (item.type || "Artist") : [item.artist, item.type].filter(Boolean).join(" · ");
    info.append(title, subtitle);
    const detailKind = kind === "artist" ? "artist" : "release-group";
    const openLink = document.createElement("a");
    openLink.className = "recommendation-open";
    openLink.href = detailPath(detailKind, item.id);
    openLink.setAttribute("aria-label", `Open details for ${item.name}`);
    openLink.append(artwork, ...(personalized ? [] : [source]), info);
    if (personalized) {
      const reason = document.createElement("p");
      reason.className = "recommendation-reason";
      reason.textContent = item.reason;
      openLink.append(reason);
      openLink.addEventListener("click", () => {
        recommendationActivity(item, "open").catch(() => {});
      });
    }
    interceptInternalLink(openLink, () => showDetail(detailKind, item.id));
    addDetailPrefetch(openLink, detailKind, item.id);
    card.append(openLink);
    const requestButton = document.createElement("button");
    requestButton.className = "recommendation-request";
    requestButton.type = "button";
    if (kind === "artist" && item.availableInLidarr) {
      requestButton.textContent = "In Lidarr";
      requestButton.disabled = true;
      requestButton.title = "This artist is already in Lidarr";
    } else {
      requestButton.textContent = personalized && kind === "release-group"
        ? (item.availability === "partial" ? "Request missing tracks" : "Request album") : "Request";
      requestButton.addEventListener("click", (event) => {
        event.stopPropagation();
        if (kind === "artist") openRequestDialog(item, messageElement);
        else requestReleaseGroup({ id: item.id, button: requestButton });
      });
    }
    card.append(requestButton);
    if (personalized) {
      const actions = document.createElement("div");
      actions.className = "recommendation-actions";
      const more = document.createElement("button");
      more.type = "button";
      const feedbackKey = `${kind}:${item.id}`;
      let liked = (recommendationFeedback.get(feedbackKey) ?? item.feedback) === "more";
      const updateMore = () => {
        more.textContent = liked ? "Undo preference" : "More like this";
        more.setAttribute("aria-pressed", String(liked));
      };
      updateMore();
      more.addEventListener("click", async () => {
        const version = recommendationRequestVersion;
        more.disabled = true;
        try {
          await recommendationActivity(item, liked ? "undo" : "more");
          if (version !== recommendationRequestVersion) return;
          liked = !liked;
          recommendationFeedback.set(feedbackKey, liked ? "more" : "neutral");
          updateMore();
          showToast(liked ? "Saved. Future picks will include more music like this." : "Preference removed.");
        } catch (error) {
          if (version === recommendationRequestVersion && error.name !== "AbortError") showToast(error.message, true);
        } finally {
          more.disabled = false;
        }
      });
      const dismiss = document.createElement("button");
      dismiss.type = "button";
      dismiss.textContent = "Not interested";
      dismiss.addEventListener("click", async () => {
        const version = recommendationRequestVersion;
        dismiss.disabled = true;
        try {
          await recommendationActivity(item, "dismiss");
          if (version !== recommendationRequestVersion) return;
          recommendationFeedback.set(feedbackKey, "dismiss");
          recommendationObserver?.unobserve(card);
          clearTimeout(recommendationVisibilityTimers.get(card));
          const content = [...card.childNodes];
          const note = document.createElement("p");
          note.textContent = `${item.name} hidden`;
          const undo = document.createElement("button");
          undo.type = "button";
          undo.className = "recommendation-request";
          undo.textContent = "Undo";
          undo.addEventListener("click", async () => {
            undo.disabled = true;
            try {
              await recommendationActivity(item, "undo");
              if (version !== recommendationRequestVersion) return;
              liked = false;
              recommendationFeedback.set(feedbackKey, "neutral");
              updateMore();
              card.replaceChildren(...content);
              dismiss.disabled = false;
              dismiss.focus();
            } catch (error) {
              if (version === recommendationRequestVersion && error.name !== "AbortError") showToast(error.message, true);
              undo.disabled = false;
            }
          });
          card.replaceChildren(note, undo);
          undo.focus();
        } catch (error) {
          if (version === recommendationRequestVersion && error.name !== "AbortError") showToast(error.message, true);
          dismiss.disabled = false;
        }
      });
      actions.append(more, dismiss);
      card.append(actions);
    }
    return card;
  }

  function recommendationRow(
    title: string,
    items: JsonObject[],
    kind: "artist" | "release-group",
    messageElement: Element = $("#recommendations-message"),
  ) {
    const group = document.createElement("section");
    group.className = "recommendation-row";
    const heading = document.createElement("h3"); heading.textContent = title;
    const carousel = document.createElement("div"); carousel.className = "recommendation-carousel";
    group.append(heading, carousel);
    const batchSize = items.some((item) => item.personalized) || window.matchMedia("(max-width: 700px)").matches ? 6 : 8;
    let rendered = 0;
    const more = document.createElement("button");
    more.className = "outline recommendation-more";
    more.type = "button";

    const renderMore = () => {
      const end = Math.min(rendered + batchSize, items.length);
      const fragment = document.createDocumentFragment();
      for (let index = rendered; index < end; index += 1) {
        const card = createRecommendationCarouselCard(items[index], items[index].kind || kind, messageElement);
        fragment.append(card);
        if (items[index].personalized) recommendationObserver?.observe(card);
      }
      carousel.append(fragment);
      rendered = end;
      if (rendered >= items.length) {
        more.remove();
      } else {
        more.textContent = `Show ${Math.min(batchSize, items.length - rendered)} more`;
        more.setAttribute("aria-label", `Show more from ${title}`);
      }
    };

    more.addEventListener("click", renderMore);
    renderMore();
    if (rendered < items.length) group.append(more);
    return group;
  }

  function tastePreferencesPanel(preferences: JsonObject) {
    const host = $("#recommendation-preferences");
    if (host.childElementCount) return;
    tasteAbort?.abort();
    tasteAbort = new AbortController();
    const signal = tasteAbort.signal;
    const details = document.createElement("details");
    details.className = "taste-preferences";
    const current = () => !signal.aborted && details.isConnected;
    const summary = document.createElement("summary");
    summary.innerHTML = `<span class="taste-summary-copy"><strong>Shape Your Recommendations</strong><span class="taste-summary-meta"></span></span><span class="taste-chevron" aria-hidden="true"></span>`;
    const summaryMeta = summary.querySelector<HTMLElement>(".taste-summary-meta")!;
    const form = document.createElement("form");
    form.innerHTML = `
      <fieldset class="taste-fields">
        <div class="taste-layout">
          <section class="taste-mix-section">
            <fieldset class="taste-mix-group">
              <legend>Find your balance</legend>
              <p class="field-help">Stay close to your favorites, or make room for something new.</p>
              <div class="taste-mix-options">
                <label><input type="radio" name="mix" value="familiar" aria-label="More familiar artists"><span>Familiar</span></label>
                <label><input type="radio" name="mix" value="balanced" aria-label="Balanced"><span>Balanced</span></label>
                <label><input type="radio" name="mix" value="discovery" aria-label="More discovery"><span>Discover</span></label>
              </div>
            </fieldset>
            <div class="taste-preview-heading">Your row order <span>Up to</span></div>
            <ol class="taste-row-preview" aria-label="Recommendation row preview" aria-live="polite"></ol>
            <p class="taste-fine-print">Counts depend on available matches. Your chart selection stays independent.</p>
          </section>
          <section class="taste-favorites-section">
            <div class="taste-section-heading"><label for="taste-artist-search">A few of your favorites</label><span class="taste-artist-count">0 / 5</span></div>
            <p class="field-help">Optional. These artists guide missing-album picks and related discoveries.</p>
            <div class="taste-artists" aria-label="Favorite artists"></div>
            <div class="taste-search-box">
              <input id="taste-artist-search" name="artist" autocomplete="off" placeholder="Search artists…" aria-label="Find a favorite artist">
              <button type="button" class="outline taste-search" aria-label="Find artists">Find</button>
            </div>
            <div class="taste-search-results" aria-live="polite"></div>
          </section>
        </div>
        <div class="taste-footer"><span class="taste-save-state">All changes saved</span><button class="taste-save" aria-label="Save taste preferences">Save changes</button></div>
      </fieldset>
      <p class="message taste-status" role="status"></p>
      <p class="taste-request-note">Requested something for someone else? Turn off <strong>Use for recommendations</strong> on your Requests page.</p>`;
    const mixValue = () => form.querySelector<HTMLInputElement>('input[name="mix"]:checked')!.value;
    const initialMode = ["familiar", "balanced", "discovery"].includes(preferences.mode) ? preferences.mode : "balanced";
    form.querySelector<HTMLInputElement>(`input[name="mix"][value="${initialMode}"]`)!.checked = true;
    let selected: JsonObject[] = [...(preferences.starterArtists || [])];
    const input = form.querySelector<HTMLInputElement>('input[name="artist"]')!;
    const search = form.querySelector<HTMLButtonElement>(".taste-search")!;
    const matches = form.querySelector<HTMLElement>(".taste-search-results")!;
    const chosen = form.querySelector<HTMLElement>(".taste-artists")!;
    const status = form.querySelector<HTMLElement>(".taste-status")!;
    const fieldset = form.querySelector<HTMLFieldSetElement>(".taste-fields")!;
    const save = form.querySelector<HTMLButtonElement>(".taste-save")!;
    const saveState = form.querySelector<HTMLElement>(".taste-save-state")!;
    const preview = form.querySelector<HTMLOListElement>(".taste-row-preview")!;
    const modeNames: Record<string, string> = { familiar: "Familiar first", balanced: "Balanced mix", discovery: "Discovery first" };
    const selectionKey = () => JSON.stringify({ mode: mixValue(), artists: selected });
    let savedKey = selectionKey();
    const updateSummary = () => {
      summaryMeta.textContent = `${modeNames[mixValue()]} · ${selected.length ? `${selected.length} favorite${selected.length === 1 ? "" : "s"}` : "Add your favorite artists"}`;
    };
    const updateMix = () => {
      const mode = mixValue();
      const rows: [string, number][] = [
        ["More from artists you love", mode === "familiar" ? 8 : mode === "discovery" ? 4 : 6],
        ["Because you requested…", 6],
        ["Try something new", mode === "discovery" ? 8 : mode === "familiar" ? 4 : 6],
      ];
      if (mode === "discovery") rows.reverse();
      preview.replaceChildren();
      rows.forEach(([title, count]) => {
        const row = document.createElement("li");
        const titleSpan = document.createElement("span");
        titleSpan.textContent = title;
        const amount = document.createElement("span");
        amount.className = "taste-row-count";
        amount.textContent = String(count);
        row.append(titleSpan, amount);
        preview.append(row);
      });
    };
    const updateDirty = () => {
      const dirty = selectionKey() !== savedKey;
      save.disabled = !dirty;
      saveState.textContent = dirty ? "Unsaved changes" : "All changes saved";
    };
    form.querySelectorAll<HTMLInputElement>('input[name="mix"]').forEach(radio => radio.addEventListener("change", () => {
      updateMix();
      updateDirty();
      status.textContent = "";
    }));
    const renderChosen = () => {
      status.textContent = "";
      chosen.replaceChildren();
      form.querySelector<HTMLElement>(".taste-artist-count")!.textContent = `${selected.length} / 5`;
      updateDirty();
      selected.forEach((artist) => {
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "taste-artist-chip";
        remove.textContent = `${artist.name} ×`;
        remove.setAttribute("aria-label", `Remove ${artist.name} from favorites`);
        remove.addEventListener("click", () => {
          selected = selected.filter((item) => item.id !== artist.id);
          renderChosen();
        });
        chosen.append(remove);
      });
    };
    let searchVersion = 0;
    input.addEventListener("input", () => { searchVersion++; matches.replaceChildren(); });
    const findArtists = async () => {
      const query = input.value.trim();
      if (query.length < 2) { status.textContent = "Enter at least two characters to find an artist."; return; }
      const version = ++searchVersion;
      search.disabled = true;
      matches.textContent = "Finding artists…";
      try {
        const result = await getJson(`/api/search?type=artist&q=${encodeURIComponent(query)}`, 30_000, signal);
        if (!current() || version !== searchVersion) return;
        matches.replaceChildren();
        (result.results || []).slice(0, 10).forEach((artist: JsonObject) => {
          const add = document.createElement("button");
          add.type = "button";
          add.className = "taste-artist-result";
          add.textContent = `${artist.name}${artist.disambiguation ? ` · ${artist.disambiguation}` : ""}`;
          add.addEventListener("click", () => {
            if (selected.some((item) => item.id === artist.id)) { status.textContent = "That artist is already selected."; return; }
            if (selected.length >= 5) { status.textContent = "You can choose up to five artists. Remove one to add another."; return; }
            selected.push({ id: artist.id, name: artist.name });
            renderChosen();
            matches.replaceChildren();
            input.value = "";
            status.textContent = "Artist added. Save your taste preferences when ready.";
            input.focus();
          });
          matches.append(add);
        });
        if (!matches.childElementCount) matches.textContent = "No artists found. Try another spelling.";
      } catch (error) {
        if (current() && version === searchVersion) matches.textContent = `Couldn’t find artists. ${error.message}`;
      } finally { if (current()) search.disabled = false; }
    };
    search.addEventListener("click", findArtists);
    input.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); findArtists(); } });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (selectionKey() === savedKey) return;
      fieldset.disabled = true;
      save.textContent = "Saving…";
      status.textContent = "Saving your taste preferences…";
      try {
        const saved = await postJson("/api/discover/preferences", { mode: mixValue(), starterArtists: selected }, signal);
        if (!current()) return;
        savedKey = selectionKey();
        updateSummary();
        matches.replaceChildren();
        input.value = "";
        status.textContent = saved.message;
        loadRecommendations($("#load-recommendations"));
      } catch (error) {
        if (current()) status.textContent = `Couldn’t save your taste preferences. ${error.message}`;
      } finally {
        if (current()) { fieldset.disabled = false; save.textContent = "Save changes"; updateDirty(); }
      }
    });
    renderChosen();
    updateMix();
    updateSummary();
    details.append(summary, form);
    host.append(details);
  }

  function pollCountryCharts(data: JsonObject) {
    clearTimeout(chartPoll);
    if (!Object.values(data.popularCharts || {}).some((chart) => (chart as JsonObject).pending)) return;
    const version = recommendationRequestVersion;
    chartPoll = setTimeout(async () => {
      try {
        const updated = await getJson("/api/discover/charts", 30_000, recommendationAbort?.signal);
        if (version !== recommendationRequestVersion) return;
        const previous = document.querySelector(".popular-albums");
        if (previous) {
          // Avoid replacing a focused selector or an active request/feedback control.
          if (!previous.contains(document.activeElement)) {
            previous.querySelectorAll("[data-personal-recommendation]").forEach(stopRecommendationTracking);
            previous.replaceWith(popularAlbumSection(updated));
          } else {
            pollCountryCharts(data);
            return;
          }
        }
        pollCountryCharts(updated);
      } catch (error) {
        if (version === recommendationRequestVersion && error.name !== "AbortError") pollCountryCharts(data);
      }
    }, 15_000);
  }

  function popularAlbumSection(data: JsonObject) {
    const section = document.createElement("section");
    section.className = "popular-albums";
    const heading = document.createElement("h3");
    heading.textContent = "Popular albums right now";
    const description = document.createElement("p");
    description.className = "recommendation-description";
    const countryLabel = document.createElement("label");
    countryLabel.className = "popular-albums-filter";
    countryLabel.append("Country ");
    const country = document.createElement("select");
    country.setAttribute("aria-label", "Chart country");
    [["us", "United States"], ["jp", "Japan"]].forEach(([value, text]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      country.append(option);
    });
    country.value = recommendationChartCountry;
    countryLabel.append(country);
    const filterLabel = document.createElement("label");
    filterLabel.className = "popular-albums-filter";
    filterLabel.append("Show ");
    const filter = document.createElement("select");
    filter.setAttribute("aria-label", "Popular album selection");
    [["recent", "New & popular · last 6 months"], ["all", "All chart albums"]].forEach(([value, text]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      filter.append(option);
    });
    filter.value = recommendationChartFilter;
    filterLabel.append(filter);
    const results = document.createElement("div");
    results.className = "popular-albums-results";
    results.setAttribute("aria-live", "polite");
    const render = () => {
      const chart = data.popularCharts?.[country.value] || (country.value === "us" ? data.popularChart : null) || {};
      const countryName = country.value === "jp" ? "Japan" : "US";
      const updated = chart.updated ? new Date(chart.updated) : null;
      description.textContent = `From Apple Music’s ${countryName} Top 100, matched to albums you can request.`
        + (updated && !Number.isNaN(updated.getTime()) ? ` Chart updated ${updated.toLocaleDateString()}.` : "")
        + (chart.stale ? " Showing the last chart we could load; a retry is scheduled."
          : chart.status === "partial" ? " Some albums are still being matched." : "");
      results.querySelectorAll("[data-personal-recommendation]").forEach(stopRecommendationTracking);
      const albums = data.popularAlbumsByCountry?.[country.value]
        || (country.value === "us" ? data.popularAlbums : []) || [];
      const items = albums.filter((item: JsonObject) =>
        (filter.value === "all" || item.recentRelease)
        && recommendationFeedback.get(`${item.kind}:${item.id}`) !== "dismiss",
      );
      results.replaceChildren();
      if (items.length) {
        const row = recommendationRow("Chart albums", items.map((item: JsonObject) => ({ ...item, personalized: true })), "release-group");
        row.querySelector("h3")?.remove();
        results.append(row);
      } else {
        const message = document.createElement("p");
        message.className = "message";
        message.textContent = country.value === "jp" && !data.popularCharts?.jp
          ? "Japan’s chart is being prepared. It will appear when recommendations refresh."
          : chart.status === "refreshing"
            ? `${countryName}’s chart is being prepared. It will appear here when ready.`
          : chart.status === "unavailable"
          ? "The album chart couldn’t be loaded. Your personal recommendations are still available."
          : filter.value === "recent"
            ? "No new chart albums to request right now. Try All chart albums."
            : "No additional chart albums to request right now.";
        results.append(message);
      }
    };
    filter.addEventListener("change", () => {
      recommendationChartFilter = filter.value;
      render();
    });
    country.addEventListener("change", () => {
      recommendationChartCountry = country.value;
      render();
    });
    const controls = document.createElement("div");
    controls.className = "popular-albums-controls";
    controls.append(countryLabel, filterLabel);
    section.append(heading, description, controls, results);
    render();
    return section;
  }

  function similarArtistsView(artistId: string) {
    const pageSize = 12;
    const section = document.createElement("section");
    section.className = "recommendation-row similar-artists-view";
    section.hidden = true;
    const heading = document.createElement("h3");
    heading.textContent = "Similar artists";
    heading.tabIndex = -1;
    const placeholder = document.createElement("div");
    placeholder.className = "similar-artists-list similar-artists-placeholder";
    placeholder.append(skeletonBlock(
      "skeleton-card",
      window.matchMedia("(max-width: 700px)").matches ? 4 : 6,
    ));
    placeholder.hidden = true;
    const list = document.createElement("div");
    list.className = "similar-artists-list";
    list.setAttribute("aria-label", "Similar artists");
    list.hidden = true;
    const status = document.createElement("p");
    status.className = "message similar-artists-status";
    status.setAttribute("aria-live", "polite");
    const more = document.createElement("button");
    more.className = "outline recommendation-more";
    more.type = "button";
    more.textContent = "Show more similar artists";
    more.hidden = true;
    section.append(heading, placeholder, list, status, more);

    const action = captureDetailActionContext();
    const renderedArtistIds = new Set<string>();
    let loaded = false;
    let loading = false;
    let nextOffset = 0;
    let provider = "";

    const requestPage = async (offset: number, pollAttempt = 0, revealNew = false) => {
      if (loading || !isCurrentDetailAction(action) || !section.isConnected) return;
      loading = true;
      section.setAttribute("aria-busy", "true");
      if (!renderedArtistIds.size) placeholder.hidden = false;
      more.hidden = false;
      more.disabled = true;
      more.textContent = pollAttempt ? "Matching similar artists." : "Loading similar artists.";

      try {
        const params = new URLSearchParams({ offset: String(offset), limit: String(pageSize) });
        if (provider) params.set("provider", provider);
        const data = await getJson(
          `/api/music/artist/${encodeURIComponent(artistId)}/similar?${params}`,
          60_000,
          detailSessionAbort.signal,
        );
        if (!isCurrentDetailAction(action) || !section.isConnected) return;
        provider = String(data.provider || provider);
        placeholder.hidden = true;
        const fragment = document.createDocumentFragment();
        let firstNewCard: HTMLElement | undefined;
        ((data.artists || []) as JsonObject[]).forEach((artist) => {
          const id = String(artist.id || "");
          if (!id || renderedArtistIds.has(id)) return;
          renderedArtistIds.add(id);
          const card = createRecommendationCarouselCard(artist, "artist", $("#detail-message"));
          const rank = Number(artist.rank);
          card.dataset.recommendationRank = String(Number.isFinite(rank) ? rank : Number.MAX_SAFE_INTEGER);
          firstNewCard ||= card;
          fragment.append(card);
        });
        list.append(fragment);
        [...list.querySelectorAll<HTMLElement>(".recommendation-card")]
          .sort((first, second) => (
            Number(first.dataset.recommendationRank) - Number(second.dataset.recommendationRank)
          ))
          .forEach((card) => list.append(card));
        list.hidden = renderedArtistIds.size === 0;
        if (revealNew && firstNewCard) {
          const focusTarget = firstNewCard.querySelector<HTMLElement>(".recommendation-open");
          focusTarget?.focus({ preventScroll: true });
          firstNewCard.scrollIntoView({
            behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
            block: "start",
            inline: "nearest",
          });
        }

        if (data.configured === false) {
          status.textContent = "Similar artists are unavailable because Last.fm is not configured.";
          more.hidden = true;
          return;
        }

        const pending = Number(data.pending || 0);
        if (pending > 0) {
          // The offset identifies a candidate slice from the selected provider. Keep polling
          // that same slice until its low-priority MusicBrainz matches settle,
          // otherwise advancing could skip recommendations that resolve later.
          nextOffset = offset;
          status.textContent = `Matching ${pending} more ${pending === 1 ? "artist" : "artists"}.`;
          more.textContent = "Matching similar artists.";
          if (pollAttempt < 40) {
            setTimeout(() => {
              if (isCurrentDetailAction(action) && section.isConnected) {
                void requestPage(offset, pollAttempt + 1, revealNew && !firstNewCard);
              }
            }, 1500);
          } else {
            status.textContent = "Some similar artists are still being matched.";
            more.disabled = false;
            more.textContent = "Continue matching";
          }
          return;
        }

        status.textContent = renderedArtistIds.size
          ? `${renderedArtistIds.size} similar ${renderedArtistIds.size === 1 ? "artist" : "artists"}`
          : "No similar artists were found.";
        const responseOffset = Number(data.nextOffset);
        if (data.hasMore === true && Number.isFinite(responseOffset)) {
          nextOffset = responseOffset;
          more.disabled = false;
          more.hidden = false;
          const remaining = Math.max(0, Number(data.total || 0) - nextOffset);
          more.textContent = remaining
            ? `Show ${Math.min(pageSize, remaining)} more`
            : "Show more similar artists";
          more.setAttribute("aria-label", "Show more similar artists");
        } else {
          more.hidden = true;
          if (revealNew && !firstNewCard) heading.focus();
        }
      } catch (error) {
        if (!isCurrentDetailAction(action) || detailSessionAbort.signal.aborted) return;
        placeholder.hidden = true;
        status.textContent = error.name === "AbortError" ? "Similar artists took too long to load." : error.message;
        nextOffset = offset;
        more.disabled = false;
        more.hidden = false;
        more.textContent = "Retry similar artists";
      } finally {
        loading = false;
        section.removeAttribute("aria-busy");
      }
    };

    more.addEventListener("click", () => void requestPage(nextOffset, 0, nextOffset > 0));
    return {
      element: section,
      load: () => {
        if (loaded) return;
        loaded = true;
        void requestPage(0);
      },
    };
  }


  function deferredTasteRows(rows: JsonObject[]) {
    const group = document.createElement("section");
    group.className = "recommendation-later";
    const copy = document.createElement("p");
    copy.textContent = `${rows.length} more ${rows.length === 1 ? "shelf is" : "shelves are"} ready from your listening tastes.`;
    const reveal = document.createElement("button");
    reveal.className = "outline";
    reveal.type = "button";
    reveal.textContent = "Show more recommendations";
    reveal.addEventListener("click", () => {
      const fragment = document.createDocumentFragment();
      rows.forEach((row) => fragment.append(
        recommendationRow(`More for your ${row.tag} taste`, row.albums, "release-group"),
      ));
      group.className = "recommendation-expanded";
      group.replaceChildren(fragment);
      const firstHeading = group.querySelector<HTMLElement>("h3");
      if (firstHeading) {
        firstHeading.tabIndex = -1;
        firstHeading.focus();
      }
    }, { once: true });
    group.append(copy, reveal);
    return group;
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

  function followedReleaseCard(group: JsonObject) {
    const card = document.createElement("article");
    card.className = "recommendation-card followed-release-card";
    const title = document.createElement("h3");
    title.textContent = releaseGroupDisplayTitle(group);
    const artist = document.createElement("span");
    artist.textContent = group.artist;
    const open = document.createElement("a");
    open.className = "recommendation-open";
    open.href = detailPath("release-group", group.id);
    open.setAttribute("aria-label", `Open details for ${title.textContent}`);
    open.title = `${title.textContent} — ${group.artist}`;
    interceptInternalLink(open, () => showDetail("release-group", group.id));
    addDetailPrefetch(open, "release-group", group.id);
    const date = document.createElement("time");
    date.dateTime = group.date;
    // Midnight UTC keeps release days stable when a browser is west of Greenwich.
    const parsed = new Date(group.date);
    date.textContent = /^\d{4}-\d{2}-\d{2}$/.test(group.date) && !Number.isNaN(parsed.getTime())
      ? parsed.toLocaleDateString(undefined, { timeZone: "UTC", month: "short", day: "numeric", year: "numeric" })
      : group.date;
    const meta = document.createElement("span");
    meta.className = "followed-release-date";
    meta.append(date, ` · ${group.type}`);
    const info = document.createElement("div");
    info.className = "followed-release-info";
    info.append(title, artist, meta);
    open.append(createCarouselArtwork(group), info);
    card.append(open);
    if (group.plexUrl) {
      const destination = mobilePlexDestination(group.plexUrl, group.plexampUrl);
      const link = createServiceIconLink(destination.url, "/icons/plex.svg", destination.label,
        "outline followed-release-action", destination.openInNewTab);
      link.append(destination.label);
      card.append(link);
    } else if (group.availability === "missing" || group.availability === "partial") {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "outline followed-release-action";
      button.textContent = group.availability === "partial" ? "Request missing tracks" : "Request";
      button.addEventListener("click", () => requestReleaseGroup({ id: group.id, button }));
      card.append(button);
    } else {
      const status = document.createElement("span");
      status.className = "followed-release-state";
      const labels: Record<string, string> = {
        downloading: requestStatusLabel(group), queued: "Queued", requested: "Requested",
        available: group.availableInPlex ? "In Plex" : "Available",
      };
      status.textContent = labels[group.availability] || "View details";
      card.append(status);
    }
    return card;
  }

  function createReleaseGroupCard(group: JsonObject) {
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

  function createBiographyCard(bio: JsonObject, artistId: string) {
    const card = document.createElement("section");
    card.className = "artist-biography-card";
    const header = document.createElement("div");
    header.className = "artist-biography-heading";
    const title = document.createElement("h3");
    title.id = `artist-biography-heading-${artistId}`;
    title.textContent = "Biography";
    card.setAttribute("aria-labelledby", title.id);
    const attribution = document.createElement("span");
    attribution.className = "artist-biography-source";
    const mark = document.createElement("span");
    mark.className = "wikipedia-mark";
    mark.setAttribute("aria-hidden", "true");
    attribution.append(mark, "From Wikipedia");
    header.append(title, attribution);

    const rawText = String(bio.text);
    let text = rawText.trim().replace(/\s+/g, " ");
    // The current API caps its extract at 1,000 code points. A capped final
    // token may be incomplete; keep the original payload and display a clean
    // excerpt instead. Wikipedia remains the source for the full biography.
    const capped = Array.from(rawText).length === 1000 && !/[.!?…][\p{Pe}\p{Pf}"']*$/u.test(text);
    if (capped) text = text.replace(/(?:\s+|^)\S*$/, "").replace(/[\s,;:–—-]+$/, "") + "…";
    const words = text.split(/\s+/);
    let preview = "";
    for (const word of words) {
      if (preview && preview.length + word.length + 1 > 380) break;
      preview += (preview ? " " : "") + word;
    }
    const expandable = preview.length < text.length;
    if (expandable) preview = preview.replace(/[\s,;:.…–—-]+$/, "") + "…";
    const paragraph = document.createElement("p");
    paragraph.id = `artist-biography-text-${artistId}`;
    paragraph.className = "artist-summary-bio";
    paragraph.textContent = expandable ? preview : text;
    const footer = document.createElement("div");
    footer.className = "artist-biography-footer";
    if (expandable) {
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "secondary-action artist-biography-toggle";
      toggle.textContent = "Show more";
      toggle.setAttribute("aria-expanded", "false");
      toggle.setAttribute("aria-controls", paragraph.id);
      toggle.addEventListener("click", () => {
        const expanded = toggle.getAttribute("aria-expanded") !== "true";
        toggle.setAttribute("aria-expanded", String(expanded));
        toggle.textContent = expanded ? "Show less" : "Show more";
        paragraph.textContent = expanded ? text : preview;
      });
      footer.append(toggle);
    }
    if (/^https:\/\/[a-z0-9-]+\.wikipedia\.org\/wiki\//.test(String(bio.sourceUrl || ""))) {
      const source = document.createElement("a");
      source.href = String(bio.sourceUrl);
      source.textContent = "Wikipedia";
      source.target = "_blank";
      source.rel = "noopener noreferrer";
      source.title = "Read the full biography on Wikipedia";
      const external = document.createElement("span");
      external.setAttribute("aria-hidden", "true");
      external.textContent = " ↗";
      source.append(external);
      footer.append(source);
    }
    card.append(header, paragraph, footer);
    return card;
  }

  function artistSummaryView(data: JsonObject) {
    const element = document.createElement("section");
    element.id = "artist-summary-view";
    element.className = "artist-summary-view";
    element.hidden = true;
    const heading = document.createElement("h2");
    heading.textContent = "Summary";
    const status = document.createElement("p");
    status.className = "message";
    status.setAttribute("role", "status");
    const body = document.createElement("div");
    element.append(heading, status, body);
    const biography = document.createElement("div");
    const trackSection = document.createElement("div");
    trackSection.className = "artist-summary-tracks";
    const list = document.createElement("ol");
    list.className = "artist-top-tracks";
    list.setAttribute("role", "list");
    list.setAttribute("aria-label", "Top Tracks from Deezer");
    const rows = new Map<string, { element: HTMLLIElement; signature: string }>();
    let biographySignature = "";
    let loaded = false;
    let loading = false;
    let pending = false;
    let polls = 0;
    let pollDelay = 350;
    let progressSignature = "";
    let timer: ReturnType<typeof setTimeout> | undefined;
    const action = captureDetailActionContext();

    async function load() {
      if (loading || (loaded && !pending) || element.hidden) return;
      clearTimeout(timer);
      loading = true;
      status.textContent = biography.childElementCount || rows.size ? "" : "Loading summary…";
      try {
        const summary = await getJson(`/api/music/artist/${encodeURIComponent(String(data.id))}/summary`, 30_000, detailSessionAbort.signal);
        if (!element.isConnected || !isCurrentDetailAction(action)) return;
        loaded = true;
        pending = Boolean(summary.pending)
          || (Object.values(summary.sources || {}) as JsonObject[]).some(source => source.pending)
          || (summary.topTracks || []).some((track: JsonObject) => track.pending);
        const nextProgress = JSON.stringify([summary.bio, summary.sources, (summary.topTracks || []).map((track: JsonObject) => [
          track.position, track.deezer_track_id, track.title, track.pending, track.details_pending,
          track.recording_mbid, track.release_group_mbid,
        ])]);
        if (nextProgress !== progressSignature) pollDelay = 350;
        progressSignature = nextProgress;
        const canonical = new Map(artistReleaseGroups(data).map(group => [String(group.id), group]));
        data.summaryReleaseGroups = (Object.values(summary.releaseGroups || {}) as JsonObject[]).map((incoming) => {
          const existing = canonical.get(String(incoming.id));
          if (existing) {
            existing.coverArt ||= incoming.coverArt;
            existing.title ||= incoming.title;
            return existing;
          }
          canonical.set(String(incoming.id), incoming);
          return incoming;
        });
        const nextBiography = JSON.stringify(summary.bio || null);
        if (nextBiography !== biographySignature) {
          biographySignature = nextBiography;
          biography.replaceChildren();
          if (summary.bio?.text) {
            biography.append(createBiographyCard(summary.bio, String(data.id)));
          }
        }
        if (biography.childElementCount && !biography.isConnected) body.prepend(biography);
        if (summary.topTracks?.length) {
          if (!trackSection.childElementCount) {
            const title = document.createElement("h3");
            title.textContent = "Top Tracks";
            const attribution = document.createElement("p");
            attribution.className = "field-help";
            attribution.textContent = "From Deezer";
            trackSection.append(title, attribution, list);
            body.append(trackSection);
          }
          const activeKeys = new Set<string>();
          summary.topTracks.forEach((track: JsonObject, index: number) => {
            const key = `${track.position || index + 1}:${track.deezer_track_id ?? index}`;
            activeKeys.add(key);
            const existing = rows.get(key);
            const row = existing?.element || document.createElement("li");
            row.value = Number(track.position || index + 1);
            const group = track.pending ? undefined : canonical.get(String(track.release_group_mbid));
            const signature = JSON.stringify([track.title, track.title_short, track.album?.title, track.artist?.name,
              Boolean(track.pending), group?.id, group?.title, group?.coverArt || track.coverArt]);
            if (signature !== existing?.signature) {
              const card = group ? createReleaseGroupCard(group)
                : createReleaseCard(String(track.title || "Untitled"), String(track.album?.title || ""), undefined, track.coverArt || "");
              card.classList.add("artist-top-track");
              card.dataset.summaryPending = String(Boolean(track.pending));
              card.querySelector("h2")!.textContent = String(track.title || track.title_short || "Untitled");
              const context = card.querySelector<HTMLParagraphElement>(".artist-info p")!;
              context.textContent = track.pending
                ? [track.artist?.name, track.album?.title].filter(Boolean).join(" · ")
                : String(group?.title || track.album?.title || "");
              context.title = context.textContent;
              const request = card.querySelector<HTMLButtonElement>(".release-group-request");
              if (request?.textContent === "Request") request.textContent = "Request Album";
              if (track.pending) {
                const matching = document.createElement("span");
                matching.className = "release-card-state artist-top-track-status";
                matching.textContent = "Finding album…";
                card.append(matching);
              }
              row.replaceChildren(card);
              rows.set(key, { element: row, signature });
            }
            // Move only when needed; stable rows keep artwork and focused buttons.
            if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
          });
          for (const [key, row] of rows) {
            if (!activeKeys.has(key)) { row.element.remove(); rows.delete(key); }
          }
        } else {
          rows.clear();
          list.replaceChildren();
          trackSection.replaceChildren();
          trackSection.remove();
        }
        applyArtistReleaseGroupAvailability(data, summary.releaseGroups || {});
        if (incompleteArtistReleaseGroups(data).length) startDetailAvailability("artist", data);
        status.replaceChildren();
        if (!biography.childElementCount && !rows.size) status.textContent = pending ? "Loading summary…" : "No summary available yet.";
        if (pending && !element.hidden && polls++ < 90) {
          timer = setTimeout(() => void load(), pollDelay);
          pollDelay = Math.min(2_000, Math.round(pollDelay * 1.5));
        }
      } catch (error) {
        if (!element.isConnected || !isCurrentDetailAction(action) || detailSessionAbort.signal.aborted) return;
        status.textContent = biography.childElementCount || rows.size ? "" : "Summary is unavailable right now. ";
        const retry = document.createElement("button");
        retry.className = "secondary-action";
        retry.textContent = "Retry";
        retry.addEventListener("click", () => { loaded = false; polls = 0; pollDelay = 350; void load(); });
        status.append(retry);
      } finally {
        loading = false;
      }
    }
    return { element, load, hide: () => { element.hidden = true; clearTimeout(timer); } };
  }

  /**
   * Group a discography by primary release type, with secondary types opt-in.
   *
   * MusicBrainz reports a separate section per combination of primary and
   * secondary types, which for a well-documented artist means dozens of
   * headings — 28 for Radiohead, where 308 live recordings bury 10 albums.
   * Melodarr instead keeps four primary sections and exposes the secondary
   * types as filters that start switched off.
   */
  function renderDiscography(data: JsonObject) {
    const primaryOrder = ["Album", "EP", "Single", "Other"];
    const primaryLabels: Record<string, string> = {
      Album: "Albums", EP: "EPs", Single: "Singles", Other: "Other releases",
    };
    const byPrimary = new Map<string, JsonObject[]>(primaryOrder.map((name) => [name, []]));
    const secondaryCounts = new Map<string, number>();
    const searchText = new Map<JsonObject, string>();
    const canonicalGroupIds = new Set<string>();
    const trackMatches = new Map<string, JsonObject>();
    let releaseQuery = "";
    let wasSearching = false;
    let filterFrame: number | undefined;
    let trackSearchTimer: ReturnType<typeof setTimeout> | undefined;
    let trackSearchVersion = 0;
    let trackSearchPending = false;
    let trackSearchFailed = false;
    let albumFanCounts: Map<string, number> | undefined;
    let releaseSortVersion = 0;
    let albumFanCountsRequest: Promise<Map<string, number> | undefined> | undefined;

    const primaryType = (group: JsonObject) => (
      primaryOrder.includes(String(group.type)) ? String(group.type) : "Other"
    );

    (Object.values(data.sections || {}) as JsonObject[][]).forEach((groups) => {
      groups.forEach((group) => {
        const primary = primaryType(group);
        byPrimary.get(primary)!.push(group);
        canonicalGroupIds.add(String(group.id));
        searchText.set(group, normalizeSearch(
          `${String(group.title || "")} ${String(group.romanizedTitle || "")} ${String(group.disambiguation || "")}`,
        ));
        (group.secondaryTypes || []).forEach((secondary: string) => {
          secondaryCounts.set(secondary, (secondaryCounts.get(secondary) || 0) + 1);
        });
      });
    });
    const totalReleaseCount = [...byPrimary.values()]
      .reduce((count, groups) => count + groups.length, 0);

    const enabledSecondary = new Set<string>();
    const isVisible = (group: JsonObject) => (
      (!releaseQuery
        || searchText.get(group)?.includes(releaseQuery)
        || trackMatches.has(String(group.id)))
      && (Boolean(releaseQuery) || (group.secondaryTypes || [])
        .every((secondary: string) => enabledSecondary.has(secondary)))
    );

    const container = document.createElement("div");
    container.className = "artist-discography";
    const tools = document.createElement("div");
    tools.className = "discography-tools";
    const controls = document.createElement("div");
    controls.className = "discography-controls";
    const filter = document.createElement("div");
    filter.className = "discography-filter";
    const filterLabel = document.createElement("label");
    filterLabel.htmlFor = "discography-search";
    filterLabel.textContent = "Search releases or tracks";
    const filterInput = document.createElement("input");
    filterInput.id = "discography-search";
    filterInput.type = "search";
    filterInput.placeholder = "Search this artist's releases or tracks…";
    filterInput.autocomplete = "off";
    const filterCount = document.createElement("span");
    filterCount.setAttribute("aria-live", "polite");
    filter.append(filterLabel, filterInput, filterCount);
    const filterMessage = document.createElement("p");
    filterMessage.className = "message";
    filterMessage.setAttribute("aria-live", "polite");
    const sortField = document.createElement("label");
    sortField.className = "discography-sort";
    const sort = document.createElement("select");
    sort.append(
      new Option("Newest first", "newest"),
      new Option("Popular albums (Deezer)", "deezer"),
    );
    sort.value = artistReleaseSort;
    sortField.append("Sort releases", sort);
    const sortStatus = document.createElement("p");
    sortStatus.className = "discography-sort-status";
    sortStatus.id = "discography-sort-status";
    sortStatus.setAttribute("role", "status");
    sort.setAttribute("aria-describedby", sortStatus.id);
    controls.append(filter);
    if (!data.libraryOnly && totalReleaseCount) controls.append(sortField);
    tools.append(controls, sortStatus, filterMessage);

    const layout = document.createElement("div");
    layout.className = "discography-layout";
    const sidebar = document.createElement("div");
    sidebar.className = "discography-sidebar";
    const index = document.createElement("nav");
    index.className = "discography-nav";
    index.setAttribute("aria-label", "Artist discography sections");
    const content = document.createElement("div");
    content.className = "discography-content";
    const releaseContent = document.createElement("div");
    releaseContent.id = "discography-release-view";
    releaseContent.className = "discography-release-view";
    const similar = similarArtistsView(String(data.id));
    const artistSummary = artistSummaryView(data);
    similar.element.id = "similar-artists-view";
    const sections: Array<{
      element: HTMLDetailsElement;
      summary: HTMLElement;
      link: HTMLAnchorElement;
      primary: string;
      groups: JsonObject[];
      rendered: boolean;
      openBeforeSearch: boolean;
    }> = [];

    function visibleSectionGroups(section: (typeof sections)[number]) {
      const visible = section.groups.filter(isVisible);
      if (releaseQuery) {
        visible.push(...[...trackMatches.values()].filter(group => (
          !canonicalGroupIds.has(String(group.id)) && primaryType(group) === section.primary
        )));
      }
      const counts = sort.value === "deezer" ? albumFanCounts : undefined;
      return visible.sort((first, second) => (
        (counts?.get(String(second.id)) || 0) - (counts?.get(String(first.id)) || 0)
        || (second.date || "").localeCompare(first.date || "")
      ));
    }

    function renderSection(
      section: (typeof sections)[number],
      visible = visibleSectionGroups(section),
    ) {
      section.summary.textContent = `${section.element.dataset.label} (${visible.length})`;
      section.element.hidden = visible.length === 0;
      section.link.hidden = visible.length === 0;
      if (!section.element.open) {
        // Cards are built when a section is first opened. A large discography
        // would otherwise create hundreds of rows the reader never expands.
        section.rendered = false;
        section.element.replaceChildren(section.summary);
        return;
      }
      section.element.replaceChildren(section.summary, ...visible.map(createReleaseGroupCard));
      section.rendered = true;
    }

    primaryOrder.forEach((primary, position) => {
      const groups = byPrimary.get(primary)!;
      const section = document.createElement("details");
      section.id = `release-type-${position}`;
      section.className = "discography-section";
      section.dataset.label = primaryLabels[primary];
      section.open = primary !== "Other";
      const summary = document.createElement("summary");
      const link = document.createElement("a");
      link.href = `#${section.id}`;
      link.textContent = primaryLabels[primary];
      const entry = {
        element: section,
        summary,
        link,
        primary,
        groups,
        rendered: false,
        openBeforeSearch: section.open,
      };
      section.append(summary);
      section.addEventListener("toggle", () => {
        if (section.open && !entry.rendered) renderSection(entry);
      });
      sections.push(entry);
      renderSection(entry);
      releaseContent.append(section);

      link.addEventListener("click", (event) => {
        if (!isPlainPrimaryClick(event)) return;
        // Keep the discography navigation inside the current rendered view.
        // Native fragment navigation changes the URL and can cause the SPA
        // route handler to re-render before the section is expanded.
        event.preventDefault();
        tools.hidden = false;
        releaseContent.hidden = false;
        similar.element.hidden = true;
        artistSummary.hide();
        section.open = true;
        section.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      index.append(link);
    });

    const animeSection = document.createElement("details");
    animeSection.id = "artist-anime";
    animeSection.className = "discography-section";
    const animeSummary = document.createElement("summary");
    animeSummary.textContent = "Anime";
    const animeBody = document.createElement("div");
    animeSection.append(animeSummary, animeBody);
    const animeLink = document.createElement("a");
    animeLink.href = "#artist-anime";
    animeLink.textContent = "Anime";
    // Keep anime below Singles, even when that release section is empty.
    releaseContent.insertBefore(animeSection, sections[3].element);
    index.insertBefore(animeLink, sections[3].link);
    let animeLoaded = false;
    let animeLoading = false;
    const animeSignal = detailSessionAbort.signal;
    async function loadArtistAnime() {
      if (animeLoaded || animeLoading) return;
      animeLoading = true;
      animeBody.textContent = "Loading anime appearances…";
      try {
        const payload = await getJson(
          `/api/music/artist/${encodeURIComponent(data.id)}/anime`, 60_000, animeSignal,
        );
        if (!animeSection.isConnected || animeSignal.aborted) return;
        const items = (payload.anime || []) as JsonObject[];
        const performances = items.flatMap((anime) => (anime.performances || []).map(
          (performance: JsonObject) => ({ ...performance, year: anime.year, season: anime.season }),
        )) as JsonObject[];
        const knownGroups = new Map(artistReleaseGroups(data).map(group => [String(group.id), group]));
        performances.forEach(performance => {
          performance.releaseGroups = (performance.releaseGroups || []).map((group: JsonObject) => {
            const existing = knownGroups.get(String(group.id));
            const shared = existing ? Object.assign(existing, group) : group;
            knownGroups.set(String(group.id), shared);
            return shared;
          });
        });
        data.animeReleaseGroups = [...new Map(performances.flatMap(performance => performance.releaseGroups)
          .map((group: JsonObject) => [String(group.id), group])).values()];
        applyArtistReleaseGroupAvailability(data, {});
        if (incompleteArtistReleaseGroups(data).length) startDetailAvailability("artist", data);
        animeSummary.textContent = `Anime (${performances.length})`;
        animeBody.replaceChildren();
        const icons = document.querySelector("#detail-results .artist-meta .external-icons");
        if (icons && items.length) {
          icons.querySelectorAll(".external-link-animethemes").forEach((link) => link.remove());
          const slugs = new Set<string>();
          (payload.artistLinks || []).forEach((artist: JsonObject) => {
            const slug = String(artist.slug || "");
            if (!slug || slugs.has(slug)) return;
            slugs.add(slug);
            icons.insertBefore(createServiceIconLink(
              `https://animethemes.moe/artist/${encodeURIComponent(slug)}`,
              "/icons/animethemes.svg", "Open on AnimeThemes",
              "external-link-animethemes",
            ), icons.querySelector(".notification-mute"));
          });
        }
        if (!performances.length) {
          animeBody.textContent = "No linked anime appearances yet. Match an anime theme to this artist's release to connect their appearances.";
        } else {
          const filter = document.createElement("label");
          filter.className = "artist-anime-sort";
          filter.textContent = "Sort themes";
          const sort = document.createElement("select");
          [
            ["newest", "Newest anime first"], ["oldest", "Oldest anime first"],
            ["anime", "Anime title (A–Z)"], ["song", "Song title (A–Z)"],
            ["type", "Openings, then endings"],
          ].forEach(([value, text]) => sort.append(new Option(text, value)));
          filter.append(sort);
          const rows = document.createElement("div");
          const compareText = (a: unknown, b: unknown) => String(a || "").localeCompare(
            String(b || ""), undefined, { numeric: true, sensitivity: "base" },
          );
          const seasons = ["winter", "spring", "summer", "fall"];
          const date = (item: JsonObject) => Number(item.year) * 4
            + seasons.indexOf(String(item.season || "").toLowerCase());
          const typeRank = (item: JsonObject) => item.themeType === "OP" ? 0 : item.themeType === "ED" ? 1 : 2;
          function renderPerformances() {
            const ordered = [...performances].sort((a, b) => {
              let comparison = 0;
              if (sort.value === "newest" || sort.value === "oldest") {
                // Unknown years stay last in either chronological direction.
                comparison = Number(!a.year) - Number(!b.year);
                if (!comparison && a.year && b.year) {
                  comparison = (date(a) - date(b)) * (sort.value === "newest" ? -1 : 1);
                }
              } else if (sort.value === "song") {
                comparison = compareText(a.songTitle, b.songTitle);
              } else if (sort.value === "type") {
                comparison = typeRank(a) - typeRank(b);
              }
              return comparison || compareText(a.animeName, b.animeName)
                || typeRank(a) - typeRank(b)
                || compareText(a.themeLabel, b.themeLabel)
                || compareText(a.songTitle, b.songTitle)
                || compareText(a.themeId, b.themeId);
            });
            const rendered = createReleaseAnimeThemes(ordered, true, data);
            rows.replaceChildren(rendered.querySelector(".release-anime-theme-list")!);
          }
          sort.addEventListener("change", renderPerformances);
          animeBody.append(filter, rows);
          renderPerformances();
        }
        animeLoaded = true;
      } catch (error) {
        if (!animeSection.isConnected || animeSignal.aborted) return;
        animeBody.textContent = "Anime appearances could not be loaded. ";
        const retry = document.createElement("button");
        retry.type = "button";
        retry.textContent = "Retry";
        retry.addEventListener("click", () => void loadArtistAnime());
        animeBody.append(retry);
      } finally {
        animeLoading = false;
      }
    }
    // Resolve external artist links even while the Anime section is collapsed.
    queueMicrotask(() => void loadArtistAnime());
    animeLink.addEventListener("click", (event) => {
      if (!isPlainPrimaryClick(event)) return;
      event.preventDefault();
      tools.hidden = false;
      releaseContent.hidden = false;
      similar.element.hidden = true;
      artistSummary.hide();
      animeSection.open = true;
      animeSection.scrollIntoView({ behavior: "smooth", block: "start" });
    });

    function refreshSections() {
      let visible = 0;
      sections.forEach((section) => {
        const visibleGroups = visibleSectionGroups(section);
        visible += visibleGroups.length;
        if (releaseQuery && visibleGroups.length) section.element.open = true;
        renderSection(section, visibleGroups);
      });
      filterCount.textContent = releaseQuery
        ? `${visible} matching ${visible === 1 ? "release" : "releases"}`
        : `${totalReleaseCount} releases`;
      if (trackSearchPending) {
        filterMessage.textContent = "Searching cached tracks…";
      } else if (trackSearchFailed) {
        filterMessage.textContent = "Track matches are unavailable; release-title matches are still shown.";
      } else if (releaseQuery && !visible) {
        filterMessage.textContent = `No releases or tracks match “${filterInput.value.trim()}”.`;
      } else if (releaseQuery && trackMatches.size) {
        const count = trackMatches.size;
        filterMessage.textContent = `${count} release ${count === 1 ? "group contains" : "groups contain"} matching tracks.`;
      } else {
        filterMessage.textContent = "";
      }
    }

    const popularityAction = captureDetailActionContext();
    async function applyReleaseSort() {
      const version = ++releaseSortVersion;
      if (sort.value === "newest") {
        sortStatus.textContent = "";
        refreshSections();
        return;
      }

      sortStatus.textContent = "Loading Deezer album fan counts…";
      albumFanCountsRequest ??= getJson(
        `/api/music/artist/${encodeURIComponent(String(data.id))}/release-popularity`,
        15_000,
        detailSessionAbort.signal,
      ).then(payload => new Map<string, number>(Object.entries(payload.fanCounts || {})))
        .catch(() => {
          albumFanCountsRequest = undefined;
          return undefined;
        });
      const counts = await albumFanCountsRequest;
      if (version !== releaseSortVersion || !container.isConnected || !isCurrentDetailAction(popularityAction)) return;
      if (counts && [...counts.keys()].some(id => canonicalGroupIds.has(id))) {
        albumFanCounts = counts;
        sortStatus.textContent = "Album fan counts from Deezer";
      } else {
        sort.value = "newest";
        sortStatus.textContent = "Deezer album rankings are unavailable. Showing newest first.";
      }
      refreshSections();
    }

    sort.addEventListener("change", () => {
      artistReleaseSort = sort.value === "deezer" ? "deezer" : "newest";
      void applyReleaseSort();
    });

    filterInput.addEventListener("input", () => {
      if (filterFrame !== undefined) return;
      filterFrame = window.requestAnimationFrame(() => {
        filterFrame = undefined;
        const rawQuery = filterInput.value.trim();
        const nextQuery = normalizeSearch(rawQuery);
        const isSearching = Boolean(nextQuery);
        if (!wasSearching && isSearching) {
          sections.forEach((section) => {
            section.openBeforeSearch = section.element.open;
          });
        }
        releaseQuery = nextQuery;
        if (wasSearching && !isSearching) {
          sections.forEach((section) => {
            section.element.open = section.openBeforeSearch;
          });
        }
        wasSearching = isSearching;
        clearTimeout(trackSearchTimer);
        const version = ++trackSearchVersion;
        trackMatches.clear();
        data.trackSearchGroups = [];
        trackSearchFailed = false;
        trackSearchPending = nextQuery.length >= 2;
        refreshSections();
        if (!trackSearchPending) return;
        trackSearchTimer = setTimeout(async () => {
          try {
            const payload = await getJson(
              `/api/music/artist/${encodeURIComponent(data.id)}/tracks?q=${encodeURIComponent(rawQuery)}`,
              30_000,
              detailSessionAbort.signal,
            );
            if (
              version !== trackSearchVersion
              || !container.isConnected
              || currentDetail?.kind !== "artist"
              || currentDetail.id !== String(data.id)
            ) return;
            (payload.results || []).forEach((group: JsonObject) => {
              trackMatches.set(String(group.id), group);
            });
            data.trackSearchGroups = [...trackMatches.values()];
            trackSearchPending = false;
            refreshSections();
          } catch (error) {
            if (
              version !== trackSearchVersion
              || !container.isConnected
              || error.name === "AbortError"
            ) return;
            trackSearchPending = false;
            trackSearchFailed = true;
            refreshSections();
          }
        }, 250);
      });
    });

    if (secondaryCounts.size) {
      const filters = document.createElement("div");
      filters.className = "type-filters";
      const label = document.createElement("p");
      label.className = "type-filters-label";
      label.textContent = "Also show";
      filters.append(label);
      [...secondaryCounts.entries()]
        .sort((first, second) => second[1] - first[1])
        .forEach(([secondary, count]) => {
          const chip = document.createElement("button");
          chip.className = "type-filter";
          chip.type = "button";
          chip.setAttribute("aria-pressed", "false");
          chip.textContent = secondary;
          const total = document.createElement("span");
          total.textContent = String(count);
          chip.append(total);
          chip.addEventListener("click", () => {
            const enabled = !enabledSecondary.has(secondary);
            if (enabled) enabledSecondary.add(secondary);
            else enabledSecondary.delete(secondary);
            chip.setAttribute("aria-pressed", String(enabled));
            refreshSections();
          });
          filters.append(chip);
        });
      tools.append(filters);
    }

    const similarButton = document.createElement("button");
    similarButton.className = "discography-similar-nav";
    similarButton.type = "button";
    similarButton.textContent = "Similar artists";
    similarButton.setAttribute("aria-controls", similar.element.id);
    similarButton.setAttribute("aria-expanded", "false");
    similarButton.addEventListener("click", () => {
      artistSummary.hide();
      tools.hidden = true;
      releaseContent.hidden = true;
      similar.element.hidden = false;
      similarButton.setAttribute("aria-expanded", "true");
      similar.load();
      similar.element.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    index.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => {
        similarButton.setAttribute("aria-expanded", "false");
      });
    });
    const summaryButton = document.createElement("button");
    summaryButton.className = "discography-similar-nav artist-summary-nav";
    summaryButton.type = "button";
    summaryButton.textContent = "Summary";
    summaryButton.setAttribute("aria-controls", artistSummary.element.id);
    summaryButton.setAttribute("aria-expanded", "false");
    summaryButton.addEventListener("click", () => {
      tools.hidden = true;
      releaseContent.hidden = true;
      similar.element.hidden = true;
      similarButton.setAttribute("aria-expanded", "false");
      artistSummary.element.hidden = false;
      summaryButton.setAttribute("aria-expanded", "true");
      void artistSummary.load();
    });
    [...index.querySelectorAll("a"), similarButton].forEach(link => {
      link.addEventListener("click", () => summaryButton.setAttribute("aria-expanded", "false"));
    });
    sidebar.append(summaryButton, index, similarButton);
    content.append(releaseContent, similar.element, artistSummary.element);
    layout.append(sidebar, content);
    container.append(tools, layout);
    refreshSections();
    if (!data.libraryOnly && totalReleaseCount && sort.value !== "newest") void applyReleaseSort();
    return container;
  }

  function animeThemeKind(theme: JsonObject) {
    const type = String(theme.type || "").toLowerCase();
    if (type === "op" || type.startsWith("open")) return "opening";
    if (type === "ed" || type.startsWith("end")) return "ending";
    return "other";
  }

  function animeThemeLabel(theme: JsonObject) {
    if (theme.label) return String(theme.label);
    const kind = animeThemeKind(theme);
    const prefix = kind === "opening" ? "Opening" : kind === "ending" ? "Ending" : "Theme";
    return theme.sequence === undefined || theme.sequence === null || theme.sequence === ""
      ? prefix
      : `${prefix} ${theme.sequence}`;
  }

  function formatEpisodeRange(value: JsonObject | number | string) {
    if (typeof value === "number" || typeof value === "string") return String(value);
    const start = value.start ?? value.from ?? value.begin;
    const end = value.end ?? value.to ?? value.stop;
    if (start !== undefined && end !== undefined && String(start) !== String(end)) {
      return `${start}–${end}`;
    }
    return String(start ?? end ?? value.label ?? "");
  }

  function animeEpisodes(episodes: unknown) {
    if (!episodes) return "";
    let range = "";
    if (Array.isArray(episodes)) {
      const numeric = episodes.every((episode) => Number.isFinite(Number(episode)))
        ? episodes.map(Number).sort((first, second) => first - second)
        : [];
      if (numeric.length) {
        const ranges: string[] = [];
        let start = numeric[0];
        let end = numeric[0];
        numeric.slice(1).forEach((episode) => {
          if (episode === end + 1) {
            end = episode;
          } else {
            ranges.push(start === end ? String(start) : `${start}–${end}`);
            start = episode;
            end = episode;
          }
        });
        ranges.push(start === end ? String(start) : `${start}–${end}`);
        range = ranges.join(", ");
      } else {
        range = episodes.map(formatEpisodeRange).filter(Boolean).join(", ");
      }
    } else if (typeof episodes === "object") {
      range = formatEpisodeRange(episodes as JsonObject);
    } else {
      range = String(episodes).trim();
    }
    if (!range) return "";
    if (/^episodes?\b/i.test(range)) return range;
    return `${range.includes(",") || range.includes("–") || range.includes("-") ? "Episodes" : "Episode"} ${range}`;
  }

  function animeArtistNames(song: JsonObject) {
    return (song.artists || [])
      .map((artist: JsonObject | string) => typeof artist === "string" ? artist : artist.name)
      .filter(Boolean)
      .join(", ");
  }

  function animeMappingState(mapping: JsonObject | undefined, unavailable = false) {
    const state = String(mapping?.state || mapping?.status || "").toLowerCase();
    if (["resolved", "matched", "mapped"].includes(state)) return "resolved";
    if (["ambiguous", "candidates", "choose"].includes(state)) return "ambiguous";
    if (["unmatched", "not-found", "not_found", "none"].includes(state)) return "unmatched";
    if (["failed", "error"].includes(state)) return "failed";
    return unavailable ? "unavailable" : "pending";
  }

  function animeRequestContext(theme: JsonObject) {
    return {
      animeSlug: String(currentDetail?.id || currentDetailData?.slug || ""),
      animeName: String(currentDetailData?.name || ""),
      themeId: String(theme.id || ""),
      themeLabel: animeThemeLabel(theme),
      songId: String(theme.song?.id || ""),
      songTitle: String(theme.song?.title || ""),
    };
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

  function animeCandidatePlexLink(candidate: JsonObject) {
    if (!candidate.availableInPlex) return null;
    const plexRelease = (candidate.plexReleases || [])
      .find((release: JsonObject) => release.url || release.plexampUrl);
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

  function updateAnimeCandidateAction(button: HTMLButtonElement, candidate: JsonObject) {
    button.disabled = Boolean(candidate.fullyAvailableInLidarr || candidate.availabilityPending)
      || ["queued", "downloading"].includes(String(candidate.requestStatus || ""));
    button.textContent = candidate.fullyAvailableInLidarr ? "Available"
      : ["queued", "downloading"].includes(String(candidate.requestStatus || ""))
        ? requestStatusLabel(candidate)
        : candidate.availabilityPending ? "Requested"
        : candidate.availableInLidarr ? "Search missing" : "Request";
  }

  function createAnimeReleaseCandidate(
    candidate: JsonObject,
    theme: JsonObject,
    recommended = false,
    confirmMatch?: (button: HTMLButtonElement) => void,
  ) {
    const id = String(candidate.id || "");
    const description = [
      candidate.artist,
      candidate.type,
      ...(candidate.secondaryTypes || []),
      candidate.date,
    ].filter(Boolean).join(" · ");
    const card = createCard(
      releaseGroupDisplayTitle(candidate),
      description,
      id ? () => showDetail("release-group", id) : undefined,
      candidate.coverArt,
      id ? "release-group" : undefined,
      id,
    );
    card.classList.add("anime-release-candidate");
    if (id) card.dataset.releaseGroupId = id;
    if (recommended) {
      const badge = document.createElement("span");
      badge.className = "anime-recommended";
      badge.textContent = "Recommended";
      card.append(badge);
    }
    if (id) {
      const requestButton = document.createElement("button");
      requestButton.className = "request release-group-request";
      requestButton.type = "button";
      updateAnimeCandidateAction(requestButton, candidate);
      requestButton.addEventListener("click", (event) => {
        event.stopPropagation();
        requestReleaseGroup({
          id,
          button: requestButton,
          animeContext: animeRequestContext(theme),
        });
      });
      card.append(requestButton);
    }
    if (confirmMatch && id) {
      const confirm = document.createElement("button");
      confirm.className = "anime-candidate-confirm";
      confirm.type = "button";
      confirm.textContent = "Confirm this release";
      confirm.addEventListener("click", (event) => {
        event.stopPropagation();
        confirmMatch(confirm);
      });
      card.append(confirm);
    }
    const plexLink = animeCandidatePlexLink(candidate);
    if (plexLink) card.append(plexLink);
    return card;
  }

  function animeMappingProvenance(mapping: JsonObject | undefined, state: string) {
    const provenance = String(
      mapping?.registryProvenance || mapping?.provenance || "",
    ).toLowerCase();
    const method = String(mapping?.matchMethod || "").toLowerCase();
    const review = String(
      mapping?.registryStatus || mapping?.mappingStatus || "",
    ).toLowerCase();
    if (provenance === "automatic-unique-single") return "Automatic · single confirmed";
    if (provenance === "manual-confirmation") return "Automatic match · confirmed";
    if (provenance === "manual") {
      return review === "confirmed" ? "Manual · confirmed" : "Manual mapping";
    }
    if (mapping?.mappingSource === "local") {
      return `Local registry${review ? ` · ${review}` : ""}`;
    }
    if (mapping?.mappingSource === "seed") return "Verified catalog mapping";
    if (method === "recording-search") return "Automatic · recording match";
    if (method === "artist-discography-title") return "Automatic · artist/title match";
    if (state === "resolved" || state === "ambiguous") return "Automatic match";
    return "Automatic lookup";
  }

  function updateAnimeThemeMapping(theme: JsonObject, payload: JsonObject) {
    const affectedReleaseGroupIds = [theme.mapping, payload.mapping]
      .flatMap((mapping: JsonObject | undefined) => [
        mapping?.preferredReleaseGroupId,
        ...(mapping?.releaseGroups || []).map((group: JsonObject) => group.id),
      ])
      .filter(Boolean);
    affectedReleaseGroupIds.forEach((id) => {
      detailRequests.delete(`release-group:${String(id)}`);
    });
    // Artist summaries embed these release-to-anime associations too.
    for (const key of detailRequests.keys()) {
      if (key.startsWith("artist:")) detailRequests.delete(key);
    }
    if (payload.theme) Object.assign(theme, payload.theme);
    if (payload.mapping !== undefined) theme.mapping = payload.mapping || {};
    if (payload.myProposal !== undefined) theme.myProposal = payload.myProposal;
    if (payload.proposals !== undefined) theme.proposals = payload.proposals;
    if (payload.proposal !== undefined) theme.myProposal = payload.proposal;
    if (
      currentDetail?.kind === "anime"
      && currentDetailData
      && (currentDetailData.themes || []).includes(theme)
    ) {
      currentDetailData.resolutionUnavailable = false;
      renderAnimeDetail(currentDetailData);
    }
    if (payload.message) showToast(String(payload.message));
  }

  function musicBrainzThemeSearchUrl(theme: JsonObject) {
    const artist = animeArtistNames(theme.song || {});
    const knownArtist = /^(unknown|unknown artist)$/i.test(artist.trim()) ? "" : artist;
    const search = [theme.song?.title, knownArtist]
      .filter(Boolean)
      .join(" ");
    const url = new URL("https://musicbrainz.org/search");
    url.searchParams.set("query", search);
    url.searchParams.set("type", "release_group");
    url.searchParams.set("method", "indexed");
    return url.href;
  }

  function createAnimeMappingField(theme: JsonObject, initialValue = "") {
    const field = document.createElement("div");
    field.className = "anime-mapping-field";
    const label = document.createElement("label");
    const inputId = `anime-mapping-${theme.id}-${Math.random().toString(36).slice(2)}`;
    label.htmlFor = inputId;
    label.textContent = "MusicBrainz release group";
    const input = document.createElement("input");
    input.id = inputId;
    input.name = "releaseGroup";
    input.required = true;
    input.autocomplete = "off";
    input.placeholder = "Release-group URL or MBID";
    input.value = initialValue;
    const search = document.createElement("a");
    search.className = "anime-musicbrainz-search";
    search.href = musicBrainzThemeSearchUrl(theme);
    search.target = "_blank";
    search.rel = "noreferrer";
    search.textContent = "Search MusicBrainz";
    field.append(label, input, search);
    return { field, input };
  }

  function proposalReleaseGroupId(proposal: JsonObject | undefined) {
    return String(
      proposal?.releaseGroupId
      || proposal?.release_group_id
      || proposal?.releaseGroupMbid
      || proposal?.release_group_mbid
      || proposal?.releaseGroup?.id
      || proposal?.mbid
      || "",
    );
  }

  function createAnimeMappingEditor(
    theme: JsonObject,
    mapping: JsonObject | undefined,
    manageMappings: boolean,
  ) {
    const isAdmin = currentUser?.role === "admin";
    if (!theme.id || (isAdmin && !manageMappings)) return null;
    const details = document.createElement("details");
    details.className = "anime-mapping-editor";
    const summary = document.createElement("summary");
    const localMapping = mapping?.mappingSource === "local";
    const seedMapping = mapping?.mappingSource === "seed";
    const myProposal = (theme.myProposal || mapping?.myProposal) as JsonObject | undefined;
    const proposalStatus = String(myProposal?.status || "pending").toLowerCase();
    summary.textContent = isAdmin
      ? (localMapping
        ? "Correct mapping"
        : mapping?.releaseGroups?.length ? "Override mapping" : "Link release group")
      : myProposal && ["pending", "submitted", "review"].includes(proposalStatus)
        ? "Mapping suggestion pending"
        : "Suggest a mapping";

    const form = document.createElement("form");
    const initialValue = isAdmin
      ? String(mapping?.preferredReleaseGroupId || mapping?.releaseGroups?.[0]?.id || "")
      : proposalReleaseGroupId(myProposal);
    const { field, input } = createAnimeMappingField(theme, initialValue);

    const message = document.createElement("p");
    message.className = "anime-mapping-editor-message";
    message.setAttribute("role", "status");
    const actions = document.createElement("div");
    actions.className = "anime-mapping-editor-actions";
    const save = document.createElement("button");
    save.type = "submit";
    save.textContent = isAdmin
      ? (localMapping ? "Save correction" : "Save mapping")
      : "Submit for admin review";
    actions.append(save);

    const themeEndpoint = `/api/anime/${encodeURIComponent(String(currentDetail?.id || ""))}`
      + `/themes/${encodeURIComponent(String(theme.id))}`;
    const endpoint = isAdmin ? `${themeEndpoint}/mapping` : `${themeEndpoint}/mapping-proposals`;
    if (!isAdmin && myProposal && ["pending", "submitted", "review"].includes(proposalStatus)) {
      save.remove();
      input.disabled = true;
      message.textContent = "Pending admin review. Your suggestion is only visible to you and administrators.";
    }
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!isAdmin && myProposal && ["pending", "submitted", "review"].includes(proposalStatus)) return;
      save.disabled = true;
      message.classList.remove("error");
      message.textContent = isAdmin ? "Verifying with MusicBrainz…" : "Submitting suggestion…";
      const action = captureDetailActionContext();
      try {
        const payload = isAdmin
          ? await api(endpoint, {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ releaseGroup: input.value.trim() }),
              signal: detailSessionAbort.signal,
            })
          : await postJson(endpoint, { releaseGroup: input.value.trim() }, detailSessionAbort.signal);
        if (!isCurrentDetailAction(action)) return;
        updateAnimeThemeMapping(theme, payload);
      } catch (error) {
        if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
        message.classList.add("error");
        message.textContent = error.message;
        save.disabled = false;
      }
    });

    if (isAdmin && (localMapping || seedMapping)) {
      const unlink = document.createElement("button");
      unlink.type = "button";
      unlink.className = "anime-mapping-unlink";
      unlink.textContent = seedMapping ? "Suppress" : "Unlink";
      unlink.addEventListener("click", async () => {
        const prompt = seedMapping
          ? "Suppress this built-in mapping on this Melodarr instance?"
          : "Remove this local anime theme mapping?";
        if (!window.confirm(prompt)) return;
        unlink.disabled = true;
        save.disabled = true;
        message.classList.remove("error");
        message.textContent = "Removing local mapping…";
        const action = captureDetailActionContext();
        try {
          const payload = await api(endpoint, {
            method: "DELETE",
            signal: detailSessionAbort.signal,
          });
          if (!isCurrentDetailAction(action)) return;
          updateAnimeThemeMapping(theme, payload);
        } catch (error) {
          if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
          message.classList.add("error");
          message.textContent = error.message;
          unlink.disabled = false;
          save.disabled = false;
        }
      });
      actions.append(unlink);
    }
    form.append(field, actions, message);
    details.append(summary, form);
    return details;
  }

  function createAnimeProposalReview(theme: JsonObject, mapping: JsonObject | undefined) {
    const proposals = (theme.proposals || mapping?.proposals || []) as JsonObject[];
    const pending = proposals.filter((proposal) => (
      !proposal.status
      || ["pending", "submitted", "review"].includes(String(proposal.status).toLowerCase())
    ));
    if (!pending.length) return null;
    const details = document.createElement("details");
    details.className = "anime-mapping-proposals";
    const summary = document.createElement("summary");
    summary.textContent = `${pending.length} user ${pending.length === 1 ? "suggestion" : "suggestions"}`;
    details.append(summary);
    pending.forEach((proposal) => {
      const row = document.createElement("div");
      row.className = "anime-mapping-proposal";
      const copy = document.createElement("div");
      const id = proposalReleaseGroupId(proposal);
      const title = document.createElement("strong");
      title.textContent = String(
        proposal.releaseGroupTitle
        || proposal.release_group_title
        || proposal.releaseGroup?.releaseGroupTitle
        || proposal.releaseGroup?.title
        || id
        || "Suggested release group",
      );
      const submittedBy = document.createElement("span");
      submittedBy.textContent = String(
        proposal.username
        || proposal.submittedBy?.username
        || proposal.submittedBy?.displayName
        || proposal.requester?.username
        || proposal.user?.username
        || "Melodarr user",
      );
      copy.append(title, submittedBy);
      const actions = document.createElement("div");
      actions.className = "anime-mapping-proposal-actions";
      if (id || proposal.musicBrainzUrl) {
        const musicBrainz = document.createElement("a");
        musicBrainz.href = String(
          proposal.musicBrainzUrl
          || `https://musicbrainz.org/release-group/${encodeURIComponent(id)}`,
        );
        musicBrainz.target = "_blank";
        musicBrainz.rel = "noreferrer";
        musicBrainz.textContent = "MusicBrainz";
        actions.append(musicBrainz);
      }
      const approve = document.createElement("button");
      approve.type = "button";
      approve.textContent = "Approve";
      const reject = document.createElement("button");
      reject.type = "button";
      reject.className = "anime-mapping-unlink";
      reject.textContent = "Reject";
      const proposalEndpoint = `/api/anime/${encodeURIComponent(String(currentDetail?.id || ""))}`
        + `/themes/${encodeURIComponent(String(theme.id))}`
        + `/mapping-proposals/${encodeURIComponent(String(proposal.id || ""))}`;
      const finish = async (approved: boolean) => {
        approve.disabled = true;
        reject.disabled = true;
        const action = captureDetailActionContext();
        try {
          const payload = approved
            ? await postJson(`${proposalEndpoint}/approve`, {}, detailSessionAbort.signal)
            : await api(proposalEndpoint, { method: "DELETE", signal: detailSessionAbort.signal });
          if (!isCurrentDetailAction(action)) return;
          if (payload.proposals === undefined) {
            theme.proposals = proposals.filter((candidate) => candidate !== proposal);
          }
          updateAnimeThemeMapping(theme, payload);
        } catch (error) {
          if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
          approve.disabled = false;
          reject.disabled = false;
          showToast(error.message, true);
        }
      };
      approve.addEventListener("click", () => finish(true));
      reject.addEventListener("click", () => finish(false));
      actions.append(approve, reject);
      row.append(copy, actions);
      details.append(row);
    });
    return details;
  }

  function createAnimeMapping(theme: JsonObject, unavailable = false, manageMappings = false) {
    const mapping = theme.mapping as JsonObject | undefined;
    const state = animeMappingState(mapping, unavailable);
    const container = document.createElement("div");
    container.className = `anime-theme-mapping anime-mapping-${state}`;
    const status = document.createElement("span");
    status.className = "anime-mapping-status";
    status.setAttribute("role", "status");
    status.textContent = mapping?.reason === "artist-recording-catalog-incomplete"
      ? "Catalog scan pending"
      : state === "resolved"
      ? "Matched"
      : state === "ambiguous"
        ? "Choose a release"
        : state === "unmatched"
          ? "No MusicBrainz match"
          : state === "failed"
            ? "Matching failed"
            : state === "unavailable" ? "Not mapped yet" : "Matching with MusicBrainz…";
    const summary = document.createElement("div");
    summary.className = "anime-mapping-summary";
    const provenance = document.createElement("span");
    provenance.className = "anime-mapping-provenance";
    provenance.textContent = animeMappingProvenance(mapping, state);
    summary.append(status, provenance);
    container.append(summary);

    if (mapping?.recordingId) {
      const recording = document.createElement("a");
      recording.className = "anime-recording-link";
      recording.href = `https://musicbrainz.org/recording/${encodeURIComponent(mapping.recordingId)}`;
      recording.target = "_blank";
      recording.rel = "noreferrer";
      recording.textContent = mapping.recordingTitle
        ? `Recording: ${mapping.recordingTitle}`
        : "Open MusicBrainz recording";
      container.append(recording);
    }

    const directGroups = (mapping?.releaseGroups || mapping?.candidates || []) as JsonObject[];
    const recordingGroups = (mapping?.recordingCandidates || [])
      .flatMap((candidate: JsonObject) => candidate.releaseGroups || []) as JsonObject[];
    const groups = [...directGroups, ...recordingGroups].filter(
      (group, index, all) => group?.id && all.findIndex((candidate) => candidate?.id === group.id) === index,
    );
    const automaticMatchMethod = String(mapping?.matchMethod || "");
    const canConfirmCandidate = currentUser?.role === "admin"
      && manageMappings
      && (state === "ambiguous" || (state === "resolved"
        && ["recording-search", "artist-discography-title"].includes(automaticMatchMethod)
        && (automaticMatchMethod !== "recording-search" || Boolean(mapping?.recordingId))))
      && groups.length > 0
      && !mapping?.mappingSource;
    const confirmAutomaticMatch = async (
      releaseGroupId: string,
      button: HTMLButtonElement,
      failureLabel: string,
    ) => {
      button.disabled = true;
      button.textContent = "Confirming…";
      const action = captureDetailActionContext();
      const endpoint = `/api/anime/${encodeURIComponent(String(currentDetail?.id || ""))}`
        + `/themes/${encodeURIComponent(String(theme.id))}/mapping`;
      try {
        const payload = await api(endpoint, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            confirmAutomatic: true,
            releaseGroup: releaseGroupId,
          }),
          signal: detailSessionAbort.signal,
        });
        if (!isCurrentDetailAction(action)) return;
        updateAnimeThemeMapping(theme, payload);
      } catch (error) {
        if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
        button.disabled = false;
        button.textContent = failureLabel;
        showToast(error.message, true);
      }
    };
    let recommendedId = "";
    if (groups.length) {
      const candidateDetails = document.createElement("details");
      candidateDetails.className = "anime-mapping-candidates";
      candidateDetails.open = true;
      const candidateSummary = document.createElement("summary");
      candidateSummary.textContent = `${groups.length} release ${groups.length === 1 ? "option" : "options"}`;
      const candidates = document.createElement("div");
      candidates.className = "anime-release-candidates";
      const preferredIds = [
        mapping?.recommendedReleaseGroupId,
        mapping?.recommended?.id,
        mapping?.preferredReleaseGroupId,
        groups.find(group => group.preferred)?.id,
      ].filter(Boolean).map(String);
      recommendedId = preferredIds.find(id => groups.some(group => String(group.id) === id))
        || String(groups[0].id);
      // Keep the recommendation visible even when alternatives are collapsed.
      const recommendedIndex = groups.findIndex(group => String(group.id) === recommendedId);
      if (recommendedIndex > 0) groups.unshift(...groups.splice(recommendedIndex, 1));
      const renderCandidateLimit = (showAll: boolean) => {
        const visible = showAll ? groups : groups.slice(0, 3);
        candidates.replaceChildren(...visible.map((group) => createAnimeReleaseCandidate(
          group,
          theme,
          Boolean(recommendedId) && String(group.id) === recommendedId,
          canConfirmCandidate
            ? (button) => confirmAutomaticMatch(String(group.id), button, "Confirm this release")
            : undefined,
        )));
        if (groups.length > 3) {
          const toggle = document.createElement("button");
          toggle.className = "secondary-action anime-candidates-toggle";
          toggle.type = "button";
          toggle.textContent = showAll ? "Show fewer" : `Show all ${groups.length}`;
          toggle.addEventListener("click", () => {
            renderCandidateLimit(!showAll);
            if (showAll) {
              window.requestAnimationFrame(() => {
                const scrollTarget = candidateDetails.closest<HTMLElement>(".anime-theme-card")
                  || candidateDetails;
                const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
                scrollTarget.scrollIntoView({
                  behavior: reduceMotion ? "auto" : "smooth",
                  block: "start",
                });
              });
            }
          });
          candidates.append(toggle);
        }
      };
      renderCandidateLimit(false);
      candidateDetails.append(candidateSummary, candidates);
      container.append(candidateDetails);
    }
    const proposalReview = currentUser?.role === "admin" && manageMappings
      ? createAnimeProposalReview(theme, mapping)
      : null;
    if (proposalReview) container.append(proposalReview);
    const editor = createAnimeMappingEditor(theme, mapping, manageMappings);
    if (editor) container.append(editor);
    return container;
  }

  function createAnimeThemeCard(
    theme: JsonObject,
    unavailable = false,
    manageMappings = false,
  ) {
    const card = document.createElement("article");
    card.className = "anime-theme-card";
    if (theme.id !== undefined && theme.id !== null && String(theme.id)) {
      card.id = `theme-${theme.id}`;
      card.dataset.themeId = String(theme.id);
    }
    const heading = document.createElement("div");
    heading.className = "anime-theme-heading";
    const sequence = document.createElement("span");
    sequence.className = "anime-theme-sequence";
    sequence.textContent = animeThemeLabel(theme);
    const title = document.createElement("h3");
    title.textContent = String(theme.song?.title || "Untitled theme");
    const artists = document.createElement("p");
    artists.className = "anime-theme-artists";
    (theme.song?.artists || []).forEach((artist: JsonObject | string) => {
      const name = typeof artist === "string" ? artist : String(artist.name || "");
      if (!name) return;
      if (artists.childNodes.length) artists.append(", ");
      const mbid = typeof artist === "string" ? "" : theme.mapping?.artistLinks?.[String(artist.id)];
      if (mbid) {
        const link = document.createElement("a");
        link.className = "artist-detail-link";
        link.href = detailPath("artist", String(mbid));
        link.textContent = name;
        interceptInternalLink(link, () => showDetail("artist", String(mbid)));
        addDetailPrefetch(link, "artist", String(mbid));
        artists.append(link);
      } else {
        artists.append(name);
      }
    });
    if (!artists.childNodes.length) artists.textContent = "Unknown artist";
    heading.append(sequence, title, artists);
    const notes = Array.isArray(theme.notes)
      ? theme.notes.filter(Boolean).join("; ")
      : String(theme.notes || "").trim();
    const facts = [animeEpisodes(theme.episodes), notes].filter(Boolean);
    if (facts.length) {
      const metadata = document.createElement("p");
      metadata.className = "anime-theme-facts";
      metadata.textContent = facts.join(" · ");
      heading.append(metadata);
    }
    card.append(heading, createAnimeMapping(theme, unavailable, manageMappings));
    return card;
  }

  function animeHashThemeId() {
    const encoded = window.location.hash.match(/^#theme-(.+)$/)?.[1];
    if (!encoded) return "";
    try {
      return decodeURIComponent(encoded);
    } catch {
      // A hand-edited malformed fragment should not prevent the anime page
      // from rendering; it simply cannot target a particular theme.
      return "";
    }
  }

  function animeResourceEntries(resources: unknown) {
    if (Array.isArray(resources)) return resources as JsonObject[];
    if (!resources || typeof resources !== "object") return [];
    return Object.entries(resources as JsonObject).map(([name, value]) => (
      typeof value === "string" ? { name, url: value } : { name, ...value }
    ));
  }

  function safeAnimeResourceUrl(resource: JsonObject) {
    const value = String(resource.url || resource.link || "");
    try {
      const url = new URL(value);
      const hostname = url.hostname.toLowerCase();
      const isMyAnimeList = hostname === "myanimelist.net"
        || hostname.endsWith(".myanimelist.net");
      return url.protocol === "https:" && isMyAnimeList
        ? url.href
        : "";
    } catch {
      return "";
    }
  }

  function animeSeriesEntries(series: unknown) {
    const entries = Array.isArray(series) ? series : series ? [series] : [];
    return entries.map((entry) => typeof entry === "string" ? { name: entry } : entry)
      .filter((entry) => entry && (entry.name || entry.title));
  }

  function appendAnimeSeriesLinks(container: Element, series: unknown) {
    const entries = animeSeriesEntries(series);
    if (!entries.length) return;
    const seriesCopy = document.createElement("p");
    seriesCopy.className = "anime-series-links";
    seriesCopy.append("Series: ");
    entries.forEach((entry: JsonObject, index: number) => {
      if (index) seriesCopy.append(", ");
      const name = String(entry.name || entry.title);
      const slug = String(entry.slug || "");
      if (!slug) {
        seriesCopy.append(name);
        return;
      }
      const link = document.createElement("a");
      link.href = detailPath("series", slug);
      link.textContent = name;
      interceptInternalLink(link, () => showDetail("series", slug));
      addDetailPrefetch(link, "series", slug);
      seriesCopy.append(link);
    });
    container.append(seriesCopy);
  }

  function animeExternalLinks(data: JsonObject) {
    const links = animeResourceEntries(data.resources)
      .map((resource) => ({ resource, url: safeAnimeResourceUrl(resource) }))
      .filter(({ resource, url }) => (
        url && String(resource.name || resource.site || "").toLowerCase() === "myanimelist"
      ))
      .map(({ url }) => ({ label: "MyAnimeList", url }));
    const slug = String(data.slug || "");
    if (slug) {
      links.push({
        label: "AnimeThemes",
        url: `https://animethemes.moe/anime/${encodeURIComponent(slug)}`,
      });
    }
    return links.filter((link, index, all) => (
      all.findIndex((candidate) => candidate.url === link.url) === index
    ));
  }

  function appendAnimeExternalLinks(container: Element, links: Array<{ label: string; url: string }>) {
    if (!links.length) return;
    const wrapper = document.createElement("div");
    wrapper.className = "anime-resource-links";
    links.forEach(({ label, url }) => {
      const provider = label === "MyAnimeList" ? "myanimelist" : "animethemes";
      wrapper.append(createServiceIconLink(
        url,
        `/icons/${provider}.svg`,
        `Open on ${label}`,
        `service-icon-link anime-resource-icon anime-resource-${provider}`,
      ));
    });
    container.append(wrapper);
  }

  function renderAnimeDetail(data: JsonObject) {
    const results = $("#detail-results");
    results.replaceChildren();
    $("#detail-eyebrow").textContent = "ANIME THEMES";
    $("#detail-title").textContent = String(data.name || "Anime");
    $("#detail-subtitle").textContent = [data.format, data.season, data.year]
      .filter(Boolean)
      .join(" · ");
    if (data.coverArt) loadDetailCover(data.coverArt, `Cover art for ${data.name}`);
    else resetDetailCover();

    const meta = document.createElement("section");
    meta.className = "artist-meta anime-meta";
    const facts = document.createElement("strong");
    facts.textContent = `AnimeThemes ID: ${data.id}`;
    meta.append(facts);
    appendAnimeSeriesLinks(meta, data.series);
    appendAnimeExternalLinks(meta, animeExternalLinks(data));
    results.append(meta);

    const slug = String(data.slug || currentDetail?.id || "");
    let ui = animeDetailUi.get(slug);
    if (!ui) {
      ui = { initialized: false, manageMappings: false, openSections: new Set() };
      animeDetailUi.set(slug, ui);
    }
    if (currentUser?.role === "admin") {
      const controls = document.createElement("div");
      controls.className = "anime-theme-controls";
      const manage = document.createElement("button");
      manage.className = "secondary-action anime-manage-mappings";
      manage.type = "button";
      manage.setAttribute("aria-pressed", String(ui.manageMappings));
      manage.textContent = ui.manageMappings ? "Done managing mappings" : "Manage mappings";
      manage.addEventListener("click", () => {
        ui!.manageMappings = !ui!.manageMappings;
        renderAnimeDetail(data);
      });
      controls.append(manage);
      results.append(controls);
    }

    const grouped: Record<string, Array<{ theme: JsonObject; index: number }>> = {
      opening: [], ending: [], other: [],
    };
    (data.themes || []).forEach((theme: JsonObject, index: number) => {
      grouped[animeThemeKind(theme)].push({ theme, index });
    });
    const sequenceOrder = (first: { theme: JsonObject; index: number }, second: { theme: JsonObject; index: number }) => {
      const firstSequence = Number(first.theme.sequence);
      const secondSequence = Number(second.theme.sequence);
      if (Number.isFinite(firstSequence) && Number.isFinite(secondSequence) && firstSequence !== secondSequence) {
        return firstSequence - secondSequence;
      }
      return first.index - second.index;
    };
    const sectionLabels: Record<string, string> = {
      opening: "Openings", ending: "Endings", other: "Other themes",
    };
    const orderedSections = Object.entries(grouped)
      .filter(([, themes]) => themes.length);
    const hashThemeId = animeHashThemeId();
    const hashSection = hashThemeId
      ? orderedSections.find(([, themes]) => themes.some(({ theme }) => String(theme.id) === hashThemeId))?.[0]
      : undefined;
    if (!ui.initialized) {
      const defaultSection = hashSection || orderedSections[0]?.[0];
      if (defaultSection) ui.openSections.add(defaultSection);
      ui.initialized = true;
    } else if (hashSection) {
      ui.openSections.add(hashSection);
    }

    const layout = document.createElement("div");
    layout.className = "discography-layout anime-theme-layout";
    const index = document.createElement("nav");
    index.className = "discography-nav anime-theme-nav";
    index.setAttribute("aria-label", "Anime theme sections");
    const content = document.createElement("div");
    content.className = "discography-content anime-theme-content";

    orderedSections.forEach(([kind, themes]) => {
      if (!themes.length) return;
      themes.sort(sequenceOrder);
      const section = document.createElement("details");
      section.id = `anime-theme-${kind}`;
      section.className = "discography-section anime-theme-section";
      section.open = ui!.openSections.has(kind);
      const summary = document.createElement("summary");
      summary.textContent = `${sectionLabels[kind]} (${themes.length})`;
      section.append(summary);
      let rendered = false;
      const renderSection = () => {
        if (!section.open) {
          rendered = false;
          section.replaceChildren(summary);
          return;
        }
        if (!rendered) {
          section.replaceChildren(summary, ...themes.map(({ theme }) => createAnimeThemeCard(
            theme,
            Boolean(theme.resolutionUnavailable || data.resolutionUnavailable),
            ui!.manageMappings,
          )));
          rendered = true;
        }
        observeAnimeThemeCards();
      };
      section.addEventListener("toggle", () => {
        if (section.open) ui!.openSections.add(kind);
        else ui!.openSections.delete(kind);
        renderSection();
      });
      renderSection();
      content.append(section);

      const link = document.createElement("a");
      link.href = `#${section.id}`;
      link.textContent = sectionLabels[kind];
      link.addEventListener("click", (event) => {
        if (!isPlainPrimaryClick(event)) return;
        event.preventDefault();
        section.open = true;
        section.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      index.append(link);
    });
    if (orderedSections.length) {
      layout.append(index, content);
      results.append(layout);
    }
    if (!(data.themes || []).length) {
      const empty = document.createElement("p");
      empty.className = "message";
      empty.textContent = "No opening or ending themes are listed for this anime yet.";
      results.append(empty);
    }
    observeAnimeThemeCards();
    if (hashThemeId) {
      window.requestAnimationFrame(() => {
        const target = document.getElementById(`theme-${hashThemeId}`);
        target?.scrollIntoView({ block: "start" });
      });
    }
  }

  function renderAnimeSeriesDetail(data: JsonObject) {
    const results = $("#detail-results");
    results.replaceChildren();
    resetDetailCover();
    $("#detail-eyebrow").textContent = "ANIME SERIES";
    $("#detail-title").textContent = String(data.name || "Anime series");
    const anime = Array.isArray(data.anime) ? data.anime : [];
    $("#detail-subtitle").textContent = `${anime.length} related anime`;

    const meta = document.createElement("section");
    meta.className = "artist-meta anime-meta anime-series-meta";
    const copy = document.createElement("p");
    copy.textContent = "Related productions and their opening and ending catalogs.";
    meta.append(copy);
    const slug = String(data.slug || currentDetail?.id || "");
    if (slug) {
      appendAnimeExternalLinks(meta, [{
        label: "AnimeThemes",
        url: `https://animethemes.moe/series/${encodeURIComponent(slug)}`,
      }]);
    }
    results.append(meta);

    if (!anime.length) {
      const empty = document.createElement("p");
      empty.className = "message";
      empty.textContent = "No related anime are listed for this series yet.";
      results.append(empty);
      return;
    }

    const grid = document.createElement("section");
    grid.className = "anime-series-grid";
    anime.forEach((entry: JsonObject) => {
      const animeSlug = String(entry.slug || "");
      if (!animeSlug) return;
      const name = String(entry.name || "Anime");
      const link = document.createElement("a");
      link.className = "anime-series-card";
      link.href = detailPath("anime", animeSlug);
      interceptInternalLink(link, () => showDetail("anime", animeSlug));
      addDetailPrefetch(link, "anime", animeSlug);

      const artwork = document.createElement("div");
      artwork.className = "anime-series-artwork";
      const fallback = document.createElement("div");
      fallback.className = "anime-series-artwork-fallback";
      fallback.textContent = name.slice(0, 1).toUpperCase();
      if (entry.coverArt) {
        const image = document.createElement("img");
        image.alt = `Cover art for ${name}`;
        image.decoding = "async";
        loadArtworkWhenNear(image, String(entry.coverArt), fallback);
        artwork.append(image);
      } else {
        artwork.append(fallback);
      }

      const info = document.createElement("div");
      info.className = "anime-series-card-info";
      const heading = document.createElement("h2");
      heading.textContent = name;
      const metadata = document.createElement("p");
      metadata.textContent = [entry.format, entry.season, entry.year]
        .filter(Boolean)
        .join(" · ");
      const themeCount = Number(entry.themeCount || 0);
      const themes = document.createElement("span");
      themes.textContent = `${themeCount} ${themeCount === 1 ? "theme" : "themes"}`;
      info.append(heading, metadata, themes);
      link.append(artwork, info);
      grid.append(link);
    });
    results.append(grid);
  }

  function animeAssociationLabel(association: JsonObject) {
    if (association.themeLabel) return String(association.themeLabel);
    const kind = String(association.themeType || "").toLowerCase();
    const prefix = kind === "op" || kind.startsWith("open")
      ? "Opening"
      : kind === "ed" || kind.startsWith("end") ? "Ending" : "Theme";
    return association.sequence === undefined || association.sequence === null
      ? prefix
      : `${prefix} ${association.sequence}`;
  }

  function animeAssociationPath(association: JsonObject) {
    const slug = String(association.animeSlug || "");
    const suppliedPath = String(association.animePath || "").split("#", 1)[0];
    const base = suppliedPath.startsWith("/anime/")
      ? suppliedPath
      : slug ? detailPath("anime", slug) : "";
    const themeId = String(association.themeId || "");
    return base && themeId ? `${base}#theme-${encodeURIComponent(themeId)}` : base;
  }

  function releaseAnimeRequestContext(data: JsonObject) {
    const associations = (data.animeThemes || []) as JsonObject[];
    const association = associations
      .map((entry, providerIndex) => ({
        entry,
        providerIndex,
        specificity: [
          entry.animeSlug,
          entry.animeName,
          entry.themeId,
          entry.themeLabel,
          entry.songId,
          entry.songTitle,
        ].filter(Boolean).length,
      }))
      .sort((first, second) => (
        second.specificity - first.specificity
        || first.providerIndex - second.providerIndex
      ))[0]?.entry;
    if (!association?.animeSlug || !association?.animeName || !association?.themeId) {
      return undefined;
    }
    return {
      animeSlug: String(association.animeSlug),
      animeName: String(association.animeName),
      themeId: String(association.themeId),
      themeLabel: animeAssociationLabel(association),
      songId: String(association.songId || ""),
      songTitle: String(association.songTitle || ""),
    };
  }

  function createArtistAnimeActionCard(association: JsonObject, link: HTMLAnchorElement) {
    const card = document.createElement("article");
    card.className = "artist-anime-action-card artist-card";
    // Keep the navigation anchor and request action as separate controls.
    link.querySelector(".release-anime-theme-arrow")?.remove();
    const actions = document.createElement("div");
    actions.className = "artist-anime-actions";
    const groups = association.releaseGroups as JsonObject[];
    let selected = groups.find(group => group.fullyAvailableInLidarr)
      || groups.find(group => group.preferred)
      || (groups.length === 1 ? groups[0] : undefined);
    const button = document.createElement("button");
    button.className = "request release-group-request";
    button.type = "button";
    function updateAction() {
      card.dataset.releaseGroupId = selected ? String(selected.id) : "";
      button.disabled = !selected || Boolean(selected.fullyAvailableInLidarr)
        || Boolean(selected.availabilityPending)
        || ["queued", "downloading"].includes(String(selected.requestStatus || ""));
      button.textContent = !selected ? "Choose release"
        : selected.fullyAvailableInLidarr ? "Available"
        : ["queued", "downloading"].includes(String(selected.requestStatus || "")) ? requestStatusLabel(selected)
        : selected.availabilityPending ? "Requested"
        : selected.availableInLidarr ? "Search missing" : "Request";
    }
    if (groups.length > 1) {
      const select = document.createElement("select");
      select.setAttribute("aria-label", `Release for ${association.songTitle}`);
      select.append(new Option("Choose release…", ""));
      groups.forEach(group => select.append(new Option(
        `${group.title || group.id}${group.preferred ? " (preferred)" : ""}`, String(group.id),
      )));
      select.value = selected ? String(selected.id) : "";
      select.addEventListener("change", () => {
        selected = groups.find(group => String(group.id) === select.value);
        updateAction();
      });
      actions.append(select);
    }
    button.addEventListener("click", () => {
      if (!selected) return;
      void requestReleaseGroup({ id: String(selected.id), button, animeContext: {
        animeSlug: association.animeSlug, animeName: association.animeName,
        themeId: String(association.themeId), themeLabel: association.themeLabel,
        songId: String(association.songId || ""), songTitle: association.songTitle,
      } });
    });
    updateAction();
    actions.append(button);
    card.append(link, actions);
    return card;
  }

  function createReleaseAnimeThemes(associations: JsonObject[], songFirst = false, artistData?: JsonObject) {
    const section = document.createElement("section");
    section.className = "release-anime-themes";
    const heading = document.createElement("h2");
    heading.textContent = "Featured in anime";
    const list = document.createElement("div");
    list.className = "release-anime-theme-list";
    associations.forEach((association) => {
      const path = animeAssociationPath(association);
      if (!path) return;
      const link = document.createElement("a");
      link.className = "release-anime-theme-link";
      link.href = path;
      const copy = document.createElement("span");
      const anime = document.createElement("strong");
      anime.textContent = String(songFirst ? association.songTitle || "Untitled song" : association.animeName || "Anime");
      const theme = document.createElement("span");
      theme.textContent = [animeAssociationLabel(association), songFirst ? association.animeName : association.songTitle]
        .filter(Boolean)
        .join(" · ");
      copy.append(anime, theme);
      if (songFirst) {
        const season = String(association.season || "").trim();
        const premiere = [
          season ? season.charAt(0).toUpperCase() + season.slice(1).toLowerCase() : "",
          association.year,
        ].filter(Boolean).join(" ");
        if (premiere) {
          const date = document.createElement("span");
          date.className = "anime-premiere";
          date.textContent = premiere;
          copy.insertBefore(date, theme);
        }
      }
      const arrow = document.createElement("span");
      arrow.className = "release-anime-theme-arrow";
      arrow.setAttribute("aria-hidden", "true");
      arrow.textContent = "→";
      link.append(copy, arrow);
      const slug = String(association.animeSlug || "");
      if (slug) {
        link.addEventListener("click", (event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          showDetail("anime", slug, true, false);
          window.history.pushState(
            detailNavigationState("anime", slug),
            "",
            path,
          );
        });
      }
      if (artistData && (association.releaseGroups || []).length) {
        list.append(createArtistAnimeActionCard(association, link));
      } else {
        list.append(link);
      }
    });
    section.append(heading, list);
    return section;
  }

  function stopAnimeResolution() {
    if (animeResolutionWatcher?.timer) clearTimeout(animeResolutionWatcher.timer);
    animeResolutionWatcher?.observer?.disconnect();
    animeResolutionWatcher = undefined;
  }

  function applyAnimeResolution(watcher: AnimeResolutionWatcher, payload: JsonObject) {
    const mappings = payload.mappings || {};
    let changed = false;
    (watcher.data.themes || []).forEach((theme: JsonObject) => {
      const mapping = mappings[String(theme.id)];
      if (!mapping) return;
      if (JSON.stringify(theme.mapping) !== JSON.stringify(mapping)) {
        theme.mapping = mapping;
        theme.resolutionUnavailable = false;
        changed = true;
      }
    });
    if (changed && currentDetail?.kind === "anime" && currentDetail.id === watcher.slug) {
      watcher.data.resolutionUnavailable = false;
      renderAnimeDetail(watcher.data);
    }
    const status = String(payload.status || "").toLowerCase();
    // Progressive responses describe every theme, so the aggregate status can
    // remain "pending" simply because a collapsed section has not been
    // requested yet. When the backend supplies its explicit queue flag, use it
    // as the authority and avoid polling for those intentionally deferred rows.
    if (payload.polling !== undefined) return payload.polling === true;
    if (["pending", "queued", "running", "resolving"].includes(status)) return true;
    return false;
  }

  function markAnimeResolutionUnavailable(watcher: AnimeResolutionWatcher) {
    (watcher.data.themes || []).forEach((theme: JsonObject) => {
      if (
        watcher.requestedThemeIds.has(String(theme.id))
        && animeMappingState(theme.mapping) === "pending"
      ) {
        theme.resolutionUnavailable = true;
      }
    });
    if (currentDetail?.kind === "anime" && currentDetail.id === watcher.slug) {
      renderAnimeDetail(watcher.data);
    }
  }

  function scheduleAnimeResolutionPoll(watcher: AnimeResolutionWatcher, delay = 1_000) {
    if (
      animeResolutionWatcher !== watcher
      || watcher.generation !== detailSessionGeneration
      || watcher.timer
    ) return;
    watcher.timer = setTimeout(() => {
      watcher.timer = undefined;
      pollAnimeResolution(watcher);
    }, delay);
  }

  async function pollAnimeResolution(watcher: AnimeResolutionWatcher) {
    if (
      animeResolutionWatcher !== watcher
      || watcher.generation !== detailSessionGeneration
    ) return;
    watcher.attempts += 1;
    try {
      const payload = await getJson(
        `/api/anime/${encodeURIComponent(watcher.slug)}/resolution`,
        30_000,
        detailSessionAbort.signal,
      );
      if (
        animeResolutionWatcher !== watcher
        || watcher.generation !== detailSessionGeneration
      ) return;
      const polling = applyAnimeResolution(watcher, payload);
      if (polling && watcher.attempts < watcher.maxAttempts) {
        scheduleAnimeResolutionPoll(watcher, 2_000);
      } else if (polling) {
        markAnimeResolutionUnavailable(watcher);
      }
    } catch {
      if (
        animeResolutionWatcher === watcher
        && watcher.generation === detailSessionGeneration
      ) markAnimeResolutionUnavailable(watcher);
    }
  }

  function requestAnimeThemeResolution(watcher: AnimeResolutionWatcher, themeId: string) {
    if (
      animeResolutionWatcher !== watcher
      || watcher.generation !== detailSessionGeneration
      || watcher.requestedThemeIds.has(themeId)
    ) return;
    watcher.requestedThemeIds.add(themeId);
    const theme = (watcher.data.themes || [])
      .find((candidate: JsonObject) => String(candidate.id) === themeId);
    if (theme) theme.resolutionUnavailable = false;
    watcher.attempts = 0;
    postJson(`/api/anime/${encodeURIComponent(watcher.slug)}/resolve`, {
      themeIds: [themeId],
    }, detailSessionAbort.signal)
      .then((payload) => {
        if (
          animeResolutionWatcher !== watcher
          || watcher.generation !== detailSessionGeneration
        ) return;
        const polling = applyAnimeResolution(watcher, payload);
        if (polling) scheduleAnimeResolutionPoll(watcher);
      })
      .catch(() => {
        if (
          animeResolutionWatcher !== watcher
          || watcher.generation !== detailSessionGeneration
        ) return;
        if (theme) theme.resolutionUnavailable = true;
        renderAnimeDetail(watcher.data);
      });
  }

  function observeAnimeThemeCards() {
    const watcher = animeResolutionWatcher;
    if (!watcher || currentDetail?.kind !== "anime" || currentDetail.id !== watcher.slug) return;
    watcher.observer?.disconnect();
    const cards = [...document.querySelectorAll<HTMLElement>(".anime-theme-card[data-theme-id]")]
      .filter((card) => !watcher.requestedThemeIds.has(String(card.dataset.themeId || "")));
    if (!("IntersectionObserver" in window)) {
      cards.forEach((card) => requestAnimeThemeResolution(
        watcher,
        String(card.dataset.themeId || ""),
      ));
      return;
    }
    watcher.observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        watcher.observer?.unobserve(entry.target);
        const themeId = String((entry.target as HTMLElement).dataset.themeId || "");
        if (themeId) requestAnimeThemeResolution(watcher, themeId);
      });
    }, { rootMargin: "350px 0px" });
    cards.forEach((card) => watcher.observer?.observe(card));
  }

  function startAnimeResolution(data: JsonObject) {
    stopAnimeResolution();
    const slug = String(data.slug || currentDetail?.id || "");
    if (!slug || !(data.themes || []).length) return;
    const themeCount = (data.themes || []).length;
    const watcher: AnimeResolutionWatcher = {
      slug,
      data,
      attempts: 0,
      // MusicBrainz is intentionally rate-limited. Larger anime catalogs need
      // a longer polling window so their background mappings can finish.
      maxAttempts: Math.max(30, Math.min(300, themeCount * 4)),
      generation: detailSessionGeneration,
      requestedThemeIds: new Set(
        (data.themes || [])
          .filter((theme: JsonObject) => (
            theme.mapping && animeMappingState(theme.mapping) !== "pending"
          ))
          .map((theme: JsonObject) => String(theme.id)),
      ),
    };
    animeResolutionWatcher = watcher;
    observeAnimeThemeCards();
  }

  function renderDetail(kind: DetailKind, data: JsonObject) {
    const results = $("#detail-results");
    currentDetailData = data;
    results.replaceChildren();
    $("#detail-message").textContent = "";

    if (kind === "anime") {
      renderAnimeDetail(data);
      startAnimeResolution(data);
      startDetailAvailability("anime", data);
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
      if (facts) meta.append(document.createElement("br"), `Artist information: ${facts}`);
      results.append(meta);
      const requestButton = document.createElement("button");
      requestButton.className = "request-artist detail-availability-action";
      if (data.availableInLidarr) {
        requestButton.textContent = "In Lidarr";
        requestButton.disabled = true;
        requestButton.title = "This artist is already in Lidarr";
      } else {
        requestButton.textContent = "Add artist to Lidarr";
        requestButton.addEventListener("click", () => openRequestDialog(data));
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
          : "Refreshing the complete discography from MusicBrainz…";
        const action = captureDetailActionContext();
        try {
          const refreshed = await postJson(
            `/api/music/artist/${encodeURIComponent(data.id)}/refresh`,
            {},
            detailSessionAbort.signal,
          );
          if (!storeSettledDetail(`artist:${data.id}`, refreshed, false, action.sessionGeneration)) return;
          if (!isCurrentDetailAction(action)) return;
          if (currentDetail?.kind === "artist" && currentDetail?.id === data.id) {
            renderDetail("artist", refreshed);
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
      startDetailAvailability("artist", data);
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
      if (data.artistId) {
        const artistLink = document.createElement("a");
        artistLink.className = "artist-detail-link";
        artistLink.href = detailPath("artist", data.artistId);
        artistLink.textContent = data.artist;
        interceptInternalLink(artistLink, () => showDetail("artist", data.artistId));
        subtitle.append(artistLink);
      } else {
        subtitle.append(data.artist || "");
      }
      [data.type, data.date].filter(Boolean).forEach((value) => subtitle.append(` · ${value}`));
      const meta = createMeta("release-group", data);
      addMuteButton(requiredDescendant<HTMLElement>(meta, ".external-icons"), "release-group", String(data.id));
      results.append(meta);
      const animeThemes = (data.animeThemes || []) as JsonObject[];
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
          : "Request release group";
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
      data.releases.forEach((release: JsonObject) => {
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
      startDetailAvailability("release-group", data);
      return;
    }

    $("#detail-eyebrow").textContent = "RELEASE TRACKLIST";
    $("#detail-title").textContent = data.title;
    $("#detail-subtitle").textContent = [data.artist, data.date, data.country].filter(Boolean).join(" · ");
    data.tracks.forEach((track: JsonObject) => {
      const title = String(track.title || "Untitled");
      const romanizedTitle = String(track.romanizedTitle || "").trim();
      const displayTitle = romanizedTitle ? `${title} (${romanizedTitle})` : title;
      results.append(createCard(`${track.number}. ${displayTitle}`, track.artist || ""));
    });
  }

  const searchTypeCopy = {
    artist: { placeholder: "Search artists…", noun: "artist" },
    album: { placeholder: "Search albums…", noun: "album" },
    track: { placeholder: "Search tracks…", noun: "match" },
    anime: { placeholder: "Search anime titles…", noun: "anime title" },
  } as const;

  function copyForSearchType(type: string) {
    return searchTypeCopy[type as keyof typeof searchTypeCopy] || searchTypeCopy.artist;
  }

  const searchType = $<HTMLSelectElement>("#search-type");
  const searchInput = $<HTMLInputElement>("#search-input");
  const searchSubmit = $<HTMLButtonElement>("#search-submit");
  const searchMusicBrainz = $<HTMLButtonElement>("#search-musicbrainz");
  let activeSearchType = searchType.value;
  let searchTypePointerActive = false;

  function updateSearchSubmitState() {
    searchSubmit.disabled = searchInput.value.trim().length < 2;
  }

  function applySearchMode(type: string) {
    searchInput.placeholder = copyForSearchType(type).placeholder;
    searchInput.setAttribute(
      "aria-label",
      type === "anime" ? "Search anime titles" : `Search ${type}s`,
    );
    searchInput.removeAttribute("maxlength");
    searchSubmit.textContent = "Search";
    updateSearchSubmitState();
  }

  applySearchMode(activeSearchType);

  const searchResultPageSize = 25;

  function searchResultMessage(type: string, shown: number, total = shown) {
    if (shown < total) return `Showing ${shown} of ${total} matches`;
    const noun = copyForSearchType(type).noun;
    const suffix = total === 1 ? "" : type === "track" ? "es" : "s";
    return `${total} ${noun}${suffix} found`;
  }

  function appendSearchResult(
    container: HTMLElement,
    result: JsonObject,
    type: string,
  ) {
    const matchedTrack = type === "track" ? String(result.matchedTrack || "").trim() : "";
    const releaseTitle = releaseGroupDisplayTitle(result);
    const sameTitle = matchedTrack.toLowerCase() === String(result.name || "").trim().toLowerCase();
    const description = type === "anime"
      ? [result.format, result.season, result.year].filter(Boolean).join(" · ")
      : type === "artist"
      ? [result.type, result.country, result.disambiguation].filter(Boolean).join(" · ")
      : [
        (matchedTrack && result.matchedTrackArtist) || result.artist,
        matchedTrack && !sameTitle ? releaseTitle : "",
        result.type,
        ...(result.secondaryTypes || []),
        result.date,
        result.disambiguation,
      ].filter(Boolean).join(" · ");
    if (type === "anime") {
      container.append(createCard(
        String(result.name || "Anime"),
        description,
        () => showDetail("anime", String(result.slug || result.id)),
        result.coverArt,
        "anime",
        String(result.slug || result.id),
      ));
      return;
    }
    if (type === "artist") {
      container.append(result.plex
        ? createPlexArtistCard(result, description, result.plex)
        : createSearchArtistCard(result, description));
      return;
    }
    const title = matchedTrack && !sameTitle ? matchedTrack : releaseTitle;
    const card = createCard(
      title,
      description,
      () => showDetail("release-group", result.id),
      result.coverArt,
      "release-group",
      result.id,
    );
    if (matchedTrack && description) {
      card.querySelector(".card-open")?.setAttribute("aria-label", `${title} · ${description}`);
    }
    container.append(card);
  }

  function animeSearchResultsByFormat(results: JsonObject[]) {
    const formatPriority = (format: unknown) => {
      const normalized = String(format || "").trim().toLowerCase();
      if (normalized === "tv" || normalized.startsWith("tv ")) return 0;
      if (normalized === "movie" || normalized.includes("film")) return 1;
      if (normalized === "ova") return 2;
      if (normalized === "ona") return 3;
      if (normalized === "special") return 4;
      return 5;
    };
    return results
      .map((result, providerIndex) => ({ result, providerIndex }))
      .sort((first, second) => (
        formatPriority(first.result.format) - formatPriority(second.result.format)
        || first.providerIndex - second.providerIndex
      ))
      .map(({ result }) => result);
  }

  searchType.addEventListener("pointerdown", () => {
    searchTypePointerActive = true;
  });
  searchType.addEventListener("keydown", () => {
    searchTypePointerActive = false;
  });
  searchType.addEventListener("blur", () => {
    searchTypePointerActive = false;
  });

  searchType.addEventListener("change", (event) => {
    const type = (event.target as HTMLSelectElement).value;
    activeSearchType = type;
    searchRequestVersion += 1;
    searchAbort?.abort();
    searchAbort = undefined;
    clearTimeout(searchDebounce);
    searchMusicBrainz.hidden = true;
    applySearchMode(type);
    if (searchInput.value.trim().length >= 2) {
      runSearch();
    }
    if (searchTypePointerActive) searchType.blur();
  });

  async function runSearch(forceMusicBrainz = false) {
    const requestVersion = ++searchRequestVersion;
    searchAbort?.abort();
    const query = searchInput.value.trim();
    const type = searchType.value;
    const canSearchMusicBrainz = type === "album" || type === "track";
    const results = $("#results");
    results.setAttribute("aria-label", "Search results");

    if (query.length < 2) {
      searchAbort = undefined;
      $("#search-form").classList.remove("searching");
      results.replaceChildren();
      $("#search-message").textContent = "";
      searchMusicBrainz.hidden = true;
      return;
    }

    const controller = new AbortController();
    searchAbort = controller;
    const keepLocalResults = forceMusicBrainz && canSearchMusicBrainz && !searchMusicBrainz.hidden;
    searchMusicBrainz.disabled = keepLocalResults;
    if (!keepLocalResults) searchMusicBrainz.hidden = true;
    $("#search-message").textContent = type === "anime"
      ? "Looking through anime themes…"
      : "Looking through MusicBrainz…";
    $("#search-form").classList.add("searching");
    results.setAttribute("aria-busy", "true");
    if (!keepLocalResults) results.replaceChildren(skeletonBlock("skeleton-card", 5));
    try {
      const data = await getJson(
        `/api/search?q=${encodeURIComponent(query)}&type=${type}${forceMusicBrainz && canSearchMusicBrainz ? "&musicbrainz=1" : ""}`,
        30_000,
        controller.signal,
      );
      if (requestVersion !== searchRequestVersion) return;
      results.replaceChildren();
      searchMusicBrainz.hidden = !(canSearchMusicBrainz && data.source === "local");
      if (!searchMusicBrainz.hidden) {
        searchMusicBrainz.textContent = type === "track"
          ? "Search MusicBrainz for more tracks"
          : "Search MusicBrainz for more albums";
      }
      const orderedResults = type === "anime"
        ? animeSearchResultsByFormat(data.results)
        : data.results as JsonObject[];
      let shown = 0;
      const appendNextPage = () => {
        results.querySelector(".search-show-more")?.remove();
        const next = orderedResults.slice(shown, shown + searchResultPageSize);
        next.forEach((result: JsonObject) => appendSearchResult(results, result, type));
        shown += next.length;
        $("#search-message").textContent = orderedResults.length
          ? searchResultMessage(type, shown, orderedResults.length)
          : "We couldn’t find a match. Try a different spelling or search type.";
        if (shown < orderedResults.length) {
          const showMore = document.createElement("button");
          showMore.type = "button";
          showMore.className = "outline search-show-more";
          showMore.textContent = `Show ${Math.min(
            searchResultPageSize,
            orderedResults.length - shown,
          )} more`;
          showMore.addEventListener("click", appendNextPage);
          results.append(showMore);
        }
      };
      appendNextPage();
    } catch (error) {
      if (requestVersion !== searchRequestVersion) return;
      if (!keepLocalResults) results.replaceChildren();
      $("#search-message").textContent = error.name === "AbortError"
        ? `${type === "anime" ? "Anime theme search" : "MusicBrainz"} is taking a little longer than usual. Please try again in a moment.`
        : `We couldn’t finish that search. ${error.message}`;
    } finally {
      if (requestVersion === searchRequestVersion) {
        searchAbort = undefined;
        searchMusicBrainz.disabled = false;
        $("#search-form").classList.remove("searching");
        results.removeAttribute("aria-busy");
      }
    }
  }

  // MusicBrainz requests are serialized at roughly one per second upstream, so
  // this waits for a genuine pause in typing rather than firing per keystroke.
  const searchDebounceMilliseconds = 450;
  searchInput.addEventListener("input", () => {
    clearTimeout(searchDebounce);
    searchMusicBrainz.hidden = true;
    updateSearchSubmitState();
    searchDebounce = setTimeout(runSearch, searchDebounceMilliseconds);
  });

  searchMusicBrainz.addEventListener("click", () => runSearch(true));

  $("#search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    clearTimeout(searchDebounce);
    runSearch();
  });

  async function loadRecommendations(button: HTMLButtonElement) {
    const requestVersion = ++recommendationRequestVersion;
    recommendationAbort?.abort();
    clearRecommendationObservers();
    recommendationFeedback.clear();
    const controller = new AbortController();
    recommendationAbort = controller;
    clearTimeout(recommendationPoll);
    clearTimeout(chartPoll);
    const message = $("#recommendations-message");
    const results = $("#recommendation-results");
    button.disabled = true;
    results.setAttribute("aria-busy", "true");
    const placeholder = document.createElement("div");
    placeholder.className = "recommendation-carousel recommendation-loading";
    placeholder.append(skeletonBlock("skeleton-art", 8));
    results.replaceChildren(placeholder);
    message.textContent = "Gathering a few recommendations for you…";
    try {
      const data = await getJson("/api/discover", 30_000, controller.signal);
      if (requestVersion !== recommendationRequestVersion) return;
      results.replaceChildren();
      if (data.tastePreferences) tastePreferencesPanel(data.tastePreferences);
      if (data.pending) {
        if (data.popularChart) results.append(popularAlbumSection(data));
        observeRecommendations();
        message.textContent = "We’re preparing your first picks. They’ll appear here when ready.";
        recommendationPoll = setTimeout(() => loadRecommendations(button), 15_000);
        return;
      }
      recommendationRefreshedAt = Number(data.refreshedAt) || 0;
      if (recommendationWaitingAfter !== undefined || data.feedVersion !== 5) {
        if (data.feedVersion === 5 && recommendationRefreshedAt > (recommendationWaitingAfter ?? 0)) {
          recommendationWaitingAfter = undefined;
        } else {
          recommendationPoll = setTimeout(() => loadRecommendations(button), 15_000);
        }
      }
      const artists = data.artists || [];
      const albums = data.albums || [];
      const singles = albums.filter((album: JsonObject) => /single/i.test(album.type || ""));
      const otherReleases = albums.filter((album: JsonObject) => !/single/i.test(album.type || ""));
      const providerStatus = data.providerStatus || {};
      const unavailableProviders = [];
      if (["partial", "unavailable"].includes(providerStatus.listenbrainz)) unavailableProviders.push("ListenBrainz");
      if (["partial", "unavailable"].includes(providerStatus.lastfm)) unavailableProviders.push("Last.fm");
      if (["partial", "unavailable"].includes(providerStatus.plexHistory)) unavailableProviders.push("Plex history");
      const retryNotice = unavailableProviders.length
        ? ` ${unavailableProviders.join(" and ")} was temporarily unavailable; available results are shown and a retry is scheduled.`
        : "";
      message.textContent = `Last refreshed ${new Date(data.refreshedAt * 1000).toLocaleString()}.${retryNotice}`;
      if ([2, 3, 4, 5].includes(data.feedVersion)) {
        const sections = data.sections || [];
        sections.forEach((section: JsonObject) => {
          const row = recommendationRow(section.title,
            section.items.map((item: JsonObject) => ({ ...item, personalized: true })), "release-group");
          const description = document.createElement("p");
          description.className = "recommendation-description";
          description.textContent = section.description;
          row.querySelector("h3")?.after(description);
          results.append(row);
        });
        if (data.popularChart) results.append(popularAlbumSection(data));
        if (!sections.length && !data.popularAlbums?.length
            && !Object.values(data.popularAlbumsByCountry || {}).some((albums) => Array.isArray(albums) && albums.length)) {
          message.textContent = "No new picks yet. Request an artist or album to start shaping your recommendations, or link your listening history." + retryNotice;
        }
        if (["partial", "unavailable"].includes(data.catalogStatus)) message.textContent += " Some familiar-artist albums couldn’t be checked; we’ll retry shortly.";
        if (data.requestStatus === "unavailable") message.textContent += " Request-based suggestions are temporarily unavailable; we’ll retry shortly.";
        if (data.requestStatus === "similarity-unconfigured") message.textContent += " An administrator can connect Last.fm to add similar-artist discoveries from your requests.";
        if (data.chartArtists?.length) {
          const browse = document.createElement("details");
          browse.className = "recommendation-browse";
          const summary = document.createElement("summary");
          summary.textContent = "Browse popular music";
          const note = document.createElement("p");
          note.className = "field-help";
          note.textContent = "Global Last.fm charts, independent of your personal picks.";
          browse.append(summary, note);
          browse.addEventListener("toggle", () => {
            if (browse.open && !browse.querySelector(".recommendation-row")) {
              browse.append(recommendationRow("Popular on Last.fm", data.chartArtists, "artist"));
            }
          });
          results.append(browse);
        }
        results.append(recommendationOutcomes());
        observeRecommendations();
        pollCountryCharts(data);
        return;
      }
      if (artists.length) results.append(recommendationRow("Artists", artists, "artist"));
      if (otherReleases.length) results.append(recommendationRow("Albums", otherReleases, "release-group"));
      if (singles.length) results.append(recommendationRow("Singles", singles, "release-group"));
      if (data.chartArtists?.length) results.append(recommendationRow("Popular on Last.fm", data.chartArtists, "artist"));
      const tagRows = (data.tagRows || []).filter((row: JsonObject) => row.albums?.length);
      if (tagRows.length) results.append(deferredTasteRows(tagRows));
      if (!artists.length && !albums.length && !data.chartArtists?.length && !tagRows.length && !unavailableProviders.length) {
        message.textContent = "We don’t have a recommendation match yet. A little more listening history will help.";
      }
    } catch (error) {
      if (requestVersion !== recommendationRequestVersion) return;
      results.replaceChildren();
      message.textContent = error.name === "AbortError"
        ? "Recommendations are taking a little longer than usual. Please try again in a moment."
        : `We couldn’t load recommendations just now. ${error.message}`;
    } finally {
      if (requestVersion === recommendationRequestVersion) {
        button.disabled = false;
        results.removeAttribute("aria-busy");
      }
    }
  }

  $("#load-recommendations").addEventListener("click", async () => {
    const button = $("#load-recommendations") as unknown as HTMLButtonElement;
    const version = recommendationRequestVersion;
    button.disabled = true;
    try {
      const data = await postJson("/api/discover/refresh", {}, recommendationAbort?.signal);
      if (version !== recommendationRequestVersion) return;
      recommendationWaitingAfter = recommendationRefreshedAt;
      $("#recommendations-message").textContent = data.message;
      clearTimeout(recommendationPoll);
      recommendationPoll = setTimeout(() => loadRecommendations(button), 15_000);
    } catch (error) {
      if (version === recommendationRequestVersion && error.name !== "AbortError") showToast(error.message, true);
    } finally {
      if (version === recommendationRequestVersion) button.disabled = false;
    }
  });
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
    animeDetailUi.clear();
    artistReleaseSort = "newest";
    currentDetail = null;
    currentDetailData = undefined;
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
    artistFollows.reset();
    artistFollows.onView();
    loadRecommendations($("#load-recommendations"));
  });
  window.addEventListener("melodarr-view-changed", () => artistFollows.onView());
  window.addEventListener("melodarr-recommendations-changed", () => loadRecommendations($("#load-recommendations")));
  window.addEventListener("melodarr-lidarr-settings-changed", () => {
    lidarrExternalUrlVersion += 1;
    lidarrExternalUrl = undefined;
    lidarrExternalUrlRequest = undefined;
  });
  window.addEventListener("melodarr-signed-out", () => {
    artistFollows.reset();
    recommendationRequestVersion += 1;
    recommendationWaitingAfter = undefined;
    recommendationRefreshedAt = 0;
    recommendationChartCountry = "us";
    recommendationChartFilter = "recent";
    clearTimeout(chartPoll);
    tasteAbort?.abort();
    $("#recommendation-preferences").replaceChildren();
    recommendationFeedback.clear();
    clearRecommendationObservers();
    searchRequestVersion += 1;
    recommendationAbort?.abort();
    searchAbort?.abort();
    clearTimeout(recommendationPoll);
    clearTimeout(searchDebounce);
    invalidateAuthenticatedDetailState();
    $("#recommendation-results").replaceChildren();
    $("#results").replaceChildren();
    searchMusicBrainz.hidden = true;
    searchMusicBrainz.disabled = false;
    $("#results").removeAttribute("aria-busy");
    $("#results").setAttribute("aria-label", "Search results");
  });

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
        origin.view === "library" ? "/library" : "/",
      );
      window.requestAnimationFrame(() => {
        window.scrollTo({ top: origin.scrollY, left: 0, behavior: "auto" });
      });
    }
  });

  window.addEventListener("melodarr-home", () => {
    invalidateDetailNavigation();
    currentDetail = null;
    currentDetailData = undefined;
    stopDetailAvailability();
    detailHistory.length = 0;
    searchRequestVersion += 1;
    clearTimeout(searchDebounce);
    searchAbort?.abort();
    $("#search-form").classList.remove("searching");
    $("#search-form").reset();
    activeSearchType = "artist";
    applySearchMode(activeSearchType);
    $("#search-message").textContent = "";
    $("#results").replaceChildren();
    searchMusicBrainz.hidden = true;
    searchMusicBrainz.disabled = false;
    $("#results").removeAttribute("aria-busy");
    $("#results").setAttribute("aria-label", "Search results");
    // Recommendation cards remain current through their own refresh events.
    // Keeping them mounted avoids refetching every thumbnail on navigation.
  });

  function showDetailFromLocation() {
    const match = window.location.pathname.match(/^\/(artists|albums|releases|anime|series)\/([^/]+)$/);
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
    detailOrigin = stateOrigin?.view === "library"
      ? { view: "library", scrollY: Number(stateOrigin.scrollY) || 0 }
      : { view: "discover", scrollY: Number(stateOrigin?.scrollY) || 0 };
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
    if (showDetailFromLocation()) return;
    invalidateDetailNavigation();
    currentDetail = null;
    currentDetailData = undefined;
    stopDetailAvailability();
    stopAnimeResolution();
    detailHistory.length = 0;
  });
  window.addEventListener("melodarr-open-detail", (event) => {
    const detail = (event as CustomEvent<{ kind: DetailKind; id: string }>).detail;
    if (detail?.kind && detail?.id) showDetail(detail.kind, detail.id);
  });
  showDetailFromLocation();

  const backToTop = $("#back-to-top");
  backToTop.addEventListener("click", () => window.scrollTo({
    top: 0,
    behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
  }));
  window.addEventListener("scroll", () => {
    backToTop.classList.toggle("visible", window.scrollY > 400);
  }, { passive: true });

  document.querySelectorAll(".close-dialog").forEach((button) => {
    button.addEventListener("click", () => $("#request-dialog").close());
  });

  $("#request-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const advanced = $("#request-dialog details");
    const artist = requestedArtist;
    if (!artist) return;
    const action = requestedArtistAction || captureDetailActionContext();
    const body: JsonObject = { mbid: artist.id };
    if (advanced.open) {
      body.rootFolderPath = $("#request-root-folder").value;
      body.tags = [...$("#request-tags").selectedOptions].map((option) => Number(option.value));
      body.searchForMissingAlbums = $("#request-search").checked;
    }

    try {
      const result = await postJson("/api/request", body, detailSessionAbort.signal);
      if (!isCurrentDetailAction(action)) return;
      $("#request-dialog").close();
      showToast(result.message);
      if (
        currentDetail?.kind === "artist"
        && currentDetail.id === artist.id
        && currentDetailData
      ) {
        startDetailAvailability("artist", currentDetailData, 0);
      }
    } catch (error) {
      if (!isCurrentDetailAction(action) || error.name === "AbortError") return;
      $("#request-message").textContent = error.message;
    }
  });
})();
