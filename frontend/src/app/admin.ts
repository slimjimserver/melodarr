import type { AdminRequest, AdminRequestPagination, AdminUser, AdminUserIdentity } from "../types";
import { $, mobilePlexDestination, normalizeSearch, setMessage, showToast, skeletonBlock, tableCell } from "../ui";
import { api, currentUser } from "./session";
import { confirmRequestDeletion, deleteRequestButton, type RequestEntry } from "./request-deletion";
import {
  adminRequestDisplayName,
  adminUserDisplayName,
  adminUserRouteUsername,
  appendRequestLifecycle,
  createAnimeHistoryLinks,
  createUserAvatar,
  joinedDate,
} from "./history";

let adminUsers: AdminUser[] = [];
let adminUsersRequest = 0;
let adminRequestsAbort: AbortController | undefined;
let adminRequestsTimer: number | undefined;
const emptyAdminPage: AdminRequestPagination = { page: 1, pageSize: 100, total: 0, totalPages: 0 };
let adminRequestsPagination = emptyAdminPage;

export function resetAdminState() {
  adminUsersRequest += 1;
  adminUsers = [];
  $("#users-search").value = "";
  $("#users-table").replaceChildren();
  setMessage($("#users-message"), "");
  setAdminUserStats();
  resetAdminRequests();
}

export function updateAdminRole(identity: AdminUserIdentity) {
  adminUsers = adminUsers.map((candidate) => (
    candidate.id === identity.id ? { ...candidate, role: identity.role } : candidate
  ));
  setAdminUserStats();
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

function createAdminRequestItem(item: AdminRequest, entry: RequestEntry, select: HTMLInputElement, refresh: () => void) {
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

  const check = document.createElement("label");
  check.className = "admin-request-check";
  check.append(select);
  const actions = document.createElement("div");
  actions.className = "admin-request-actions";
  const plexBadge = createAdminRequestPlexBadge(item);
  if (plexBadge) actions.append(plexBadge);
  actions.append(deleteRequestButton(entry, refresh));
  row.append(check, detail, requester, actions);
  appendRequestLifecycle(copy, row, item, currentUser?.role === "admin");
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
  $("#admin-requests-selection").hidden = !requests.length;
  if (!requests.length) {
    const empty = document.createElement("p");
    empty.className = "message admin-request-empty";
    empty.textContent = filtered
      ? "No requests match the current filters."
      : "No requests yet. Requests from users and automation will appear here.";
    list.append(empty);
  } else {
    const selectPage = $<HTMLInputElement>("#admin-select-page");
    const remove = $<HTMLButtonElement>("#admin-delete-selected");
    const entries = requests.map(item => ({
      id: item.id,
      label: [item.name, item.artist_name, item.release_type, adminRequestDisplayName(item)].filter(Boolean).join(" · "),
    }));
    const checks = entries.map(entry => {
      const input = document.createElement("input");
      input.type = "checkbox";
      input.setAttribute("aria-label", "Select request for " + entry.label);
      return input;
    });
    const selected = () => entries.filter((_, index) => checks[index].checked);
    const updateSelection = () => {
      const count = selected().length;
      selectPage.checked = count === entries.length;
      selectPage.indeterminate = count > 0 && count < entries.length;
      remove.disabled = !count;
      remove.textContent = count ? `Delete selected (${count})` : "Delete selected";
    };
    const refresh = async (index: number) => {
      if ($("#settings-requests").hidden) return;
      await refreshAdminRequests();
      if ($("#settings-requests").hidden || document.activeElement !== document.body) return;
      const titles = list.querySelectorAll<HTMLAnchorElement>(".history-title");
      (titles[Math.min(index, titles.length - 1)] ?? $("#admin-requests-search")).focus();
    };
    requests.forEach((item, index) => {
      checks[index].addEventListener("change", updateSelection);
      list.append(createAdminRequestItem(item, entries[index], checks[index], () => refresh(index)));
    });
    selectPage.onchange = () => {
      checks.forEach(check => { check.checked = selectPage.checked; });
      updateSelection();
    };
    remove.onclick = () => confirmRequestDeletion(selected(), () => refresh(0));
    updateSelection();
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
  $("#admin-requests-selection").hidden = true;
  $("#admin-select-page").onchange = null;
  $("#admin-delete-selected").onclick = null;
}

function resetAdminRequests() {
  cancelAdminRequests();
  adminRequestsPagination = emptyAdminPage;
  $("#admin-requests-search").value = "";
  $("#admin-requests-type").value = "all";
  $("#admin-requests-status").value = "all";
  $("#admin-requests-list").replaceChildren();
  $("#admin-requests-list").removeAttribute("aria-busy");
  setMessage($("#admin-requests-message"), "");
  setAdminRequestStats([], false);
  renderAdminRequestPagination();
}

export async function refreshAdminRequests(page = adminRequestsPagination.page) {
  cancelAdminRequests();
  if (currentUser?.role !== "admin") return;
  const controller = new AbortController();
  adminRequestsAbort = controller;
  const { signal } = controller;
  const query = $("#admin-requests-search").value.trim();
  const kind = $("#admin-requests-type").value;
  const status = $("#admin-requests-status").value;
  const filtered = Boolean(query) || kind !== "all" || status !== "all";
  const params = new URLSearchParams({ page: String(page) });
  if (query) params.set("q", query);
  if (kind !== "all") params.set("kind", kind);
  if (status !== "all") params.set("status", status);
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
      return refreshAdminRequests(Math.max(1, result.pagination.totalPages));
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

export function setupAdminRequests() {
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
  $("#admin-requests-status").addEventListener("change", () => refreshAdminRequests(1));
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
      window.dispatchEvent(new CustomEvent("melodarr-open-profile", { detail: routeUsername }));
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

export async function refreshAdminUsers() {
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
  const owner = currentUser;
  if (owner?.role !== "admin") return;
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
    if (currentUser !== owner) return;
    adminUsers = adminUsers.filter((candidate) => candidate.id !== user.id);
    setAdminUserStats();
    renderAdminUsers();
    const message = `Deleted ${displayName}.`;
    setMessage($("#users-message"), message);
    showToast(message);
  } catch (error) {
    if (currentUser !== owner) return;
    setMessage($("#users-message"), error.message, true);
    showToast(error.message, true);
    if (button.isConnected) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
  }
}

export function setupAdminUsers() {
  $("#refresh-users").addEventListener("click", () => refreshAdminUsers());
  $<HTMLInputElement>("#users-search").addEventListener("input", () => renderAdminUsers());
}
