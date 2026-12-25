import { $, isPlainPrimaryClick, skeletonBlock } from "../ui";
import { releaseShelf } from "./home";
import { moveAlbums, navigateAlbums } from "./carousel";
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
  let recommendationChartFilter = "all";
  let chartView: ReturnType<typeof popularAlbumSection> | undefined;
  let latestChartData: CountryCharts | undefined;
  let chartHidden = false;
  let chartDirty = false;
  let chartReturnPosition: { left: number; top: number } | undefined;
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

  function chartVisible() {
    return !document.hidden && ($("#popular").classList.contains("active")
      || ($("#discover").classList.contains("active") && !chartHidden));
  }

  function pollCountryCharts(data: CountryCharts, soon = false) {
    clearTimeout(chartPoll);
    chartPoll = undefined;
    if (!chartVisible()) return;
    const pending = Object.values(data.popularCharts || {}).some(chart => chart.pending)
      || data.popularChart?.pending;
    const active = Object.values(data.popularAlbumsByCountry || { us: data.popularAlbums || [] })
      .some(items => items.some(item => item.availability === "queued" || item.availability === "downloading"));
    const version = recommendationRequestVersion;
    chartPoll = setTimeout(async () => {
      chartPoll = undefined;
      if (!chartVisible()) return;
      try {
        const updated = await getJson<CountryCharts>("/api/discover/charts", 30_000, recommendationAbort?.signal);
        if (version !== recommendationRequestVersion) return;
        if (chartView && Array.from(chartView.list.querySelectorAll("button:disabled"))
          .some(button => button.textContent?.startsWith("Sending to Lidarr"))) {
          pollCountryCharts(data, true);
          return;
        }
        updateChart(updated);
        chartDirty = false;
        pollCountryCharts(updated);
      } catch (error) {
        if (version === recommendationRequestVersion && error.name !== "AbortError") pollCountryCharts(data, true);
      }
    }, soon || pending || active ? 15_000 : 300_000);
  }

  function popularAlbumSection(data: CountryCharts) {
    const open = document.createElement("a");
    open.id = "open-popular";
    open.href = "/discover/popular-albums";
    open.textContent = "View all ";
    const arrow = document.createElement("span");
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "→";
    open.append(arrow);
    const { section, heading, list } = releaseShelf("recommendation-charts", "Popular albums right now", [], open);
    section.classList.add("popular-albums");
    list.id = "popular-list";
    list.setAttribute("aria-roledescription", "carousel");
    const description = document.createElement("div");
    description.className = "weekly-source popular-albums-source";
    const icon = document.createElement("img");
    icon.src = "/icons/apple-music.svg";
    icon.width = icon.height = 17;
    icon.alt = "";
    const sourceLabel = document.createElement("span");
    description.append(icon, sourceLabel);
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
    [["all", "All chart albums"], ["recent", "New & popular · last 6 months"]].forEach(([value, text]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      filter.append(option);
    });
    filter.value = recommendationChartFilter;
    filterLabel.append(filter);
    const message = document.createElement("p");
    message.className = "message";
    message.setAttribute("role", "status");
    const carouselControls = document.createElement("div");
    carouselControls.className = "followed-release-controls";
    const previous = document.createElement("button");
    const next = document.createElement("button");
    for (const [button, id, name, direction] of [
      [previous, "popular-previous", "Previous albums", -1],
      [next, "popular-next", "Next albums", 1],
    ] as const) {
      button.id = id;
      button.className = "outline";
      button.type = "button";
      button.setAttribute("aria-label", name);
      button.setAttribute("aria-controls", list.id);
      button.addEventListener("click", () => moveAlbums(list, direction));
      carouselControls.append(button);
    }
    heading.append(carouselControls);
    open.addEventListener("click", event => {
      if (!isPlainPrimaryClick(event)) return;
      event.preventDefault();
      chartReturnPosition = { left: list.scrollLeft, top: window.scrollY };
      window.dispatchEvent(new Event("melodarr-open-popular"));
    });
    function controls() {
      if (!list.clientWidth || list.classList.contains("following-grid")) return;
      const end = list.scrollWidth - list.clientWidth;
      carouselControls.hidden = end <= 1;
      previous.disabled = list.scrollLeft <= 1;
      next.disabled = list.scrollLeft >= end - 1;
    }
    list.addEventListener("scroll", controls, { passive: true });
    const resize = new ResizeObserver(controls);
    resize.observe(list);
    navigateAlbums(list);

    let rendered: string[] = [];
    const render = (resetPosition = false) => {
      const chart: ChartState = data.popularCharts?.[country.value] || (country.value === "us" ? data.popularChart : null) || {};
      const countryName = country.value === "jp" ? "Japan" : "US";
      const albums = data.popularAlbumsByCountry?.[country.value]
        || (country.value === "us" ? data.popularAlbums : []) || [];
      const items = albums.filter(item => filter.value === "all" || item.recentRelease);
      sourceLabel.textContent = "Apple Music · " + items.length + (items.length === 1 ? " album" : " albums")
        + (chart.stale ? " · Last saved chart" : chart.status === "partial" ? " · Some albums are still being matched" : "");
      items.forEach((item, index) => {
        const signature = JSON.stringify(item);
        if (rendered[index] === signature) return;
        const card = albumCard({
          ...item, artist: item.artist || "", type: item.type || "Album", date: item.date || "",
          availability: !item.availability || item.availability === "unknown" ? "missing" : item.availability,
        });
        if (list.children[index]) list.children[index].replaceWith(card);
        else list.append(card);
        rendered[index] = signature;
      });
      while (list.children.length > items.length) list.lastElementChild!.remove();
      rendered.length = items.length;
      list.hidden = !items.length;
      message.hidden = !!items.length;
      if (!items.length) {
        message.textContent = country.value === "jp" && !data.popularCharts?.jp
          ? "Japan's chart is being prepared. It will appear when recommendations refresh."
          : chart.status === "refreshing"
            ? countryName + "'s chart is being prepared. It will appear here when ready."
            : chart.status === "unavailable"
              ? "The album chart couldn’t be loaded. Your personal recommendations are still available."
              : filter.value === "recent" ? "No recent chart albums. Try All chart albums." : "No matched chart albums right now.";
      }
      if (resetPosition) list.scrollTo({ left: 0, behavior: "instant" });
      controls();
    };
    filter.addEventListener("change", () => {
      recommendationChartFilter = filter.value;
      render(true);
    });
    country.addEventListener("change", () => {
      recommendationChartCountry = country.value;
      render(true);
    });
    const selectors = document.createElement("div");
    selectors.className = "popular-albums-controls";
    selectors.append(countryLabel, filterLabel);
    heading.insertBefore(description, open);
    heading.after(selectors);
    section.append(message);
    decorateRow(section, "charts");
    function update(nextData: CountryCharts) { data = nextData; render(); }
    render();
    function invalidate(id?: string) {
      Array.from(list.children).forEach((card, index) => {
        if (!id || (card as HTMLElement).dataset.itemId === id) rendered[index] = "";
      });
    }
    return { section, list, open, controls, update, invalidate, reset: () => resize.disconnect() };
  }

  function updateChart(data: CountryCharts) {
    latestChartData = data;
    if (!chartView) chartView = popularAlbumSection(data);
    else chartView.update(data);
    $("#popular-loading").hidden = true;
    mountChart();
  }

  function mountChart() {
    if (!chartView) return;
    const { section, list, open, controls } = chartView;
    const grid = $("#popular");
    const discover = $("#discover");
    if (!grid.classList.contains("active") && !discover.classList.contains("active")) return;
    const asGrid = grid.classList.contains("active");
    const wasGrid = grid.contains(section);
    list.classList.toggle("following-grid", asGrid);
    list.classList.toggle("recommendation-carousel", !asGrid);
    if (asGrid) {
      list.removeAttribute("aria-roledescription");
      list.removeAttribute("tabindex");
      delete section.dataset.recommendationRow;
      section.hidden = false;
      if (!wasGrid) grid.append(section);
    } else {
      list.setAttribute("aria-roledescription", "carousel");
      list.tabIndex = 0;
      section.dataset.recommendationRow = "charts";
      section.hidden = chartHidden;
      const results = $("#recommendation-results");
      if (!results.contains(section)) results.append(section);
      const position = chartReturnPosition;
      if (wasGrid) {
        chartReturnPosition = undefined;
        if (position) requestAnimationFrame(() => {
          if (!discover.classList.contains("active")) return;
          list.scrollTo({ left: position.left, behavior: "instant" });
          open.focus({ preventScroll: true });
          window.scrollTo({ top: position.top, behavior: "instant" });
          controls();
        });
      }
    }
    controls();
  }

  function onView(hidden: boolean) {
    chartHidden = hidden;
    mountChart();
    if (!chartVisible()) {
      clearTimeout(chartPoll);
      chartPoll = undefined;
    } else if (!chartPoll && latestChartData) pollCountryCharts(latestChartData, chartDirty);
  }

  function invalidateChart(id?: string) {
    chartView?.invalidate(id);
    chartDirty = true;
    if (latestChartData) pollCountryCharts(latestChartData, true);
  }
  document.addEventListener("visibilitychange", () => onView(chartHidden));

  async function loadRecommendations() {
    const version = ++recommendationRequestVersion;
    recommendationAbort?.abort();
    const controller = new AbortController();
    recommendationAbort = controller;
    clearTimeout(recommendationPoll);
    clearTimeout(chartPoll);
    chartPoll = undefined;
    const results = $("#recommendation-results");
    results.setAttribute("aria-busy", "true");
    const placeholder = document.createElement("div");
    placeholder.className = "recommendation-carousel followed-release-list recommendation-loading";
    placeholder.append(skeletonBlock("skeleton-art", 8));
    results.replaceChildren(placeholder, ...(chartView && results.contains(chartView.section) ? [chartView.section] : []));

    async function readFeed() {
      try {
        const data = await getJson<RecommendationFeed>("/api/discover", 30_000, controller.signal);
        if (version !== recommendationRequestVersion) return;
        placeholder.remove();
        if (data.pending) {
          recommendationPoll = setTimeout(readFeed, 15_000);
        }
        // A cold personal cache must not hold up the independently refreshed charts.
        const hadChart = Boolean(chartView);
        if (data.popularChart) { updateChart(data); pollCountryCharts(data); }
        if (data.pending && hadChart) {
          if (!data.sections?.length || results.querySelector(".discover-shelf:not(.popular-albums)")) return;
        }
        if (data.catalogStatus === "partial" || data.catalogStatus === "unavailable") {
          recommendationPoll = setTimeout(readFeed, 300_000);
        }
        const rows = document.createDocumentFragment();
        for (const section of data.sections || []) {
          if (Object.hasOwn(albumRows, section.id) && section.items.length) rows.append(albumRow(section));
        }
        if (chartView && !$("#popular").contains(chartView.section)) rows.append(chartView.section);
        results.replaceChildren(rows);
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
    recommendationChartFilter = "all";
    chartView?.reset();
    chartView?.section.remove();
    chartView = latestChartData = chartReturnPosition = undefined;
    $("#popular-loading").hidden = false;
    clearTimeout(chartPoll);
    chartPoll = undefined;
    chartDirty = false;
    recommendationAbort?.abort();
    clearTimeout(recommendationPoll);
    $("#recommendation-results").replaceChildren();
  }

  return { loadRecommendations, resetRecommendations, createSimilarArtistCard, onView, invalidateChart };
}

export type Recommendations = ReturnType<typeof createRecommendations>;
