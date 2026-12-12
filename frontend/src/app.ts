type JsonObject = Record<string, any>;
type AppForm = HTMLFormElement & {
  username: HTMLInputElement;
  password: HTMLInputElement;
  remember: HTMLInputElement;
  listenbrainzUsername: HTMLInputElement;
  lastfmUsername: HTMLInputElement;
  invitationLink: HTMLInputElement;
};
type MelodarrSettingsForm = HTMLFormElement & {
  applicationTitle: HTMLInputElement;
  applicationUrl: HTMLInputElement;
  apiKey: HTMLInputElement;
};
interface AppElement extends HTMLElement {
  value: string;
  placeholder: string;
  checked: boolean;
  disabled: boolean;
  open: boolean;
  selectedOptions: HTMLCollectionOf<HTMLOptionElement>;
  hostname: HTMLInputElement;
  port: HTMLInputElement;
  useSsl: HTMLInputElement;
  externalUrl: HTMLInputElement;
  monitor: HTMLSelectElement;
  monitorNewItems: HTMLSelectElement;
  searchForMissingAlbums: HTMLInputElement;
  remember: HTMLInputElement;
  reset(): void;
  close(): void;
  showModal(): void;
  src: string;
  alt: string;
  fetchPriority: string;
}
type AccountPage = "profile" | "requests" | "general" | "linked-accounts" | "notifications" | "invitations";
type AppView = "discover" | "detail" | "library" | "settings" | "account" | "rooms";
type SettingsPage = "services" | "notifications" | "requests" | "users" | "jobs";
type ThemeName = "midnight" | "warm";

interface CurrentUser {
  id?: number;
  username: string;
  role: "admin" | "user";
  csrfToken?: string;
  authProvider?: "local" | "plex";
  plexLinked?: boolean;
  plexUsername?: string;
  plexEmail?: string;
  listenbrainzUsername?: string;
  lastfmUsername?: string;
  lastfmConfigured?: boolean;
  applicationTitle?: string;
  version?: string;
}

interface AdminUserIdentity {
  id: number;
  username: string;
  localUsername?: string;
  userType: "plex" | "local";
  role: "admin" | "user";
  plexUsername?: string;
  plexEmail?: string;
  plexAvatar?: string;
}

interface AdminUser extends AdminUserIdentity {
  requestCount: number;
  joinedAt: number | string;
  listenbrainzUsername?: string;
  lastfmUsername?: string;
  lastfmConfigured?: boolean;
}

interface AdminRequest {
  id: number | string;
  source: "user" | "automation";
  kind: "artist" | "release-group";
  mbid: string;
  name: string;
  artist_name?: string;
  release_type?: string;
  release_date?: string;
  created_at: number | string;
  availableInPlex: boolean;
  requestStatus?: string;
  downloadStatus?: { progress?: number };
  plexUrl?: string;
  plexampUrl?: string;
  animeSlug?: string;
  animeName?: string;
  themeId?: string | number;
  themeLabel?: string;
  songId?: string | number;
  songTitle?: string;
  anime_slug?: string;
  anime_name?: string;
  theme_id?: string | number;
  theme_label?: string;
  song_id?: string | number;
  song_title?: string;
  animeThemes?: AnimeThemeLink[];
  requester: AdminUserIdentity | {
    id: null;
    username: string;
    userType: "automation";
  };
}

function pushDeviceMetadata(): JsonObject {
  // This intentionally derives a small presentation label in the browser and
  // sends no raw user-agent string to the server.
  const navigatorWithHints = navigator as Navigator & { userAgentData?: { mobile?: boolean; platform?: string; brands?: Array<{ brand: string }> } };
  const userAgent = navigator.userAgent || "";
  const mobileHint = Boolean(navigatorWithHints.userAgentData?.mobile);
  const iPhone = /iPhone/i.test(userAgent);
  const iPad = /iPad/i.test(userAgent) || (/Macintosh/i.test(userAgent) && /Mobile/i.test(userAgent));
  const android = /Android/i.test(userAgent) || /Android/i.test(navigatorWithHints.userAgentData?.platform || "");
  const platform = navigatorWithHints.userAgentData?.platform || navigator.platform || "";
  const deviceName = iPhone ? "iPhone" : iPad ? "iPad" : android ? "Android Device" : mobileHint ? "Mobile Device" : "Desktop Device";
  const operatingSystem = iPhone || iPad ? "iOS" : android ? "Android" : /Win/i.test(platform) ? "Windows" : /Mac/i.test(platform) ? "macOS" : /Linux/i.test(platform) ? "Linux" : "Unknown";
  const brands = (navigatorWithHints.userAgentData?.brands || []).map((brand) => brand.brand).join(" ");
  const browser = /Edg|Edge/i.test(userAgent + brands) ? "Edge" : /Firefox/i.test(userAgent + brands) ? "Firefox" : /CriOS|Chrome|Chromium/i.test(userAgent + brands) ? "Chrome" : /Safari/i.test(userAgent) && (iPhone || iPad || mobileHint) ? "Mobile Safari" : /Safari/i.test(userAgent) ? "Safari" : "Unknown";
  const engine = iPhone || iPad ? "WebKit" : /AppleWebKit|Chrome|Chromium/i.test(userAgent + brands) ? "Blink" : /Gecko/i.test(userAgent) ? "Gecko" : "Unknown";
  return { deviceName, operatingSystem, browser, engine };
}

interface AnimeThemeLink {
  animeSlug?: string;
  animeName?: string;
  animePath?: string;
  themeId?: string | number;
  themeLabel?: string;
  themeType?: string;
  sequence?: string | number | null;
  songId?: string | number | null;
  songTitle?: string;
}

interface AdminRequestPagination {
  page: number;
  pageSize: number;
  total: number;
  totalPages: number;
}

type LastfmSettingsForm = HTMLFormElement & {
  apiKey: HTMLInputElement;
};

type MusicBrainzSettingsForm = HTMLFormElement & {
  baseUrl: HTMLInputElement;
  userAgent: HTMLInputElement;
  requestIntervalMs: HTMLInputElement;
};

interface PlexConnection extends JsonObject {
  uri: string;
  local: boolean;
  secure: boolean;
}

interface PlexServer extends JsonObject {
  id: string;
  name: string;
  connections: PlexConnection[];
}

interface LidarrDefaults extends JsonObject {
  rootFolderPath?: string;
  qualityProfileId?: number;
  metadataProfileId?: number;
  tags?: number[];
  monitor?: string;
  monitorNewItems?: string;
  searchForMissingAlbums?: boolean;
}

function $<T extends Element = AppElement>(selector: string): T {
  const element = document.querySelector<T>(selector);
  if (!element) throw new Error(`Required element not found: ${selector}`);
  return element;
}

function requiredDescendant<T extends Element>(parent: ParentNode, selector: string): T {
  const element = parent.querySelector<T>(selector);
  if (!element) throw new Error(`Required descendant not found: ${selector}`);
  return element;
}

function isPlainPrimaryClick(event: MouseEvent) {
  return (
    event.button === 0
    && !event.metaKey
    && !event.ctrlKey
    && !event.shiftKey
    && !event.altKey
    && !event.defaultPrevented
  );
}

function normalizeSearch(value: string) {
  return value
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLocaleLowerCase()
    .trim();
}

function isMobileDevice() {
  return /Android|iPhone|iPad|iPod/i.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

function mobilePlexDestination(plexUrl: string, plexampUrl: string) {
  return isMobileDevice() && plexampUrl
    ? { url: plexampUrl, label: "Open in Plexamp", openInNewTab: false }
    : { url: plexUrl, label: "Open in Plex", openInNewTab: true };
}

let lidarrOptions: JsonObject | undefined;
let lidarrDefaults: LidarrDefaults = {};
let currentUser: CurrentUser | undefined;
let showAccountPage: ((
  page?: AccountPage,
  updateHistory?: boolean,
  username?: string,
  requestPage?: number | string,
  requestQuery?: string,
  requestStatus?: string,
) => void) | undefined;
let invitationToken = "";
let setupPlexFlowToken = "";
let setupPlexServers: PlexServer[] = [];
let settingsPlexFlowToken = "";
let settingsPlexServers: PlexServer[] = [];
let maintenanceRefreshTimer: number | undefined;
let maintenanceRefreshInFlight = false;
let adminUsers: AdminUser[] = [];
let adminUsersRequest = 0;
let adminRequestsAbort: AbortController | undefined;
let adminRequestsTimer: number | undefined;
const emptyAdminPage: AdminRequestPagination = { page: 1, pageSize: 100, total: 0, totalPages: 0 };
let adminRequestsPagination = emptyAdminPage;
let discoveryLoad: Promise<void> | undefined;
let discoverySession: CurrentUser | undefined;
let accountRenderGeneration = 0;
let accountRenderAbort: AbortController | undefined;
let sessionExpiryHandled = false;
// Plex holdings tell a requester what is already available, so the library is
// readable by every account. Settings remains administrator-only.
const VIEWS_FOR_EVERY_USER = ["discover", "detail", "library", "account", "rooms"];

if ("scrollRestoration" in window.history) {
  window.history.scrollRestoration = "manual";
}

function resetPageScroll() {
  window.scrollTo({ top: 0, left: 0, behavior: "auto" });
}

function focusMainContent() {
  $<HTMLElement>("#main-content").focus();
}

/**
 * Restore pull-to-refresh for installed PWAs, where the browser's own gesture
 * is not consistently exposed. It only activates from the document top so it
 * cannot interfere with normal scrolling or horizontal carousels.
 */
function setupStandalonePullToRefresh() {
  const isStandalone = window.matchMedia("(display-mode: standalone)").matches
    || (navigator as Navigator & { standalone?: boolean }).standalone === true;
  if (!isStandalone) return;

  const indicator = document.querySelector<HTMLElement>("#pull-to-refresh");
  if (!indicator) return;
  let startY = 0;
  let tracking = false;
  const threshold = 84;

  document.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 1 || window.scrollY > 0) return;
    const target = event.target as Element | null;
    if (target?.closest("input, textarea, select, button, a, [contenteditable=true]")) return;
    startY = event.touches[0].clientY;
    tracking = true;
  }, { passive: true });

  document.addEventListener("touchmove", (event) => {
    if (!tracking) return;
    const distance = Math.max(0, event.touches[0].clientY - startY);
    if (!distance) return;
    if (distance > 8) event.preventDefault();
    const progress = Math.min(distance / threshold, 1);
    indicator.style.setProperty("--pull-progress", String(progress));
    indicator.classList.toggle("ready", distance >= threshold);
    indicator.classList.add("visible");
  }, { passive: false });

  document.addEventListener("touchend", () => {
    if (!tracking) return;
    const shouldRefresh = indicator.classList.contains("ready");
    tracking = false;
    indicator.classList.remove("ready", "visible");
    indicator.style.removeProperty("--pull-progress");
    if (shouldRefresh) window.location.reload();
  }, { passive: true });
}

function setMessage(element: Element, message: string, isError = false) {
  element.textContent = message;
  element.classList.add("message");
  element.classList.toggle("error", isError);
  if (element instanceof HTMLElement && element.classList.contains("service-state")) {
    element.dataset.state = isError ? "warning" : "idle";
  }
}

function setupTheme() {
  const button = $<HTMLButtonElement>("#theme-toggle");
  const label = requiredDescendant<HTMLElement>(button, ".theme-label");
  const storageKey = "melodarr-theme";

  const applyTheme = (theme: ThemeName, persist = false) => {
    const nextTheme: ThemeName = theme === "midnight" ? "warm" : "midnight";
    document.documentElement.dataset.theme = theme;
    label.textContent = theme === "midnight" ? "Midnight" : "Warm";
    button.setAttribute("aria-label", `Switch to ${nextTheme === "midnight" ? "Midnight" : "Warm"} theme`);
    button.title = `Switch to ${nextTheme === "midnight" ? "Midnight" : "Warm"} theme`;
    document.querySelector('meta[name="theme-color"]')?.setAttribute(
      "content",
      theme === "midnight" ? "#050506" : "#f6f0e7",
    );
    if (persist) {
      try {
        window.localStorage.setItem(storageKey, theme);
      } catch {
        // The selected theme still applies for this page when storage is
        // unavailable in a strict privacy mode.
      }
    }
  };

  applyTheme(document.documentElement.dataset.theme === "warm" ? "warm" : "midnight");
  button.addEventListener("click", () => {
    applyTheme(
      document.documentElement.dataset.theme === "midnight" ? "warm" : "midnight",
      true,
    );
  });
}

function loadDiscovery() {
  if (discoveryLoad) return discoveryLoad;
  discoveryLoad = new Promise<void>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = document.body.dataset.discoverySrc || "/static/discovery.js";
    script.async = true;
    script.addEventListener("load", () => resolve(), { once: true });
    script.addEventListener("error", () => {
      discoveryLoad = undefined;
      reject(new Error("We couldn’t finish loading the music browser. Please refresh and try again."));
    }, { once: true });
    document.body.append(script);
  });
  return discoveryLoad;
}

async function activateDiscovery() {
  const user = currentUser;
  if (!user) return false;
  await loadDiscovery();
  if (user !== currentUser) return false;
  if (discoverySession !== user) {
    discoverySession = user;
    window.dispatchEvent(new Event("melodarr-authenticated"));
  }
  return true;
}

function isDetailPath(pathname: string) {
  return /^\/(?:artists|albums|releases|anime|series)\/[^/]+\/?$/.test(pathname);
}

function pathNeedsDiscovery(pathname = window.location.pathname) {
  return pathname === "/" || pathname === "/discover" || isDetailPath(pathname);
}

function startDiscovery() {
  const path = window.location.pathname;
  void activateDiscovery().then(active => {
    // Back/Forward can reach a detail route before the lazy bundle has a popstate listener.
    if (active && path === window.location.pathname && isDetailPath(path)) {
      window.dispatchEvent(new Event("melodarr-restore-detail"));
    }
  }).catch((error) => showToast(error.message, true));
}

async function copyInputValue(input: HTMLInputElement) {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(input.value);
      return true;
    } catch {
      // Fall through to the synchronous copy path for denied permissions.
    }
  }
  try {
    input.select();
    input.setSelectionRange(0, input.value.length);
    return document.execCommand("copy");
  } catch {
    return false;
  }
}

/**
 * Announce the result of an action next to the reader's thumb.
 *
 * Request buttons can sit hundreds of rows down a discography, where a message
 * written into the page heading is never seen.
 */
function showToast(message: string, isError = false) {
  if (!message) return;
  const container = document.querySelector("#toasts");
  if (!container) return;
  const toast = document.createElement("div");
  toast.className = `toast${isError ? " error" : ""}`;
  toast.setAttribute("role", isError ? "alert" : "status");
  toast.textContent = message;
  container.append(toast);
  window.setTimeout(() => {
    toast.classList.add("leaving");
    toast.addEventListener("animationend", () => toast.remove(), { once: true });
  }, isError ? 7_000 : 4_500);
}

/** Build a shimmering stand-in with the same shape as the pending content. */
function skeletonBlock(className: string, count = 1) {
  const fragment = document.createDocumentFragment();
  for (let index = 0; index < count; index += 1) {
    const block = document.createElement("div");
    block.className = `skeleton ${className}`;
    fragment.append(block);
  }
  return fragment;
}

/** Give intentionally empty surfaces the same clear hierarchy as loaded content. */
function emptyState(title: string, copy: string) {
  const state = document.createElement("section");
  state.className = "empty-state";
  const heading = document.createElement("h2");
  heading.textContent = title;
  const description = document.createElement("p");
  description.textContent = copy;
  state.append(heading, description);
  return state;
}

function setServiceState(element: HTMLElement, text: string, state: "ready" | "idle" | "warning") {
  element.textContent = text;
  element.classList.remove("message", "error");
  element.dataset.state = state;
}

function applyApplicationIdentity(title?: string) {
  const applicationTitle = String(title || "Melodarr").trim() || "Melodarr";
  document.title = `${applicationTitle} — Music requests`;
  document.querySelectorAll<HTMLElement>(".brand span, .setup-brand span").forEach((element) => {
    element.textContent = applicationTitle;
  });
  document.querySelector<HTMLAnchorElement>(".brand")?.setAttribute(
    "aria-label",
    `${applicationTitle} home`,
  );
}

async function api<T = JsonObject>(url: string, options: RequestInit = {}): Promise<T> {
  const requestUser = currentUser;
  const requestOptions = { ...options };
  const method = (requestOptions.method || "GET").toUpperCase();
  const headers = new Headers(requestOptions.headers || {});
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && currentUser?.csrfToken) {
    headers.set("X-CSRF-Token", currentUser.csrfToken);
  }
  requestOptions.headers = headers;
  const response = await fetch(url, requestOptions);
  if (requestUser === currentUser) handleAuthenticationFailure(response);
  const responseText = await response.text();
  let body: T & { error?: string };
  try {
    body = (responseText ? JSON.parse(responseText) : {}) as T & { error?: string };
  } catch {
    const message = response.ok
      ? "We received an unexpected response. Please try again."
      : "We couldn’t complete that request. Please try again.";
    throw new Error(message);
  }

  if (!response.ok) {
    throw new Error(body.error || "We couldn’t complete that request. Please try again.");
  }
  return body;
}

/** Return an expired authenticated session to the sign-in screen exactly once. */
function handleAuthenticationFailure(response: Response) {
  if (response.status !== 401 || !currentUser || sessionExpiryHandled) return false;
  sessionExpiryHandled = true;
  window.dispatchEvent(new Event("melodarr-signed-out"));
  void showAuth({ resetPath: true });
  return true;
}

function wait(milliseconds: number) {
  return new Promise<void>((resolve) => window.setTimeout(resolve, milliseconds));
}

async function startPlexAuthentication(
  purpose: "login" | "server" | "link",
  message: Element,
  onComplete: (result: JsonObject) => Promise<void> | void,
  accountUsername?: string,
) {
  const popup = window.open(
    "",
    "Melodarr Plex Sign In",
    "popup=yes,scrollbars=yes,width=600,height=700",
  );
  if (!popup) {
    setMessage(message, "Allow popups for Melodarr, then try again.", true);
    return;
  }
  popup.document.title = "Opening Plex…";
  popup.document.body.textContent = "Opening secure Plex sign-in…";
  setMessage(message, "Opening secure Plex sign-in…");

  try {
    const started = await api("/api/auth/plex/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        purpose,
        ...(accountUsername ? { username: accountUsername } : {}),
      }),
    });
    popup.location.href = started.authorizationUrl;
    const deadline = Math.min(
      Number(started.expiresAt || (Date.now() / 1000) + 900) * 1000,
      Date.now() + 15 * 60 * 1000,
    );

    while (Date.now() < deadline) {
      if (popup.closed) {
        throw new Error("Plex sign-in was closed. Try again.");
      }
      const result = await api("/api/auth/plex/poll", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ flowToken: started.flowToken }),
      });
      if (!result.pending) {
        popup.close();
        await onComplete({ ...result, flowToken: started.flowToken });
        return;
      }
      await wait(1_000);
    }
    throw new Error("Plex sign-in expired before it was completed.");
  } catch (error) {
    popup.close();
    setMessage(message, error.message, true);
  }
}

function plexControlElements(scope: "setup" | "settings") {
  return {
    server: $<HTMLSelectElement>(`#${scope}-plex-server-select`),
    connection: $<HTMLSelectElement>(`#${scope}-plex-connection-select`),
  };
}

function populatePlexConnections(scope: "setup" | "settings", servers: PlexServer[]) {
  const controls = plexControlElements(scope);
  const server = servers.find((item) => item.id === controls.server.value) || servers[0];
  controls.connection.replaceChildren();
  (server?.connections || []).forEach((connection) => {
    const location = connection.local ? "local" : "remote";
    const security = connection.secure ? " · secure" : "";
    controls.connection.add(
      new Option(`${connection.uri} · ${location}${security}`, connection.uri),
    );
  });
  controls.connection.disabled = !server?.connections.length;
}

function populatePlexServers(scope: "setup" | "settings", servers: PlexServer[]) {
  const controls = plexControlElements(scope);
  controls.server.replaceChildren();
  servers.forEach((server) => controls.server.add(new Option(server.name, server.id)));
  controls.server.disabled = servers.length === 0;
  populatePlexConnections(scope, servers);
}

function selectedPlexConnection(scope: "setup" | "settings") {
  const controls = plexControlElements(scope);
  return {
    serverId: controls.server.value,
    connectionUri: controls.connection.value,
  };
}

function addSelectOptions(select: HTMLSelectElement, options: JsonObject[], labelKey: string, valueKey: string, selected: Array<string | number | undefined> = []) {
  const selectedValues = new Set(selected.map(String));
  select.replaceChildren();

  options.forEach((option) => {
    const label = option[labelKey] || option.path;
    const value = option[valueKey];
    select.add(new Option(label, value, false, selectedValues.has(String(value))));
  });
}

function populateOptionPicker(
  picker: HTMLElement,
  options: JsonObject[],
  labelKey: string,
  valueKey: string,
  selected: Array<string | number | undefined> = [],
) {
  const selectedValues = new Set(selected.map(String));
  picker.replaceChildren();

  options.forEach((option) => {
    const value = String(option[valueKey]);
    const choice = document.createElement("label");
    choice.className = "option-choice";

    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = value;
    input.checked = selectedValues.has(value);

    const label = document.createElement("span");
    label.textContent = String(option[labelKey] || option.path || value);
    choice.append(input, label);
    picker.append(choice);
  });
}

function selectedOptionPickerValues(selector: string) {
  return [...document.querySelectorAll<HTMLInputElement>(`${selector} input:checked`)]
    .map((input) => input.value);
}

function populateLidarrOptions(options: JsonObject) {
  lidarrOptions = options;
  addSelectOptions($("#default-root-folders"), options.rootFolders, "path", "path", [lidarrDefaults.rootFolderPath]);
  addSelectOptions($("#default-quality-profiles"), options.qualityProfiles, "name", "id", [lidarrDefaults.qualityProfileId]);
  addSelectOptions($("#default-metadata-profiles"), options.metadataProfiles, "name", "id", [lidarrDefaults.metadataProfileId]);
  populateOptionPicker($("#default-tags"), options.tags, "label", "id", lidarrDefaults.tags || []);
}

function populatePlexLibraries(libraries: JsonObject[], selected: Array<string | number> = []) {
  populateOptionPicker($("#plex-library-sections"), libraries, "title", "id", selected);
  $("#plex-libraries").disabled = libraries.length === 0;
}

function parseLidarrUrl(value: string) {
  try {
    const url = new URL(value);
    return { hostname: url.hostname, port: url.port || "8686", useSsl: url.protocol === "https:" };
  } catch {
    return { hostname: "", port: "8686", useSsl: false };
  }
}

async function refreshSettings(loadLidarrOptions = true) {
  const settings = await api("/api/settings");
  const { lidarr, plex } = settings;
  lidarrDefaults = lidarr.defaults || {};

  const melodarr = settings.melodarr || {};
  const melodarrForm = $<MelodarrSettingsForm>("#melodarr-settings");
  melodarrForm.applicationTitle.value = melodarr.applicationTitle || "Melodarr";
  melodarrForm.applicationUrl.value = melodarr.applicationUrl || "";
  melodarrForm.apiKey.value = melodarr.apiKey || "";
  melodarrForm.apiKey.type = "password";
  const toggleApiKeyButton = $<HTMLButtonElement>("#toggle-melodarr-api-key");
  toggleApiKeyButton.setAttribute("aria-pressed", "false");
  toggleApiKeyButton.setAttribute("aria-label", "Show API key");
  toggleApiKeyButton.title = "Show API key";
  const version = String(melodarr.version || "development");
  const versionBadge = $<HTMLAnchorElement>("#melodarr-version");
  versionBadge.textContent = `Version ${version}`;
  if (/^v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/.test(version)) {
    versionBadge.href = `https://github.com/slimjimserver/melodarr/releases/tag/${encodeURIComponent(version)}`;
    versionBadge.target = "_blank";
    versionBadge.rel = "noopener noreferrer";
    versionBadge.setAttribute("aria-label", `View Melodarr ${version} release notes`);
    versionBadge.title = `View ${version} release notes`;
  } else {
    versionBadge.removeAttribute("href");
    versionBadge.removeAttribute("target");
    versionBadge.removeAttribute("rel");
    versionBadge.removeAttribute("aria-label");
    versionBadge.removeAttribute("title");
  }
  applyApplicationIdentity(melodarr.applicationTitle);
  const regenerateButton = $<HTMLButtonElement>("#regenerate-melodarr-api-key");
  regenerateButton.disabled = Boolean(melodarr.apiKeyManagedByEnvironment);
  regenerateButton.title = melodarr.apiKeyManagedByEnvironment
    ? "Remove MELODARR_AUTOMATION_API_KEY to manage this key in Melodarr."
    : "";
  $("#melodarr-api-key-help").textContent = melodarr.apiKeyManagedByEnvironment
    ? "This key is supplied by MELODARR_AUTOMATION_API_KEY. Change that environment variable to rotate it."
    : "Send this secret in X-Api-Key when calling authenticated API endpoints.";

  const musicbrainz = settings.musicbrainz || {};
  const musicbrainzForm = $<MusicBrainzSettingsForm>("#musicbrainz-settings");
  musicbrainzForm.baseUrl.value = musicbrainz.baseUrl || "";
  musicbrainzForm.userAgent.value = musicbrainz.userAgent || "";
  musicbrainzForm.requestIntervalMs.value = String(
    musicbrainz.requestIntervalMs ?? 1100,
  );
  let musicbrainzState = "Self-hosted service";
  try {
    const host = new URL(musicbrainz.baseUrl).hostname;
    musicbrainzState = host === "musicbrainz.org"
      ? "Hosted service"
      : `Self-hosted · ${host}`;
  } catch {
    // Keep a useful fallback if the settings response is unexpectedly incomplete.
  }
  setServiceState($("#musicbrainz-state"), musicbrainzState, "ready");

  const lastfmConfigured = Boolean(settings.lastfm?.configured);
  setServiceState(
    $("#lastfm-state"),
    lastfmConfigured ? "API key configured" : "Not configured",
    lastfmConfigured ? "ready" : "idle",
  );
  const lastfmForm = $<LastfmSettingsForm>("#lastfm-settings");
  lastfmForm.apiKey.value = "";
  lastfmForm.apiKey.placeholder = lastfmConfigured
    ? "Enter a new key to replace the saved key"
    : "Last.fm API key";
  $("#clear-lastfm-key").hidden = !lastfmConfigured;

  setServiceState(
    $("#lidarr-state"),
    lidarr.configured ? `Connected · ${lidarr.url}` : "Not connected",
    lidarr.configured ? "ready" : "idle",
  );
  setServiceState(
    $("#plex-state"),
    plex.configured ? `Connected · ${plex.serverName || plex.url}` : "Not connected",
    plex.configured ? "ready" : "idle",
  );
  $("#connect-plex").firstChild!.textContent = plex.configured
    ? "Reconnect with "
    : "Sign in with ";
  const currentPlexConnection = $("#plex-current-connection");
  currentPlexConnection.hidden = !plex.configured;
  $("#plex-current-server").textContent =
    plex.serverName || (plex.configured ? "Plex Media Server" : "");
  $("#plex-current-url").textContent = plex.url || "";
  const selectedPlexLibraryIds = new Set(
    (plex.librarySectionIds || []).map((value: string | number) => String(value)),
  );
  const selectedPlexLibraryNames = (plex.libraries || [])
    .filter((library: JsonObject) => selectedPlexLibraryIds.has(String(library.id)))
    .map((library: JsonObject) => library.title);
  $("#plex-current-libraries").textContent =
    selectedPlexLibraryNames.join(", ") || (plex.configured ? "None selected" : "");
  populatePlexLibraries(plex.libraries || [], plex.librarySectionIds || []);

  const form = $<AppForm>("#lidarr-settings");
  form.apiKey.value = "";
  if (lidarr.url) {
    const connection = parseLidarrUrl(lidarr.url);
    form.hostname.value = connection.hostname;
    form.port.value = connection.port;
    form.useSsl.checked = connection.useSsl;
    form.externalUrl.value = lidarr.externalUrl || "";
    $("#lidarr-defaults").disabled = false;

    if (loadLidarrOptions) {
      try {
        populateLidarrOptions(await api("/api/lidarr/options"));
      } catch {
        // A saved configuration may no longer be reachable. The settings form
        // remains usable so the user can correct it.
      }
    }
  }

  form.monitor.value = lidarrDefaults.monitor || "all";
  form.monitorNewItems.value = lidarrDefaults.monitorNewItems || "all";
  form.searchForMissingAlbums.checked = lidarrDefaults.searchForMissingAlbums !== false;

  const status = $("#status");
  status.textContent = lidarr.configured
    ? `Lidarr connected${plex.configured ? " · Plex connected" : ""}`
    : "Connect Lidarr in Settings";
  status.className = `status ${lidarr.configured ? "ready" : "warn"}`;
}

async function refreshServiceStatus() {
  const services = await api("/api/health");
  if (typeof services.lidarr !== "boolean" || typeof services.plex !== "boolean") return;
  const status = $("#status");
  status.textContent = services.lidarr
    ? `Lidarr connected${services.plex ? " · Plex connected" : ""}`
    : "Connect Lidarr in Settings";
  status.className = `status ${services.lidarr ? "ready" : "warn"}`;
}

async function refreshAdminStartupState() {
  if (currentUser?.role !== "admin") return;
  if (window.location.pathname.startsWith("/settings")) {
    await refreshSettings(window.location.pathname === "/settings");
  } else {
    await refreshServiceStatus();
  }
}

async function refreshNotificationSettings() {
  if (currentUser?.role !== "admin") return;
  const globalForm = document.querySelector<HTMLFormElement>("#notification-global-settings");
  const emailForm = document.querySelector<HTMLFormElement>("#notification-email-settings");
  const pushForm = document.querySelector<HTMLFormElement>("#notification-web-push-settings");
  if (!globalForm || !emailForm || !pushForm) return;
  try {
    const config = await api("/api/settings/notifications");
    const state = $<HTMLElement>("#notification-state");
    setServiceState(state, config.enabled ? "Enabled" : "Disabled", config.enabled ? "ready" : "idle");
    const input = (form: HTMLFormElement, name: string) => requiredDescendant<HTMLInputElement | HTMLSelectElement>(form, `[name="${name}"]`);
    (input(globalForm, "enabled") as HTMLInputElement).checked = Boolean(config.enabled);
    (input(globalForm, "delaySeconds") as HTMLInputElement).value = String(config.delaySeconds || 0);
    (input(emailForm, "host") as HTMLInputElement).value = config.email?.host || "";
    (input(emailForm, "port") as HTMLInputElement).value = String(config.email?.port || 587);
    (input(emailForm, "encryption") as HTMLSelectElement).value = config.email?.encryption || "starttls";
    (input(emailForm, "username") as HTMLInputElement).value = config.email?.username || "";
    (input(emailForm, "senderName") as HTMLInputElement).value = config.email?.senderName || "";
    (input(emailForm, "sender") as HTMLInputElement).value = config.email?.sender || "";
    (input(emailForm, "password") as HTMLInputElement).value = "";
    (input(emailForm, "emailEnabled") as HTMLInputElement).checked = Boolean(config.email?.enabled);
    (input(pushForm, "contact") as HTMLInputElement).value = config.webPush?.contact || "";
    (input(pushForm, "webPushEnabled") as HTMLInputElement).checked = Boolean(config.webPush?.enabled);
    const bindSave = (form: HTMLFormElement, path: string, payload: () => JsonObject, success: string) => {
      if (form.dataset.bound) return;
      form.dataset.bound = "true";
      const message = requiredDescendant<HTMLElement>(form, ".form-message");
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        try { await api(path, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload()) }); setMessage(message, success); await refreshNotificationSettings(); }
        catch (error) { setMessage(message, error.message, true); }
      });
    };
    bindSave(globalForm, "/api/settings/notifications/global", () => ({ enabled: (input(globalForm, "enabled") as HTMLInputElement).checked, delaySeconds: (input(globalForm, "delaySeconds") as HTMLInputElement).value }), "Global notification settings saved.");
    bindSave(emailForm, "/api/settings/notifications/email", () => ({ enabled: (input(emailForm, "emailEnabled") as HTMLInputElement).checked, host: (input(emailForm, "host") as HTMLInputElement).value, port: (input(emailForm, "port") as HTMLInputElement).value, encryption: (input(emailForm, "encryption") as HTMLSelectElement).value, username: (input(emailForm, "username") as HTMLInputElement).value, senderName: (input(emailForm, "senderName") as HTMLInputElement).value, sender: (input(emailForm, "sender") as HTMLInputElement).value, password: (input(emailForm, "password") as HTMLInputElement).value }), "Email notification settings saved.");
    bindSave(pushForm, "/api/settings/notifications/web-push", () => ({ enabled: (input(pushForm, "webPushEnabled") as HTMLInputElement).checked, contact: (input(pushForm, "contact") as HTMLInputElement).value }), "Web Push notification settings saved.");
    const tests: Array<[HTMLFormElement, string]> = [[emailForm, "/api/settings/notifications/email/test"], [pushForm, "/api/settings/notifications/web-push/test"]];
    tests.forEach(([form, path]) => {
      if (form.dataset.testBound) return;
      form.dataset.testBound = "true";
      requiredDescendant<HTMLButtonElement>(form, ".notification-test").addEventListener("click", async () => {
        const message = requiredDescendant<HTMLElement>(form, ".form-message");
        try { const result = await api(path as string, { method: "POST" }); setMessage(message, result.message || "Test sent."); }
        catch (error) { setMessage(message, error.message, true); }
      });
    });
  } catch (error) { setMessage($<HTMLElement>("#notification-state"), error.message, true); }
}

function formatBytes(bytes: number) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const unit = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / (1024 ** unit);
  return `${value.toFixed(unit === 0 || value >= 10 ? 0 : 1)} ${units[unit]}`;
}

function tableCell(row: HTMLTableRowElement, value: string) {
  const cell = document.createElement("td");
  cell.textContent = value;
  row.append(cell);
  return cell;
}

async function refreshMaintenance() {
  if (currentUser?.role !== "admin") return;
  if (maintenanceRefreshInFlight) return;
  maintenanceRefreshInFlight = true;
  const jobsTable = $<HTMLTableSectionElement>("#jobs-table");
  const cacheTable = $<HTMLTableSectionElement>("#cache-table");
  const message = $("#maintenance-message");
  try {
    const data = await api("/api/settings/maintenance");
    jobsTable.replaceChildren();
    data.jobs.forEach((job: JsonObject) => {
      const row = document.createElement("tr");
      tableCell(row, job.name);
      const type = tableCell(row, "");
      const badge = document.createElement("span"); badge.className = "job-type"; badge.textContent = job.type; type.append(badge);
      tableCell(row, job.schedule);
      const statusCell = tableCell(row, "");
      const status = document.createElement("span");
      status.className = `job-status${job.running ? " running" : ""}`;
      if (job.running) {
        const progress = job.total ? ` · ${job.completed}/${job.total}` : "";
        status.textContent = `${job.phase && job.phase !== "idle" ? job.phase : "Running"}${progress}`;
      }
      else if (job.queued) status.textContent = `${job.queued} queued${job.retrying ? ` · ${job.retrying} retrying` : ""}`;
      else if (job.id === "plex-history" && job.lastError) {
        status.textContent = `Error · ${job.lastError}`;
      }
      else if (job.id === "plex-history" && job.lastCompletedAt) {
        const userCount = Number(job.users || 0);
        const stored = Number(job.stored || 0).toLocaleString();
        const users = userCount.toLocaleString();
        status.textContent = `${stored} listens · ${users} ${userCount === 1 ? "user" : "users"}`;
        const timing = [`Last ${new Date(Number(job.lastCompletedAt) * 1000).toLocaleString()}`];
        if (job.nextExecutionAt) {
          timing.push(`Next ${new Date(Number(job.nextExecutionAt) * 1000).toLocaleString()}`);
        }
        status.title = timing.join(" · ");
      }
      else if (job.nextExecutionAt) status.textContent = `Next ${new Date(job.nextExecutionAt * 1000).toLocaleString()}`;
      else status.textContent = "Idle";
      statusCell.append(status);
      const actions = tableCell(row, "");
      const run = document.createElement("button");
      run.type = "button"; run.className = "run-job"; run.textContent = job.running ? "Running…" : "Run now"; run.disabled = Boolean(job.running);
      run.addEventListener("click", async () => {
        run.disabled = true;
        try {
          const result = await api(`/api/settings/jobs/${encodeURIComponent(job.id)}/run`, { method: "POST" });
          setMessage(message, result.message);
          await refreshMaintenance();
        } catch (error) { setMessage(message, error.message, true); }
        finally { run.disabled = false; }
      });
      actions.append(run);
      jobsTable.append(row);
    });

    cacheTable.replaceChildren();
    data.caches.forEach((cache: JsonObject) => {
      const row = document.createElement("tr");
      tableCell(row, cache.name);
      tableCell(row, Number(cache.entries || 0).toLocaleString());
      tableCell(row, Number(cache.expired || 0).toLocaleString());
      tableCell(row, formatBytes(Number(cache.valueBytes || 0)));
      tableCell(row, cache.latestExpiry ? new Date(cache.latestExpiry * 1000).toLocaleString() : "On demand");
      const actions = tableCell(row, "");
      const flush = document.createElement("button");
      flush.type = "button"; flush.textContent = "Flush cache";
      flush.addEventListener("click", async () => {
        if (!window.confirm(`Flush ${cache.name}? It will be rebuilt as Melodarr uses it.`)) return;
        flush.disabled = true;
        try {
          const result = await api(`/api/settings/cache/${encodeURIComponent(cache.id)}/flush`, { method: "POST" });
          setMessage(message, result.message);
          await refreshMaintenance();
        } catch (error) { setMessage(message, error.message, true); }
        finally { flush.disabled = false; }
      });
      actions.append(flush);
      cacheTable.append(row);
    });
    $("#metadata-cache-size").textContent = `Metadata DB · ${formatBytes(data.metadataDatabaseBytes)}`;
  } catch (error) {
    setMessage(message, error.message, true);
  } finally {
    maintenanceRefreshInFlight = false;
  }
}

function showSettingsPage(page: SettingsPage, updateHistory = true) {
  if (currentUser?.role !== "admin") {
    if (maintenanceRefreshTimer !== undefined) window.clearInterval(maintenanceRefreshTimer);
    maintenanceRefreshTimer = undefined;
    return;
  }
  let currentTab: HTMLAnchorElement | undefined;
  document.querySelectorAll<HTMLAnchorElement>("[data-settings-page]").forEach((button) => {
    const isCurrent = button.dataset.settingsPage === page;
    if (isCurrent) currentTab = button;
    button.classList.toggle("active", isCurrent);
    button.setAttribute("aria-selected", String(isCurrent));
    button.tabIndex = isCurrent ? 0 : -1;
  });
  document.querySelectorAll<HTMLElement>(".settings-panel").forEach((panel) => {
    panel.hidden = panel.id !== `settings-${page}`;
  });
  if (maintenanceRefreshTimer !== undefined) window.clearInterval(maintenanceRefreshTimer);
  maintenanceRefreshTimer = undefined;
  if (page === "jobs") {
    refreshMaintenance();
    maintenanceRefreshTimer = window.setInterval(refreshMaintenance, 10_000);
  } else if (page === "notifications") {
    refreshNotificationSettings();
  } else if (page === "requests") {
    refreshAdminRequests();
  } else if (page === "users") {
    refreshAdminUsers();
  }
  if (updateHistory) {
    const path = page === "services" ? "/settings" : `/settings/${page}`;
    window.history.pushState({ view: "settings", settings: page }, "", path);
    resetPageScroll();
  }
  if (currentTab && window.matchMedia("(max-width: 700px)").matches) {
    window.requestAnimationFrame(() => currentTab?.scrollIntoView({ block: "nearest", inline: "center" }));
  }
}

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

function createAnimeHistoryLinks(item: JsonObject) {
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

function setupNavigation() {
  let activeAccountUsername = "";
  let activeAccountRequestPage: number | string = 1;
  let activeAccountRequestQuery = "";
  let activeAccountRequestStatus = "all";
  const tasteMutations = new Map<string, {
    owner: CurrentUser; included: boolean; previous: boolean; pending: boolean; message: string;
  }>();
  window.addEventListener("melodarr-signed-out", () => tasteMutations.clear());

  function setActiveAccountRoute(page: AccountPage | null) {
    document.querySelectorAll<HTMLAnchorElement>("[data-account-route]").forEach((link) => {
      const route = link.dataset.accountRoute as AccountPage;
      const username = activeAccountUsername || currentUser?.username;
      if (username) {
        link.href = accountPath(route, username, 1, false);
      }
      const isCurrent = page !== null && link.dataset.accountRoute === page;
      link.classList.toggle("active", isCurrent);
      if (isCurrent) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
  }

  function isOwnAccountUsername(username: string) {
    if (!currentUser) return false;
    const normalizedUsername = username.toLocaleLowerCase();
    const selfNames = currentUser.role === "admin"
      ? [currentUser.username]
      : [currentUser.username, currentUser.plexUsername];
    return selfNames
      .filter(Boolean)
      .some((candidate) => candidate!.toLocaleLowerCase() === normalizedUsername);
  }

  function updatePrimaryRequestsLinks() {
    if (!currentUser) return;
    const username = currentUser.username;
    document.querySelectorAll<HTMLAnchorElement>('[data-primary-account="requests"]').forEach((link) => {
      link.href = accountPath("requests", username, 1, false);
    });
  }

  function showView(view: AppView, updateHistory = true, accountPage: AccountPage | null = null) {
    if (!currentUser || (currentUser.role !== "admin" && !VIEWS_FOR_EVERY_USER.includes(view))) view = "discover";
    if (view !== "account") {
      accountRenderGeneration += 1;
      accountRenderAbort?.abort();
      accountRenderAbort = undefined;
    }
    document.querySelectorAll(".nav-link, .view").forEach((element) => element.classList.remove("active"));
    updatePrimaryRequestsLinks();
    // Both primary navigation bars share active state, with Requests mapped
    // to its existing account page rather than a separate application view.
    document.querySelectorAll<HTMLElement>("[data-view]").forEach((button) => {
      const isCurrent = button.dataset.primaryAccount === "requests"
        ? view === "account" && accountPage === "requests"
        : button.dataset.view === view;
      button.classList.toggle("active", isCurrent);
      if (isCurrent) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    $(`#${view}`).classList.add("active");
    if (view === "discover" && currentUser && discoverySession !== currentUser) {
      startDiscovery();
    }
    if (view !== "account") setActiveAccountRoute(null);
    if (view === "library") {
      window.dispatchEvent(new Event("melodarr-library-visible"));
    }
    if (view !== "settings" && maintenanceRefreshTimer !== undefined) {
      window.clearInterval(maintenanceRefreshTimer);
      maintenanceRefreshTimer = undefined;
    }

    if (updateHistory) {
      const path = view === "discover" ? "/" : `/${view}`;
      window.history.pushState({ view }, "", path);
    }
    window.dispatchEvent(new CustomEvent("melodarr-view-changed", { detail: view }));
    if (view === "rooms") {
      void import(document.body.dataset.roomsSrc || "/static/rooms.js").then((module) => {
        if (document.querySelector("#rooms.active") && currentUser) module.showHostRooms(currentUser.csrfToken || "");
      }).catch((error) => showToast(error.message, true));
    }
    resetPageScroll();
    focusMainContent();
  }

  function accountPath(
    page: AccountPage,
    username = activeAccountUsername || currentUser?.username || "",
    requestPage = activeAccountRequestPage,
    includeRequestFilters = true,
  ) {
    if (!currentUser) throw new Error("Account navigation requires an authenticated user.");
    const encodedUsername = encodeURIComponent(username);
    if (page === "profile") return `/${encodedUsername}`;
    if (page === "requests") {
      const query = new URLSearchParams();
      if (Number(requestPage) > 1) query.set("page", String(requestPage));
      if (includeRequestFilters && activeAccountRequestQuery) query.set("q", activeAccountRequestQuery);
      if (includeRequestFilters && activeAccountRequestStatus !== "all") query.set("status", activeAccountRequestStatus);
      return `/${encodedUsername}/requests${query.size ? `?${query}` : ""}`;
    }
    return `/${encodedUsername}/settings/${page}`;
  }

  function createHistoryItem(item: JsonObject, route: string, editableTaste = false) {
    const row = document.createElement("article");
    row.className = "history-item";
    const main = document.createElement("div");
    main.className = "history-main";
    row.append(main);

    const detailLink = document.createElement("div");
    detailLink.className = "history-detail";

    const copy = document.createElement("span");
    copy.className = "history-copy";
    const title = document.createElement("a");
    title.className = "history-title history-resource-link";
    title.href = `/${route}/${encodeURIComponent(item.mbid)}`;
    title.textContent = item.name;
    copy.append(title);

    if (route === "albums") {
      const releaseType = String(item.release_type || "");
      const metadata = [
        item.artist_name,
        releaseType ? releaseType[0].toUpperCase() + releaseType.slice(1) : "",
        item.release_date,
      ].filter(Boolean);
      if (metadata.length) {
        const secondary = document.createElement("span");
        secondary.className = "history-meta";
        secondary.textContent = metadata.join(" · ");
        copy.append(secondary);
      }
    }
    const animeLinks = createAnimeHistoryLinks(item);
    if (animeLinks) copy.append(animeLinks);

    const requestedAtDate = new Date(Number(item.created_at) * 1000);
    const requestedAt = document.createElement("time");
    requestedAt.className = "history-request-date";
    requestedAt.dateTime = requestedAtDate.toISOString();
    requestedAt.textContent = requestedAtDate.toLocaleDateString();
    detailLink.append(copy, requestedAt);
    main.append(detailLink);
    appendRequestLifecycle(copy, item);
    if (editableTaste && item.id !== undefined) {
      const owner = currentUser!;
      const requestId = String(item.id);
      const remembered = tasteMutations.get(requestId);
      if (remembered && (remembered.owner !== owner || (!remembered.pending && remembered.included === (item.use_for_recommendations !== 0 && item.use_for_recommendations !== false)))) {
        // Once a fresh read acknowledges a save, use server state again.
        tasteMutations.delete(requestId);
      }
      row.dataset.tasteRequestId = requestId;
      const label = document.createElement("label");
      label.className = "request-taste-toggle";
      const toggle = document.createElement("input");
      toggle.type = "checkbox";
      toggle.checked = item.use_for_recommendations !== 0 && item.use_for_recommendations !== false;
      label.append(toggle, "Use for recommendations");
      toggle.setAttribute("aria-describedby", "request-taste-help");
      const status = document.createElement("span");
      status.className = "field-help";
      status.setAttribute("aria-live", "polite");
      const controls = document.createElement("div");
      controls.className = "request-taste-controls";
      controls.append(label, status);
      row.append(controls);
      const sync = () => {
        const mutation = tasteMutations.get(requestId);
        if (mutation?.owner !== owner) return;
        toggle.checked = mutation.included;
        // Keep keyboard focus during saving; the change guard below prevents
        // further mutations while aria-disabled communicates the pending state.
        if (mutation.pending) toggle.setAttribute("aria-disabled", "true");
        else toggle.removeAttribute("aria-disabled");
        status.textContent = mutation.message;
      };
      // A pending save belongs to the request, not to a particular card node.
      row.addEventListener("request-taste-updated", sync);
      sync();
      toggle.addEventListener("change", async () => {
        const included = toggle.checked;
        const existing = tasteMutations.get(requestId);
        if (existing?.owner === owner && existing.pending) {
          toggle.checked = existing.included;
          return;
        }
        const mutation = { owner, included, previous: !included, pending: true, message: "Saving…" };
        tasteMutations.set(requestId, mutation);
        const updateVisibleCards = () => {
          if (currentUser !== owner || tasteMutations.get(requestId) !== mutation) return;
          document.querySelectorAll<HTMLElement>("#account-content [data-taste-request-id]").forEach(card => {
            if (card.dataset.tasteRequestId === requestId) card.dispatchEvent(new Event("request-taste-updated"));
          });
        };
        updateVisibleCards();
        try {
          await api("/api/discover/request-influence", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ requestId: item.id, useForRecommendations: included }),
          });
          mutation.message = included ? "This request shapes your picks." : "Excluded from your taste profile. Your request is unchanged.";
          if (currentUser === owner) window.dispatchEvent(new Event("melodarr-recommendations-changed"));
        } catch (error) {
          mutation.included = mutation.previous;
          mutation.message = "Couldn’t save this preference. Please try again.";
        } finally {
          mutation.pending = false;
          updateVisibleCards();
        }
      });
    }


    if (item.availableInPlex) {
      const destination = mobilePlexDestination(
        String(item.plexUrl || ""),
        String(item.plexampUrl || ""),
      );
      const plexBadge: HTMLElement = destination.url
        ? document.createElement("a")
        : document.createElement("span");
      plexBadge.className = "history-plex";
      plexBadge.title = destination.url ? destination.label : "Available in Plex";
      plexBadge.setAttribute("aria-label", plexBadge.title);
      if (plexBadge instanceof HTMLAnchorElement) {
        plexBadge.href = destination.url;
        if (destination.openInNewTab) {
          plexBadge.target = "_blank";
          plexBadge.rel = "noreferrer";
        }
      }
      const icon = document.createElement("img");
      icon.src = "/icons/plex.svg";
      icon.alt = "";
      plexBadge.append(icon);
      main.append(plexBadge);
    }
    row.querySelectorAll<HTMLElement>('a, input[type="checkbox"]').forEach(control => {
      const identity = control instanceof HTMLAnchorElement ? `link:${control.getAttribute("href")}` : "recommendations";
      control.dataset.requestFocusKey = JSON.stringify([route, item.id ?? item.mbid, identity]);
    });
    return row;
  }

  async function renderAccount(page: AccountPage) {
    const user = currentUser;
    if (!user) return;
    const targetUsername = activeAccountUsername || user.username;
    const targetRequestPage = activeAccountRequestPage;
    const isOwnAccount = isOwnAccountUsername(targetUsername);
    const accountApiPath = (path: string) => `${path}?username=${encodeURIComponent(targetUsername)}`;
    const renderGeneration = ++accountRenderGeneration;
    accountRenderAbort?.abort();
    const controller = new AbortController();
    accountRenderAbort = controller;
    const isCurrentRender = () => (
      renderGeneration === accountRenderGeneration
      && currentUser === user
      && activeAccountUsername === targetUsername
    );
    const content = $("#account-content");
    $("#account-title").textContent = page === "profile" ? "Profile" : page.split("-").map((word) => word[0].toUpperCase() + word.slice(1)).join(" ");
    setActiveAccountRoute(page);
    document.querySelectorAll<HTMLElement>("[data-account-owner-only]").forEach((element) => {
      element.hidden = element.classList.contains("admin-only")
        ? user.role !== "admin"
        : !isOwnAccount && user.role !== "admin";
    });
    document.querySelectorAll<HTMLElement>("[data-account-self-only]").forEach((element) => {
      element.hidden = !isOwnAccount;
    });
    content.replaceChildren();
    const message = document.createElement("p");
    message.className = "message";
    message.textContent = "Loading…";
    content.append(message);
    try {
      if (page === "profile") {
        const data = await api(
          `/api/account/profile?username=${encodeURIComponent(targetUsername)}&page=1`,
          { signal: controller.signal },
        );
        if (!isCurrentRender()) return;
        content.replaceChildren();
        const identity = data.user as AdminUserIdentity;
        const section = document.createElement("section");
        section.className = "account-section profile-summary";
        const avatar = createUserAvatar(identity);
        avatar.classList.add("user-avatar-large");
        const copy = document.createElement("div");
        const heading = document.createElement("h2");
        heading.textContent = adminUserDisplayName(identity);
        const accountType = document.createElement("p");
        accountType.textContent = `${identity.userType === "plex" ? "Plex user" : "Local account"} · ${identity.role === "admin" ? "Administrator" : "User"}`;
        copy.append(heading, accountType);
        section.append(avatar, copy);

        content.append(section);
        if (user.role === "admin") {
          const roleForm = document.createElement("form");
          roleForm.className = "service-card account-form";
          roleForm.innerHTML = `
            <h2>Account access</h2>
            <label>
              Role
              <small class="account-role-help">Controls access to administrative settings.</small>
              <select name="role">
                <option value="user">User</option>
                <option value="admin">Administrator</option>
              </select>
            </label>
            <div class="form-actions">
              <p class="form-message"></p>
              <button>Save account access</button>
            </div>
          `;
          const roleSelect = requiredDescendant<HTMLSelectElement>(
            roleForm,
            'select[name="role"]',
          );
          const roleHelp = requiredDescendant<HTMLElement>(
            roleForm,
            ".account-role-help",
          );
          const roleMessage = requiredDescendant<HTMLElement>(
            roleForm,
            ".form-message",
          );
          const saveRole = requiredDescendant<HTMLButtonElement>(
            roleForm,
            "button",
          );
          const currentSession = user.id !== undefined
            ? user.id === identity.id
            : isOwnAccount;
          roleSelect.value = identity.role;
          roleSelect.disabled = currentSession;
          saveRole.disabled = currentSession;
          if (currentSession) {
            roleHelp.textContent = "You cannot change your own role while signed in.";
          }
          roleForm.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (currentSession) return;
            saveRole.disabled = true;
            setMessage(roleMessage, "Saving account access…");
            try {
              const result = await api<{ user: AdminUserIdentity; message?: string }>(
                `/api/admin/users/${encodeURIComponent(String(identity.id))}`,
                {
                  method: "PATCH",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ role: roleSelect.value }),
                },
              );
              identity.role = result.user.role;
              roleSelect.value = identity.role;
              accountType.textContent = `${identity.userType === "plex" ? "Plex user" : "Local account"} · ${identity.role === "admin" ? "Administrator" : "User"}`;
              adminUsers = adminUsers.map((candidate) => (
                candidate.id === identity.id
                  ? { ...candidate, role: identity.role }
                  : candidate
              ));
              setAdminUserStats();
              setMessage(roleMessage, result.message || "Account access saved.");
            } catch (error) {
              setMessage(roleMessage, error.message, true);
            } finally {
              saveRole.disabled = false;
            }
          });
          content.append(roleForm);
        }
      } else if (page === "requests") {
        content.replaceChildren();
        if (isOwnAccount) {
          const tasteHelp = document.createElement("p");
          tasteHelp.id = "request-taste-help";
          tasteHelp.className = "request-taste-help";
          tasteHelp.textContent = "Requested something for someone else? Turn off Use for recommendations to keep it out of your taste profile.";
          content.append(tasteHelp);
        }
        const searchForm = document.createElement("form");
        searchForm.className = "request-history-search";
        const searchInput = document.createElement("input");
        searchInput.type = "search";
        searchInput.placeholder = "Search artists, albums, or anime";
        searchInput.setAttribute("aria-label", "Search request history");
        searchInput.autocomplete = "off";
        searchInput.maxLength = 500;
        searchInput.value = activeAccountRequestQuery;
        const clear = document.createElement("button");
        clear.type = "button";
        clear.className = "outline";
        clear.textContent = "Clear";
        clear.setAttribute("aria-label", "Clear request search");
        clear.hidden = !searchInput.value;
        const statusLabel = document.createElement("label");
        statusLabel.className = "request-history-status";
        const statusName = document.createElement("span");
        statusName.textContent = "Request status";
        const statusSelect = document.createElement("select");
        for (const [value, label] of [["all", "All"], ["requested", "Requested"], ["available", "Available"]]) {
          const option = document.createElement("option");
          option.value = value;
          option.textContent = label;
          statusSelect.append(option);
        }
        statusSelect.value = activeAccountRequestStatus;
        statusLabel.append(statusName, statusSelect);
        const searchField = document.createElement("div");
        searchField.className = "request-history-search-field";
        const searchStatus = document.createElement("p");
        searchStatus.className = "request-search-status field-help";
        searchStatus.setAttribute("role", "status");
        const results = document.createElement("div");
        results.className = "request-history-results";
        searchField.append(searchInput, clear);
        searchForm.append(searchField, statusLabel);
        content.append(searchForm, searchStatus, results);
        let searchTimer: number | undefined;
        let searchGeneration = 0;
        let searchAbort: AbortController | undefined;
        let composing = false;
        const focusedResultKey = () => {
          const focused = document.activeElement;
          return focused instanceof HTMLElement && results.contains(focused)
            ? focused.dataset.requestFocusKey || "" : null;
        };
        const restoreResultFocus = (key: string | null, fallback: HTMLElement) => {
          if (key === null) return;
          const replacement = Array.from(results.querySelectorAll<HTMLElement>("[data-request-focus-key]"))
            .find(control => key && control.dataset.requestFocusKey === key);
          if (replacement && !replacement.matches(":disabled")) {
            const section = replacement.closest("details");
            if (section && !replacement.matches("summary")) section.open = true;
            replacement.focus();
          } else fallback.focus();
        };
        const disablePagination = () => {
          results.querySelectorAll<HTMLButtonElement>(".request-pagination button").forEach(button => { button.disabled = true; });
        };
        controller.signal.addEventListener("abort", () => {
          window.clearTimeout(searchTimer);
          searchAbort?.abort();
        });

        const renderResults = (data: JsonObject, query: string, requestStatus: string, focusFallback: HTMLElement) => {
          // Read focus at replacement time, rather than when loading began:
          // users can continue navigating while a response is pending.
          const focusKey = focusedResultKey();
          results.replaceChildren();
          const filtered = Boolean(query) || requestStatus !== "all";
          const emptyMessage = query ? "No matching requests."
            : requestStatus === "requested" ? "No requested items found."
            : requestStatus === "available" ? "No available items found." : "No requests yet.";
          const requestGroups: [string, JsonObject[], string][] = [
            ["Artists", data.requests?.artist || [], "artists"],
            ["Release groups", data.requests?.["release-group"] || [], "albums"],
          ];
          requestGroups.forEach(([title, requests, route]) => {
            const section = document.createElement("details");
            section.className = "account-section request-history-section";
            const summary = document.createElement("summary");
            summary.dataset.requestFocusKey = `section:${route}`;
            const heading = document.createElement("h2");
            const count = data.matchCounts?.[route === "artists" ? "artist" : "release-group"] ?? requests.length;
            section.open = filtered ? count > 0 : route === "albums";
            heading.textContent = filtered ? `${title} (${count.toLocaleString()})` : title;
            summary.append(heading);
            const list = document.createElement("div"); list.className = "results";
            if (!requests.length) {
              const empty = document.createElement("p");
              empty.className = "message";
              empty.textContent = filtered && count > 0 ? "No matching requests on this page." : emptyMessage;
              list.append(empty);
            }
            requests.forEach((item: JsonObject) => list.append(createHistoryItem(item, route, isOwnAccount)));
            section.append(summary, list); results.append(section);
          });

          const pagination = data.pagination || {
            page: activeAccountRequestPage,
            pageSize: 100,
            total: requestGroups.reduce((total, [, requests]) => total + requests.length, 0),
            totalPages: 1,
          };
          const paginationControls = document.createElement("nav");
          paginationControls.className = "request-pagination";
          paginationControls.setAttribute("aria-label", "Request history pages");
          const previous = document.createElement("button");
          previous.type = "button";
          previous.className = "outline";
          previous.textContent = "Previous";
          previous.disabled = pagination.page <= 1;
          const status = document.createElement("span");
          status.textContent = pagination.total
            ? `Page ${pagination.page.toLocaleString()} of ${pagination.totalPages.toLocaleString()} · ${pagination.total.toLocaleString()} requests`
            : "No requests";
          setMessage(searchStatus, filtered
            ? pagination.total ? `${pagination.total.toLocaleString()} matching requests.` : emptyMessage
            : "");
          const next = document.createElement("button");
          next.type = "button";
          next.className = "outline";
          next.textContent = "Next";
          next.disabled = pagination.totalPages === 0 || pagination.page >= pagination.totalPages;
          const showRequestPage = (nextPage: number) => {
            showAccountPage?.("requests", true, targetUsername, nextPage, query, requestStatus);
          };
          previous.addEventListener("click", () => showRequestPage(pagination.page - 1));
          next.addEventListener("click", () => showRequestPage(pagination.page + 1));
          paginationControls.append(previous, status, next);
          results.append(paginationControls);
          restoreResultFocus(focusKey, focusFallback);
        };

        const loadResults = async (query: string, requestPage: number | string, requestStatus: string, focusFallback: HTMLElement = searchInput) => {
          searchAbort?.abort();
          const generation = ++searchGeneration;
          const fetchController = new AbortController();
          searchAbort = fetchController;
          disablePagination();
          results.setAttribute("aria-busy", "true");
          setMessage(searchStatus, query ? "Searching…" : "Loading…");
          try {
            const rawPage = String(requestPage);
            if (rawPage !== rawPage.trim() || !/^[1-9][0-9]*$/.test(rawPage) || rawPage.length > 17 || BigInt(rawPage) > ((2n ** 63n - 1n) / 100n) + 1n) {
              throw new Error("Page must be a positive integer.");
            }
            const params = new URLSearchParams({ username: targetUsername, page: String(requestPage) });
            if (query) params.set("q", query);
            params.set("status", requestStatus);
            let data = await api(`/api/account/profile?${params}`, { signal: fetchController.signal });
            if (!isCurrentRender() || generation !== searchGeneration) return;
            if (Number(requestPage) > Math.max(1, data.pagination?.totalPages ?? 1)) {
              activeAccountRequestPage = 1;
              window.history.replaceState({ account: "requests", username: targetUsername, page: 1 }, "", accountPath("requests", targetUsername, 1));
              params.set("page", "1");
              data = await api(`/api/account/profile?${params}`, { signal: fetchController.signal });
            }
            if (!isCurrentRender() || generation !== searchGeneration) return;
            renderResults(data, query, requestStatus, focusFallback);
          } catch (error) {
            if (error.name !== "AbortError" && isCurrentRender() && generation === searchGeneration) {
              const focusKey = focusedResultKey();
              results.replaceChildren();
              const validation = ["Page must be a positive integer.", "Search must be 500 characters or fewer.", "Status must be all, requested, or available."];
              setMessage(searchStatus, validation.includes(error.message) ? error.message : "Requests could not be loaded. Please try again.", true);
              restoreResultFocus(focusKey, focusFallback);
            }
          } finally {
            if (generation === searchGeneration) results.removeAttribute("aria-busy");
          }
        };
        const applySearch = (focusFallback: HTMLElement = searchInput) => {
          window.clearTimeout(searchTimer);
          if (!isCurrentRender() || composing) return;
          activeAccountRequestQuery = searchInput.value.trim();
          activeAccountRequestStatus = statusSelect.value;
          activeAccountRequestPage = 1;
          window.history.replaceState(
            { account: "requests", username: targetUsername, page: 1 }, "", accountPath("requests", targetUsername, 1),
          );
          void loadResults(activeAccountRequestQuery, 1, activeAccountRequestStatus, focusFallback);
        };
        const scheduleSearch = () => {
          clear.hidden = !searchInput.value;
          window.clearTimeout(searchTimer);
          searchAbort?.abort();
          searchGeneration += 1;
          disablePagination();
          if (!composing) searchTimer = window.setTimeout(applySearch, 250);
        };
        searchInput.addEventListener("compositionstart", () => { composing = true; scheduleSearch(); });
        searchInput.addEventListener("compositionend", () => { composing = false; scheduleSearch(); });
        searchInput.addEventListener("input", scheduleSearch);
        searchForm.addEventListener("submit", event => { event.preventDefault(); applySearch(); });
        statusSelect.addEventListener("change", () => applySearch(statusSelect));
        clear.addEventListener("click", () => {
          composing = false;
          searchInput.value = "";
          clear.hidden = true;
          searchInput.focus();
          applySearch();
        });
        await loadResults(activeAccountRequestQuery, targetRequestPage, activeAccountRequestStatus);
      } else if (page === "general") {
        const accountSettings = await api(accountApiPath("/api/account/settings"), {
          signal: controller.signal,
        });
        if (!isCurrentRender()) return;
        content.replaceChildren();
        const form = document.createElement("form") as AppForm; form.className = "service-card account-form";
        form.innerHTML = '<h2>General</h2><label>Username<input name="username" autocomplete="username" required></label><label>New password<small>Leave blank to keep your current password.</small><input name="password" type="password" autocomplete="new-password" minlength="12"></label><div class="form-actions"><p class="form-message"></p><button>Save general settings</button></div>';
        form.username.value = accountSettings.username;
        form.addEventListener("submit", async (event) => {
          event.preventDefault();
          const formMessage = requiredDescendant<HTMLElement>(form, ".form-message");
          try {
            const result = await api(accountApiPath("/api/account/general"), {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(Object.fromEntries(new FormData(form))),
            });
            const formStillActive = form.isConnected
              && activeAccountUsername === targetUsername;
            if (formStillActive) activeAccountUsername = result.username;
            if (isOwnAccount) {
              user.username = result.username;
              const accountMenu = $<HTMLAnchorElement>("#account-menu");
              accountMenu.textContent = result.username.slice(0, 1).toUpperCase();
              accountMenu.href = accountPath("profile");
              updatePrimaryRequestsLinks();
            }
            formMessage.textContent = result.message;
            if (formStillActive) {
              window.history.replaceState(
                { account: "general" },
                "",
                accountPath("general"),
              );
            }
          } catch (error) {
            setMessage(formMessage, error.message, true);
          }
        });
        content.append(form);
      } else if (page === "linked-accounts") {
        const accountSettings = await api(accountApiPath("/api/account/settings"), {
          signal: controller.signal,
        });
        if (!isCurrentRender()) return;
        content.replaceChildren();
        const form = document.createElement("form") as AppForm; form.className = "service-card account-form";
        form.innerHTML = `
          <h2>Linked accounts</h2>
          <fieldset>
            <legend>Plex</legend>
            <div class="linked-account-summary">
              <img src="/icons/plex.svg" width="42" height="42" alt="">
              <div>
                <strong id="account-plex-status"></strong>
                <small id="account-plex-detail"></small>
              </div>
              <button id="account-link-plex" class="plex-button" type="button">
                Link with <img src="/icons/plex.svg" alt="Plex">
              </button>
            </div>
            <p id="account-plex-message" class="form-message" aria-live="polite"></p>
          </fieldset>
          <fieldset>
            <legend>ListenBrainz</legend>
            <label>Username<small>Used to tailor recommendations. Leave blank to disconnect it.</small><input name="listenbrainzUsername" autocomplete="username" placeholder="your-listenbrainz-name"></label>
          </fieldset>
          <fieldset>
            <legend>Last.fm</legend>
            <label>Username<small>Used to tailor recommendations from your Last.fm listening history. An administrator manages the shared API key.</small><input name="lastfmUsername" autocomplete="username" placeholder="your-lastfm-name"></label>
          </fieldset>
          <div class="form-actions"><p class="form-message"></p><button>Save linked accounts</button></div>
        `;
        let plexLinked = Boolean(accountSettings.plexLinked);
        let plexUsername = accountSettings.plexUsername || "";
        let plexEmail = accountSettings.plexEmail || "";
        form.listenbrainzUsername.value = accountSettings.listenbrainzUsername || "";
        form.lastfmUsername.value = accountSettings.lastfmUsername || "";
        const plexStatus = requiredDescendant<HTMLElement>(form, "#account-plex-status");
        const plexDetail = requiredDescendant<HTMLElement>(form, "#account-plex-detail");
        const plexButton = requiredDescendant<HTMLButtonElement>(form, "#account-link-plex");
        const plexMessage = requiredDescendant<HTMLElement>(form, "#account-plex-message");
        const renderPlexLinkStatus = () => {
          if (plexLinked) {
            plexStatus.textContent = plexUsername || plexEmail || "Plex account linked";
            plexDetail.textContent = "You can sign in with either your local credentials or Plex.";
            plexButton.hidden = true;
          } else if (accountSettings.plexConfigured) {
            plexStatus.textContent = "Not linked";
            plexDetail.textContent = "Link a Plex account that has access to this server.";
            plexButton.hidden = false;
            plexButton.disabled = false;
          } else {
            plexStatus.textContent = "Plex is not configured";
            plexDetail.textContent = "An administrator must connect a Plex server first.";
            plexButton.hidden = false;
            plexButton.disabled = true;
          }
        };
        renderPlexLinkStatus();
        plexButton.addEventListener("click", async () => {
          plexButton.disabled = true;
          await startPlexAuthentication("link", plexMessage, async (result) => {
            plexLinked = true;
            plexUsername = result.plexUsername || "";
            plexEmail = result.plexEmail || "";
            if (isOwnAccount) {
              user.plexLinked = plexLinked;
              user.plexUsername = plexUsername;
              user.plexEmail = plexEmail;
            }
            renderPlexLinkStatus();
            setMessage(plexMessage, result.message);
          }, targetUsername);
          if (!plexLinked && accountSettings.plexConfigured) {
            plexButton.disabled = false;
          }
        });
        form.addEventListener("submit", async (event) => {
          event.preventDefault();
          const formMessage = requiredDescendant<HTMLElement>(form, ".form-message");
          setMessage(formMessage, "Saving linked accounts…");
          const submitController = new AbortController();
          accountRenderAbort?.abort();
          accountRenderAbort = submitController;
          const isCurrentSubmit = () => (
            isCurrentRender() && accountRenderAbort === submitController
          );
          try {
            const outcomes = await Promise.allSettled([
              api(accountApiPath("/api/account/settings"), {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  username: form.listenbrainzUsername.value,
                }),
                signal: submitController.signal,
              }),
              api(accountApiPath("/api/account/lastfm"), {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  username: form.lastfmUsername.value,
                }),
                signal: submitController.signal,
              }),
            ]);
            if (!isCurrentSubmit()) return;

            const providerMessages = outcomes.map((outcome, index) => {
              const provider = index === 0 ? "ListenBrainz" : "Last.fm";
              if (outcome.status === "fulfilled") return `${provider}: ${outcome.value.message}`;
              return `${provider}: ${outcome.reason.message || "could not be saved."}`;
            });
            const hasProviderFailure = outcomes.some((outcome) => outcome.status === "rejected");
            const hasProviderSuccess = outcomes.some((outcome) => outcome.status === "fulfilled");
            let refreshError: Error | undefined;
            try {
              const refreshed = await api(accountApiPath("/api/account/settings"), {
                signal: submitController.signal,
              });
              if (!isCurrentSubmit()) return;
              plexLinked = Boolean(refreshed.plexLinked);
              plexUsername = refreshed.plexUsername || "";
              plexEmail = refreshed.plexEmail || "";
              form.listenbrainzUsername.value = refreshed.listenbrainzUsername || "";
              form.lastfmUsername.value = refreshed.lastfmUsername || "";
              if (isOwnAccount) {
                user.plexLinked = plexLinked;
                user.plexUsername = plexUsername;
                user.plexEmail = plexEmail;
                user.listenbrainzUsername = refreshed.listenbrainzUsername || "";
                user.lastfmUsername = refreshed.lastfmUsername || "";
                user.lastfmConfigured = Boolean(refreshed.lastfmConfigured);
              }
              renderPlexLinkStatus();
            } catch (error) {
              refreshError = error;
            }
            if (!isCurrentSubmit()) return;
            if (refreshError) {
              providerMessages.push(`Account refresh: ${refreshError.message}`);
            }
            if (hasProviderSuccess) providerMessages.push("Recommendations are being refreshed.");
            setMessage(formMessage, providerMessages.join(" "), hasProviderFailure || Boolean(refreshError));
            if (hasProviderSuccess) window.dispatchEvent(new Event("melodarr-recommendations-changed"));
          } finally {
            if (accountRenderAbort === submitController) accountRenderAbort = undefined;
          }
        });
        content.append(form);
      } else if (page === "notifications" && isOwnAccount) {
        const prefs = await api("/api/account/notifications", { signal: controller.signal });
        if (!isCurrentRender()) return;
        content.replaceChildren();
        const form = document.createElement("form"); form.className = "account-form notification-preferences";
        form.innerHTML = `<h2>Notifications</h2>
          <fieldset class="notification-preference-card notification-master-card">
            <legend>Music alerts</legend>
            <label class="notification-toggle"><input name="enabled" type="checkbox"><span><strong>Enable music notifications</strong><small>Receive music alerts using the preferences below.</small></span></label>
          </fieldset>
          <fieldset class="notification-preference-card">
            <legend>Music Notifications</legend>
            <label>When music becomes available in your library<select name="musicNotifications"><option value="requested">Requested Music</option><option value="all">All Music</option><option value="none">Off</option></select></label>
            <label class="notification-toggle"><input name="followedReleases" type="checkbox"><span><strong>New releases from followed artists</strong><small>Alert me when an artist I follow releases an album, EP, or single.</small></span></label>
          </fieldset>
          ${user.role === "admin" ? `<fieldset class="notification-preference-card admin-request-notifications">
            <legend>Administrator alerts</legend>
            <label class="notification-toggle"><input name="adminRequestNotifications" type="checkbox"><span><strong>New music requests</strong><small>Notify me when another user requests a release group. Your own requests are excluded.</small></span></label>
          </fieldset>` : ""}
          <fieldset class="notification-preference-card">
            <legend>Delivery methods</legend>
            <label>Notification email<input name="notificationEmail" type="email" autocomplete="email"></label>
            <label class="notification-toggle"><input name="emailEnabled" type="checkbox"><span><strong>Email</strong><small>Send music alerts to this email address.</small></span></label>
            <label class="notification-toggle"><input name="webPushEnabled" type="checkbox"><span><strong>Web Push</strong><small>Show music alerts on registered browsers.</small></span></label>
            <div class="push-device-row"><p class="push-state" aria-live="polite"></p><button type="button" class="outline enable-push">Enable this device</button></div>
          </fieldset>
          <div class="form-actions"><p class="form-message" aria-live="polite"></p><button>Save notification preferences</button></div>`;
        const input = (name: string) => requiredDescendant<HTMLInputElement>(form, `[name="${name}"]`);
        ["enabled", "emailEnabled", "webPushEnabled", "followedReleases"].forEach((name) => { input(name).checked = Boolean(prefs[name]); });
        if (user.role === "admin") input("adminRequestNotifications").checked = Boolean(prefs.adminRequestNotifications);
        const musicNotifications = requiredDescendant<HTMLSelectElement>(form, '[name="musicNotifications"]');
        musicNotifications.value = prefs.allNewMusic ? "all" : prefs.requestedAvailable === false ? "none" : "requested";
        input("notificationEmail").value = prefs.notificationEmail || "";
        const plexDerivedEmail = prefs.notificationEmailSource === "plex" ? String(prefs.notificationEmail || "") : "";
        const formMessage = requiredDescendant<HTMLElement>(form, ".form-message");
        const pushState = requiredDescendant<HTMLElement>(form, ".push-state");
        const pushButton = requiredDescendant<HTMLButtonElement>(form, ".enable-push");
        const permission = "Notification" in window ? Notification.permission : "unsupported";
        pushState.textContent = `Email ${prefs.global?.emailAvailable ? "is available" : "is not configured"}. Web Push: ${prefs.global?.webPushAvailable ? permission : "not configured"}.`;
        pushButton.disabled = !prefs.global?.webPushAvailable || !("serviceWorker" in navigator) || !window.isSecureContext;
        const musicPreferencePayload = () => ({
          followedReleases: input("followedReleases").checked,
          requestedAvailable: musicNotifications.value === "requested",
          allNewMusic: musicNotifications.value === "all",
        });
        const adminRequestPreferencePayload = () => user.role === "admin"
          ? { adminRequestNotifications: input("adminRequestNotifications").checked }
          : {};
        const notificationEmailPayload = () => {
          const displayed = input("notificationEmail").value.trim();
          return plexDerivedEmail && displayed === plexDerivedEmail ? "" : displayed;
        };
        form.addEventListener("submit", async (event) => { event.preventDefault(); try {
          await api("/api/account/notifications", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
            enabled: input("enabled").checked, emailEnabled: input("emailEnabled").checked, webPushEnabled: input("webPushEnabled").checked,
            ...musicPreferencePayload(), ...adminRequestPreferencePayload(), notificationEmail: notificationEmailPayload(),
          }) }); setMessage(formMessage, "Notification preferences saved.");
        } catch (error) { setMessage(formMessage, error.message, true); } });
        pushButton.addEventListener("click", async () => { try {
          const registration = await navigator.serviceWorker.register("/service-worker.js", { scope: "/" });
          const granted = await Notification.requestPermission(); if (granted !== "granted") throw new Error("Browser notification permission was not granted.");
          const key = prefs.global?.publicKey; if (!key) throw new Error("Web Push is not configured.");
          const bytes = Uint8Array.from(atob(key.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - key.length % 4) % 4)), c => c.charCodeAt(0));
          let subscription = await registration.pushManager.getSubscription();
          const sameKey = subscription && subscription.options.applicationServerKey
            && Array.from(new Uint8Array(subscription.options.applicationServerKey)).join(",") === Array.from(bytes).join(",");
          if (subscription && !sameKey) {
            const oldDevice = (prefs.devices || []).find((device: JsonObject) => String(device.endpoint || "") === subscription!.endpoint);
            await subscription.unsubscribe();
            if (oldDevice) await api(`/api/account/notifications/subscriptions/${encodeURIComponent(String(oldDevice.id))}`, { method: "DELETE" });
            subscription = null;
          }
          if (!subscription) subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes });
          await api("/api/account/notifications/subscriptions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...subscription.toJSON(), ...pushDeviceMetadata() }) });
          await api("/api/account/notifications", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: input("enabled").checked, emailEnabled: input("emailEnabled").checked, webPushEnabled: true, ...musicPreferencePayload(), ...adminRequestPreferencePayload(), notificationEmail: notificationEmailPayload() }) });
          input("webPushEnabled").checked = true; setMessage(formMessage, "This device is registered and Web Push notifications are enabled.");
          showAccountPage?.("notifications", false, targetUsername);
        } catch (error) { setMessage(formMessage, error.message, true); } });
        const devices = document.createElement("section"); devices.className = "account-section notification-devices";
        const deviceTitle = document.createElement("h2"); deviceTitle.className = "manage-devices-title"; deviceTitle.textContent = "Manage Devices"; devices.append(deviceTitle);
        const deviceRows = prefs.devices || [];
        if (!deviceRows.length) { const empty = document.createElement("p"); empty.className = "message"; empty.textContent = "No browsers are registered for Web Push."; devices.append(empty); }
        deviceRows.forEach((device: JsonObject) => {
          const row = document.createElement("article"); row.className = "notification-device-card";
          const icon = document.createElement("img"); icon.src = "/icons/mobile-device.svg"; icon.width = 42; icon.height = 42; icon.alt = "";
          const identity = document.createElement("div"); identity.className = "notification-device-identity";
          const title = document.createElement("strong"); title.textContent = String(device.device_name || "Browser");
          const registered = document.createElement("small"); registered.textContent = `Registered ${new Date(Number(device.created_at) * 1000).toLocaleString()}`;
          const metadata = document.createElement("dl"); metadata.className = "notification-device-metadata";
          [["Operating System", device.operating_system], ["Browser", device.browser], ["Engine", device.engine]].forEach(([label, value]) => {
            const term = document.createElement("dt"); term.textContent = label;
            const definition = document.createElement("dd"); definition.textContent = String(value || "Unknown"); metadata.append(term, definition);
          });
          identity.append(title, registered);
          const remove = document.createElement("button"); remove.type = "button"; remove.className = "notification-delete-subscription"; remove.setAttribute("aria-label", `Delete subscription for ${title.textContent}`);
          const trash = document.createElementNS("http://www.w3.org/2000/svg", "svg"); trash.setAttribute("viewBox", "0 0 24 24"); trash.setAttribute("width", "18"); trash.setAttribute("height", "18"); trash.setAttribute("aria-hidden", "true"); trash.setAttribute("focusable", "false");
          const trashPath = document.createElementNS("http://www.w3.org/2000/svg", "path"); trashPath.setAttribute("d", "M4 7h16M10 11v6m4-6v6M9 7l1-2h4l1 2m-9 0 1 13h10l1-13"); trashPath.setAttribute("fill", "none"); trashPath.setAttribute("stroke", "currentColor"); trashPath.setAttribute("stroke-width", "2"); trashPath.setAttribute("stroke-linecap", "round"); trashPath.setAttribute("stroke-linejoin", "round"); trash.append(trashPath);
          remove.append(trash, document.createTextNode("Delete Subscription"));
          remove.addEventListener("click", async () => { remove.disabled = true; try { await api(`/api/account/notifications/subscriptions/${encodeURIComponent(String(device.id))}`, { method: "DELETE" }); showAccountPage?.("notifications", false, targetUsername); } catch (error) { setMessage(formMessage, error.message, true); remove.disabled = false; } });
          row.append(icon, identity, metadata, remove); devices.append(row);
        });
        content.append(form);
        content.append(devices);
      } else if (page === "invitations") {
        content.replaceChildren();
        const form = document.createElement("form") as AppForm; form.className = "service-card account-form";
        form.innerHTML = '<h2>Account invitations</h2><p class="intro">Create a private, one-time signup link. Each link expires after seven days.</p><div class="form-actions"><p class="form-message"></p><button>Create invitation link</button></div><div class="invitation-result" hidden><label>Invitation link<input name="invitationLink" readonly></label><button class="outline" type="button">Copy link</button></div>';
        const formMessage = requiredDescendant<HTMLElement>(form, ".form-message");
        const result = requiredDescendant<HTMLElement>(form, ".invitation-result");
        const linkInput = form.invitationLink;
        form.addEventListener("submit", async (event) => {
          event.preventDefault();
          result.hidden = true;
          setMessage(formMessage, "Creating invitation…");
          try {
            const invitation = await api("/api/account/invitations", { method: "POST" });
            linkInput.value = new URL(invitation.path, window.location.origin).href;
            result.hidden = false;
            setMessage(formMessage, `This one-time link expires ${new Date(invitation.expiresAt * 1000).toLocaleString()}.`);
          } catch (error) { setMessage(formMessage, error.message, true); }
        });
        requiredDescendant<HTMLButtonElement>(result, "button").addEventListener("click", async () => {
          const copied = await copyInputValue(linkInput);
          setMessage(
            formMessage,
            copied ? "Invitation link copied." : "Copy the selected invitation link.",
          );
        });
        content.append(form);
      }
    } catch (error) {
      if (error.name !== "AbortError" && isCurrentRender()) {
        setMessage(message, error.message, true);
      }
    } finally {
      if (accountRenderAbort === controller && page !== "requests") accountRenderAbort = undefined;
    }
  }

  showAccountPage = (
    page = "profile",
    updateHistory = true,
    username = activeAccountUsername || currentUser?.username,
    requestPage = 1,
    requestQuery = "",
    requestStatus = "all",
  ) => {
    if (!currentUser || !username) return;
    const isOwnAccount = isOwnAccountUsername(username);
    if (!isOwnAccount && currentUser.role !== "admin") {
      showView("discover");
      return;
    }
    const allowedPages: AccountPage[] = ["profile", "requests"];
    if (isOwnAccount || currentUser.role === "admin") {
      allowedPages.push("general", "linked-accounts");
    }
    if (isOwnAccount) allowedPages.push("notifications");
    if (currentUser.role === "admin") allowedPages.push("invitations");
    page = allowedPages.includes(page) ? page : "profile";
    activeAccountUsername = username;
    activeAccountRequestPage = page === "requests" ? requestPage : 1;
    activeAccountRequestQuery = page === "requests" ? requestQuery.trim() : "";
    activeAccountRequestStatus = page === "requests" ? requestStatus : "all";
    showView("account", false, page);
    if (updateHistory) {
      window.history.pushState(
        { account: page, username, page: activeAccountRequestPage },
        "",
        accountPath(page, username, activeAccountRequestPage),
      );
    } else if (page === "requests" && requestQuery !== activeAccountRequestQuery) {
      const url = new URL(window.location.href);
      if (activeAccountRequestQuery) url.searchParams.set("q", activeAccountRequestQuery);
      else url.searchParams.delete("q");
      window.history.replaceState(window.history.state, "", url);
    }
    renderAccount(page);
  };

  document.querySelectorAll<HTMLAnchorElement>(".nav-link").forEach((link) => {
    link.addEventListener("click", (event) => {
      if (!isPlainPrimaryClick(event)) return;
      event.preventDefault();
      if (link.dataset.primaryAccount === "requests") {
        showAccountPage?.("requests", true, currentUser?.username);
        return;
      }
      showView(link.dataset.view as AppView);
      if (link.dataset.view === "discover") {
        window.dispatchEvent(new Event("melodarr-home"));
      } else if (link.dataset.view === "settings" && currentUser?.role === "admin") {
        showSettingsPage("services", false);
        refreshSettings(true).catch(() => {});
      }
    });
  });

  $(".brand").addEventListener("click", (event) => {
    // Keep the real href as a no-JavaScript fallback, but avoid reloading the
    // entire application when an authenticated user returns home.
    if (!currentUser || !isPlainPrimaryClick(event)) return;
    event.preventDefault();
    showView("discover");
    window.dispatchEvent(new Event("melodarr-home"));
  });

  window.addEventListener("popstate", () => {
    // Fixed application routes take precedence over username routes, including
    // when authentication restores the current URL after a full page load.
    if (["/", "/discover", "/library", "/library/", "/rooms"].includes(window.location.pathname)) {
      showView(window.location.pathname === "/rooms" ? "rooms" : window.location.pathname.startsWith("/library") ? "library" : "discover", false);
      return;
    }
    if (["/settings", "/settings/notifications", "/settings/requests", "/settings/users", "/settings/jobs"].includes(window.location.pathname)) {
      if (currentUser?.role !== "admin") {
        showView("discover", false);
        window.history.replaceState({ view: "discover" }, "", "/");
        window.dispatchEvent(new Event("melodarr-home"));
        return;
      }
      showView("settings", false);
      const page: SettingsPage = window.location.pathname.endsWith("/requests")
        ? "requests"
        : window.location.pathname.endsWith("/notifications")
          ? "notifications"
        : window.location.pathname.endsWith("/users")
          ? "users"
          : window.location.pathname.endsWith("/jobs") ? "jobs" : "services";
      showSettingsPage(page, false);
      return;
    }
    const accountMatch = window.location.pathname.match(
      /^\/([^/]+)(?:\/(requests)|\/settings\/(general|linked-accounts|notifications|invitations))?\/?$/,
    );
    const accountUsername = accountMatch ? decodeURIComponent(accountMatch[1]) : "";
    const canViewAccount = accountMatch && currentUser && (
      isOwnAccountUsername(accountUsername)
      || currentUser.role === "admin"
    );
    if (accountMatch && canViewAccount) {
      const accountPage = (accountMatch[2] || accountMatch[3] || "profile") as AccountPage;
      const requestPage = accountPage === "requests"
        ? new URLSearchParams(window.location.search).get("page") ?? "1"
        : 1;
      const requestQuery = accountPage === "requests" ? new URLSearchParams(window.location.search).get("q") || "" : "";
      const requestStatus = accountPage === "requests" ? new URLSearchParams(window.location.search).get("status") || "all" : "all";
      showAccountPage?.(accountPage, false, accountUsername, requestPage, requestQuery, requestStatus);
      return;
    }
    const view = window.location.pathname.slice(1) || "discover";
    showView((["discover", "library", "settings", "rooms"].includes(view) ? view : "discover") as AppView, false);
  });

  const initialView = window.location.pathname.slice(1) || "discover";
  if (["settings/notifications", "settings/requests", "settings/users", "settings/jobs"].includes(initialView)) showView("settings", false);
  else if (["library", "settings", "rooms"].includes(initialView)) showView(initialView as AppView, false);

  document.querySelectorAll<HTMLAnchorElement>(".tab-bar .nav-link").forEach((link) => link.addEventListener("click", (event) => {
    if (event.defaultPrevented) {
      window.scrollTo({ top: 0, behavior: "auto" });
    }
  }));

  $<HTMLAnchorElement>("#account-menu").addEventListener("click", (event) => {
    if (!currentUser || !isPlainPrimaryClick(event)) return;
    event.preventDefault();
    showAccountPage?.("profile", true, currentUser.username);
  });
  document.querySelectorAll<HTMLAnchorElement>("[data-account-route]").forEach((link) => link.addEventListener("click", (event) => {
    if (!isPlainPrimaryClick(event)) return;
    event.preventDefault();
    showAccountPage?.(link.dataset.accountRoute as AccountPage);
  }));
  document.querySelector("#account-logout")?.addEventListener("click", () => signOut());
  const settingsTabs = Array.from(document.querySelectorAll<HTMLAnchorElement>("[data-settings-page]"));
  settingsTabs.forEach((button, index) => {
    button.addEventListener("click", (event) => {
      if (!isPlainPrimaryClick(event)) return;
      event.preventDefault();
      showSettingsPage(button.dataset.settingsPage as SettingsPage);
    });
    button.addEventListener("keydown", (event) => {
      let nextIndex: number | undefined;
      if (event.key === "ArrowRight") nextIndex = (index + 1) % settingsTabs.length;
      else if (event.key === "ArrowLeft") nextIndex = (index - 1 + settingsTabs.length) % settingsTabs.length;
      else if (event.key === "Home") nextIndex = 0;
      else if (event.key === "End") nextIndex = settingsTabs.length - 1;
      if (nextIndex === undefined) return;
      event.preventDefault();
      const nextTab = settingsTabs[nextIndex];
      nextTab.focus();
      showSettingsPage(nextTab.dataset.settingsPage as SettingsPage);
    });
  });
  document.querySelector("#refresh-maintenance")?.addEventListener("click", () => refreshMaintenance());
}

async function applyCurrentUser(user: CurrentUser) {
  sessionExpiryHandled = false;
  currentUser = user;
  applyApplicationIdentity(user.applicationTitle);
  document.body.classList.add("authenticated");
  updateSessionChrome();
  if (pathNeedsDiscovery()) {
    try {
      if (!await activateDiscovery()) return;
    } catch (error) {
      if (user !== currentUser) return;
      showToast(error.message, true);
    }
  }
  // Re-evaluate the bookmarked route after authentication. Detail routes wait
  // for their lazy bundle above; Library, Settings, and Account become usable
  // without downloading or executing discovery code.
  window.dispatchEvent(new PopStateEvent("popstate"));
}

function appendRequestLifecycle(container: HTMLElement, item: JsonObject) {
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

function adminUserDisplayName(user: AdminUserIdentity) {
  if (user.userType === "plex") {
    return user.plexUsername || user.username || user.plexEmail || "Plex user";
  }
  return user.localUsername || user.username || "Local user";
}

/** Use the unique local identity for routes; Plex display names may collide. */
function adminUserRouteUsername(user: AdminUserIdentity) {
  return user.localUsername || user.username;
}

function adminRequestDisplayName(item: AdminRequest) {
  return item.requester.userType === "automation"
    ? "Automation API"
    : adminUserDisplayName(item.requester);
}

function createUserAvatar(user: AdminUserIdentity, large = false) {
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

function joinedDate(value: number | string) {
  const numeric = Number(value);
  const date = Number.isFinite(numeric)
    ? new Date(numeric * (numeric < 10_000_000_000 ? 1_000 : 1))
    : new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date;
}

function createAdminRequestPlexBadge(item: AdminRequest) {
  if (!item.availableInPlex) return undefined;
  const destination = mobilePlexDestination(
    String(item.plexUrl || ""),
    String(item.plexampUrl || ""),
  );
  const badge: HTMLElement = destination.url
    ? document.createElement("a")
    : document.createElement("span");
  badge.className = "history-plex admin-request-plex";
  badge.title = destination.url ? destination.label : "Available in Plex";
  badge.setAttribute("aria-label", badge.title);
  if (badge instanceof HTMLAnchorElement) {
    badge.href = destination.url;
    if (destination.openInNewTab) {
      badge.target = "_blank";
      badge.rel = "noreferrer";
    }
  }
  const icon = document.createElement("img");
  icon.src = "/icons/plex.svg";
  icon.alt = "";
  badge.append(icon);
  return badge;
}

function createAdminRequestItem(item: AdminRequest) {
  const row = document.createElement("article");
  row.className = "admin-request-item";

  const detail = document.createElement("div");
  detail.className = "admin-request-detail";
  const route = item.kind === "artist" ? "artists" : "albums";

  const kind = document.createElement("span");
  kind.className = `admin-request-kind ${item.kind === "artist" ? "artist" : "release"}`;
  kind.textContent = item.kind === "artist" ? "Artist" : "Release group";

  const copy = document.createElement("span");
  copy.className = "history-copy";
  const title = document.createElement("a");
  title.className = "history-title history-resource-link";
  title.href = `/${route}/${encodeURIComponent(item.mbid)}`;
  title.textContent = item.name;
  copy.append(title);
  if (item.kind === "release-group") {
    const releaseType = String(item.release_type || "");
    const metadata = [
      item.artist_name,
      releaseType ? releaseType[0].toUpperCase() + releaseType.slice(1) : "",
      item.release_date,
    ].filter(Boolean);
    if (metadata.length) {
      const secondary = document.createElement("span");
      secondary.className = "history-meta";
      secondary.textContent = metadata.join(" · ");
      copy.append(secondary);
    }
  }
  const animeLinks = createAnimeHistoryLinks(item);
  if (animeLinks) copy.append(animeLinks);
  appendRequestLifecycle(copy, item as unknown as JsonObject);
  detail.append(kind, copy);

  const requester = document.createElement("div");
  requester.className = "admin-request-requester";
  const requesterCopy = document.createElement("span");
  let requesterName: HTMLElement;
  let avatar: HTMLElement;
  if (item.requester.userType === "automation") {
    requesterName = document.createElement("strong");
    avatar = document.createElement("span");
    avatar.className = "user-avatar";
    avatar.textContent = "A";
    avatar.setAttribute("aria-hidden", "true");
  } else {
    const link = document.createElement("a");
    link.className = "admin-request-requester-link";
    link.href = `/${encodeURIComponent(adminUserRouteUsername(item.requester))}`;
    requesterName = link;
    avatar = createUserAvatar(item.requester);
  }
  requesterName.textContent = adminRequestDisplayName(item);
  const requesterMeta = document.createElement("small");
  const requestedAtDate = joinedDate(item.created_at);
  const accountType = item.requester.userType === "automation"
    ? "Automation"
    : item.requester.userType === "plex" ? "Plex user" : "Local account";
  if (requestedAtDate) {
    const requestedAt = document.createElement("time");
    requestedAt.dateTime = requestedAtDate.toISOString();
    requestedAt.title = requestedAtDate.toLocaleString();
    requestedAt.textContent = requestedAtDate.toLocaleDateString();
    requesterMeta.append(`${accountType} · `, requestedAt);
  } else {
    requesterMeta.textContent = accountType;
  }
  requesterCopy.append(requesterName, requesterMeta);
  requester.append(avatar, requesterCopy);

  row.append(detail, requester);
  const plexBadge = createAdminRequestPlexBadge(item);
  if (plexBadge) row.append(plexBadge);
  return row;
}

function setAdminRequestStats(requests: AdminRequest[], filtered: boolean) {
  $("#admin-requests-total").textContent = adminRequestsPagination.total.toLocaleString();
  $("#admin-requests-total-label").textContent = filtered ? "Matching requests" : "Total requests";
  $("#admin-requests-artists").textContent = requests
    .filter((item) => item.kind === "artist").length.toLocaleString();
  $("#admin-requests-releases").textContent = requests
    .filter((item) => item.kind === "release-group").length.toLocaleString();
}

function renderAdminRequestPagination() {
  const pagination = $("#admin-requests-pagination");
  const previous = $<HTMLButtonElement>("#admin-requests-previous");
  const next = $<HTMLButtonElement>("#admin-requests-next");
  const pageLabel = $("#admin-requests-page");
  const { page, totalPages } = adminRequestsPagination;
  pagination.hidden = totalPages <= 1;
  previous.disabled = page <= 1;
  next.disabled = totalPages === 0 || page >= totalPages;
  pageLabel.textContent = `Page ${page.toLocaleString()} of ${Math.max(totalPages, 1).toLocaleString()}`;
}

function renderAdminRequests(requests: AdminRequest[], filtered: boolean) {
  const list = $("#admin-requests-list");
  list.replaceChildren();
  if (!requests.length) {
    const empty = document.createElement("p");
    empty.className = "message admin-request-empty";
    empty.textContent = filtered
      ? "No requests match the current filters."
      : "No requests yet. Requests from users and automation will appear here.";
    list.append(empty);
  } else {
    requests.forEach((item) => list.append(createAdminRequestItem(item)));
  }

  const { page, pageSize, total } = adminRequestsPagination;
  const firstResult = (page - 1) * pageSize + 1;
  const lastResult = firstResult + requests.length - 1;
  const noun = filtered ? "matching request" : "request";
  const message = total > 1
    ? `Showing ${firstResult.toLocaleString()}–${lastResult.toLocaleString()} of ${total.toLocaleString()} ${noun}s.`
    : total === 1 ? `1 ${noun}.` : `No ${noun}s.`;
  setMessage($("#admin-requests-message"), message);
  setAdminRequestStats(requests, filtered);
  renderAdminRequestPagination();
}

function cancelAdminRequests() {
  window.clearTimeout(adminRequestsTimer);
  adminRequestsAbort?.abort();
  adminRequestsAbort = undefined;
}

function resetAdminRequests() {
  cancelAdminRequests();
  adminRequestsPagination = emptyAdminPage;
  $("#admin-requests-search").value = "";
  $("#admin-requests-type").value = "all";
  $("#admin-requests-list").replaceChildren();
  $("#admin-requests-list").removeAttribute("aria-busy");
  setMessage($("#admin-requests-message"), "");
  setAdminRequestStats([], false);
  renderAdminRequestPagination();
}

async function refreshAdminRequests(page = adminRequestsPagination.page) {
  cancelAdminRequests();
  if (currentUser?.role !== "admin") return;
  const controller = new AbortController();
  adminRequestsAbort = controller;
  const { signal } = controller;
  const query = $("#admin-requests-search").value.trim();
  const kind = $("#admin-requests-type").value;
  const filtered = Boolean(query) || kind !== "all";
  const params = new URLSearchParams({ page: String(page) });
  if (query) params.set("q", query);
  if (kind !== "all") params.set("kind", kind);
  const list = $("#admin-requests-list");
  list.setAttribute("aria-busy", "true");
  list.replaceChildren(skeletonBlock("admin-request-item", 6));
  setMessage($("#admin-requests-message"), filtered ? "Searching…" : "Loading requests…");
  $("#admin-requests-previous").disabled = true;
  $("#admin-requests-next").disabled = true;
  try {
    const result = await api<{
      requests: AdminRequest[];
      pagination: AdminRequestPagination;
    }>(`/api/admin/requests?${params}`, { signal });
    if (signal.aborted) return;
    if (page > Math.max(1, result.pagination.totalPages)) {
      // A refresh may follow a deletion that removed the last page.
      return refreshAdminRequests(1);
    }
    adminRequestsPagination = result.pagination;
    renderAdminRequests(result.requests, filtered);
  } catch (error) {
    if (signal.aborted) return;
    adminRequestsPagination = { ...emptyAdminPage, page };
    setAdminRequestStats([], filtered);
    renderAdminRequestPagination();
    list.replaceChildren();
    const errorState = document.createElement("div");
    errorState.className = "admin-request-load-error";
    const copy = document.createElement("p");
    copy.className = "message error";
    copy.textContent = error.message;
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "outline";
    retry.textContent = "Try again";
    retry.addEventListener("click", () => refreshAdminRequests());
    errorState.append(copy, retry);
    list.append(errorState);
    setMessage($("#admin-requests-message"), "Requests could not be loaded.", true);
  } finally {
    if (!signal.aborted) list.removeAttribute("aria-busy");
  }
}

function setupAdminRequests() {
  const search = $<HTMLInputElement>("#admin-requests-search");
  let composing = false;
  const scheduleSearch = () => {
    // Cancel immediately, including while the next query is being typed.
    cancelAdminRequests();
    adminRequestsPagination = emptyAdminPage;
    $("#admin-requests-pagination").hidden = true;
    if (!composing) adminRequestsTimer = window.setTimeout(() => refreshAdminRequests(1), 250);
  };
  search.addEventListener("compositionstart", () => { composing = true; scheduleSearch(); });
  search.addEventListener("compositionend", () => { composing = false; scheduleSearch(); });
  search.addEventListener("input", scheduleSearch);
  search.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing && !composing) {
      event.preventDefault();
      void refreshAdminRequests(1);
    }
  });
  $("#admin-requests-type").addEventListener("change", () => refreshAdminRequests(1));
  $("#refresh-admin-requests").addEventListener("click", () => refreshAdminRequests());
  $("#admin-requests-previous").addEventListener("click", () => {
    if (adminRequestsPagination.page <= 1) return;
    refreshAdminRequests(adminRequestsPagination.page - 1);
  });
  $("#admin-requests-next").addEventListener("click", () => {
    if (adminRequestsPagination.page >= adminRequestsPagination.totalPages) return;
    refreshAdminRequests(adminRequestsPagination.page + 1);
  });
}

function updateSessionChrome() {
  if (!currentUser) return;
  const user = currentUser;
  const isAdmin = user.role === "admin";
  document.querySelectorAll<HTMLElement>(".admin-only").forEach((element) => {
    element.hidden = !isAdmin;
  });
  const status = $("#status");
  status.textContent = `Signed in as ${user.username}${isAdmin ? " · Administrator" : ""}`;
  status.className = "status ready";
  const accountMenu = $<HTMLAnchorElement>("#account-menu");
  accountMenu.textContent = user.username.slice(0, 1).toUpperCase();
  accountMenu.href = `/${encodeURIComponent(user.username)}`;
  accountMenu.setAttribute("aria-label", `Open settings for ${user.username}`);
}

function isCurrentSessionUser(user: AdminUser) {
  if (!currentUser) return false;
  if (currentUser.id !== undefined) return currentUser.id === user.id;
  const currentName = currentUser.username.toLocaleLowerCase();
  return [user.username, user.localUsername, user.plexUsername]
    .filter(Boolean)
    .some((name) => name!.toLocaleLowerCase() === currentName);
}

function renderAdminUsers() {
  const table = $<HTMLTableSectionElement>("#users-table");
  const query = normalizeSearch($<HTMLInputElement>("#users-search").value);
  const visibleUsers = adminUsers.filter((user) => normalizeSearch([
    adminUserDisplayName(user),
    user.localUsername,
    user.plexEmail,
    user.userType,
    user.role,
  ].filter(Boolean).join(" ")).includes(query));
  table.replaceChildren();

  if (!visibleUsers.length) {
    const row = document.createElement("tr");
    const empty = tableCell(
      row,
      adminUsers.length
        ? `No users match “${$<HTMLInputElement>("#users-search").value.trim()}”.`
        : "No users have joined yet. Create an invitation from your account to welcome someone in.",
    );
    empty.className = "table-empty";
    empty.colSpan = 6;
    table.append(row);
    return;
  }

  visibleUsers.forEach((user) => {
    const row = document.createElement("tr");
    const identityCell = tableCell(row, "");
    identityCell.dataset.label = "Username";
    const identity = document.createElement("div");
    identity.className = "user-identity";
    const copy = document.createElement("span");
    const name = document.createElement("strong");
    name.textContent = adminUserDisplayName(user);
    copy.append(name);
    const secondaryParts = user.userType === "plex"
      ? [user.localUsername ? `Local: ${user.localUsername}` : "", user.plexEmail]
      : [];
    const secondaryText = secondaryParts.filter(Boolean).join(" · ");
    if (secondaryText) {
      const secondary = document.createElement("small");
      secondary.textContent = secondaryText;
      copy.append(secondary);
    }
    identity.append(createUserAvatar(user), copy);
    identityCell.append(identity);

    const requests = tableCell(row, "");
    requests.dataset.label = "Requests";
    requests.className = "user-request-count";
    const requestLink = document.createElement("a");
    requestLink.href = `/${encodeURIComponent(adminUserRouteUsername(user))}/requests`;
    requestLink.textContent = Number(user.requestCount || 0).toLocaleString();
    requestLink.setAttribute(
      "aria-label",
      `View requests from ${adminUserDisplayName(user)}`,
    );
    requests.append(requestLink);

    const typeCell = tableCell(row, "");
    typeCell.dataset.label = "User type";
    const type = document.createElement("span");
    type.className = `user-badge user-type ${user.userType}`;
    type.textContent = user.userType === "plex" ? "Plex user" : "Local account";
    typeCell.append(type);

    const roleCell = tableCell(row, "");
    roleCell.dataset.label = "Role";
    const role = document.createElement("span");
    role.className = `user-badge user-role ${user.role}`;
    role.textContent = user.role === "admin" ? "Administrator" : "User";
    roleCell.append(role);

    const joinedCell = tableCell(row, "");
    joinedCell.dataset.label = "Joined";
    const date = joinedDate(user.joinedAt);
    if (date) {
      const time = document.createElement("time");
      time.dateTime = date.toISOString();
      time.textContent = date.toLocaleDateString(undefined, {
        year: "numeric",
        month: "short",
        day: "numeric",
      });
      joinedCell.append(time);
    } else {
      joinedCell.textContent = "Unknown";
    }

    const actionCell = tableCell(row, "");
    actionCell.className = "user-actions";
    const actionButtons = document.createElement("div");
    actionButtons.className = "user-action-buttons";
    const edit = document.createElement("a");
    edit.className = "outline edit-user";
    const routeUsername = adminUserRouteUsername(user);
    edit.href = `/${encodeURIComponent(routeUsername)}`;
    edit.textContent = "Edit";
    edit.setAttribute("aria-label", `Edit settings for ${routeUsername}`);
    edit.addEventListener("click", (event) => {
      if (
        event.button !== 0
        || event.metaKey
        || event.ctrlKey
        || event.shiftKey
        || event.altKey
      ) return;
      event.preventDefault();
      showAccountPage?.("profile", true, routeUsername);
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "outline delete-user";
    remove.textContent = "Delete";
    remove.setAttribute("aria-label", `Delete ${adminUserDisplayName(user)}`);
    const currentSession = isCurrentSessionUser(user);
    remove.disabled = currentSession;
    if (currentSession) {
      remove.title = "You cannot delete your own account.";
    }
    remove.addEventListener("click", () => deleteAdminUser(user, remove));
    actionButtons.append(edit, remove);
    actionCell.append(actionButtons);
    table.append(row);
  });
}

function setAdminUserStats() {
  $("#users-total").textContent = adminUsers.length.toLocaleString();
  $("#users-plex").textContent = adminUsers.filter((user) => user.userType === "plex").length.toLocaleString();
  $("#users-local").textContent = adminUsers.filter((user) => user.userType === "local").length.toLocaleString();
}

async function refreshAdminUsers() {
  const request = ++adminUsersRequest;
  const table = $<HTMLTableSectionElement>("#users-table");
  const message = $("#users-message");
  table.innerHTML = '<tr><td colspan="6" class="table-empty">Loading users…</td></tr>';
  setMessage(message, "");
  try {
    const result = await api<{ users: AdminUser[] }>("/api/admin/users");
    if (request !== adminUsersRequest) return;
    adminUsers = result.users || [];
    setAdminUserStats();
    renderAdminUsers();
    setMessage(
      message,
      `${adminUsers.length.toLocaleString()} ${adminUsers.length === 1 ? "user" : "users"}.`,
    );
  } catch (error) {
    if (request !== adminUsersRequest) return;
    adminUsers = [];
    setAdminUserStats();
    table.replaceChildren();
    const row = document.createElement("tr");
    const cell = tableCell(row, "");
    cell.colSpan = 6;
    cell.className = "table-empty user-load-error";
    const copy = document.createElement("span");
    copy.textContent = error.message;
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "outline";
    retry.textContent = "Try again";
    retry.addEventListener("click", () => refreshAdminUsers());
    cell.append(copy, retry);
    table.append(row);
    setMessage(message, "Users could not be loaded.", true);
  }
}

async function deleteAdminUser(user: AdminUser, button: HTMLButtonElement) {
  const displayName = adminUserDisplayName(user);
  if (!window.confirm(
    `Delete ${displayName}? This permanently removes their account, request history, invitations, and queued work. This cannot be undone.`,
  )) return;

  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = "Deleting…";
  try {
    await api(`/api/admin/users/${encodeURIComponent(String(user.id))}`, {
      method: "DELETE",
    });
    adminUsers = adminUsers.filter((candidate) => candidate.id !== user.id);
    setAdminUserStats();
    renderAdminUsers();
    const message = `Deleted ${displayName}.`;
    setMessage($("#users-message"), message);
    showToast(message);
  } catch (error) {
    setMessage($("#users-message"), error.message, true);
    showToast(error.message, true);
    if (button.isConnected) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
  }
}

function setupAdminUsers() {
  $("#refresh-users").addEventListener("click", () => refreshAdminUsers());
  $<HTMLInputElement>("#users-search").addEventListener("input", () => renderAdminUsers());
}

function showSetupPanel(
  panel: "choice" | "plex-login" | "local-account" | "plex-server",
) {
  const panelIds = {
    choice: "setup-choice",
    "plex-login": "setup-plex-login",
    "local-account": "setup-local-account",
    "plex-server": "setup-plex-server",
  };
  Object.values(panelIds).forEach((id) => {
    $(`#${id}`).hidden = id !== panelIds[panel];
  });
  const step = panel === "choice" ? 1 : panel === "plex-server" ? 3 : 2;
  const localPath = panel === "local-account";
  document.querySelectorAll<HTMLElement>("[data-setup-step]").forEach((item) => {
    const itemStep = Number(item.dataset.setupStep);
    item.hidden = localPath && itemStep === 3;
    item.classList.toggle("active", itemStep === step);
    item.classList.toggle("completed", itemStep < step);
  });
  const secondLabel = document.querySelector<HTMLElement>(
    '[data-setup-step="2"] strong',
  );
  if (secondLabel) secondLabel.textContent = localPath ? "Admin account" : "Sign in";
}

async function showAuth({ resetPath = false } = {}) {
  accountRenderGeneration += 1;
  accountRenderAbort?.abort();
  accountRenderAbort = undefined;
  adminUsersRequest += 1;
  resetAdminRequests();
  // The form can accept text before the lazy script has registered its sign-out handler.
  if (!discoverySession) $("#search-form").reset();
  discoverySession = undefined;
  if (maintenanceRefreshTimer !== undefined) window.clearInterval(maintenanceRefreshTimer);
  maintenanceRefreshTimer = undefined;
  currentUser = undefined;
  document.body.classList.remove("authenticated");
  const authCard = $("#auth-card");
  const setupWizard = $("#setup-wizard");
  const loginForm = $("#login-form");
  const registerForm = $("#register-form");
  const plexLoginOption = $("#plex-login-option");
  loginForm.reset();
  registerForm.reset();
  setMessage(requiredDescendant(loginForm, ".form-message"), "");
  setMessage(requiredDescendant(registerForm, ".form-message"), "");
  setMessage(requiredDescendant(plexLoginOption, ".form-message"), "");
  $<HTMLButtonElement>("#plex-login").disabled = false;
  loginForm.hidden = true;
  registerForm.hidden = true;
  plexLoginOption.hidden = true;
  authCard.hidden = false;
  setupWizard.hidden = true;
  if (resetPath) window.history.replaceState({}, "", "/");

  const parameters = new URLSearchParams(window.location.search);
  invitationToken = parameters.get("invite") || "";
  try {
    const query = invitationToken ? `?invite=${encodeURIComponent(invitationToken)}` : "";
    const status = await api(`/api/auth/status${query}`);
    applyApplicationIdentity(status.applicationTitle);
    if (status.firstAccount) {
      invitationToken = "";
      window.history.replaceState({ setup: true }, "", "/setup");
      authCard.hidden = true;
      setupWizard.hidden = false;
      showSetupPanel("choice");
    } else if (invitationToken && status.invitationValid) {
      $("#auth-title").innerHTML = "You’re<br><em>invited.</em>";
      $("#auth-intro").textContent = "Create your account using this one-time invitation.";
      $("#register-title").textContent = "Create invited account";
      registerForm.hidden = false;
    } else {
      if (window.location.pathname === "/setup" || window.location.pathname === "/register") {
        window.history.replaceState({}, "", "/");
      }
      $("#auth-title").innerHTML = "Music, for<br><em>your people.</em>";
      $("#auth-intro").textContent = invitationToken
        ? "That invitation is invalid, expired, or already used. Ask an administrator for a new link."
        : "Sign in to discover and request music.";
      invitationToken = "";
      loginForm.hidden = false;
      plexLoginOption.hidden = !status.plexConfigured;
    }
  } catch (error) {
    $("#auth-intro").textContent = error.message;
    loginForm.hidden = false;
  }
}

async function completeAuthentication(endpoint: string, form: HTMLFormElement, message: Element, extra: JsonObject = {}) {
  const body = { ...Object.fromEntries(new FormData(form)), ...extra };
  try {
    const user = await api<CurrentUser>(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (endpoint === "/api/auth/register") {
      // Remove the one-time invitation bearer token from browser history as
      // soon as it has been consumed.
      window.history.replaceState({ view: "discover" }, "", "/");
    }
    await applyCurrentUser(user);
    form.reset();
    await refreshAdminStartupState();
  } catch (error) {
    setMessage(message, error.message, true);
  }
}

function setupAuth() {
  const loginForm = $<AppForm>("#login-form");
  const registerForm = $<AppForm>("#register-form");
  const setupLocalForm = $<AppForm>("#setup-local-form");
  loginForm.addEventListener("submit", (event) => {
    event.preventDefault();
    completeAuthentication(
      "/api/auth/login",
      loginForm,
      requiredDescendant(loginForm, ".form-message"),
      { remember: loginForm.remember.checked },
    );
  });
  registerForm.addEventListener("submit", (event) => {
    event.preventDefault();
    completeAuthentication(
      "/api/auth/register",
      registerForm,
      requiredDescendant(registerForm, ".form-message"),
      { invitationToken },
    );
  });
  setupLocalForm.addEventListener("submit", (event) => {
    event.preventDefault();
    completeAuthentication(
      "/api/auth/register",
      setupLocalForm,
      requiredDescendant(setupLocalForm, ".form-message"),
    );
  });

  $("#setup-choose-plex").addEventListener("click", () => showSetupPanel("plex-login"));
  $("#setup-skip-plex").addEventListener("click", () => showSetupPanel("local-account"));
  document.querySelectorAll<HTMLElement>("[data-setup-back]").forEach((button) => {
    button.addEventListener("click", () => {
      const destination = button.dataset.setupBack;
      if (destination === "plex-login") showSetupPanel("plex-login");
      else showSetupPanel("choice");
    });
  });

  const setupPlexButton = $<HTMLButtonElement>("#setup-plex-login-button");
  const setupPlexMessage = $("#setup-plex-login .form-message");
  const setupPlexServerMessage =
    document.querySelector<HTMLElement>("#setup-plex-message")
    || document.querySelector<HTMLElement>("#setup-plex-server .form-message")
    || $<HTMLElement>("#setup-plex-server .message");
  setupPlexButton.addEventListener("click", async () => {
    setupPlexButton.disabled = true;
    await startPlexAuthentication("server", setupPlexMessage, async (result) => {
      setupPlexFlowToken = result.flowToken;
      setupPlexServers = result.servers;
      populatePlexServers("setup", setupPlexServers);
      $("#setup-plex-account").textContent =
        `Signed in as ${result.account.username || result.account.email}. Choose how Melodarr should reach your server.`;
      showSetupPanel("plex-server");
      setMessage(setupPlexServerMessage, "");
    });
    setupPlexButton.disabled = false;
  });

  const regularPlexButton = $<HTMLButtonElement>("#plex-login");
  const regularPlexMessage = $("#plex-login-option .form-message");
  regularPlexButton.addEventListener("click", async () => {
    regularPlexButton.disabled = true;
    await startPlexAuthentication("login", regularPlexMessage, async (result) => {
      window.history.replaceState({ view: "discover" }, "", "/");
      await applyCurrentUser(result as CurrentUser);
      await refreshAdminStartupState();
    });
    regularPlexButton.disabled = false;
  });

  const resetSetupPlexLibraries = () => {
    $("#setup-plex-libraries").disabled = true;
    $<HTMLButtonElement>("#setup-finish-plex").disabled = true;
  };
  plexControlElements("setup").server.addEventListener("change", () => {
    populatePlexConnections("setup", setupPlexServers);
    resetSetupPlexLibraries();
  });
  plexControlElements("setup").connection.addEventListener(
    "change",
    resetSetupPlexLibraries,
  );

  const inspectButton = $<HTMLButtonElement>("#setup-test-plex");
  inspectButton.addEventListener("click", async () => {
    inspectButton.disabled = true;
    setMessage(setupPlexServerMessage, "Connecting to Plex…");
    try {
      const result = await api("/api/auth/plex/inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          flowToken: setupPlexFlowToken,
          ...selectedPlexConnection("setup"),
        }),
      });
      populateOptionPicker(
        $("#setup-plex-library-sections"),
        result.libraries,
        "title",
        "id",
        result.libraries.map((library: JsonObject) => library.id),
      );
      $("#setup-plex-libraries").disabled = false;
      $<HTMLButtonElement>("#setup-finish-plex").disabled = false;
      setMessage(setupPlexServerMessage, result.message);
    } catch (error) {
      $("#setup-plex-libraries").disabled = true;
      $<HTMLButtonElement>("#setup-finish-plex").disabled = true;
      setMessage(setupPlexServerMessage, error.message, true);
    } finally {
      inspectButton.disabled = false;
    }
  });

  const finishButton = $<HTMLButtonElement>("#setup-finish-plex");
  finishButton.addEventListener("click", async () => {
    const selectedIds = selectedOptionPickerValues("#setup-plex-library-sections");
    if (!selectedIds.length) {
      setMessage(
        setupPlexServerMessage,
        "Select at least one Plex music library.",
        true,
      );
      return;
    }
    finishButton.disabled = true;
    setMessage(
      setupPlexServerMessage,
      "Saving Plex and creating your administrator…",
    );
    try {
      const user = await api<CurrentUser>("/api/auth/plex/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          flowToken: setupPlexFlowToken,
          librarySectionIds: selectedIds,
        }),
      });
      window.history.replaceState({ view: "discover" }, "", "/");
      await applyCurrentUser(user);
      await refreshAdminStartupState();
    } catch (error) {
      setMessage(setupPlexServerMessage, error.message, true);
      finishButton.disabled = false;
    }
  });
  $("#logout").addEventListener("click", () => signOut());
}

/** End the session from either the header button or the account menu. */
async function signOut() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } finally {
    if (!sessionExpiryHandled) {
      window.dispatchEvent(new Event("melodarr-signed-out"));
      void showAuth({ resetPath: true });
    }
  }
}

function setupMelodarrSettings() {
  const form = $<MelodarrSettingsForm>("#melodarr-settings");
  const saveButton = requiredDescendant<HTMLButtonElement>(form, 'button[type="submit"]');
  const copyButton = $<HTMLButtonElement>("#copy-melodarr-api-key");
  const toggleButton = $<HTMLButtonElement>("#toggle-melodarr-api-key");
  const regenerateButton = $<HTMLButtonElement>("#regenerate-melodarr-api-key");
  const message = requiredDescendant<HTMLElement>(form, ".form-message");

  toggleButton.addEventListener("click", () => {
    const reveal = form.apiKey.type === "password";
    form.apiKey.type = reveal ? "text" : "password";
    toggleButton.setAttribute("aria-pressed", String(reveal));
    toggleButton.setAttribute("aria-label", reveal ? "Hide API key" : "Show API key");
    toggleButton.title = reveal ? "Hide API key" : "Show API key";
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    saveButton.disabled = true;
    setMessage(message, "Saving Melodarr settings…");
    try {
      const result = await api("/api/settings/melodarr", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          applicationTitle: form.applicationTitle.value,
          applicationUrl: form.applicationUrl.value,
        }),
      });
      applyApplicationIdentity(result.melodarr?.applicationTitle);
      setMessage(message, result.message || "Melodarr settings saved.");
    } catch (error) {
      setMessage(message, error.message, true);
    } finally {
      saveButton.disabled = false;
    }
  });

  copyButton.addEventListener("click", async () => {
    const copied = await copyInputValue(form.apiKey);
    setMessage(
      message,
      copied ? "API key copied." : "Copy the selected API key.",
      !copied,
    );
  });

  regenerateButton.addEventListener("click", async () => {
    if (!window.confirm(
      "Regenerate the API key? Existing AnimeThemes integrations will stop working until they use the new key.",
    )) return;
    regenerateButton.disabled = true;
    setMessage(message, "Regenerating API key…");
    try {
      const result = await api("/api/settings/melodarr/api-key/regenerate", {
        method: "POST",
      });
      form.apiKey.value = result.melodarr.apiKey;
      form.apiKey.type = "password";
      toggleButton.setAttribute("aria-pressed", "false");
      toggleButton.setAttribute("aria-label", "Show API key");
      toggleButton.title = "Show API key";
      setMessage(message, result.message);
    } catch (error) {
      setMessage(message, error.message, true);
    } finally {
      regenerateButton.disabled = false;
    }
  });
}

function setupLidarrSettings() {
  const form = $<AppForm>("#lidarr-settings");
  const testButton = $("#test-lidarr");
  const message = requiredDescendant<HTMLElement>(form, ".form-message");

  testButton.addEventListener("click", async () => {
    const body: JsonObject = Object.fromEntries(new FormData(form));
    body.useSsl = form.useSsl.checked;
    testButton.disabled = true;
    setMessage(message, "Testing connection…");

    try {
      const result = await api("/api/settings/lidarr/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      populateLidarrOptions(result.options);
      $("#lidarr-defaults").disabled = false;
      setMessage(message, `${result.message} Choose defaults, then save.`);
    } catch (error) {
      $("#lidarr-defaults").disabled = true;
      setMessage(message, error.message, true);
    } finally {
      testButton.disabled = false;
    }
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submitButton = requiredDescendant<HTMLButtonElement>(form, "fieldset button");
    const body: JsonObject = Object.fromEntries(new FormData(form));
    body.useSsl = form.useSsl.checked;
    body.tags = selectedOptionPickerValues("#default-tags").map(Number);
    body.searchForMissingAlbums = form.searchForMissingAlbums.checked;
    submitButton.disabled = true;
    setMessage(message, "Saving service…");

    try {
      await api("/api/settings/lidarr", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      setMessage(message, "Lidarr service saved.");
      await refreshSettings();
      window.dispatchEvent(new Event("melodarr-lidarr-settings-changed"));
    } catch (error) {
      setMessage(message, error.message, true);
    } finally {
      submitButton.disabled = false;
    }
  });
}

function setupMusicBrainzSettings() {
  const form = $<MusicBrainzSettingsForm>("#musicbrainz-settings");
  const testButton = $<HTMLButtonElement>("#test-musicbrainz");
  const saveButton = $<HTMLButtonElement>("#save-musicbrainz");
  const message = requiredDescendant<HTMLElement>(form, ".form-message");

  const payload = () => ({
    baseUrl: form.baseUrl.value,
    userAgent: form.userAgent.value,
    requestIntervalMs: Number(form.requestIntervalMs.value),
  });
  const setBusy = (busy: boolean) => {
    testButton.disabled = busy;
    saveButton.disabled = busy;
    form.toggleAttribute("aria-busy", busy);
  };

  testButton.addEventListener("click", async () => {
    if (!form.reportValidity()) return;
    setBusy(true);
    setMessage(message, "Testing MusicBrainz connection…");
    try {
      const result = await api("/api/settings/musicbrainz/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload()),
      });
      setMessage(message, `${result.message} (${result.latencyMs} ms)`);
    } catch (error) {
      setMessage(message, error.message, true);
    } finally {
      setBusy(false);
    }
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    setBusy(true);
    setMessage(message, "Saving MusicBrainz settings…");
    try {
      const result = await api("/api/settings/musicbrainz", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload()),
      });
      setMessage(message, result.message || "MusicBrainz settings saved.");
      await refreshSettings(false);
    } catch (error) {
      setMessage(message, error.message, true);
    } finally {
      setBusy(false);
    }
  });

  form.addEventListener("input", () => setMessage(message, ""));
}

function setupLastfmSettings() {
  const form = $<LastfmSettingsForm>("#lastfm-settings");
  const saveButton = $<HTMLButtonElement>("#save-lastfm-key");
  const clearButton = $<HTMLButtonElement>("#clear-lastfm-key");
  const message = requiredDescendant<HTMLElement>(form, ".form-message");

  const saveApiKey = async (apiKey: string, successMessage: string) => {
    saveButton.disabled = true;
    clearButton.disabled = true;
    form.setAttribute("aria-busy", "true");
    setMessage(message, apiKey ? "Saving Last.fm API key…" : "Clearing Last.fm API key…");
    try {
      const result = await api("/api/settings/lastfm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ apiKey }),
      });
      form.apiKey.value = "";
      setMessage(message, result.message || successMessage);
      await refreshSettings(false);
      window.dispatchEvent(new Event("melodarr-recommendations-changed"));
    } catch (error) {
      setMessage(message, error.message, true);
    } finally {
      saveButton.disabled = false;
      clearButton.disabled = false;
      form.removeAttribute("aria-busy");
    }
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const apiKey = form.apiKey.value.trim();
    if (!apiKey) {
      setMessage(message, "Enter a Last.fm API key to save.", true);
      form.apiKey.focus();
      return;
    }
    await saveApiKey(apiKey, "Last.fm API key saved.");
  });

  clearButton.addEventListener("click", async () => {
    if (!window.confirm(
      "Clear the shared Last.fm API key? Personalized Last.fm recommendations will stop for every user until a new key is saved.",
    )) return;
    await saveApiKey("", "Last.fm API key cleared.");
  });
}

function setupPlexSettings() {
  const card = $("#plex-settings");
  const connectButton = $<HTMLButtonElement>("#connect-plex");
  const testButton = $<HTMLButtonElement>("#settings-test-plex");
  const saveButton = $<HTMLButtonElement>("#settings-save-plex");
  const message = requiredDescendant<HTMLElement>(card, ".form-message");

  plexControlElements("settings").server.addEventListener("change", () => {
    populatePlexConnections("settings", settingsPlexServers);
    $("#plex-libraries").disabled = true;
    saveButton.disabled = true;
  });
  plexControlElements("settings").connection.addEventListener("change", () => {
    $("#plex-libraries").disabled = true;
    saveButton.disabled = true;
  });

  connectButton.addEventListener("click", async () => {
    connectButton.disabled = true;
    await startPlexAuthentication("server", message, async (result) => {
      settingsPlexFlowToken = result.flowToken;
      settingsPlexServers = result.servers;
      populatePlexServers("settings", settingsPlexServers);
      $("#plex-current-connection").hidden = true;
      $("#plex-settings-config").hidden = false;
      $("#plex-libraries").disabled = true;
      saveButton.disabled = true;
      setMessage(
        message,
        `Signed in as ${result.account.username || result.account.email}. Choose a server connection.`,
      );
    });
    connectButton.disabled = false;
  });

  testButton.addEventListener("click", async () => {
    testButton.disabled = true;
    setMessage(message, "Connecting to Plex…");
    try {
      const result = await api("/api/auth/plex/inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          flowToken: settingsPlexFlowToken,
          ...selectedPlexConnection("settings"),
        }),
      });
      populatePlexLibraries(
        result.libraries,
        result.libraries.map((library: JsonObject) => library.id),
      );
      saveButton.disabled = false;
      setMessage(message, result.message);
    } catch (error) {
      $("#plex-libraries").disabled = true;
      saveButton.disabled = true;
      setMessage(message, error.message, true);
    } finally {
      testButton.disabled = false;
    }
  });

  saveButton.addEventListener("click", async () => {
    const selectedIds = selectedOptionPickerValues("#plex-library-sections");
    if (!selectedIds.length) {
      setMessage(message, "Select at least one Plex music library.", true);
      return;
    }
    saveButton.disabled = true;
    setMessage(message, "Saving Plex libraries…");

    try {
      const user = await api<CurrentUser>("/api/auth/plex/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          flowToken: settingsPlexFlowToken,
          librarySectionIds: selectedIds,
        }),
      });
      currentUser = user;
      $("#plex-settings-config").hidden = true;
      setMessage(message, "Connected to Plex; full music-library scan queued.");
      await refreshSettings();
    } catch (error) {
      setMessage(message, error.message, true);
      saveButton.disabled = false;
    }
  });
}

function setupLibrary() {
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

  const loadLibrary = async (force = false) => {
    if (loadState === "loading" || (!force && loadState !== "idle")) return;
    loadState = "loading";
    if (filterFrame !== undefined) {
      window.cancelAnimationFrame(filterFrame);
      filterFrame = undefined;
    }
    loadButton.disabled = true;
    loadButton.textContent = "Loading…";
    results.setAttribute("aria-busy", "true");
    artworkObserver?.disconnect();
    deferredArtwork.clear();
    artworkQueue.length = 0;
    paginationObserver?.disconnect();
    results.replaceChildren(skeletonBlock("library-card", 12));
    discardDetachedArtwork();
    renderVersion += 1;
    libraryArtists = [];
    visibleArtists = [];
    renderedArtistCount = 0;
    search.value = "";
    filter.hidden = true;
    setMessage($("#library-message"), "Loading Plex library…");

    try {
      const library = await api("/api/library");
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
      results.replaceChildren();
      loadState = "error";
      loadButton.textContent = "Retry";
      setMessage($("#library-message"), `We couldn’t load your Plex library. ${error.message}`, true);
    } finally {
      results.removeAttribute("aria-busy");
      loadButton.disabled = false;
      if (loadState === "loaded") loadButton.textContent = "Reload";
    }
  };

  loadButton.addEventListener("click", () => loadLibrary(true));
  window.addEventListener("melodarr-library-visible", () => loadLibrary());
}

setupTheme();
setupNavigation();
setupAdminRequests();
setupAdminUsers();
setupStandalonePullToRefresh();
setupMelodarrSettings();
setupMusicBrainzSettings();
setupLidarrSettings();
setupLastfmSettings();
setupPlexSettings();
setupLibrary();
setupAuth();

api<CurrentUser>("/api/auth/me")
  .then(async (user) => {
    if (["/setup", "/register"].includes(window.location.pathname)) {
      window.history.replaceState({ view: "discover" }, "", "/");
    }
    await applyCurrentUser(user);
    await refreshAdminStartupState();
  })
  .catch(() => showAuth());
