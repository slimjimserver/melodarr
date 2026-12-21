import { $, skeletonBlock } from "../ui";
import { createPlexIconLink, releaseGroupDisplayTitle } from "./links";
import type { DetailActions } from "./details";
import type { DiscoveryClient } from "./client";
import type { Cards } from "./cards";
import type { AnimeTitle } from "./anime-types";
import type { ArtistIdentity, PlexArtist } from "./catalog";
import { createTrackActions, type TrackMatch } from "./track-actions";

interface MusicResult extends ArtistIdentity, TrackMatch {
  title?: string;
  romanizedTitle?: string;
  artist?: string;
  type?: string;
  secondaryTypes?: string[];
  country?: string;
  date?: string;
  matchedTrack?: string;
  matchedTrackArtist?: string;
  plex?: PlexArtist | null;
}

type SearchResponse =
  | { type: "artist" | "album" | "track"; results: MusicResult[]; source?: string }
  | { type: "anime"; results: AnimeTitle[] };

export function setupSearch(
  client: DiscoveryClient,
  { showDetail }: DetailActions,
  { createSearchArtistCard, createPlexArtistCard, createCard }: Cards,
  onRequested: () => void,
) {
  const { getJson } = client;
  const trackActions = createTrackActions(client, onRequested);
  let searchRequestVersion = 0;
  let searchDebounce: ReturnType<typeof setTimeout>;
  let searchAbort: AbortController | undefined;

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
    updateSearchSubmitState();
  }

  applySearchMode(searchType.value);

  function resetSearch() {
    searchRequestVersion += 1;
    clearTimeout(searchDebounce);
    searchAbort?.abort();
    searchAbort = undefined;
    searchTypePointerActive = false;
    $("#search-form").classList.remove("searching");
    $("#search-form").reset();
    applySearchMode(searchType.value);
    $("#search-message").textContent = "";
    $("#results").replaceChildren();
    $("#results").removeAttribute("aria-busy");
    $("#results").setAttribute("aria-label", "Search results");
    searchMusicBrainz.hidden = true;
    searchMusicBrainz.disabled = false;
  }

  const searchResultPageSize = 25;

  function searchResultMessage(type: string, shown: number, total = shown) {
    if (shown < total) return `Showing ${shown} of ${total} matches`;
    const noun = copyForSearchType(type).noun;
    const suffix = total === 1 ? "" : type === "track" ? "es" : "s";
    return `${total} ${noun}${suffix} found`;
  }

  function renderPages<T>(
    container: HTMLElement,
    type: string,
    items: T[],
    append: (container: HTMLElement, result: T, type: string) => void,
  ) {
    let shown = 0;
    const appendNextPage = () => {
      container.querySelector(".search-show-more")?.remove();
      const next = items.slice(shown, shown + searchResultPageSize);
      next.forEach(result => append(container, result, type));
      shown += next.length;
      $("#search-message").textContent = items.length
        ? searchResultMessage(type, shown, items.length)
        : "We couldn’t find a match. Try a different spelling or search type.";
      if (shown < items.length) {
        const showMore = document.createElement("button");
        showMore.type = "button";
        showMore.className = "outline search-show-more";
        showMore.textContent = `Show ${Math.min(searchResultPageSize, items.length - shown)} more`;
        showMore.addEventListener("click", appendNextPage);
        container.append(showMore);
      }
    };
    appendNextPage();
  }

  function appendMusicResult(
    container: HTMLElement,
    result: MusicResult,
    type: string,
  ) {
    const matchedTrack = type === "track" ? String(result.matchedTrack || "").trim() : "";
    const releaseTitle = releaseGroupDisplayTitle(result);
    const sameTitle = matchedTrack.toLowerCase() === String(result.name || "").trim().toLowerCase();
    const description = type === "artist"
      ? [result.type, result.country, result.disambiguation].filter(Boolean).join(" · ")
      : [
        (matchedTrack && result.matchedTrackArtist) || result.artist,
        matchedTrack && !sameTitle ? releaseTitle : "",
        result.type,
        ...(result.secondaryTypes || []),
        result.date,
        result.disambiguation,
      ].filter(Boolean).join(" · ");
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
    if (type === "track") {
      trackActions.attach(card, result, matchedTrack || title, result.matchedTrackArtist || result.artist);
    } else if (result.plex?.url) {
      card.append(createPlexIconLink(result.plex));
    }
    container.append(card);
  }

  function appendAnimeResult(container: HTMLElement, result: AnimeTitle) {
    const slug = String(result.slug || result.id);
    container.append(createCard(
      String(result.name || "Anime"),
      [result.format, result.season, result.year].filter(Boolean).join(" · "),
      () => showDetail("anime", slug),
      result.coverArt,
      "anime",
      slug,
    ));
  }

  function animeSearchResultsByFormat(results: AnimeTitle[]) {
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
    clearTimeout(searchDebounce);
    searchMusicBrainz.hidden = true;
    applySearchMode(type);
    runSearch();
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
      results.removeAttribute("aria-busy");
      $("#search-message").textContent = "";
      searchMusicBrainz.hidden = true;
      searchMusicBrainz.disabled = false;
      return;
    }

    const controller = new AbortController();
    searchAbort = controller;
    const keepLocalResults = forceMusicBrainz && canSearchMusicBrainz && !searchMusicBrainz.hidden;
    if (!keepLocalResults) trackActions.beginQuery();
    searchMusicBrainz.disabled = keepLocalResults;
    if (!keepLocalResults) searchMusicBrainz.hidden = true;
    $("#search-message").textContent = type === "anime"
      ? "Looking through anime themes…"
      : "Looking through MusicBrainz…";
    $("#search-form").classList.add("searching");
    results.setAttribute("aria-busy", "true");
    if (!keepLocalResults) results.replaceChildren(skeletonBlock("skeleton-card", 5));
    try {
      const data = await getJson<SearchResponse>(
        `/api/search?q=${encodeURIComponent(query)}&type=${type}${forceMusicBrainz && canSearchMusicBrainz ? "&musicbrainz=1" : ""}`,
        30_000,
        controller.signal,
      );
      if (requestVersion !== searchRequestVersion) return;
      results.replaceChildren();
      searchMusicBrainz.hidden = !(canSearchMusicBrainz && data.type !== "anime" && data.source === "local");
      if (!searchMusicBrainz.hidden) {
        searchMusicBrainz.textContent = type === "track"
          ? "Search MusicBrainz for more tracks"
          : "Search MusicBrainz for more albums";
      }
      if (data.type === "anime") {
        renderPages(results, type, animeSearchResultsByFormat(data.results), appendAnimeResult);
      } else {
        renderPages(results, type, data.results, appendMusicResult);
      }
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
    if (searchSubmit.disabled) runSearch();
    else searchDebounce = setTimeout(runSearch, searchDebounceMilliseconds);
  });

  searchMusicBrainz.addEventListener("click", () => runSearch(true));

  $("#search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    clearTimeout(searchDebounce);
    runSearch();
  });

  function findArtists() {
    if (searchType.value !== "artist") {
      searchType.value = "artist";
      searchType.dispatchEvent(new Event("change"));
    }
    searchInput.focus();
    searchInput.select();
  }

  return { resetSearch, findArtists, resetTrackActions: trackActions.reset };
}
