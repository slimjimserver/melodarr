import { $, showToast, skeletonBlock } from "../ui";
import { createCarouselArtwork } from "./artwork";
import { detailPath, interceptInternalLink } from "./links";
import type { DetailActions } from "./details";
import type { DiscoveryClient } from "./client";
import type { ArtistIdentity } from "./catalog";

export interface Recommendation extends ArtistIdentity {
  kind?: "artist" | "release-group";
  personalized?: boolean;
  recommendationSource?: string;
  type?: string;
  artist?: string;
  reason?: string;
  feedback?: string;
  availability?: string;
  availableInLidarr?: boolean;
  recentRelease?: boolean;
}

interface TastePreferences {
  mode: string;
  starterArtists?: ArtistIdentity[];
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
  popularAlbumsByCountry?: Record<string, Recommendation[]>;
  popularAlbums?: Recommendation[];
}

type TasteRow = { tag: string; albums: Recommendation[] };

interface RecommendationFeed extends CountryCharts {
  pending?: boolean;
  tastePreferences?: TastePreferences;
  refreshedAt: number;
  feedVersion: number;
  providerStatus?: Record<string, string>;
  catalogStatus?: string;
  requestStatus?: string;
  artists?: Recommendation[];
  albums?: Recommendation[];
  chartArtists?: Recommendation[];
  sections?: { id?: string; title: string; items: Recommendation[]; description: string }[];
  tagRows?: TasteRow[];
}

interface RecommendationMetrics {
  shown: number;
  opened: number;
  requested: number;
  played: number | null;
}

export function createRecommendations(
  { getJson, postJson }: DiscoveryClient,
  { showDetail, addDetailPrefetch, openRequestDialog, requestReleaseGroup }: DetailActions,
  decorateRow: (row: HTMLElement, key?: string) => void,
) {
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

  function recommendationActivity(
    item: { id?: string; kind?: string },
    action: "more" | "undo" | "dismiss" | "impression" | "open",
  ) {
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
        const data = await getJson<RecommendationMetrics>("/api/discover/metrics", 30_000, recommendationAbort?.signal);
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

  let nextCardId = 0;

  function createRecommendationCarouselCard(
    item: Recommendation,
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
    title.id = `recommendation-title-${++nextCardId}`;
    title.textContent = item.name;
    const subtitle = document.createElement("span");
    subtitle.textContent = kind === "artist" ? (item.type || "Artist") : [item.artist, item.type].filter(Boolean).join(" · ");
    info.append(title, subtitle);
    // Include the visible action so a change such as Request → Queued is announced too.
    function labelAction(button: HTMLButtonElement, action: string) {
      button.id = `${title.id}-${action}`;
      button.setAttribute("aria-labelledby", `${button.id} ${title.id}`);
    }
    const detailKind = kind === "artist" ? "artist" : "release-group";
    const openLink = document.createElement("a");
    openLink.className = "recommendation-open";
    openLink.href = detailPath(detailKind, item.id);
    openLink.setAttribute("aria-label", `Open details for ${item.name}`);
    openLink.append(artwork, ...(personalized ? [] : [source]), info);
    if (personalized) {
      const reason = document.createElement("p");
      reason.className = "recommendation-reason";
      reason.textContent = item.reason || "";
      openLink.append(reason);
      openLink.addEventListener("click", () => {
        recommendationActivity(item, "open").catch(() => {});
      });
    }
    interceptInternalLink(openLink, () => showDetail(detailKind, item.id));
    addDetailPrefetch(openLink, detailKind, item.id);
    card.append(openLink);
    const requestButton = document.createElement("button");
    labelAction(requestButton, "request");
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
      labelAction(more, "more");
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
      labelAction(dismiss, "dismiss");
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
    items: Recommendation[],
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

  function tastePreferencesPanel(preferences: TastePreferences) {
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
    let selected: ArtistIdentity[] = [...(preferences.starterArtists || [])];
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
        const result = await getJson<{ results: ArtistIdentity[] }>(
          `/api/search?type=artist&q=${encodeURIComponent(query)}`, 30_000, signal,
        );
        if (!current() || version !== searchVersion) return;
        matches.replaceChildren();
        (result.results || []).slice(0, 10).forEach((artist) => {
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
        const saved = await postJson<{ message: string }>("/api/discover/preferences", { mode: mixValue(), starterArtists: selected }, signal);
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

  function popularAlbumSection(data: CountryCharts) {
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
      const chart: ChartState = data.popularCharts?.[country.value] || (country.value === "us" ? data.popularChart : null) || {};
      const countryName = country.value === "jp" ? "Japan" : "US";
      const updated = chart.updated ? new Date(chart.updated) : null;
      description.textContent = `From Apple Music’s ${countryName} Top 100, matched to albums you can request.`
        + (updated && !Number.isNaN(updated.getTime()) ? ` Chart updated ${updated.toLocaleDateString()}.` : "")
        + (chart.stale ? " Showing the last chart we could load; a retry is scheduled."
          : chart.status === "partial" ? " Some albums are still being matched." : "");
      results.querySelectorAll("[data-personal-recommendation]").forEach(stopRecommendationTracking);
      const albums = data.popularAlbumsByCountry?.[country.value]
        || (country.value === "us" ? data.popularAlbums : []) || [];
      const items = albums.filter((item) =>
        (filter.value === "all" || item.recentRelease)
        && recommendationFeedback.get(`${item.kind}:${item.id}`) !== "dismiss",
      );
      results.replaceChildren();
      if (items.length) {
        const row = recommendationRow("Chart albums", items.map((item) => ({ ...item, personalized: true })), "release-group");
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
    decorateRow(section, "charts");
    render();
    return section;
  }

  function deferredTasteRows(rows: TasteRow[]) {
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
      const data = await getJson<RecommendationFeed>("/api/discover", 30_000, controller.signal);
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
      const singles = albums.filter((album) => /single/i.test(album.type || ""));
      const otherReleases = albums.filter((album) => !/single/i.test(album.type || ""));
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
        sections.forEach((section) => {
          const row = recommendationRow(section.title,
            section.items.map((item) => ({ ...item, personalized: true })), "release-group");
          const description = document.createElement("p");
          description.className = "recommendation-description";
          description.textContent = section.description;
          row.querySelector("h3")?.after(description);
          decorateRow(row, section.id);
          results.append(row);
        });
        if (data.popularChart) results.append(popularAlbumSection(data));
        if (!sections.length && !data.popularAlbums?.length
            && !Object.values(data.popularAlbumsByCountry || {}).some((albums) => Array.isArray(albums) && albums.length)) {
          message.textContent = "No new picks yet. Link your listening history to get personalized recommendations." + retryNotice;
        }
        if (["partial", "unavailable"].includes(data.catalogStatus || "")) message.textContent += " Some familiar-artist albums couldn’t be checked; we’ll retry shortly.";
        if (data.requestStatus === "unavailable") message.textContent += " Request-based suggestions are temporarily unavailable; we’ll retry shortly.";
        if (data.requestStatus === "similarity-unconfigured") message.textContent += " An administrator can connect Last.fm to add similar-artist discoveries from your requests.";
        const chartArtists = data.chartArtists;
        if (chartArtists?.length) {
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
              browse.append(recommendationRow("Popular on Last.fm", chartArtists, "artist"));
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
      const tagRows = (data.tagRows || []).filter((row) => row.albums?.length);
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
    const button = $<HTMLButtonElement>("#load-recommendations");
    const version = recommendationRequestVersion;
    button.disabled = true;
    try {
      const data = await postJson<{ message: string }>("/api/discover/refresh", {}, recommendationAbort?.signal);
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

  function resetRecommendations() {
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
    recommendationAbort?.abort();
    clearTimeout(recommendationPoll);
    $("#recommendation-results").replaceChildren();
  }

  return { loadRecommendations, resetRecommendations, createRecommendationCarouselCard };
}

export type Recommendations = ReturnType<typeof createRecommendations>;
