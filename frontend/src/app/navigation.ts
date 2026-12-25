import type { AccountPage, AppView, SettingsPage } from "../types";
import { $, focusMainContent, isPlainPrimaryClick, resetPageScroll, showToast } from "../ui";
import { currentUser } from "./session";
import { discoverySession, startDiscovery } from "./loader";
import { refreshMaintenance, refreshSettings, showSettingsPage, stopMaintenanceRefresh } from "./settings";
import { cancelAccountRender, createAccountPages } from "./account";
import { signOut } from "./auth";

// Plex holdings tell a requester what is already available, so the library is
// readable by every account. Settings remains administrator-only.
const VIEWS_FOR_EVERY_USER = ["discover", "following", "weekly", "popular", "detail", "library", "account", "rooms"];

if ("scrollRestoration" in window.history) {
  window.history.scrollRestoration = "manual";
}

export function setupNavigation() {
  // WebKit can mark dialog autofocus and the restored tab panel as focus-visible after a tap.
  document.addEventListener("pointerdown", event => {
    document.documentElement.toggleAttribute("data-touch", event.pointerType === "touch");
  }, true);
  document.addEventListener("keydown", () => document.documentElement.removeAttribute("data-touch"), true);

  const { showAccountPage, isOwnAccountUsername, setActiveAccountRoute, updatePrimaryRequestsLinks } =
    createAccountPages(showView);

  window.addEventListener("melodarr-open-profile", (event) => {
    showAccountPage("profile", true, (event as CustomEvent<string>).detail);
  });

  function showView(view: AppView, updateHistory = true, accountPage: AccountPage | null = null) {
    if (!currentUser || (currentUser.role !== "admin" && !VIEWS_FOR_EVERY_USER.includes(view))) view = "discover";
    if (view !== "account") cancelAccountRender();
    document.querySelectorAll(".nav-link, .view").forEach((element) => element.classList.remove("active"));
    updatePrimaryRequestsLinks();
    // Both primary navigation bars share active state, with Requests mapped
    // to its existing account page rather than a separate application view.
    document.querySelectorAll<HTMLElement>("[data-view]").forEach((button) => {
      const isCurrent = button.dataset.primaryAccount === "requests"
        ? view === "account" && accountPage === "requests"
        : button.dataset.view === (view === "following" || view === "weekly" || view === "popular" ? "discover" : view);
      button.classList.toggle("active", isCurrent);
      if (isCurrent) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    $(`#${view}`).classList.add("active");
    if ((view === "discover" || view === "following" || view === "weekly" || view === "popular") && currentUser && discoverySession !== currentUser) {
      startDiscovery();
    }
    if (view !== "account") setActiveAccountRoute(null);
    if (view === "library") {
      window.dispatchEvent(new Event("melodarr-library-visible"));
    }
    if (view !== "settings") stopMaintenanceRefresh();
    if (updateHistory) {
      const path = view === "discover" ? "/" : view === "following" ? "/discover/following"
        : view === "weekly" ? "/discover/albums-of-the-week" : view === "popular" ? "/discover/popular-albums" : `/${view}`;
      window.history.pushState(view === "weekly" || view === "popular" ? { view, fromDiscover: true } : { view }, "", path);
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

  $("#open-following").addEventListener("click", event => {
    if (!isPlainPrimaryClick(event)) return;
    event.preventDefault();
    showView("following");
  });
  $("#open-weekly").addEventListener("click", event => {
    if (!isPlainPrimaryClick(event)) return;
    event.preventDefault();
    showView("weekly");
  });
  window.addEventListener("melodarr-open-popular", () => showView("popular"));
  window.addEventListener("melodarr-return-discover", () => showView("discover"));

  document.querySelectorAll<HTMLAnchorElement>(".nav-link").forEach((link) => {
    link.addEventListener("click", (event) => {
      if (!isPlainPrimaryClick(event)) return;
      event.preventDefault();
      if (link.dataset.primaryAccount === "requests") {
        showAccountPage("requests", true, currentUser?.username);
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
    if (window.location.pathname === "/discover/following" || window.location.pathname === "/discover/albums-of-the-week" || window.location.pathname === "/discover/popular-albums") {
      showView(window.location.pathname === "/discover/following" ? "following" : window.location.pathname === "/discover/popular-albums" ? "popular" : "weekly", false);
      return;
    }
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
      showAccountPage(accountPage, false, accountUsername, requestPage, requestQuery, requestStatus);
      return;
    }
    const view = window.location.pathname.slice(1) || "discover";
    showView((["discover", "library", "settings", "rooms"].includes(view) ? view : "discover") as AppView, false);
  });

  const initialView = window.location.pathname.slice(1) || "discover";
  if (initialView === "discover/following") showView("following", false);
  if (initialView === "discover/albums-of-the-week") showView("weekly", false);
  if (initialView === "discover/popular-albums") showView("popular", false);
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
    showAccountPage("profile", true, currentUser.username);
  });
  document.querySelectorAll<HTMLAnchorElement>("[data-account-route]").forEach((link) => link.addEventListener("click", (event) => {
    if (!isPlainPrimaryClick(event)) return;
    event.preventDefault();
    showAccountPage(link.dataset.accountRoute as AccountPage);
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
