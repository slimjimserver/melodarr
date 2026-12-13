import type { JsonObject, PlexServer } from "../types";
import { $, setMessage } from "../ui";
import { api } from "./session";

function wait(milliseconds: number) {
  return new Promise<void>((resolve) => window.setTimeout(resolve, milliseconds));
}

export async function startPlexAuthentication(
  purpose: "login" | "server" | "link",
  message: Element,
  onComplete: (result: JsonObject) => Promise<void> | void,
  accountUsername?: string,
) {
  const popup = window.open(
    "",
    "Melodarr Plex Sign In",
    "popup=yes,scrollbars=yes,width=600,height=700",
  );
  if (!popup) {
    setMessage(message, "Allow popups for Melodarr, then try again.", true);
    return;
  }
  popup.document.title = "Opening Plex…";
  popup.document.body.textContent = "Opening secure Plex sign-in…";
  setMessage(message, "Opening secure Plex sign-in…");

  try {
    const started = await api("/api/auth/plex/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        purpose,
        ...(accountUsername ? { username: accountUsername } : {}),
      }),
    });
    popup.location.href = started.authorizationUrl;
    const deadline = Math.min(
      Number(started.expiresAt || (Date.now() / 1000) + 900) * 1000,
      Date.now() + 15 * 60 * 1000,
    );

    while (Date.now() < deadline) {
      if (popup.closed) {
        throw new Error("Plex sign-in was closed. Try again.");
      }
      const result = await api("/api/auth/plex/poll", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ flowToken: started.flowToken }),
      });
      if (!result.pending) {
        popup.close();
        await onComplete({ ...result, flowToken: started.flowToken });
        return;
      }
      await wait(1_000);
    }
    throw new Error("Plex sign-in expired before it was completed.");
  } catch (error) {
    popup.close();
    setMessage(message, error.message, true);
  }
}

export function plexControlElements(scope: "setup" | "settings") {
  return {
    server: $<HTMLSelectElement>(`#${scope}-plex-server-select`),
    connection: $<HTMLSelectElement>(`#${scope}-plex-connection-select`),
  };
}

export function populatePlexConnections(scope: "setup" | "settings", servers: PlexServer[]) {
  const controls = plexControlElements(scope);
  const server = servers.find((item) => item.id === controls.server.value) || servers[0];
  controls.connection.replaceChildren();
  (server?.connections || []).forEach((connection) => {
    const location = connection.local ? "local" : "remote";
    const security = connection.secure ? " · secure" : "";
    controls.connection.add(
      new Option(`${connection.uri} · ${location}${security}`, connection.uri),
    );
  });
  controls.connection.disabled = !server?.connections.length;
}

export function populatePlexServers(scope: "setup" | "settings", servers: PlexServer[]) {
  const controls = plexControlElements(scope);
  controls.server.replaceChildren();
  servers.forEach((server) => controls.server.add(new Option(server.name, server.id)));
  controls.server.disabled = servers.length === 0;
  populatePlexConnections(scope, servers);
}

export function selectedPlexConnection(scope: "setup" | "settings") {
  const controls = plexControlElements(scope);
  return {
    serverId: controls.server.value,
    connectionUri: controls.connection.value,
  };
}
