import { showToast } from "../ui";
import type { PlexLink } from "./catalog";
import type { DiscoveryClient } from "./client";
import { createPlexIconLink } from "./links";

export interface RecordingState {
  status: "ready" | "not_requested" | "queued" | "requested" | "downloading" | "waiting_for_plex";
  available?: boolean;
  plex?: PlexLink;
  retrying?: boolean;
  downloadStatus?: { progress?: number } | null;
}

export interface TrackMatch {
  recordingMbid?: string;
  recordingState?: RecordingState;
  plex?: PlexLink | null;
}

function label(state: RecordingState) {
  if (state.available || state.status === "ready") return "In Plex";
  switch (state.status) {
    case "downloading": {
      const progress = state.downloadStatus?.progress;
      return typeof progress === "number" && Number.isFinite(progress)
        ? "Downloading " + Math.round(Math.max(0, Math.min(100, progress))) + "%"
        : "Downloading";
    }
    case "waiting_for_plex": return "Waiting for Plex";
    case "queued": return state.retrying ? "Retry queued" : "Queued";
    case "requested": return "Requested";
    default: return "";
  }
}

export function createTrackActions({ postJson }: DiscoveryClient, requested: () => void) {
  let session = new AbortController();
  const submitting = new Set<string>();
  // Newly revealed editions and a delayed MusicBrainz expansion can both
  // carry the pre-request snapshot. Keep accepted states for this query.
  const accepted = new Map<string, RecordingState>();

  function showState(host: HTMLElement, state: RecordingState, album = state.plex) {
    const focused = host.contains(document.activeElement);
    if ((state.available || state.status === "ready") && album?.url) {
      const link = createPlexIconLink(album);
      host.replaceChildren(link);
      if (focused) link.focus({ preventScroll: true });
      return;
    }
    const badge = document.createElement("span");
    badge.className = "recording-status";
    badge.dataset.state = state.available ? "ready" : state.status;
    badge.textContent = label(state);
    host.replaceChildren(badge);
    if (focused) host.closest("article")?.querySelector<HTMLElement>(".card-open")?.focus({ preventScroll: true });
  }

  function setBusy(action: HTMLButtonElement, busy: boolean) {
    // Native disabled drops keyboard focus before the response arrives.
    action.setAttribute("aria-disabled", String(busy));
    action.setAttribute("aria-busy", String(busy));
    action.textContent = busy ? "Requesting…" : "Request";
  }

  // A recording can appear on multiple releases in the same result set.
  function update(id: string, state?: RecordingState) {
    document.querySelectorAll<HTMLElement>("#results [data-recording]").forEach(host => {
      if (host.dataset.recording !== id) return;
      const action = host.querySelector("button");
      if (!action) return; // A newer search may already have a playable copy.
      if (state) showState(host, state);
      else setBusy(action, submitting.has(id));
    });
  }

  async function submit(id: string) {
    if (submitting.has(id)) return;
    const { signal } = session;
    submitting.add(id);
    update(id);
    let state: RecordingState;
    try {
      state = await postJson<RecordingState>("/api/music/recording/" + encodeURIComponent(id) + "/request", {}, signal);
      if (signal.aborted) return;
      if (!state || !label(state)) throw new Error("Unable to confirm this request. Please try again.");
    } catch (error) {
      if (signal.aborted) return;
      submitting.delete(id);
      update(id);
      showToast(error.message, true);
      return;
    }
    submitting.delete(id);
    accepted.set(id, state);
    update(id, state);
    requested();
    showToast(state.available ? "This track is already in Plex." : "Recording requested.");
  }

  function attach(card: HTMLElement, match: TrackMatch, title: string, artist?: string) {
    const { recordingMbid: id, recordingState: state } = match;
    if (!id || !state) return;
    const host = document.createElement("div");
    host.dataset.recording = id;
    host.setAttribute("aria-live", "polite");
    const current = state.status === "not_requested" && !state.available ? accepted.get(id) ?? state : state;
    if (label(current)) {
      showState(host, current, match.plex ?? current.plex);
    } else if (current.status === "not_requested") {
      const action = document.createElement("button");
      action.type = "button";
      action.className = "request";
      action.setAttribute("aria-label", "Request " + title + (artist ? " by " + artist : ""));
      action.title = "Request a release containing this exact recording";
      action.addEventListener("click", () => void submit(id));
      setBusy(action, submitting.has(id));
      host.append(action);
    } else return;
    card.append(host);
  }

  function reset() {
    session.abort();
    session = new AbortController();
    submitting.clear();
    accepted.clear();
  }

  return { attach, reset, beginQuery: () => accepted.clear() };
}
