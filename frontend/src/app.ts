import type { CurrentUser, ThemeName } from "./types";
import { $, requiredDescendant } from "./ui";
import { api } from "./app/session";
import {
  refreshAdminStartupState,
  setupLastfmSettings,
  setupLidarrSettings,
  setupMelodarrSettings,
  setupMusicBrainzSettings,
  setupPlexSettings,
} from "./app/settings";
import { setupNavigation } from "./app/navigation";
import { setupAdminRequests, setupAdminUsers } from "./app/admin";
import { applyCurrentUser, setupAuth, showAuth } from "./app/auth";
import { setupLibrary } from "./app/library";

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
