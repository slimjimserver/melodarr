import type { CurrentUser } from "../types";
import type { DetailKind, LoadedDetail } from "./details";

import type { api, handleAuthenticationFailure } from "../app/session";
import type { deleteRequestButton } from "../app/request-deletion";

export interface DiscoverySession {
  readonly currentUser?: CurrentUser;
  readonly active: boolean;
  api: typeof api;
  deleteRequestButton: typeof deleteRequestButton;
  handleAuthenticationFailure: typeof handleAuthenticationFailure;
}

export function createDiscoveryClient(session: DiscoverySession) {
  const { api, handleAuthenticationFailure } = session;

  async function getJson<T>(
    url: string,
    timeoutMilliseconds = 30_000,
    signal?: AbortSignal,
  ): Promise<T> {
    const requestUser = session.currentUser;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMilliseconds);
    const abort = () => controller.abort();
    // A superseded typeahead query aborts through the caller's signal, while
    // the timeout above still bounds every request.
    if (signal?.aborted) abort();
    else signal?.addEventListener("abort", abort, { once: true });

    try {
      const response = await fetch(url, { signal: controller.signal });
      handleAuthenticationFailure(response, requestUser);
      if (response.status === 204) {
        const error = new Error("Requested detail is not cached.");
        error.name = "CacheMissError";
        throw error;
      }
      const body = await response.json() as T & { error?: string };
      if (!response.ok) throw new Error(body.error || "MusicBrainz couldn’t complete that request just now.");
      return body;
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener("abort", abort);
    }
  }

  function postJson<T>(url: string, body: object, signal?: AbortSignal): Promise<T> {
    return api<T>(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
  }

  async function getDetail(kind: DetailKind, url: string, timeout: number, signal: AbortSignal) {
    // The route identifies the payload shape. Keep both together in the cache.
    const data = await getJson(url, timeout, signal);
    return { kind, data } as LoadedDetail;
  }

  return { getJson, getDetail, postJson };
}

export type DiscoveryClient = ReturnType<typeof createDiscoveryClient>;
