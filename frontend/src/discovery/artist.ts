import { animeProgressText, type AnimeProgress } from "../anime-progress";
import { $, isPlainPrimaryClick, normalizeSearch, skeletonBlock } from "../ui";
import { createServiceIconLink } from "./links";
import type { DetailView } from "./details";
import type { DiscoveryClient } from "./client";
import type { Cards } from "./cards";
import type { Availability } from "./availability";
import { applyArtistReleaseGroupAvailability, artistReleaseGroups, incompleteArtistReleaseGroups } from "./availability";
import type { Recommendations, SimilarArtist } from "./recommendations";
import type { AnimePages } from "./anime";
import type { ArtistDetail, ReleaseGroup } from "./catalog";
import type { AnimeAssociation } from "./anime-types";

interface SimilarArtists {
  artists?: SimilarArtist[];
  provider?: string;
  configured?: boolean;
  pending?: number;
  hasMore?: boolean;
  nextOffset?: number;
  total?: number;
}

interface ArtistBio {
  text: string;
  sourceUrl?: string;
}

interface ArtistSummary {
  pending?: boolean;
  bio?: ArtistBio | null;
  sources?: Record<string, { pending?: boolean }>;
  releaseGroups?: Record<string, ReleaseGroup>;
  topTracks?: {
    position?: number;
    deezer_track_id?: number;
    title?: string;
    title_short?: string;
    pending?: boolean;
    details_pending?: boolean;
    recording_mbid?: string | null;
    release_group_mbid?: string | null;
    album?: { title?: string };
    artist?: { name?: string };
    coverArt?: string;
  }[];
}

interface ArtistAnime {
  anime?: { year?: number | null; season?: string; performances?: AnimeAssociation[] }[];
  artistLinks?: { slug?: string }[];
  matching?: boolean;
  progress?: AnimeProgress;
}

export function createArtistPage(
  view: DetailView,
  { getJson }: DiscoveryClient,
  { createReleaseCard, createReleaseGroupCard }: Cards,
  { startDetailAvailability }: Availability,
  { createSimilarArtistCard }: Recommendations,
  { createAnimeThemeRow }: AnimePages,
) {
  const { captureDetailActionContext, isCurrentDetailAction } = view;
  let artistReleaseSort: "newest" | "deezer" = "newest";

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
        const data = await getJson<SimilarArtists>(
          `/api/music/artist/${encodeURIComponent(artistId)}/similar?${params}`,
          60_000,
          view.signal,
        );
        if (!isCurrentDetailAction(action) || !section.isConnected) return;
        provider = String(data.provider || provider);
        placeholder.hidden = true;
        const fragment = document.createDocumentFragment();
        let firstNewCard: HTMLElement | undefined;
        (data.artists || []).forEach((artist) => {
          const id = String(artist.id || "");
          if (!id || renderedArtistIds.has(id)) return;
          renderedArtistIds.add(id);
          const card = createSimilarArtistCard(artist);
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
        if (!isCurrentDetailAction(action) || view.signal.aborted) return;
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

  function createBiographyCard(bio: ArtistBio, artistId: string) {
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

  function artistSummaryView(data: ArtistDetail) {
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
        const summary = await getJson<ArtistSummary>(`/api/music/artist/${encodeURIComponent(String(data.id))}/summary`, 30_000, view.signal);
        if (!element.isConnected || !isCurrentDetailAction(action)) return;
        loaded = true;
        pending = Boolean(summary.pending)
          || Object.values(summary.sources || {}).some(source => source.pending)
          || (summary.topTracks || []).some((track) => track.pending);
        const nextProgress = JSON.stringify([summary.bio, summary.sources, (summary.topTracks || []).map((track) => [
          track.position, track.deezer_track_id, track.title, track.pending, track.details_pending,
          track.recording_mbid, track.release_group_mbid,
        ])]);
        if (nextProgress !== progressSignature) pollDelay = 350;
        progressSignature = nextProgress;
        const canonical = new Map(artistReleaseGroups(data).map(group => [String(group.id), group]));
        data.summaryReleaseGroups = Object.values(summary.releaseGroups || {}).map((incoming) => {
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
          summary.topTracks.forEach((track, index: number) => {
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
        if (incompleteArtistReleaseGroups(data).length) startDetailAvailability({ kind: "artist", data });
        status.replaceChildren();
        if (!biography.childElementCount && !rows.size) status.textContent = pending ? "Loading summary…" : "No summary available yet.";
        if (pending && !element.hidden && polls++ < 90) {
          timer = setTimeout(() => void load(), pollDelay);
          pollDelay = Math.min(2_000, Math.round(pollDelay * 1.5));
        }
      } catch (error) {
        if (!element.isConnected || !isCurrentDetailAction(action) || view.signal.aborted) return;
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
  function renderDiscography(data: ArtistDetail) {
    const primaryOrder = ["Album", "EP", "Single", "Other"];
    const primaryLabels: Record<string, string> = {
      Album: "Albums", EP: "EPs", Single: "Singles", Other: "Other releases",
    };
    const byPrimary = new Map<string, ReleaseGroup[]>(primaryOrder.map((name) => [name, []]));
    const secondaryCounts = new Map<string, number>();
    const searchText = new Map<ReleaseGroup, string>();
    const canonicalGroupIds = new Set<string>();
    const trackMatches = new Map<string, ReleaseGroup>();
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

    const primaryType = (group: ReleaseGroup) => (
      primaryOrder.includes(String(group.type)) ? String(group.type) : "Other"
    );

    Object.values(data.sections || {}).forEach((groups) => {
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
    const isVisible = (group: ReleaseGroup) => (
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
      groups: ReleaseGroup[];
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
    const animeStatus = document.createElement("div");
    animeStatus.className = "field-help";
    animeStatus.setAttribute("role", "status");
    animeSection.append(animeSummary, animeStatus, animeBody);
    const animeLink = document.createElement("a");
    animeLink.href = "#artist-anime";
    animeLink.textContent = "Anime";
    // Keep anime below Singles, even when that release section is empty.
    releaseContent.insertBefore(animeSection, sections[3].element);
    index.insertBefore(animeLink, sections[3].link);
    let performanceSignature = "";
    let animeLoading = false;
    let animeMatching = false;
    let animeRetryAt = 0;
    let animePolls = 0;
    let animeTimer: ReturnType<typeof setTimeout> | undefined;
    const animeSignal = view.signal;
    const animeAction = captureDetailActionContext();
    const currentArtist = () => animeSection.isConnected && isCurrentDetailAction(animeAction);
    const animeFilter = document.createElement("label");
    animeFilter.className = "artist-anime-sort";
    animeFilter.textContent = "Sort themes";
    const animeSort = document.createElement("select");
    [
      ["newest", "Newest anime first"], ["oldest", "Oldest anime first"],
      ["anime", "Anime title (A–Z)"], ["song", "Song title (A–Z)"],
      ["type", "Openings, then endings"],
    ].forEach(([value, text]) => animeSort.append(new Option(text, value)));
    animeFilter.append(animeSort);
    const rows = document.createElement("div");
    rows.className = "release-anime-theme-list";
    let themeRows = new Map<string, HTMLElement>();

    function scheduleAnimeUpdate() {
      clearTimeout(animeTimer);
      if ((!animeMatching && !animeRetryAt) || !animeSection.open || animeSignal.aborted || document.hidden) return;
      // Slow down on long queues and leave failed jobs alone until their retry.
      const delay = animeMatching ? (animePolls < 60 ? 5_000 : 15_000) : Math.max(5_000, animeRetryAt - Date.now());
      animeTimer = setTimeout(() => {
        if (!currentArtist() || !animeSection.open) return;
        animePolls++;
        void loadArtistAnime();
      }, delay);
    }
    document.addEventListener("visibilitychange", scheduleAnimeUpdate, { signal: animeSignal });
    animeSignal.addEventListener("abort", () => clearTimeout(animeTimer), { once: true });
    animeSection.addEventListener("toggle", () => {
      animePolls = 0;
      scheduleAnimeUpdate();
    });

    async function loadArtistAnime() {
      if (animeLoading) return;
      animeLoading = true;
      if (!performanceSignature) animeStatus.textContent = "Loading anime appearances…";
      try {
        const payload = await getJson<ArtistAnime>(
          `/api/music/artist/${encodeURIComponent(data.id)}/anime${animeSection.open ? "?watch=1" : ""}`, 60_000, animeSignal,
        );
        if (!currentArtist()) return;
        animeMatching = Boolean(payload.matching);
        const progress = payload.progress;
        animeRetryAt = (progress?.retryAt || 0) * 1000;
        let status = progress ? animeProgressText(progress) : animeMatching ? "Matching themes…" : "";
        if (animeRetryAt) status += " · Next retry " + new Date(animeRetryAt).toLocaleString();
        if (animeStatus.textContent !== status) animeStatus.textContent = status;
        scheduleAnimeUpdate();
        const items = payload.anime || [];
        const performances = items.flatMap((anime) => (anime.performances || []).map(
          (performance) => ({ ...performance, year: anime.year, season: anime.season }),
        ));
        // An unchanged poll must not restart availability checks or reset an active request.
        const signature = JSON.stringify(performances);
        if (signature === performanceSignature) return;
        const knownGroups = new Map(artistReleaseGroups(data).map(group => [String(group.id), group]));
        performances.forEach(performance => {
          performance.releaseGroups = (performance.releaseGroups || []).map((group: ReleaseGroup) => {
            const existing = knownGroups.get(String(group.id));
            const shared = existing ? Object.assign(existing, group) : group;
            knownGroups.set(String(group.id), shared);
            return shared;
          });
        });
        data.animeReleaseGroups = [...new Map(performances.flatMap(performance => performance.releaseGroups || [])
          .map((group: ReleaseGroup) => [String(group.id), group])).values()];
        applyArtistReleaseGroupAvailability(data, {});
        if (incompleteArtistReleaseGroups(data).length) startDetailAvailability({ kind: "artist", data });
        animeSummary.textContent = `Anime (${performances.length})`;
        const icons = document.querySelector("#detail-results .artist-meta .external-icons");
        if (icons && items.length) {
          icons.querySelectorAll(".external-link-animethemes").forEach((link) => link.remove());
          const slugs = new Set<string>();
          (payload.artistLinks || []).forEach((artist) => {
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
          const sort = animeSort;
          if (!rows.isConnected) animeBody.replaceChildren(animeFilter, rows);
          const compareText = (a: unknown, b: unknown) => String(a || "").localeCompare(
            String(b || ""), undefined, { numeric: true, sensitivity: "base" },
          );
          const seasons = ["winter", "spring", "summer", "fall"];
          const date = (item: AnimeAssociation) => Number(item.year) * 4
            + seasons.indexOf(String(item.season || "").toLowerCase());
          const typeRank = (item: AnimeAssociation) => item.themeType === "OP" ? 0 : item.themeType === "ED" ? 1 : 2;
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
            // Keep focused controls and release selections when another song matches.
            const nextRows = new Map<string, HTMLElement>();
            for (const item of ordered) {
              const key = JSON.stringify({ ...item, releaseGroups: item.releaseGroups?.map(
                group => [group.id, group.title, group.preferred],
              ) });
              const row = themeRows.get(key) || createAnimeThemeRow(item, true);
              if (!row) continue;
              nextRows.set(key, row);
            }
            for (const [key, row] of themeRows) if (!nextRows.has(key)) row.remove();
            let index = 0;
            for (const row of nextRows.values()) {
              if (rows.children[index] !== row) rows.insertBefore(row, rows.children[index] || null);
              index++;
            }
            themeRows = nextRows;
          }
          sort.onchange = renderPerformances;
          renderPerformances();
        }
        performanceSignature = signature;
      } catch (error) {
        if (!currentArtist()) return;
        clearTimeout(animeTimer);
        animeStatus.textContent = performanceSignature ? "Could not refresh matches. " : "Anime appearances could not be loaded. ";
        const retry = document.createElement("button");
        retry.type = "button";
        retry.textContent = "Retry";
        retry.addEventListener("click", () => void loadArtistAnime());
        animeStatus.append(retry);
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
      albumFanCountsRequest ??= getJson<{ fanCounts?: Record<string, number> }>(
        `/api/music/artist/${encodeURIComponent(String(data.id))}/release-popularity`,
        15_000,
        view.signal,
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
            const payload = await getJson<{ results: ReleaseGroup[] }>(
              `/api/music/artist/${encodeURIComponent(data.id)}/tracks?q=${encodeURIComponent(rawQuery)}`,
              30_000,
              view.signal,
            );
            if (
              version !== trackSearchVersion
              || !container.isConnected
              || view.currentDetail?.kind !== "artist"
              || view.currentDetail.id !== String(data.id)
            ) return;
            (payload.results || []).forEach((group: ReleaseGroup) => {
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

  return { renderDiscography, resetSort: () => { artistReleaseSort = "newest"; } };
}
