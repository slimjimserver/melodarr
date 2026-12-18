import type { AccountPage, AdminUserIdentity, AppForm, AppView, CurrentUser, JsonObject } from "../types";
import { $, copyInputValue, mobilePlexDestination, requiredDescendant, setMessage } from "../ui";
import { api, currentUser } from "./session";
import { startPlexAuthentication } from "./plex";
import { adminUserDisplayName, appendRequestLifecycle, createAnimeHistoryLinks, createUserAvatar } from "./history";
import { updateAdminRole } from "./admin";
import { deleteRequestButton } from "./request-deletion";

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

let accountRenderGeneration = 0;
let accountRenderAbort: AbortController | undefined;

export function cancelAccountRender() {
  accountRenderGeneration += 1;
  accountRenderAbort?.abort();
  accountRenderAbort = undefined;
}

export function createAccountPages(
  showView: (view: AppView, updateHistory?: boolean, accountPage?: AccountPage) => void,
) {
  let activeAccountUsername = "";
  let activeAccountRequestPage: number | string = 1;
  let activeAccountRequestQuery = "";
  let activeAccountRequestStatus = "all";
  const tasteMutations = new Map<string, {
    owner: CurrentUser; included: boolean; previous: boolean; pending: boolean; message: string;
  }>();
  window.addEventListener("melodarr-signed-out", () => {
    tasteMutations.clear();
    activeAccountUsername = "";
    activeAccountRequestQuery = "";
    $("#account-content").replaceChildren();
  });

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

  function createHistoryItem(item: JsonObject, route: string, editableTaste: boolean, refresh: () => void) {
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
    appendRequestLifecycle(copy, row, item, currentUser?.role === "admin");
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
    if (typeof item.id === "number" && (editableTaste || currentUser?.role === "admin")) {
      const label = [item.name, item.artist_name, item.release_type, !editableTaste && activeAccountUsername]
        .filter(Boolean).join(" · ");
      const remove = deleteRequestButton({ id: item.id, label }, () => {
        tasteMutations.delete(String(item.id));
        refresh();
      });
      remove.dataset.requestFocusKey = JSON.stringify([route, item.id, "delete"]);
      (row.querySelector(".request-taste-controls") ?? main).append(remove);
    }
    row.querySelectorAll<HTMLElement>('a, input[type="checkbox"], .request-progress-toggle').forEach(control => {
      const identity = control instanceof HTMLAnchorElement ? `link:${control.getAttribute("href")}`
        : control instanceof HTMLButtonElement ? "progress" : "recommendations";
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
              updateAdminRole(identity);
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

        const renderResults = (data: JsonObject, query: string, requestStatus: string, focusFallback: HTMLElement, afterDelete: boolean) => {
          // Read focus at replacement time, rather than when loading began:
          // users can continue navigating while a response is pending.
          let focusKey = focusedResultKey();
          const previousSections = Array.from(results.querySelectorAll("details"));
          if (afterDelete && focusKey && document.activeElement?.matches(".request-delete")) {
            const section = document.activeElement.closest("details")!;
            const row = document.activeElement.closest("article")!;
            const neighbor = row.nextElementSibling ?? row.previousElementSibling;
            focusKey = neighbor?.querySelector<HTMLElement>(".history-title")?.dataset.requestFocusKey
              ?? section.querySelector("summary")!.dataset.requestFocusKey!;
          }
          results.replaceChildren();
          const filtered = Boolean(query) || requestStatus !== "all";
          const emptyMessage = query ? "No matching requests."
            : requestStatus === "requested" ? "No requested items found."
            : requestStatus === "available" ? "No available items found." : "No requests yet.";
          const requestGroups: [string, JsonObject[], string][] = [
            ["Artists", data.requests?.artist || [], "artists"],
            ["Release groups", data.requests?.["release-group"] || [], "albums"],
          ];
          requestGroups.forEach(([title, requests, route], index) => {
            const section = document.createElement("details");
            section.className = "account-section request-history-section";
            const summary = document.createElement("summary");
            summary.dataset.requestFocusKey = `section:${route}`;
            const heading = document.createElement("h2");
            const count = data.matchCounts?.[route === "artists" ? "artist" : "release-group"] ?? requests.length;
            section.open = afterDelete && previousSections[index] ? previousSections[index].open
              : filtered ? count > 0 : route === "albums";
            heading.textContent = filtered ? `${title} (${count.toLocaleString()})` : title;
            summary.append(heading);
            const list = document.createElement("div"); list.className = "results";
            if (!requests.length) {
              const empty = document.createElement("p");
              empty.className = "message";
              empty.textContent = filtered && count > 0 ? "No matching requests on this page." : emptyMessage;
              list.append(empty);
            }
            const refresh = () => {
              if (!isCurrentRender()) return;
              void loadResults(activeAccountRequestQuery, activeAccountRequestPage, activeAccountRequestStatus, searchInput, true);
            };
            requests.forEach((item: JsonObject) => list.append(createHistoryItem(item, route, isOwnAccount, refresh)));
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
            showAccountPage("requests", true, targetUsername, nextPage, query, requestStatus);
          };
          previous.addEventListener("click", () => showRequestPage(pagination.page - 1));
          next.addEventListener("click", () => showRequestPage(pagination.page + 1));
          paginationControls.append(previous, status, next);
          results.append(paginationControls);
          restoreResultFocus(focusKey, focusFallback);
        };

        const loadResults = async (query: string, requestPage: number | string, requestStatus: string, focusFallback: HTMLElement = searchInput, afterDelete = false) => {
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
              const page = afterDelete ? Math.max(1, data.pagination?.totalPages ?? 1) : 1;
              activeAccountRequestPage = page;
              window.history.replaceState({ account: "requests", username: targetUsername, page }, "", accountPath("requests", targetUsername, page));
              params.set("page", String(page));
              data = await api(`/api/account/profile?${params}`, { signal: fetchController.signal });
            }
            if (!isCurrentRender() || generation !== searchGeneration) return;
            renderResults(data, query, requestStatus, focusFallback, afterDelete);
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
          showAccountPage("notifications", false, targetUsername);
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
          remove.addEventListener("click", async () => { remove.disabled = true; try { await api(`/api/account/notifications/subscriptions/${encodeURIComponent(String(device.id))}`, { method: "DELETE" }); showAccountPage("notifications", false, targetUsername); } catch (error) { setMessage(formMessage, error.message, true); remove.disabled = false; } });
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

  function showAccountPage(
    page: AccountPage = "profile",
    updateHistory = true,
    username = activeAccountUsername || currentUser?.username,
    requestPage: number | string = 1,
    requestQuery = "",
    requestStatus = "all",
  ) {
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
  }

  return { showAccountPage, isOwnAccountUsername, setActiveAccountRoute, updatePrimaryRequestsLinks };
}
