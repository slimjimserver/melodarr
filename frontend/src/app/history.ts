import type { AdminRequest, AdminUserIdentity, JsonObject } from "../types";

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

export function appendRequestLifecycle(container: HTMLElement, item: JsonObject) {
  const status = String(item.requestStatus || "");
  if (!status) return;
  const lifecycle = document.createElement("span");
  lifecycle.className = `request-lifecycle ${status}`;
  const progress = Number((item.downloadStatus as JsonObject | undefined)?.progress || 0);
  lifecycle.textContent = status === "downloading"
    ? `Downloading ${progress}%`
    : status[0].toUpperCase() + status.slice(1);
  container.append(lifecycle);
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
