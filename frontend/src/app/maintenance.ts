import { animeProgressText, type AnimeProgress } from "../anime-progress";
import { $, setMessage, tableCell } from "../ui";
import { openLidarrRetries } from "./lidarr-retries";
import { api, currentUser } from "./session";

type Job = {
  id: string;
  name: string;
  schedule?: string;
  failed?: boolean;
  running?: boolean;
  phase?: string;
  queued?: number;
  retrying?: number;
  total?: number;
  completed?: number;
  users?: number;
  stored?: number;
  lastSuccessfulAt?: number | null;
  lastFailedAt?: number | null;
  nextExecutionAt?: number | null;
  retryAt?: number | null;
};
type AnimeQueueArtist = AnimeProgress & { mbid: string; name: string };
type Service = "plex" | "lidarr";
type Health = {
  observedAt: number;
  workers: (Job & { artists?: AnimeQueueArtist[] })[];
  configured: Record<Service, boolean>;
  databaseBytes: number | null;
  artworkBytes: number;
  artworkLimitBytes: number;
  providers: {
    name: string; samples: number; failures: number; status: number | null;
    lastCheckedAt: number | null; lastMs: number | null; averageMs: number | null;
  }[];
  deliveries: {
    channel: "email" | "web-push"; kind: string; attempts: number;
    status: "pending" | "leased" | "sent" | "dead"; updatedAt: number; retryAt: number | null;
  }[];
};
type Maintenance = {
  jobs: (Job & { artists?: number })[];
  health?: Health;
  metadataDatabaseBytes: number;
  caches: {
    name: string; id: string; entries: number; expired: number;
    valueBytes: number; latestExpiry: number | null;
  }[];
};

let session: AbortController | undefined;
let refreshTimer: number | undefined;
let countdownTimer: number | undefined;
let loading = false;
let refreshAfterLoad = false;
let serverOffset = 0;

function formatBytes(bytes: number | null) {
  if (bytes === null) return "Unknown";
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const unit = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / (1024 ** unit);
  return value.toFixed(unit === 0 || value >= 10 ? 0 : 1) + " " + units[unit];
}

function timestamp(seconds?: number | null) {
  return seconds ? new Date(seconds * 1000).toLocaleString() : "—";
}

function updateCountdowns() {
  const now = (Date.now() + serverOffset) / 1000;
  document.querySelectorAll<HTMLElement>("#settings-jobs [data-retry-at]").forEach(cell => {
    const left = Math.ceil(Number(cell.dataset.retryAt) - now);
    const duration = left >= 3600 ? Math.floor(left / 3600) + "h " + Math.floor(left / 60) % 60 + "m"
      : left >= 60 ? Math.floor(left / 60) + "m " + left % 60 + "s" : left + "s";
    cell.textContent = left > 0 ? "Retry in " + duration : "Retry due";
  });
}

function retryCell(row: HTMLTableRowElement, retryAt?: number | null, next?: number | null) {
  const cell = tableCell(row, timestamp(next));
  if (retryAt) {
    cell.dataset.retryAt = String(retryAt);
    cell.title = timestamp(retryAt);
  }
}

function summary(title: string, value: string, detail: string, warning = false) {
  const block = document.createElement("div");
  const name = document.createElement("h3");
  name.textContent = title;
  const state = document.createElement("strong");
  state.textContent = value;
  if (warning) state.className = "health-warning";
  const description = document.createElement("span");
  description.textContent = detail;
  block.append(name, state, description);
  return block;
}

function syncSummary(service: Service, jobs: Job[], health: Health) {
  const title = service === "plex" ? "Plex" : "Lidarr";
  if (!health.configured[service]) return summary(title, "Not configured", "Connect in Services");
  const scans = jobs.filter(job => service === "plex"
    ? job.id === "plex-recent" || job.id === "plex-full" : job.id === "lidarr-library" || job.id === "lidarr-downloads");
  const issue = scans.find(job => job.failed);
  if (issue) return summary(title, "Scan failed", issue.name, true);
  const latest = Math.max(0, ...scans.filter(job => job.id !== "lidarr-downloads").map(job => job.lastSuccessfulAt || 0));
  const state = scans.some(job => job.running) ? "Syncing" : latest ? "Synced" : "Awaiting scan";
  return summary(title, state, latest ? "Last scan " + timestamp(latest) : "No successful scan recorded");
}

function renderHealth(data: Maintenance, health: Health) {
  serverOffset = health.observedAt * 1000 - Date.now();
  const allJobs: Job[] = [...data.jobs, ...health.workers];
  const failed = allJobs.filter(job => job.failed || job.retrying).length;
  $("#health-updated").textContent = "Updated " + timestamp(health.observedAt) + " · Refreshes every 10 seconds";
  $("#health-overview").replaceChildren(
    syncSummary("plex", allJobs, health), syncSummary("lidarr", allJobs, health),
    summary("Jobs", failed ? failed + (failed === 1 ? " needs attention" : " need attention") : "No failures",
      allJobs.filter(job => job.running).length + " running", failed > 0),
    summary("Storage", formatBytes(health.databaseBytes) + " database",
      formatBytes(health.artworkBytes) + " of " + formatBytes(health.artworkLimitBytes) + " artwork"),
  );

  const workers = $("#health-workers");
  let queueRendered = false;
  workers.replaceChildren(...health.workers.map(worker => {
    const row = jobRow(worker, health);
    if (worker.id === "anime-artists" && Array.isArray(worker.artists)) {
      renderAnimeQueue(row.cells[0], worker.artists);
      queueRendered = true;
    }
    return row;
  }));
  if (!queueRendered) clearAnimeQueue();

  const duration = (ms: number | null) => ms === null ? "—" : ms.toLocaleString() + " ms";
  const providers = $("#health-providers");
  providers.replaceChildren(...health.providers.map(provider => {
    const row = document.createElement("tr");
    tableCell(row, provider.name);
    const result = tableCell(row, !provider.samples ? "No requests" :
      provider.status ? "HTTP " + provider.status : "No response");
    if (provider.samples && (!provider.status || provider.status >= 400)) result.className = "health-warning";
    tableCell(row, duration(provider.lastMs));
    tableCell(row, duration(provider.averageMs));
    tableCell(row, provider.samples ? provider.failures + " of " + provider.samples : "—");
    tableCell(row, timestamp(provider.lastCheckedAt));
    return row;
  }));

  const deliveries = $("#health-deliveries");
  const labels = { pending: "Pending", leased: "Sending", sent: "Sent", dead: "Failed" };
  deliveries.replaceChildren(...health.deliveries.map(delivery => {
    const row = document.createElement("tr");
    tableCell(row, delivery.channel === "web-push" ? "Web Push" : "Email");
    tableCell(row, delivery.kind.replaceAll("-", " "));
    const status = tableCell(row, labels[delivery.status]);
    if (delivery.status === "dead") status.className = "health-warning";
    tableCell(row, String(delivery.attempts));
    tableCell(row, timestamp(delivery.updatedAt));
    retryCell(row, delivery.retryAt);
    return row;
  }));
  if (!health.deliveries.length) {
    const row = document.createElement("tr");
    tableCell(row, "No delivery history yet.").colSpan = 6;
    deliveries.append(row);
  }
}

function renderAnimeQueue(name: HTMLTableCellElement, artists: AnimeQueueArtist[]) {
  const count = artists.length;
  const total = count ? " · " + count + (count === 1 ? " artist" : " artists") : "";
  const panel = $<HTMLElement>("#anime-match-queue");
  const button = document.createElement("button");
  button.type = "button";
  button.className = "queue-toggle";
  button.dataset.action = "anime-match-queue";
  button.setAttribute("aria-controls", panel.id);
  function showQueue(open: boolean) {
    panel.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    button.textContent = (open ? "Hide queue" : "View queue") + total;
  }
  showQueue(!panel.hidden);
  button.addEventListener("click", () => showQueue(Boolean(panel.hidden)));
  name.append(button);

  const list = $("#anime-match-queue ul");
  list.replaceChildren(...artists.map(artist => {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = "/artists/" + encodeURIComponent(artist.mbid);
    link.dataset.action = "artist-" + artist.mbid;
    link.textContent = artist.name;
    const status = document.createElement("span");
    status.className = "job-status";
    if (artist.state === "matching" || artist.state === "refreshing") status.classList.add("running");
    if (artist.state === "retrying") status.classList.add("health-warning");
    status.textContent = animeProgressText(artist);
    item.append(link, status);
    if (artist.retryAt) {
      const retry = document.createElement("span");
      retry.dataset.retryAt = String(artist.retryAt);
      retry.title = timestamp(artist.retryAt);
      item.append(retry);
    }
    return item;
  }));
  if (!count) {
    const empty = document.createElement("li");
    empty.textContent = "No artists in the queue.";
    list.append(empty);
  }
}

function jobRow(job: Job, health?: Health) {
  const row = document.createElement("tr");
  const name = tableCell(row, job.name);
  if (job.schedule) {
    const schedule = document.createElement("small");
    schedule.textContent = job.schedule;
    name.append(schedule);
  }
  const service = job.id.startsWith("plex-") ? "plex" : job.id.startsWith("lidarr-") ? "lidarr" : undefined;
  const showRetryDetails = job.id === "lidarr-followups" && !!job.retrying && (!health || health.configured.lidarr);
  const status = document.createElement(showRetryDetails ? "button" : "span");
  status.className = "job-status";
  if (service && health && !health.configured[service]) status.textContent = "Not configured";
  else if (showRetryDetails && status instanceof HTMLButtonElement) {
    status.type = "button";
    status.classList.add("job-retry-details", "health-warning");
    status.textContent = job.retrying + " retrying";
    status.dataset.action = "lidarr-retry-details";
    status.setAttribute("aria-haspopup", "dialog");
    status.addEventListener("click", () => {
      if (session) openLidarrRetries(session.signal, refreshAfterQueueChange);
    });
  } else if (job.running) {
    status.classList.add("running");
    const phase = job.phase && job.phase !== "idle" ? job.phase : "Running";
    status.textContent = phase + (job.total ? " · " + job.completed + "/" + job.total : "");
  } else if (job.id === "anime-artists" && job.queued) {
    status.textContent = job.queued + (job.queued === 1 ? " check queued" : " checks queued");
  } else if (job.failed || job.retrying) {
    status.classList.add("health-warning");
    status.textContent = job.retrying ? job.retrying + " retrying" : "Failed";
    if (job.lastFailedAt) status.title = "Last failure " + timestamp(job.lastFailedAt);
  } else if (job.queued) status.textContent = job.queued + " queued";
  else if (job.id === "plex-history" && job.lastSuccessfulAt) {
    status.textContent = (job.stored || 0).toLocaleString() + " listens · " + (job.users || 0) + " users";
  } else status.textContent = "Idle";
  tableCell(row, "").append(status);
  tableCell(row, timestamp(job.lastSuccessfulAt));
  retryCell(row, job.retryAt, job.nextExecutionAt);
  return row;
}

function action(row: HTMLTableRowElement, path: string, cache?: string, running = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = cache ? "Flush cache" : running ? "Running…" : "Run now";
  button.disabled = running;
  if (!cache) button.className = "run-job";
  button.dataset.action = path;
  button.addEventListener("click", async () => {
    if (!session || currentUser?.role !== "admin") return;
    const { signal } = session;
    if (cache && !window.confirm("Flush " + cache + "? It will be rebuilt as Melodarr uses it.")) return;
    button.disabled = true;
    try {
      const result = await api<{ message: string }>(path, { method: "POST", signal });
      if (signal.aborted) return;
      setMessage($("#maintenance-message"), result.message);
      await refreshMaintenance();
    } catch (error) {
      if (!signal.aborted) setMessage($("#maintenance-message"), error.message, true);
    } finally { button.disabled = false; }
  });
  tableCell(row, "").append(button);
}

export async function refreshMaintenance() {
  if (!session || currentUser?.role !== "admin" || loading) return;
  const { signal } = session;
  loading = true;
  try {
    const data = await api<Maintenance>("/api/settings/maintenance", { signal });
    if (signal.aborted) return;
    const focused = document.activeElement instanceof HTMLElement ? document.activeElement.dataset.action : undefined;
    $("#health-updated").classList.remove("error");
    if (data.health) renderHealth(data, data.health);
    $("#jobs-table").replaceChildren(...data.jobs.map(job => {
      const row = jobRow(job, data.health);
      action(row, "/api/settings/jobs/" + encodeURIComponent(job.id) + "/run", undefined, job.running);
      return row;
    }));
    $("#cache-table").replaceChildren(...data.caches.map(cache => {
      const row = document.createElement("tr");
      tableCell(row, cache.name);
      tableCell(row, cache.entries.toLocaleString());
      tableCell(row, cache.expired.toLocaleString());
      tableCell(row, formatBytes(cache.valueBytes));
      tableCell(row, cache.latestExpiry ? timestamp(cache.latestExpiry) : "On demand");
      action(row, "/api/settings/cache/" + encodeURIComponent(cache.id) + "/flush", cache.name);
      return row;
    }));
    if (focused) document.querySelectorAll<HTMLElement>("#settings-jobs [data-action]").forEach(control => {
      if (control.dataset.action === focused) control.focus({ preventScroll: true });
    });
    $("#metadata-cache-size").textContent = "Metadata DB · " + formatBytes(data.metadataDatabaseBytes);
    updateCountdowns();
  } catch (error) {
    if (!signal.aborted) setMessage($("#health-updated"), error.message, true);
  } finally {
    if (!signal.aborted) {
      loading = false;
      if (refreshAfterLoad) {
        refreshAfterLoad = false;
        void refreshMaintenance();
      }
    }
  }
}

async function refreshAfterQueueChange() {
  if (loading) refreshAfterLoad = true;
  else await refreshMaintenance();
}

export function startMaintenanceRefresh() {
  session = new AbortController();
  void refreshMaintenance();
  refreshTimer = window.setInterval(refreshMaintenance, 10_000);
  countdownTimer = window.setInterval(updateCountdowns, 1_000);
}

function clearAnimeQueue() {
  $("#anime-match-queue").hidden = true;
  $("#anime-match-queue ul").replaceChildren();
}

export function stopMaintenanceRefresh() {
  if (!session) return;
  session.abort();
  session = undefined;
  loading = false;
  refreshAfterLoad = false;
  window.clearInterval(refreshTimer);
  window.clearInterval(countdownTimer);
  clearAnimeQueue();
  for (const id of ["health-overview", "jobs-table", "cache-table", "health-workers", "health-providers", "health-deliveries"]) {
    $("#" + id).replaceChildren();
  }
  $("#health-updated").textContent = "Checking local job and cache information…";
  $("#maintenance-message").textContent = "";
  $("#metadata-cache-size").textContent = "Metadata DB · —";
}
