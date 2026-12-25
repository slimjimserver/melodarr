import type { CurrentUser } from "../types";
import { $, showToast } from "../ui";
import { api, currentUser, handleAuthenticationFailure } from "./session";
import { deleteRequestButton } from "./request-deletion";

let discoveryLoad: Promise<void> | undefined;
export let discoverySession: CurrentUser | undefined;

export function resetDiscoverySession() {
  // The search form accepts text even before the lazy bundle is ready.
  if (!discoverySession) $("#search-form").reset();
  discoverySession = undefined;
}

function loadDiscovery() {
  if (discoveryLoad) return discoveryLoad;
  const source = document.body.dataset.discoverySrc || "/static/discovery.js";
  // Both bundles must reference the same session, including after a sign-out.
  discoveryLoad = import(source)
    .then(({ setupDiscovery }: typeof import("../discovery")) => setupDiscovery({
      get currentUser() { return currentUser; },
      get active() { return Boolean(currentUser && discoverySession === currentUser); },
      api,
      deleteRequestButton,
      handleAuthenticationFailure,
    }))
    .catch(() => {
      discoveryLoad = undefined;
      throw new Error("We couldn’t finish loading the music browser. Please refresh and try again.");
    });
  return discoveryLoad;
}

export async function activateDiscovery() {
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

export function pathNeedsDiscovery(pathname = window.location.pathname) {
  return pathname === "/" || pathname === "/discover" || pathname === "/discover/following"
    || pathname === "/discover/albums-of-the-week" || pathname === "/discover/popular-albums" || isDetailPath(pathname);
}

export function startDiscovery() {
  const path = window.location.pathname;
  void activateDiscovery().then(active => {
    // Back/Forward can reach a detail route before the lazy bundle has a popstate listener.
    if (active && path === window.location.pathname && isDetailPath(path)) {
      window.dispatchEvent(new Event("melodarr-restore-detail"));
    }
  }).catch((error) => showToast(error.message, true));
}
