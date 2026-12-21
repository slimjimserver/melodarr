import type {
  AppForm,
  CurrentUser,
  JsonObject,
  LastfmSettingsForm,
  LidarrDefaults,
  MelodarrSettingsForm,
  MusicBrainzSettingsForm,
  PlexServer,
  SettingsPage,
} from "../types";
import {
  $,
  addSelectOptions,
  applyApplicationIdentity,
  copyInputValue,
  populateOptionPicker,
  requiredDescendant,
  resetPageScroll,
  selectedOptionPickerValues,
  setMessage,
  setServiceState,
} from "../ui";
import { api, currentUser, setCurrentUser } from "./session";
import {
  plexControlElements,
  populatePlexConnections,
  populatePlexServers,
  selectedPlexConnection,
  startPlexAuthentication,
} from "./plex";
import { refreshAdminRequests, refreshAdminUsers } from "./admin";
import { startMaintenanceRefresh, stopMaintenanceRefresh } from "./maintenance";

export { refreshMaintenance, stopMaintenanceRefresh } from "./maintenance";

let lidarrDefaults: LidarrDefaults = {};
let serviceReadVersion = 0;
let notificationReadVersion = 0;

let settingsPlexFlowToken = "";
let settingsPlexServers: PlexServer[] = [];

function populateLidarrOptions(options: JsonObject) {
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

function setMelodarrApiKey(value: string) {
  const form = $<MelodarrSettingsForm>("#melodarr-settings");
  form.apiKey.value = value;
  form.apiKey.type = "password";
  const toggle = $("#toggle-melodarr-api-key");
  toggle.setAttribute("aria-pressed", "false");
  toggle.setAttribute("aria-label", "Show API key");
  toggle.title = "Show API key";
}

// Both endpoints report saved settings. Neither probes the remote servers.
function showServiceConfiguration(lidarr: boolean, plex: boolean) {
  if (typeof lidarr !== "boolean" || typeof plex !== "boolean") return;
  const status = $("#status");
  const labels = [lidarr ? "Lidarr configured" : "Lidarr not configured"];
  if (plex) labels.push("Plex configured");
  status.textContent = labels.join(" · ");
  status.className = lidarr ? "status" : "status warn";
  $("#lidarr-setup-tip").hidden = lidarr;
}

export async function refreshSettings(loadLidarrOptions = true) {
  const user = currentUser;
  if (user?.role !== "admin") return;
  const readVersion = ++serviceReadVersion;
  const loadError = $("#settings-load-error");
  let settings: JsonObject;
  try {
    settings = await api("/api/settings");
  } catch {
    // Loading /settings is separate from authenticating. A transient error
    // must not trigger the sign-in screen or offer an empty form to save.
    if (currentUser !== user || readVersion !== serviceReadVersion) return;
    $("#status").textContent = "Service settings unavailable";
    $("#status").className = "status warn";
    loadError.hidden = false;
    $("#retry-settings").focus();
    return;
  }
  if (currentUser !== user || readVersion !== serviceReadVersion) return;
  if (!loadError.hidden) {
    loadError.hidden = true;
    if (window.location.hash === "#lidarr-settings") focusLidarrHostname();
    else $("#settings-services").focus();
  }
  const { lidarr, plex } = settings;
  showServiceConfiguration(lidarr.configured, plex.configured);
  lidarrDefaults = lidarr.defaults || {};

  const melodarr = settings.melodarr || {};
  const melodarrForm = $<MelodarrSettingsForm>("#melodarr-settings");
  melodarrForm.applicationTitle.value = melodarr.applicationTitle || "Melodarr";
  melodarrForm.applicationUrl.value = melodarr.applicationUrl || "";
  setMelodarrApiKey(melodarr.apiKey || "");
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
    lidarr.configured ? `Configured · ${lidarr.url}` : "Not configured",
    lidarr.configured ? "ready" : "idle",
  );
  setServiceState(
    $("#plex-state"),
    plex.configured ? `Configured · ${plex.serverName || plex.url}` : "Not configured",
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
  $("#lidarr-key-hint").hidden = !lidarr.configured;
  if (lidarr.url) {
    const connection = parseLidarrUrl(lidarr.url);
    form.hostname.value = connection.hostname;
    form.port.value = connection.port;
    form.useSsl.checked = connection.useSsl;
    form.externalUrl.value = lidarr.externalUrl || "";
    $("#lidarr-defaults").disabled = false;
  }

  form.monitor.value = lidarrDefaults.monitor || "all";
  form.monitorNewItems.value = lidarrDefaults.monitorNewItems || "all";
  form.searchForMissingAlbums.checked = lidarrDefaults.searchForMissingAlbums !== false;

  if (lidarr.url && loadLidarrOptions) {
    try {
      const options = await api("/api/lidarr/options");
      if (currentUser !== user || readVersion !== serviceReadVersion) return;
      populateLidarrOptions(options);
    } catch {
      // Leave the form usable so an administrator can correct the configuration.
      if (currentUser !== user || readVersion !== serviceReadVersion) return;
      setServiceState($("#lidarr-state"), "Configured · Couldn’t load options", "warning");
    }
  }
}

async function refreshServiceStatus() {
  const user = currentUser;
  const readVersion = ++serviceReadVersion;
  try {
    const services = await api("/api/health");
    if (currentUser !== user || readVersion !== serviceReadVersion) return;
    showServiceConfiguration(services.lidarr, services.plex);
  } catch {
    // A failed configuration read must not turn a valid login into a sign-out.
    if (currentUser !== user || readVersion !== serviceReadVersion) return;
    $("#status").textContent = "Service settings unavailable";
    $("#status").className = "status warn";
  }
}

export async function refreshAdminStartupState() {
  if (currentUser?.role !== "admin") return;
  if (window.location.pathname.startsWith("/settings")) {
    await refreshSettings(window.location.pathname === "/settings");
  } else {
    await refreshServiceStatus();
  }
}

async function refreshNotificationSettings() {
  const user = currentUser;
  if (user?.role !== "admin") return;
  const globalForm = document.querySelector<HTMLFormElement>("#notification-global-settings");
  const emailForm = document.querySelector<HTMLFormElement>("#notification-email-settings");
  const pushForm = document.querySelector<HTMLFormElement>("#notification-web-push-settings");
  if (!globalForm || !emailForm || !pushForm) return;
  const readVersion = ++notificationReadVersion;
  const state = $("#notification-state");
  const groups = document.querySelectorAll<HTMLFieldSetElement>("#settings-notifications fieldset");
  // Until the saved values and submit handlers are ready, a native submission
  // would put the form fields in the browser URL.
  groups.forEach(group => { group.disabled = true; });
  setServiceState(state, "Loading…", "idle");
  try {
    const config = await api("/api/settings/notifications");
    if (currentUser !== user || readVersion !== notificationReadVersion) return;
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
    groups.forEach(group => { group.disabled = false; });
  } catch (error) {
    if (currentUser !== user || readVersion !== notificationReadVersion) return;
    setMessage(state, `${error.message} Reopen Notifications to retry.`, true);
  }
}

function focusLidarrHostname() {
  const hostname = $<HTMLInputElement>('#lidarr-settings [name="hostname"]');
  hostname.focus({ preventScroll: true });
  hostname.scrollIntoView({ block: "center" });
}

export function showSettingsPage(page: SettingsPage, updateHistory = true) {
  if (currentUser?.role !== "admin") {
    stopMaintenanceRefresh();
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
  stopMaintenanceRefresh();
  if (page === "jobs") {
    startMaintenanceRefresh();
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
  if (page === "services" && window.location.hash === "#lidarr-settings") {
    focusLidarrHostname();
  } else if (currentTab && window.matchMedia("(max-width: 700px)").matches) {
    window.requestAnimationFrame(() => currentTab?.scrollIntoView({ block: "nearest", inline: "center" }));
  }
}

export function setupMelodarrSettings() {
  window.addEventListener("melodarr-signed-out", () => {
    serviceReadVersion += 1;
    notificationReadVersion += 1;
    settingsPlexFlowToken = "";
    settingsPlexServers = [];
    document.querySelectorAll<HTMLFormElement>("#settings form").forEach(form => form.reset());
    setMelodarrApiKey("");
  });
  const retry = $<HTMLButtonElement>("#retry-settings");
  retry.addEventListener("click", async () => {
    retry.disabled = true;
    try {
      await refreshSettings();
    } finally {
      retry.disabled = false;
      if (!$("#settings-load-error").hidden) retry.focus();
    }
  });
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
    const owner = currentUser;
    if (!window.confirm(
      "Regenerate the API key? Existing AnimeThemes integrations will stop working until they use the new key.",
    )) return;
    regenerateButton.disabled = true;
    setMessage(message, "Regenerating API key…");
    try {
      const result = await api("/api/settings/melodarr/api-key/regenerate", {
        method: "POST",
      });
      if (owner !== currentUser) return;
      setMelodarrApiKey(result.melodarr.apiKey);
      setMessage(message, result.message);
    } catch (error) {
      if (owner === currentUser) setMessage(message, error.message, true);
    } finally {
      if (owner === currentUser) regenerateButton.disabled = false;
    }
  });
}

export function setupLidarrSettings() {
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

export function setupMusicBrainzSettings() {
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

export function setupLastfmSettings() {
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

export function setupPlexSettings() {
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
    const owner = currentUser;
    if (owner?.role !== "admin") return;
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
      if (currentUser !== owner) return;
      setCurrentUser(user);
      $("#plex-settings-config").hidden = true;
      setMessage(message, "Connected to Plex; full music-library scan queued.");
      await refreshSettings();
    } catch (error) {
      setMessage(message, error.message, true);
      saveButton.disabled = false;
    }
  });
}
