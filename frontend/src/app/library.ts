import type { JsonObject } from "../types";
import { $, emptyState, isPlainPrimaryClick, normalizeSearch, setMessage, showToast, skeletonBlock } from "../ui";
import { api } from "./session";
import { activateDiscovery } from "./loader";

export function setupLibrary() {
  const results = $("#library-results");
  const search = $("#library-search") as HTMLInputElement;
  const filter = $("#library-filter");
  const filterCount = $("#library-filter-count");
  const loadButton = $<HTMLButtonElement>("#load-library");
  const renderBatchSize = 24;
  const maxArtworkRequests = 6;
  let libraryArtists: JsonObject[] = [];
  let visibleArtists: JsonObject[] = [];
  let renderedArtistCount = 0;
  let loadState: "idle" | "loading" | "loaded" | "error" = "idle";
  let sessionVersion = 0;
  let renderVersion = 0;
  let filterFrame: number | undefined;
  const activeArtworkLoads = new Map<HTMLImageElement, number>();
  const artworkQueue: Array<{ image: HTMLImageElement; source: string }> = [];
  const deferredArtwork = new Map<Element, string>();

  const discardDetachedArtwork = () => {
    for (let index = artworkQueue.length - 1; index >= 0; index -= 1) {
      if (!artworkQueue[index].image.isConnected) artworkQueue.splice(index, 1);
    }
    activeArtworkLoads.forEach((guard, image) => {
      if (image.isConnected) return;
      window.clearTimeout(guard);
      activeArtworkLoads.delete(image);
      image.removeAttribute("src");
    });
  };

  const pumpArtworkQueue = () => {
    discardDetachedArtwork();
    while (activeArtworkLoads.size < maxArtworkRequests && artworkQueue.length) {
      const artwork = artworkQueue.shift()!;
      if (!artwork.image.isConnected) continue;
      let finished = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        activeArtworkLoads.delete(artwork.image);
        window.clearTimeout(guard);
        pumpArtworkQueue();
      };
      const guard = window.setTimeout(finish, 45_000);
      activeArtworkLoads.set(artwork.image, guard);
      artwork.image.addEventListener("load", finish, { once: true });
      artwork.image.addEventListener("error", () => {
        artwork.image.remove();
        finish();
      }, { once: true });
      artwork.image.src = artwork.source;
    }
  };

  const artworkObserver = "IntersectionObserver" in window
    ? new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          artworkObserver?.unobserve(entry.target);
          const source = deferredArtwork.get(entry.target);
          deferredArtwork.delete(entry.target);
          if (source) {
            artworkQueue.push({
              image: entry.target as HTMLImageElement,
              source,
            });
            pumpArtworkQueue();
          }
        });
      }, { rootMargin: "350px" })
    : null;

  const deferArtwork = (image: HTMLImageElement, source: string) => {
    if (artworkObserver) {
      deferredArtwork.set(image, source);
      artworkObserver.observe(image);
      return;
    }
    window.setTimeout(() => {
      artworkQueue.push({ image, source });
      pumpArtworkQueue();
    }, 0);
  };

  const createArtistCard = (artist: JsonObject) => {
    const card = artist.musicbrainzId
      ? document.createElement("a")
      : document.createElement("div");
    card.className = `library-card${artist.musicbrainzId ? " clickable" : ""}`;
    card.dataset.search = artist.search;
    const artwork = document.createElement("div");
    artwork.className = "library-artwork";
    if (artist.artwork) {
      const image = document.createElement("img");
      image.alt = "";
      image.decoding = "async";
      image.fetchPriority = "low";
      image.width = 384;
      image.height = 384;
      // Do not assign src until the card is near the viewport. Large Plex
      // libraries otherwise start hundreds of authenticated artwork requests.
      const separator = String(artist.artwork).includes("?") ? "&" : "?";
      deferArtwork(image, `${artist.artwork}${separator}size=card`);
      artwork.append(image);
    }
    const info = document.createElement("div");
    info.className = "library-card-info";
    const name = document.createElement("strong");
    name.textContent = artist.name;
    const section = document.createElement("span");
    section.textContent = artist.musicbrainzId
      ? `${artist.section} · View discography`
      : `${artist.section} · MusicBrainz match unavailable`;
    info.append(name, section);
    card.append(artwork, info);
    if (card instanceof HTMLAnchorElement) {
      card.href = `/artists/${encodeURIComponent(String(artist.musicbrainzId))}`;
      const openArtist = async () => {
        try {
          if (!await activateDiscovery()) return;
          window.dispatchEvent(new CustomEvent(
            "melodarr-open-detail",
            { detail: { kind: "artist", id: artist.musicbrainzId } },
          ));
        } catch (error) {
          showToast(error.message, true);
        }
      };
      card.addEventListener("click", (event) => {
        if (!isPlainPrimaryClick(event)) return;
        event.preventDefault();
        void openArtist();
      });
    }
    return card;
  };

  const createRenderSentinel = () => {
    const sentinel = document.createElement("div");
    sentinel.className = "library-render-sentinel";
    sentinel.setAttribute("aria-hidden", "true");
    return sentinel;
  };
  let renderSentinel = createRenderSentinel();

  let paginationObserver: IntersectionObserver | null = null;

  const renderArtists = (version: number) => {
    if (
      version !== renderVersion
      || !renderSentinel.isConnected
      || renderSentinel.parentElement !== results
    ) return;
    paginationObserver?.unobserve(renderSentinel);
    const fragment = document.createDocumentFragment();
    const end = Math.min(renderedArtistCount + renderBatchSize, visibleArtists.length);
    for (let index = renderedArtistCount; index < end; index += 1) {
      fragment.append(createArtistCard(visibleArtists[index]));
    }
    results.insertBefore(fragment, renderSentinel);
    renderedArtistCount = end;
    if (end < visibleArtists.length) {
      paginationObserver?.observe(renderSentinel);
    } else {
      renderSentinel.remove();
    }
  };

  const maybeRenderMore = () => {
    if (
      !paginationObserver
      && renderSentinel.isConnected
      && renderSentinel.getBoundingClientRect().top < window.innerHeight + 800
    ) {
      renderArtists(renderVersion);
      window.requestAnimationFrame(maybeRenderMore);
    }
  };

  if ("IntersectionObserver" in window) {
    paginationObserver = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting && entry.target === renderSentinel)) {
        renderArtists(renderVersion);
      }
    }, { rootMargin: "800px 0px" });
  }
  if (!paginationObserver) {
    window.addEventListener("scroll", maybeRenderMore, { passive: true });
    window.addEventListener("resize", maybeRenderMore);
  }

  const filterArtists = () => {
    const query = normalizeSearch(search.value);
    visibleArtists = query
      ? libraryArtists.filter((artist) => artist.search.includes(query))
      : libraryArtists;
    filterCount.textContent = query
      ? `${visibleArtists.length} of ${libraryArtists.length} artists`
      : `${libraryArtists.length} artists`;
    setMessage(
      $("#library-message"),
      query && !visibleArtists.length ? `No Plex artists match “${search.value.trim()}”.` : "",
    );

    // Filtering starts a new viewport-sized result set instead of walking or
    // retaining every card in a large Plex library.
    renderVersion += 1;
    renderedArtistCount = 0;
    paginationObserver?.disconnect();
    renderSentinel = createRenderSentinel();
    artworkObserver?.disconnect();
    deferredArtwork.clear();
    artworkQueue.length = 0;
    if (!visibleArtists.length) {
      results.replaceChildren();
      discardDetachedArtwork();
      return;
    }
    results.replaceChildren(renderSentinel);
    discardDetachedArtwork();
    renderArtists(renderVersion);
    window.requestAnimationFrame(maybeRenderMore);
  };

  search.addEventListener("input", () => {
    if (filterFrame !== undefined) return;
    filterFrame = window.requestAnimationFrame(() => {
      filterFrame = undefined;
      filterArtists();
    });
  });

  const clearLibrary = () => {
    if (filterFrame !== undefined) {
      window.cancelAnimationFrame(filterFrame);
      filterFrame = undefined;
    }
    artworkObserver?.disconnect();
    deferredArtwork.clear();
    artworkQueue.length = 0;
    paginationObserver?.disconnect();
    results.replaceChildren();
    discardDetachedArtwork();
    renderVersion += 1;
    libraryArtists = [];
    visibleArtists = [];
    renderedArtistCount = 0;
    search.value = "";
    filter.hidden = true;
  };

  const loadLibrary = async (force = false) => {
    if (loadState === "loading" || (!force && loadState !== "idle")) return;
    const version = sessionVersion;
    loadState = "loading";
    clearLibrary();
    loadButton.disabled = true;
    loadButton.textContent = "Loading…";
    results.setAttribute("aria-busy", "true");
    results.append(skeletonBlock("library-card", 12));
    setMessage($("#library-message"), "Loading Plex library…");

    try {
      const library = await api("/api/library");
      if (version !== sessionVersion) return;
      results.replaceChildren();
      libraryArtists = library.artists.map((artist: JsonObject) => ({
        ...artist,
        search: normalizeSearch(
          [artist.name, artist.sortName].filter(Boolean).join(" "),
        ),
      }));
      const artistLabel = library.artistCount === 1 ? "artist" : "artists";
      $("#library-copy").textContent = `${library.artistCount} ${artistLabel} available in your Plex music libraries.`;
      setMessage($("#library-message"), "");
      filter.hidden = libraryArtists.length === 0;
      if (libraryArtists.length) {
        filterArtists();
      } else {
        results.append(emptyState(
          "No music has arrived yet",
          "Plex did not return any artists from the selected music libraries. Check the Plex library selection, then use Reload to try again.",
        ));
      }
      loadState = "loaded";
    } catch (error) {
      if (version !== sessionVersion) return;
      results.replaceChildren();
      loadState = "error";
      loadButton.textContent = "Retry";
      setMessage($("#library-message"), `We couldn’t load your Plex library. ${error.message}`, true);
    } finally {
      if (version === sessionVersion) {
        results.removeAttribute("aria-busy");
        loadButton.disabled = false;
        if (loadState === "loaded") loadButton.textContent = "Reload";
      }
    }
  };

  loadButton.addEventListener("click", () => loadLibrary(true));
  window.addEventListener("melodarr-library-visible", () => loadLibrary());
  window.addEventListener("melodarr-signed-out", () => {
    sessionVersion += 1;
    loadState = "idle";
    clearLibrary();
    $("#library-copy").textContent = "";
    setMessage($("#library-message"), "");
  });
}
