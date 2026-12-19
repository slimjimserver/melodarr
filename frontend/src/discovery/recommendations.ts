import { $, skeletonBlock } from "../ui";
import { releaseShelf } from "./home";
import { albumRows } from "./layout";
import { createCarouselArtwork } from "./artwork";
import { detailPath, interceptInternalLink } from "./links";
import type { DetailActions } from "./details";
import type { DiscoveryClient } from "./client";
import type { ArtistIdentity, ReleaseGroup } from "./catalog";
import type { Cards, ShelfRelease } from "./cards";

export interface SimilarArtist extends ArtistIdentity {
  recommendationSource?: string;
  type?: string;
  availableInLidarr?: boolean;
  rank?: number;
}

interface ChartAlbum extends ReleaseGroup {
  reason?: string;
  chartRank?: number;
  availability?: ShelfRelease["availability"] | "unknown";
  recentRelease?: boolean;
}

interface ChartState {
  pending?: boolean;
  updated?: string;
  stale?: boolean;
  status?: string;
}

interface CountryCharts {
  popularCharts?: Record<string, ChartState>;
  popularChart?: ChartState;
  popularAlbumsByCountry?: Record<string, ChartAlbum[]>;
  popularAlbums?: ChartAlbum[];
}

interface AlbumRow {
  id: string;
  title: string;
  items: ShelfRelease[];
  description?: string;
}

interface RecommendationFeed extends CountryCharts {
  pending?: boolean;
  catalogStatus?: string;
  sections?: AlbumRow[];
}

export function createRecommendations(
  { getJson }: DiscoveryClient,
  { showDetail, addDetailPrefetch, openRequestDialog }: DetailActions,
  { followedReleaseCard }: Cards,
  decorateRow: (row: HTMLElement, key?: string) => void,
) {
  let chartPoll: ReturnType<typeof setTimeout> | undefined;
  let recommendationPoll: ReturnType<typeof setTimeout> | undefined;
  let recommendationRequestVersion = 0;
  let recommendationAbort: AbortController | undefined;
  let recommendationChartCountry = "us";
  let recommendationChartFilter = "recent";
  let nextCardId = 0;

  function createSimilarArtistCard(item: SimilarArtist) {
    const card = document.createElement("article");
    card.className = "recommendation-card";
    const artwork = createCarouselArtwork(item);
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
    title.id = `recommendation-title-${++nextCardId}`;
    title.textContent = item.name;
    const subtitle = document.createElement("span");
    subtitle.textContent = item.type || "Artist";
    info.append(title, subtitle);
    const openLink = document.createElement("a");
    openLink.className = "recommendation-open";
    openLink.href = detailPath("artist", item.id);
    openLink.setAttribute("aria-label", `Open details for ${item.name}`);
    openLink.append(artwork, source, info);
    interceptInternalLink(openLink, () => showDetail("artist", item.id));
    addDetailPrefetch(openLink, "artist", item.id);
    card.append(openLink);
    const requestButton = document.createElement("button");
    requestButton.id = `${title.id}-request`;
    requestButton.setAttribute("aria-labelledby", `${requestButton.id} ${title.id}`);
    requestButton.className = "recommendation-request";
    requestButton.type = "button";
    if (item.availableInLidarr) {
      requestButton.textContent = "In Lidarr";
      requestButton.disabled = true;
      requestButton.title = "This artist is already in Lidarr";
    } else {
      requestButton.textContent = "Request";
      requestButton.addEventListener("click", (event) => {
        event.stopPropagation();
        openRequestDialog(item, $("#detail-message"));
      });
    }
    card.append(requestButton);
    return card;
  }

  function albumCard(item: ShelfRelease) {
    const card = followedReleaseCard(item);
    card.dataset.itemId = item.id;
    return card;
  }

  function albumRow(section: AlbumRow) {
    const { section: row, heading } = releaseShelf(
      "recommendation-" + section.id, section.title, section.items.map(albumCard),
    );
    if (section.description) {
      const description = document.createElement("p");
      description.className = "followed-message";
      description.textContent = section.description;
      heading.after(description);
    }
    decorateRow(row, section.id);
    return row;
  }

  function pollCountryCharts(data: CountryCharts) {
    clearTimeout(chartPoll);
    if (!Object.values(data.popularCharts || {}).some((chart) => chart.pending)) return;
    const version = recommendationRequestVersion;
    chartPoll = setTimeout(async () => {
      try {
        const updated = await getJson<CountryCharts>("/api/discover/charts", 30_000, recommendationAbort?.signal);
        if (version !== recommendationRequestVersion) return;
        const previous = document.querySelector(".popular-albums");
        if (previous) {
          // Avoid replacing a focused selector or an active request.
          if (!previous.contains(document.activeElement)) {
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

  function popularAlbumSection(data: CountryCharts) {
    const { section, heading, list } = releaseShelf("recommendation-charts", "Popular albums right now", []);
    section.classList.add("popular-albums");
    const description = document.createElement("p");
    description.className = "followed-message";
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
    list.setAttribute("aria-live", "polite");
    const message = document.createElement("p");
    message.className = "message";
    message.setAttribute("role", "status");
    const more = document.createElement("button");
    more.className = "outline recommendation-more";
    more.type = "button";
    more.setAttribute("aria-label", "Show more from Chart albums");

    const batchSize = 6;
    let items: ChartAlbum[] = [];
    let rendered = 0;
    const renderMore = () => {
      const batch = items.slice(rendered, rendered + batchSize);
      list.append(...batch.map(item => albumCard({
        ...item, artist: item.artist || "", type: item.type || "Album", date: item.date || "",
        // Chart matches can be requested before their Lidarr status is known.
        availability: !item.availability || item.availability === "unknown" ? "missing" : item.availability,
      })));
      rendered += batch.length;
      const remaining = items.length - rendered;
      more.hidden = remaining === 0;
      if (remaining) more.textContent = `Show ${Math.min(batchSize, remaining)} more`;
    };
    more.addEventListener("click", renderMore);

    const render = () => {
      const chart: ChartState = data.popularCharts?.[country.value] || (country.value === "us" ? data.popularChart : null) || {};
      const countryName = country.value === "jp" ? "Japan" : "US";
      const updated = chart.updated ? new Date(chart.updated) : null;
      description.textContent = `From Apple Music’s ${countryName} Top 100, matched to albums you can request.`
        + (updated && !Number.isNaN(updated.getTime()) ? ` Chart updated ${updated.toLocaleDateString()}.` : "")
        + (chart.stale ? " Showing the last chart we could load; a retry is scheduled."
          : chart.status === "partial" ? " Some albums are still being matched." : "");
      const albums = data.popularAlbumsByCountry?.[country.value]
        || (country.value === "us" ? data.popularAlbums : []) || [];
      items = albums.filter(item => filter.value === "all" || item.recentRelease);
      rendered = 0;
      list.replaceChildren();
      list.hidden = !items.length;
      message.hidden = !!items.length;
      renderMore();
      list.scrollTo({ left: 0, behavior: "instant" });
      if (!items.length) {
        message.textContent = country.value === "jp" && !data.popularCharts?.jp
          ? "Japan’s chart is being prepared. It will appear when recommendations refresh."
          : chart.status === "refreshing"
            ? `${countryName}’s chart is being prepared. It will appear here when ready.`
          : chart.status === "unavailable"
          ? "The album chart couldn’t be loaded. Your personal recommendations are still available."
          : filter.value === "recent"
            ? "No new chart albums to request right now. Try All chart albums."
            : "No additional chart albums to request right now.";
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
    heading.after(description, controls);
    section.append(more, message);
    decorateRow(section, "charts");
    render();
    return section;
  }

  async function loadRecommendations() {
    const version = ++recommendationRequestVersion;
    recommendationAbort?.abort();
    const controller = new AbortController();
    recommendationAbort = controller;
    clearTimeout(recommendationPoll);
    clearTimeout(chartPoll);
    const results = $("#recommendation-results");
    results.setAttribute("aria-busy", "true");
    const placeholder = document.createElement("div");
    placeholder.className = "recommendation-carousel followed-release-list recommendation-loading";
    placeholder.append(skeletonBlock("skeleton-art", 8));
    results.replaceChildren(placeholder);

    async function readFeed() {
      try {
        const data = await getJson<RecommendationFeed>("/api/discover", 30_000, controller.signal);
        if (version !== recommendationRequestVersion) return;
        placeholder.remove();
        if (data.pending) {
          recommendationPoll = setTimeout(readFeed, 15_000);
        }
        // A cold personal cache must not hold up the independently refreshed charts.
        const chart = results.querySelector(".popular-albums");
        if (data.pending && chart) {
          if (!data.sections?.length || results.querySelector(".discover-shelf:not(.popular-albums)")) return;
        }
        if (data.catalogStatus === "partial" || data.catalogStatus === "unavailable") {
          recommendationPoll = setTimeout(readFeed, 300_000);
        }
        const rows = document.createDocumentFragment();
        for (const section of data.sections || []) {
          if (Object.hasOwn(albumRows, section.id) && section.items.length) rows.append(albumRow(section));
        }
        if (data.popularChart) rows.append(popularAlbumSection(data));
        results.replaceChildren(rows);
        pollCountryCharts(data);
      } catch {
        if (version !== recommendationRequestVersion) return;
        placeholder.remove();
        recommendationPoll = setTimeout(readFeed, 30_000);
      } finally {
        if (version === recommendationRequestVersion) results.removeAttribute("aria-busy");
      }
    }

    await readFeed();
  }

  function resetRecommendations() {
    recommendationRequestVersion += 1;
    recommendationChartCountry = "us";
    recommendationChartFilter = "recent";
    clearTimeout(chartPoll);
    recommendationAbort?.abort();
    clearTimeout(recommendationPoll);
    $("#recommendation-results").replaceChildren();
  }

  return { loadRecommendations, resetRecommendations, createSimilarArtistCard };
}

export type Recommendations = ReturnType<typeof createRecommendations>;
