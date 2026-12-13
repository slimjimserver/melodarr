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
  tableCell,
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

let lidarrDefaults: LidarrDefaults = {};

let settingsPlexFlowToken = "";
let settingsPlexServers: PlexServer[] = [];
let maintenanceRefreshTimer: number | undefined;
let maintenanceRefreshInFlight = false;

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

export async function refreshSettings(loadLidarrOptions = true) {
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

export async function refreshAdminStartupState() {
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

export async function refreshMaintenance() {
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

export function stopMaintenanceRefresh() {
  if (maintenanceRefreshTimer !== undefined) window.clearInterval(maintenanceRefreshTimer);
  maintenanceRefreshTimer = undefined;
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

export function setupMelodarrSettings() {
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
