import type { AdminRequest, AdminUserIdentity, JsonObject, RequestProgress, RequestStage } from "../types";

function animeRequestContexts(item: JsonObject) {
  const slug = String(item.animeSlug || item.anime_slug || "");
  const explicit = slug
    ? [{
        slug,
        name: String(item.animeName || item.anime_name || "Anime"),
        path: String(item.animePath || ""),
        themeId: String(item.themeId || item.theme_id || ""),
        themeLabel: String(item.themeLabel || item.theme_label || "Theme"),
      }]
    : [];
  const linked = explicit.length ? [] : (item.animeThemes || [])
    .map((link: JsonObject) => ({
      slug: String(link.animeSlug || link.anime_slug || ""),
      name: String(link.animeName || link.anime_name || "Anime"),
      path: String(link.animePath || link.anime_path || ""),
      themeId: String(link.themeId || link.theme_id || ""),
      themeLabel: String(link.themeLabel || link.theme_label || "Theme"),
    }))
    .filter((link: JsonObject) => Boolean(link.slug));
  const seen = new Set<string>();
  return [...explicit, ...linked].filter((link) => {
    const key = `${link.slug}:${link.themeId}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function createAnimeHistoryLinks(item: JsonObject) {
  const contexts = animeRequestContexts(item);
  if (!contexts.length) return undefined;
  const links = document.createDocumentFragment();
  contexts.forEach((context, index) => {
    if (index) links.append(document.createTextNode(" · "));
    const link = document.createElement("a");
    link.className = "history-anime-context";
    const hash = context.themeId ? `#theme-${encodeURIComponent(context.themeId)}` : "";
    link.href = context.path || `/anime/${encodeURIComponent(context.slug)}${hash}`;
    link.textContent = `${context.name} · ${context.themeLabel}`;
    links.append(link);
  });
  return links;
}

const stageNames: Record<RequestStage, string> = {
  requested: "Requested",
  lidarr: "Added to Lidarr",
  searching: "Searching",
  downloading: "Downloading",
  plex: "Waiting for Plex",
  available: "Available",
};

function renderProgress(panel: HTMLElement, progress: RequestProgress, admin: boolean) {
  const timeline = document.createElement("ol");
  timeline.className = "request-progress-steps";
  timeline.setAttribute("aria-label", "Request stages");
  const current = progress.steps.indexOf(progress.stage);
  progress.steps.forEach((step, index) => {
    const point = document.createElement("li");
    point.textContent = stageNames[step];
    if (index < current) point.className = "complete";
    if (index === current) point.setAttribute("aria-current", "step");
    timeline.append(point);
  });
  const detail = document.createElement("p");
  detail.textContent = progress.detail;
  panel.append(timeline, detail);

  const info = progress.diagnostics;
  if (!admin || !info) return;
  const diagnostics = document.createElement("dl");
  diagnostics.setAttribute("aria-label", "Administrator diagnostics");
  const field = (label: string, value?: string | number) => {
    if (value === undefined) return;
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = String(value);
    diagnostics.append(term, description);
  };
  field("Lidarr", info.library);
  field("Tracks", info.tracks);
  field("Plex", info.plex);
  field("Job", info.command);
  field("Attempts", info.attempts);
  if (info.retryAt) field("Next retry", joinedDate(info.retryAt)?.toLocaleString());
  panel.append(diagnostics);
}

let progressId = 0;

/** Keep the compact badge on older responses. Expand details only when requested. */
export function appendRequestLifecycle(
  copy: HTMLElement, row: HTMLElement,
  item: Pick<AdminRequest, "requestStatus" | "downloadStatus" | "progress"> & { name?: string },
  admin: boolean,
) {
  const progress = item.progress;
  const stage = progress?.stage;
  const status = stage === "lidarr" && item.requestStatus === "queued" ? "queued" : stage || item.requestStatus;
  if (!status) return;
  const badge = document.createElement("span");
  badge.className = `request-lifecycle ${status}`;
  const percent = item.downloadStatus?.progress;
  badge.textContent = status === "downloading" && typeof percent === "number"
    ? `Downloading ${Math.round(Math.max(0, Math.min(100, percent)))}%`
    : status === "queued" ? "Queued" : stageNames[status];
  if (!progress) {
    copy.append(badge);
    return;
  }

  const button = document.createElement("button");
  button.type = "button";
  button.className = "request-progress-toggle";
  button.setAttribute("aria-label", `Request progress for ${item.name}, ${badge.textContent}`);
  button.setAttribute("aria-expanded", "false");
  button.append(badge);
  const panel = document.createElement("div");
  panel.id = `request-progress-${++progressId}`;
  panel.className = "request-progress";
  panel.hidden = true;
  button.setAttribute("aria-controls", panel.id);
  button.addEventListener("click", () => {
    if (!panel.childElementCount) renderProgress(panel, progress, admin);
    panel.hidden = !panel.hidden;
    button.setAttribute("aria-expanded", String(!panel.hidden));
  });
  copy.append(button);
  row.append(panel);
}

export function adminUserDisplayName(user: AdminUserIdentity) {
  if (user.userType === "plex") {
    return user.plexUsername || user.username || user.plexEmail || "Plex user";
  }
  return user.localUsername || user.username || "Local user";
}

/** Use the unique local identity for routes; Plex display names may collide. */
export function adminUserRouteUsername(user: AdminUserIdentity) {
  return user.localUsername || user.username;
}

export function adminRequestDisplayName(item: AdminRequest) {
  return item.requester.userType === "automation"
    ? "Automation API"
    : adminUserDisplayName(item.requester);
}

export function createUserAvatar(user: AdminUserIdentity, large = false) {
  const avatar = document.createElement("span");
  avatar.className = `user-avatar${large ? " user-avatar-large" : ""}`;
  const displayName = adminUserDisplayName(user);
  avatar.textContent = displayName.slice(0, 1).toLocaleUpperCase() || "?";
  if (user.plexAvatar) {
    const image = document.createElement("img");
    image.src = user.plexAvatar;
    image.alt = "";
    image.loading = "lazy";
    image.decoding = "async";
    image.addEventListener("error", () => image.remove(), { once: true });
    avatar.append(image);
  }
  return avatar;
}

export function joinedDate(value: number | string) {
  const numeric = Number(value);
  const date = Number.isFinite(numeric)
    ? new Date(numeric * (numeric < 10_000_000_000 ? 1_000 : 1))
    : new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date;
}
