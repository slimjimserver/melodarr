import type { CurrentUser, JsonObject } from "../types";

export let currentUser: CurrentUser | undefined;

export let sessionExpiryHandled = false;

export function setCurrentUser(user?: CurrentUser) {
  currentUser = user;
  if (user) sessionExpiryHandled = false;
}

export async function api<T = JsonObject>(url: string, options: RequestInit = {}): Promise<T> {
  const requestUser = currentUser;
  const requestOptions = { ...options };
  const method = (requestOptions.method || "GET").toUpperCase();
  const headers = new Headers(requestOptions.headers || {});
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && currentUser?.csrfToken) {
    headers.set("X-CSRF-Token", currentUser.csrfToken);
  }
  requestOptions.headers = headers;
  const response = await fetch(url, requestOptions);
  handleAuthenticationFailure(response, requestUser);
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

/** A late response may only expire the session that sent the request. */
export function handleAuthenticationFailure(response: Response, requestUser: CurrentUser | undefined) {
  if (response.status !== 401 || !currentUser || requestUser !== currentUser || sessionExpiryHandled) return false;
  sessionExpiryHandled = true;
  window.dispatchEvent(new Event("melodarr-signed-out"));
  return true;
}
