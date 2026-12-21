import type { AppForm, CurrentUser, JsonObject, PlexServer } from "../types";
import {
  $,
  applyApplicationIdentity,
  populateOptionPicker,
  requiredDescendant,
  selectedOptionPickerValues,
  setMessage,
  showToast,
} from "../ui";
import { api, currentUser, setCurrentUser } from "./session";
import { activateDiscovery, pathNeedsDiscovery, resetDiscoverySession } from "./loader";
import {
  plexControlElements,
  populatePlexConnections,
  populatePlexServers,
  selectedPlexConnection,
  startPlexAuthentication,
} from "./plex";
import { refreshAdminStartupState, stopMaintenanceRefresh } from "./settings";
import { cancelAccountRender } from "./account";
import { resetAdminState } from "./admin";

let invitationToken = "";
let setupPlexFlowToken = "";
let setupPlexServers: PlexServer[] = [];

export async function applyCurrentUser(user: CurrentUser) {
  setCurrentUser(user);
  applyApplicationIdentity(user.applicationTitle);
  document.body.classList.add("authenticated");
  updateSessionChrome();
  if (pathNeedsDiscovery()) {
    try {
      if (!await activateDiscovery()) return;
    } catch (error) {
      if (user !== currentUser) return;
      showToast(error.message, true);
    }
  }
  // Re-evaluate the bookmarked route after authentication. Detail routes wait
  // for their lazy bundle above; Library, Settings, and Account become usable
  // without downloading or executing discovery code.
  window.dispatchEvent(new PopStateEvent("popstate"));
}

function updateSessionChrome() {
  if (!currentUser) return;
  const user = currentUser;
  const isAdmin = user.role === "admin";
  document.querySelectorAll<HTMLElement>(".admin-only").forEach((element) => {
    element.hidden = !isAdmin;
  });
  // Setup guidance is only shown after this administrator's configuration loads.
  $("#lidarr-setup-tip").hidden = true;
  const status = $("#status");
  status.textContent = `Signed in as ${user.username}${isAdmin ? " · Administrator" : ""}`;
  status.className = "status";
  const accountMenu = $<HTMLAnchorElement>("#account-menu");
  accountMenu.textContent = user.username.slice(0, 1).toUpperCase();
  accountMenu.href = `/${encodeURIComponent(user.username)}`;
  accountMenu.setAttribute("aria-label", `Open settings for ${user.username}`);
}

function showSetupPanel(
  panel: "choice" | "plex-login" | "local-account" | "plex-server",
) {
  const panelIds = {
    choice: "setup-choice",
    "plex-login": "setup-plex-login",
    "local-account": "setup-local-account",
    "plex-server": "setup-plex-server",
  };
  Object.values(panelIds).forEach((id) => {
    $(`#${id}`).hidden = id !== panelIds[panel];
  });
  const step = panel === "choice" ? 1 : panel === "plex-server" ? 3 : 2;
  const localPath = panel === "local-account";
  document.querySelectorAll<HTMLElement>("[data-setup-step]").forEach((item) => {
    const itemStep = Number(item.dataset.setupStep);
    item.hidden = localPath && itemStep === 3;
    if (itemStep === step) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
    item.classList.toggle("active", itemStep === step);
    item.classList.toggle("completed", itemStep < step);
  });
  const secondLabel = document.querySelector<HTMLElement>(
    '[data-setup-step="2"] strong',
  );
  if (secondLabel) secondLabel.textContent = localPath ? "Admin account" : "Sign in";
}

export async function showAuth({ resetPath = false } = {}) {
  cancelAccountRender();
  resetAdminState();
  resetDiscoverySession();
  stopMaintenanceRefresh();
  setCurrentUser();
  document.body.classList.remove("authenticated");
  const authCard = $("#auth-card");
  const setupWizard = $("#setup-wizard");
  const loginForm = $("#login-form");
  const registerForm = $("#register-form");
  const plexLoginOption = $("#plex-login-option");
  loginForm.reset();
  registerForm.reset();
  setMessage(requiredDescendant(loginForm, ".form-message"), "");
  setMessage(requiredDescendant(registerForm, ".form-message"), "");
  setMessage(requiredDescendant(plexLoginOption, ".form-message"), "");
  $<HTMLButtonElement>("#plex-login").disabled = false;
  loginForm.hidden = true;
  registerForm.hidden = true;
  plexLoginOption.hidden = true;
  authCard.hidden = false;
  setupWizard.hidden = true;
  if (resetPath) window.history.replaceState({}, "", "/");

  const parameters = new URLSearchParams(window.location.search);
  invitationToken = parameters.get("invite") || "";
  try {
    const query = invitationToken ? `?invite=${encodeURIComponent(invitationToken)}` : "";
    const status = await api(`/api/auth/status${query}`);
    applyApplicationIdentity(status.applicationTitle);
    if (status.firstAccount) {
      invitationToken = "";
      window.history.replaceState({ setup: true }, "", "/setup");
      authCard.hidden = true;
      setupWizard.hidden = false;
      showSetupPanel("choice");
    } else if (invitationToken && status.invitationValid) {
      $("#auth-title").innerHTML = "You’re<br><em>invited.</em>";
      $("#auth-intro").textContent = "Create your account using this one-time invitation.";
      $("#register-title").textContent = "Create invited account";
      registerForm.hidden = false;
    } else {
      if (window.location.pathname === "/setup" || window.location.pathname === "/register") {
        window.history.replaceState({}, "", "/");
      }
      $("#auth-title").textContent = "Sign in";
      $("#auth-intro").textContent = invitationToken
        ? "That invitation is invalid, expired, or already used. Ask an administrator for a new link."
        : "Browse your shared library and request new music.";
      invitationToken = "";
      loginForm.hidden = false;
      plexLoginOption.hidden = !status.plexConfigured;
    }
  } catch (error) {
    $("#auth-intro").textContent = error.message;
    loginForm.hidden = false;
  }
}

async function completeAuthentication(endpoint: string, form: HTMLFormElement, message: Element, extra: JsonObject = {}) {
  const body = { ...Object.fromEntries(new FormData(form)), ...extra };
  try {
    const user = await api<CurrentUser>(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (endpoint === "/api/auth/register") {
      // Remove the one-time invitation bearer token from browser history as
      // soon as it has been consumed.
      window.history.replaceState({ view: "discover" }, "", "/");
    }
    await applyCurrentUser(user);
    form.reset();
    await refreshAdminStartupState();
  } catch (error) {
    setMessage(message, error.message, true);
  }
}

export function setupAuth() {
  window.addEventListener("melodarr-signed-out", () => void showAuth({ resetPath: true }));
  const loginForm = $<AppForm>("#login-form");
  const registerForm = $<AppForm>("#register-form");
  const setupLocalForm = $<AppForm>("#setup-local-form");
  loginForm.addEventListener("submit", (event) => {
    event.preventDefault();
    completeAuthentication(
      "/api/auth/login",
      loginForm,
      requiredDescendant(loginForm, ".form-message"),
      { remember: loginForm.remember.checked },
    );
  });
  registerForm.addEventListener("submit", (event) => {
    event.preventDefault();
    completeAuthentication(
      "/api/auth/register",
      registerForm,
      requiredDescendant(registerForm, ".form-message"),
      { invitationToken },
    );
  });
  setupLocalForm.addEventListener("submit", (event) => {
    event.preventDefault();
    completeAuthentication(
      "/api/auth/register",
      setupLocalForm,
      requiredDescendant(setupLocalForm, ".form-message"),
    );
  });

  $("#setup-choose-plex").addEventListener("click", () => showSetupPanel("plex-login"));
  $("#setup-skip-plex").addEventListener("click", () => showSetupPanel("local-account"));
  document.querySelectorAll<HTMLElement>("[data-setup-back]").forEach((button) => {
    button.addEventListener("click", () => {
      const destination = button.dataset.setupBack;
      if (destination === "plex-login") showSetupPanel("plex-login");
      else showSetupPanel("choice");
    });
  });

  const setupPlexButton = $<HTMLButtonElement>("#setup-plex-login-button");
  const setupPlexMessage = $("#setup-plex-login .form-message");
  const setupPlexServerMessage =
    document.querySelector<HTMLElement>("#setup-plex-message")
    || document.querySelector<HTMLElement>("#setup-plex-server .form-message")
    || $<HTMLElement>("#setup-plex-server .message");
  setupPlexButton.addEventListener("click", async () => {
    setupPlexButton.disabled = true;
    await startPlexAuthentication("server", setupPlexMessage, async (result) => {
      setupPlexFlowToken = result.flowToken;
      setupPlexServers = result.servers;
      populatePlexServers("setup", setupPlexServers);
      $("#setup-plex-account").textContent =
        `Signed in as ${result.account.username || result.account.email}. Choose how Melodarr should reach your server.`;
      showSetupPanel("plex-server");
      setMessage(setupPlexServerMessage, "");
    });
    setupPlexButton.disabled = false;
  });

  const regularPlexButton = $<HTMLButtonElement>("#plex-login");
  const regularPlexMessage = $("#plex-login-option .form-message");
  regularPlexButton.addEventListener("click", async () => {
    regularPlexButton.disabled = true;
    await startPlexAuthentication("login", regularPlexMessage, async (result) => {
      window.history.replaceState({ view: "discover" }, "", "/");
      await applyCurrentUser(result as CurrentUser);
      await refreshAdminStartupState();
    });
    regularPlexButton.disabled = false;
  });

  const resetSetupPlexLibraries = () => {
    $("#setup-plex-libraries").disabled = true;
    $<HTMLButtonElement>("#setup-finish-plex").disabled = true;
  };
  plexControlElements("setup").server.addEventListener("change", () => {
    populatePlexConnections("setup", setupPlexServers);
    resetSetupPlexLibraries();
  });
  plexControlElements("setup").connection.addEventListener(
    "change",
    resetSetupPlexLibraries,
  );

  const inspectButton = $<HTMLButtonElement>("#setup-test-plex");
  inspectButton.addEventListener("click", async () => {
    inspectButton.disabled = true;
    setMessage(setupPlexServerMessage, "Connecting to Plex…");
    try {
      const result = await api("/api/auth/plex/inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          flowToken: setupPlexFlowToken,
          ...selectedPlexConnection("setup"),
        }),
      });
      populateOptionPicker(
        $("#setup-plex-library-sections"),
        result.libraries,
        "title",
        "id",
        result.libraries.map((library: JsonObject) => library.id),
      );
      $("#setup-plex-libraries").disabled = false;
      $<HTMLButtonElement>("#setup-finish-plex").disabled = false;
      setMessage(setupPlexServerMessage, result.message);
    } catch (error) {
      $("#setup-plex-libraries").disabled = true;
      $<HTMLButtonElement>("#setup-finish-plex").disabled = true;
      setMessage(setupPlexServerMessage, error.message, true);
    } finally {
      inspectButton.disabled = false;
    }
  });

  const finishButton = $<HTMLButtonElement>("#setup-finish-plex");
  finishButton.addEventListener("click", async () => {
    const selectedIds = selectedOptionPickerValues("#setup-plex-library-sections");
    if (!selectedIds.length) {
      setMessage(
        setupPlexServerMessage,
        "Select at least one Plex music library.",
        true,
      );
      return;
    }
    finishButton.disabled = true;
    setMessage(
      setupPlexServerMessage,
      "Saving Plex and creating your administrator…",
    );
    try {
      const user = await api<CurrentUser>("/api/auth/plex/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          flowToken: setupPlexFlowToken,
          librarySectionIds: selectedIds,
        }),
      });
      window.history.replaceState({ view: "discover" }, "", "/");
      await applyCurrentUser(user);
      await refreshAdminStartupState();
    } catch (error) {
      setMessage(setupPlexServerMessage, error.message, true);
      finishButton.disabled = false;
    }
  });
  $("#logout").addEventListener("click", () => signOut());
}

/** End the session from either the header button or the account menu. */
export async function signOut() {
  const user = currentUser;
  const button = $<HTMLButtonElement>("#logout");
  if (!user || button.disabled) return;
  button.disabled = true;
  try {
    await api("/api/auth/logout", { method: "POST" });
    if (user === currentUser) {
      window.dispatchEvent(new Event("melodarr-signed-out"));
    }
  } catch {
    // A 401 already expires the session. Other failures may leave its cookie active.
    if (user === currentUser) showToast("Couldn’t sign out. Please try again.", true);
  } finally {
    button.disabled = false;
  }
}
