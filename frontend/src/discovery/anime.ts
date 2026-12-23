import { $, isPlainPrimaryClick, showToast } from "../ui";
import { loadArtworkWhenNear, loadDetailCover, resetDetailCover } from "./artwork";
import { createServiceIconLink, detailPath, interceptInternalLink, releaseGroupDisplayTitle } from "./links";
import type { DetailActions, DetailKind, DetailView } from "./details";
import type { DiscoveryClient, DiscoverySession } from "./client";
import type { Cards } from "./cards";
import { animeCandidatePlexLink, requestStatusLabel, updateAnimeCandidateAction } from "./availability";
import type { ReleaseGroup, ReleaseGroupDetail } from "./catalog";
import type {
  AnimeAssociation,
  AnimeDetail,
  AnimeMapping,
  AnimeProposal,
  AnimeResolution,
  AnimeResource,
  AnimeSeriesDetail,
  AnimeSong,
  AnimeTheme,
  Episode,
  MappingChange,
} from "./anime-types";

type AnimeResolutionWatcher = {
  slug: string;
  data: AnimeDetail;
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

function animeThemeKind(theme: AnimeTheme) {
  const type = String(theme.type || "").toLowerCase();
  if (type === "op" || type.startsWith("open")) return "opening";
  if (type === "ed" || type.startsWith("end")) return "ending";
  return "other";
}

function animeThemeLabel(theme: AnimeTheme) {
  if (theme.label) return String(theme.label);
  const kind = animeThemeKind(theme);
  const prefix = kind === "opening" ? "Opening" : kind === "ending" ? "Ending" : "Theme";
  return theme.sequence === undefined || theme.sequence === null || theme.sequence === ""
    ? prefix
    : `${prefix} ${theme.sequence}`;
}

function formatEpisodeRange(value: Episode) {
  if (typeof value === "number" || typeof value === "string") return String(value);
  const start = value.start ?? value.from ?? value.begin;
  const end = value.end ?? value.to ?? value.stop;
  if (start !== undefined && end !== undefined && String(start) !== String(end)) {
    return `${start}–${end}`;
  }
  return String(start ?? end ?? value.label ?? "");
}

function animeEpisodes(episodes: AnimeTheme["episodes"]) {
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
    range = formatEpisodeRange(episodes);
  } else {
    range = String(episodes).trim();
  }
  if (!range) return "";
  if (/^episodes?\b/i.test(range)) return range;
  return `${range.includes(",") || range.includes("–") || range.includes("-") ? "Episodes" : "Episode"} ${range}`;
}

function animeArtistNames(song: AnimeSong) {
  return (song.artists || [])
    .map((artist) => typeof artist === "string" ? artist : artist.name)
    .filter(Boolean)
    .join(", ");
}

function animeMappingState(mapping: AnimeMapping | undefined, unavailable = false) {
  const state = String(mapping?.state || mapping?.status || "").toLowerCase();
  if (["resolved", "matched", "mapped"].includes(state)) return "resolved";
  if (["ambiguous", "candidates", "choose"].includes(state)) return "ambiguous";
  if (["unmatched", "not-found", "not_found", "none"].includes(state)) return "unmatched";
  if (["failed", "error"].includes(state)) return "failed";
  return unavailable ? "unavailable" : "pending";
}

function animeMappingProvenance(mapping: AnimeMapping | undefined, state: string) {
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
  if (state === "ambiguous") return "Automatic · possible matches";
  if (method === "recording-search") return "Automatic · recording match";
  if (method === "artist-discography-title") return "Automatic · artist/title match";
  if (state === "resolved") return "Automatic match";
  return "Automatic lookup";
}

function musicBrainzThemeSearchUrl(theme: AnimeTheme) {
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

function createAnimeMappingField(theme: AnimeTheme, initialValue = "") {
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

function proposalReleaseGroupId(proposal: AnimeProposal | null | undefined) {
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

function animeResourceEntries(resources: AnimeDetail["resources"]) {
  if (Array.isArray(resources)) return resources;
  if (!resources || typeof resources !== "object") return [];
  return Object.entries(resources).map(([name, value]) => (
    typeof value === "string" ? { name, url: value } : { name, ...value }
  ));
}

function safeAnimeResourceUrl(resource: AnimeResource) {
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

function animeSeriesEntries(series: AnimeDetail["series"]) {
  const entries = Array.isArray(series) ? series : series ? [series] : [];
  return entries.map((entry) => typeof entry === "string" ? { name: entry } : entry)
    .filter((entry) => entry && (entry.name || entry.title));
}

function animeExternalLinks(data: AnimeDetail) {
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

function animeAssociationLabel(association: AnimeAssociation) {
  if (association.themeLabel) return String(association.themeLabel);
  const kind = String(association.themeType || "").toLowerCase();
  const prefix = kind === "op" || kind.startsWith("open")
    ? "Opening"
    : kind === "ed" || kind.startsWith("end") ? "Ending" : "Theme";
  return association.sequence === undefined || association.sequence === null
    ? prefix
    : `${prefix} ${association.sequence}`;
}

function animeAssociationPath(association: AnimeAssociation) {
  const slug = String(association.animeSlug || "");
  const suppliedPath = String(association.animePath || "").split("#", 1)[0];
  const base = suppliedPath.startsWith("/anime/")
    ? suppliedPath
    : slug ? detailPath("anime", slug) : "";
  const themeId = String(association.themeId || "");
  return base && themeId ? `${base}#theme-${encodeURIComponent(themeId)}` : base;
}

export function releaseAnimeRequestContext(data: ReleaseGroupDetail) {
  const associations = data.animeThemes || [];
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

export function createAnimePages(
  session: DiscoverySession,
  view: DetailView,
  { getJson, postJson }: DiscoveryClient,
  { showDetail, addDetailPrefetch, requestReleaseGroup }: DetailActions,
  { createCard }: Cards,
  detailNavigationState: (kind: DetailKind, id: string) => object,
  invalidateAssociations: (ids: string[]) => void,
) {
  const { api } = session;
  const { captureDetailActionContext, isCurrentDetailAction } = view;
  let animeResolutionWatcher: AnimeResolutionWatcher | undefined;
  const animeDetailUi = new Map<string, AnimeDetailUiState>();

  function animeRequestContext(theme: AnimeTheme) {
    return {
      animeSlug: String(view.currentDetail?.id || view.currentAnime?.slug || ""),
      animeName: String(view.currentAnime?.name || ""),
      themeId: String(theme.id || ""),
      themeLabel: animeThemeLabel(theme),
      songId: String(theme.song?.id || ""),
      songTitle: String(theme.song?.title || ""),
    };
  }

  function createAnimeReleaseCandidate(
    candidate: ReleaseGroup,
    theme: AnimeTheme,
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

  function updateAnimeThemeMapping(theme: AnimeTheme, payload: MappingChange) {
    const affectedReleaseGroupIds = [theme.mapping, payload.mapping]
      .flatMap((mapping) => [
        mapping?.preferredReleaseGroupId,
        ...(mapping?.releaseGroups || []).map((group) => group.id),
      ])
      .filter((id): id is string => Boolean(id));
    invalidateAssociations(affectedReleaseGroupIds);
    if (payload.theme) Object.assign(theme, payload.theme);
    if (payload.mapping !== undefined) theme.mapping = payload.mapping || {};
    if (payload.myProposal !== undefined) theme.myProposal = payload.myProposal;
    if (payload.proposals !== undefined) theme.proposals = payload.proposals;
    if (payload.proposal !== undefined) theme.myProposal = payload.proposal;
    if (
      view.currentDetail?.kind === "anime"
      && view.currentAnime
      && (view.currentAnime.themes || []).includes(theme)
    ) {
      view.currentAnime.resolutionUnavailable = false;
      renderAnimeDetail(view.currentAnime);
    }
    if (payload.message) showToast(String(payload.message));
  }

  function createAnimeMappingEditor(
    theme: AnimeTheme,
    mapping: AnimeMapping | undefined,
    manageMappings: boolean,
  ) {
    const isAdmin = session.currentUser?.role === "admin";
    if (!theme.id || (isAdmin && !manageMappings)) return null;
    const details = document.createElement("details");
    details.className = "anime-mapping-editor";
    const summary = document.createElement("summary");
    const localMapping = mapping?.mappingSource === "local";
    const seedMapping = mapping?.mappingSource === "seed";
    const myProposal = theme.myProposal || mapping?.myProposal;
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

    const themeEndpoint = `/api/anime/${encodeURIComponent(String(view.currentDetail?.id || ""))}`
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
          ? await api<MappingChange>(endpoint, {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ releaseGroup: input.value.trim() }),
              signal: view.signal,
            })
          : await postJson<MappingChange>(endpoint, { releaseGroup: input.value.trim() }, view.signal);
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
          const payload = await api<MappingChange>(endpoint, {
            method: "DELETE",
            signal: view.signal,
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

  function createAnimeProposalReview(theme: AnimeTheme, mapping: AnimeMapping | undefined) {
    const proposals = theme.proposals || mapping?.proposals || [];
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
      const proposalEndpoint = `/api/anime/${encodeURIComponent(String(view.currentDetail?.id || ""))}`
        + `/themes/${encodeURIComponent(String(theme.id))}`
        + `/mapping-proposals/${encodeURIComponent(String(proposal.id || ""))}`;
      const finish = async (approved: boolean) => {
        approve.disabled = true;
        reject.disabled = true;
        const action = captureDetailActionContext();
        try {
          const payload = approved
            ? await postJson<MappingChange>(`${proposalEndpoint}/approve`, {}, view.signal)
            : await api<MappingChange>(proposalEndpoint, { method: "DELETE", signal: view.signal });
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

  function createAnimeMapping(theme: AnimeTheme, unavailable = false, manageMappings = false) {
    const mapping = theme.mapping;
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

    const directGroups = mapping?.releaseGroups || mapping?.candidates || [];
    const recordingGroups = (mapping?.recordingCandidates || [])
      .flatMap((candidate) => candidate.releaseGroups || []);
    const groups = [...directGroups, ...recordingGroups].filter(
      (group, index, all) => group?.id && all.findIndex((candidate) => candidate?.id === group.id) === index,
    );
    const automaticMatchMethod = String(mapping?.matchMethod || "");
    const canConfirmCandidate = session.currentUser?.role === "admin"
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
      const endpoint = `/api/anime/${encodeURIComponent(String(view.currentDetail?.id || ""))}`
        + `/themes/${encodeURIComponent(String(theme.id))}/mapping`;
      try {
        const payload = await api<MappingChange>(endpoint, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            confirmAutomatic: true,
            releaseGroup: releaseGroupId,
          }),
          signal: view.signal,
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
      // An ordered candidate list alone is not a recommendation.
      recommendedId = preferredIds.find(id => groups.some(group => String(group.id) === id))
        || (state === "resolved" ? String(groups[0].id) : "");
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
    const proposalReview = session.currentUser?.role === "admin" && manageMappings
      ? createAnimeProposalReview(theme, mapping)
      : null;
    if (proposalReview) container.append(proposalReview);
    const editor = createAnimeMappingEditor(theme, mapping, manageMappings);
    if (editor) container.append(editor);
    return container;
  }

  function createAnimeThemeCard(
    theme: AnimeTheme,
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
    (theme.song?.artists || []).forEach((artist) => {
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

  function appendAnimeSeriesLinks(container: Element, series: AnimeDetail["series"]) {
    const entries = animeSeriesEntries(series);
    if (!entries.length) return;
    const seriesCopy = document.createElement("p");
    seriesCopy.className = "anime-series-links";
    seriesCopy.append("Series: ");
    entries.forEach((entry, index) => {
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

  function renderAnimeDetail(data: AnimeDetail) {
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

    const slug = String(data.slug || view.currentDetail?.id || "");
    let ui = animeDetailUi.get(slug);
    if (!ui) {
      ui = { initialized: false, manageMappings: false, openSections: new Set() };
      animeDetailUi.set(slug, ui);
    }
    if (session.currentUser?.role === "admin") {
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

    const grouped: Record<string, Array<{ theme: AnimeTheme; index: number }>> = {
      opening: [], ending: [], other: [],
    };
    (data.themes || []).forEach((theme: AnimeTheme, index: number) => {
      grouped[animeThemeKind(theme)].push({ theme, index });
    });
    const sequenceOrder = (first: { theme: AnimeTheme; index: number }, second: { theme: AnimeTheme; index: number }) => {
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

  function renderAnimeSeriesDetail(data: AnimeSeriesDetail) {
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
    const slug = String(data.slug || view.currentDetail?.id || "");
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
    anime.forEach((entry) => {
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

  function createArtistAnimeActionCard(association: AnimeAssociation, link: HTMLAnchorElement) {
    const card = document.createElement("article");
    card.className = "artist-anime-action-card artist-card";
    // Keep the navigation anchor and request action as separate controls.
    link.querySelector(".release-anime-theme-arrow")?.remove();
    const actions = document.createElement("div");
    actions.className = "artist-anime-actions";
    const groups = association.releaseGroups || [];
    let selected = groups.find(group => group.preferred)
      || groups.find(group => group.fullyAvailableInLidarr)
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

  function createAnimeThemeRow(association: AnimeAssociation, songFirst: boolean) {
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
    return songFirst && association.releaseGroups?.length
      ? createArtistAnimeActionCard(association, link) : link;
  }

  function createReleaseAnimeThemes(associations: AnimeAssociation[]) {
    const section = document.createElement("section");
    section.className = "release-anime-themes";
    const heading = document.createElement("h2");
    heading.textContent = "Featured in anime";
    const list = document.createElement("div");
    list.className = "release-anime-theme-list";
    associations.forEach((association) => {
      const row = createAnimeThemeRow(association, false);
      if (row) list.append(row);
    });
    section.append(heading, list);
    return section;
  }

  function stopAnimeResolution() {
    if (animeResolutionWatcher?.timer) clearTimeout(animeResolutionWatcher.timer);
    animeResolutionWatcher?.observer?.disconnect();
    animeResolutionWatcher = undefined;
  }

  function applyAnimeResolution(watcher: AnimeResolutionWatcher, payload: AnimeResolution) {
    const mappings = payload.mappings || {};
    let changed = false;
    (watcher.data.themes || []).forEach((theme: AnimeTheme) => {
      const mapping = mappings[String(theme.id)];
      if (!mapping) return;
      if (JSON.stringify(theme.mapping) !== JSON.stringify(mapping)) {
        theme.mapping = mapping;
        theme.resolutionUnavailable = false;
        changed = true;
      }
    });
    if (changed && view.currentDetail?.kind === "anime" && view.currentDetail.id === watcher.slug) {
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
    (watcher.data.themes || []).forEach((theme: AnimeTheme) => {
      if (
        watcher.requestedThemeIds.has(String(theme.id))
        && animeMappingState(theme.mapping) === "pending"
      ) {
        theme.resolutionUnavailable = true;
      }
    });
    if (view.currentDetail?.kind === "anime" && view.currentDetail.id === watcher.slug) {
      renderAnimeDetail(watcher.data);
    }
  }

  function scheduleAnimeResolutionPoll(watcher: AnimeResolutionWatcher, delay = 1_000) {
    if (
      animeResolutionWatcher !== watcher
      || watcher.generation !== view.generation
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
      || watcher.generation !== view.generation
    ) return;
    watcher.attempts += 1;
    try {
      const payload = await getJson<AnimeResolution>(
        `/api/anime/${encodeURIComponent(watcher.slug)}/resolution`,
        30_000,
        view.signal,
      );
      if (
        animeResolutionWatcher !== watcher
        || watcher.generation !== view.generation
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
        && watcher.generation === view.generation
      ) markAnimeResolutionUnavailable(watcher);
    }
  }

  function requestAnimeThemeResolution(watcher: AnimeResolutionWatcher, themeId: string) {
    if (
      animeResolutionWatcher !== watcher
      || watcher.generation !== view.generation
      || watcher.requestedThemeIds.has(themeId)
    ) return;
    watcher.requestedThemeIds.add(themeId);
    const theme = (watcher.data.themes || [])
      .find((candidate) => String(candidate.id) === themeId);
    if (theme) theme.resolutionUnavailable = false;
    watcher.attempts = 0;
    postJson<AnimeResolution>(`/api/anime/${encodeURIComponent(watcher.slug)}/resolve`, {
      themeIds: [themeId],
    }, view.signal)
      .then((payload) => {
        if (
          animeResolutionWatcher !== watcher
          || watcher.generation !== view.generation
        ) return;
        const polling = applyAnimeResolution(watcher, payload);
        if (polling) scheduleAnimeResolutionPoll(watcher);
      })
      .catch(() => {
        if (
          animeResolutionWatcher !== watcher
          || watcher.generation !== view.generation
        ) return;
        if (theme) theme.resolutionUnavailable = true;
        renderAnimeDetail(watcher.data);
      });
  }

  function observeAnimeThemeCards() {
    const watcher = animeResolutionWatcher;
    if (!watcher || view.currentDetail?.kind !== "anime" || view.currentDetail.id !== watcher.slug) return;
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

  function startAnimeResolution(data: AnimeDetail) {
    stopAnimeResolution();
    const slug = String(data.slug || view.currentDetail?.id || "");
    if (!slug || !(data.themes || []).length) return;
    const themeCount = (data.themes || []).length;
    const watcher: AnimeResolutionWatcher = {
      slug,
      data,
      attempts: 0,
      // MusicBrainz is intentionally rate-limited. Larger anime catalogs need
      // a longer polling window so their background mappings can finish.
      maxAttempts: Math.max(30, Math.min(300, themeCount * 4)),
      generation: view.generation,
      requestedThemeIds: new Set(
        (data.themes || [])
          .filter((theme: AnimeTheme) => (
            theme.mapping && animeMappingState(theme.mapping) !== "pending"
          ))
          .map((theme: AnimeTheme) => String(theme.id)),
      ),
    };
    animeResolutionWatcher = watcher;
    observeAnimeThemeCards();
  }

  return {
    createAnimeThemeRow,
    createReleaseAnimeThemes,
    renderAnimeDetail,
    renderAnimeSeriesDetail,
    startAnimeResolution,
    stopAnimeResolution,
    clearUi: () => animeDetailUi.clear(),
  };
}

export type AnimePages = ReturnType<typeof createAnimePages>;
