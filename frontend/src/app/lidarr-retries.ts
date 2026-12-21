import { requiredDescendant } from "../ui";
import { api, currentUser } from "./session";

const path = "/api/settings/maintenance/lidarr-followups";
const triggerSelector = "[data-action='lidarr-retry-details']";

type Retry = {
  id: number;
  name: string;
  stage: string;
  lastError: string;
  attempts: number;
  nextAttemptAt: number;
  canRemove: boolean;
};

export function openLidarrRetries(signal: AbortSignal, refreshMaintenance: () => Promise<void>) {
  const user = currentUser;
  if (signal.aborted || user?.role !== "admin" || document.querySelector(".lidarr-retries-dialog[open]")) return;
  const dialog = document.createElement("dialog");
  dialog.className = "lidarr-retries-dialog";
  dialog.setAttribute("aria-labelledby", "lidarr-retries-title");
  dialog.innerHTML = `<h2 id="lidarr-retries-title">Lidarr Search Follow-Ups</h2>
    <p class="message" role="status"></p>
    <p class="message error" role="alert" hidden></p>
    <div class="lidarr-retries-body"></div>
    <div class="lidarr-retries-actions">
      <button type="button" class="outline" autofocus>Close</button>
      <button type="button" class="confirm-delete" hidden>Remove from queue</button>
    </div>`;
  const body = requiredDescendant<HTMLElement>(dialog, ".lidarr-retries-body");
  const notice = requiredDescendant<HTMLElement>(dialog, "[role=status]");
  const error = requiredDescendant<HTMLElement>(dialog, "[role=alert]");
  const close = requiredDescendant<HTMLButtonElement>(dialog, ".outline");
  const remove = requiredDescendant<HTMLButtonElement>(dialog, ".confirm-delete");
  const request = new AbortController();
  let confirmItem: Retry | undefined;
  let busy = false;
  let closingFromNavigation = false;
  let items: Retry[] = [];

  function active() {
    return user === currentUser && !signal.aborted && !request.signal.aborted && dialog.open;
  }
  function clearError() {
    error.hidden = true;
    error.textContent = "";
  }
  function showList() {
    confirmItem = undefined;
    dialog.removeAttribute("aria-describedby");
    remove.hidden = true;
    close.textContent = "Close";
    body.replaceChildren();
    const list = document.createElement("ul");
    list.className = "lidarr-retries-list";
    for (const item of items) {
      const row = document.createElement("li");
      const title = document.createElement("h3");
      title.textContent = item.name;
      const details = document.createElement("dl");
      for (const [label, value] of [
        ["Step", item.stage], ["Last error", item.lastError], ["Retry attempts", String(item.attempts)],
        ["Next retry", item.nextAttemptAt ? new Date(item.nextAttemptAt * 1000).toLocaleString() : "Not scheduled"],
      ]) {
        const term = document.createElement("dt");
        const description = document.createElement("dd");
        term.textContent = label;
        description.textContent = value;
        details.append(term, description);
      }
      const button = document.createElement("button");
      button.type = "button";
      button.className = "outline";
      button.textContent = item.canRemove ? "Remove from queue" : "Retry in progress";
      button.disabled = !item.canRemove;
      button.setAttribute("aria-label", button.textContent + ": " + item.name);
      button.addEventListener("click", () => {
        confirmItem = item;
        clearError();
        notice.textContent = "";
        close.textContent = "Cancel";
        remove.hidden = false;
        const title = document.createElement("h3");
        title.id = "lidarr-retry-remove-title";
        title.textContent = "Remove " + item.name + " from the queue?";
        const explanation = document.createElement("p");
        explanation.id = "lidarr-retry-remove-explanation";
        explanation.textContent = "This stops retrying only this follow-up. Your request history and Plex library stay unchanged.";
        body.replaceChildren(title, explanation);
        dialog.setAttribute("aria-describedby", title.id + " " + explanation.id);
        close.focus();
      });
      row.append(title, details, button);
      list.append(row);
    }
    if (items.length) body.append(list);
  }
  async function load(message = "", preserveError = false) {
    if (!preserveError) clearError();
    items = [];
    body.replaceChildren();
    notice.textContent = message || "Loading retry details.";
    try {
      const data = await api<{ items: Retry[]; total: number }>(path, { signal: request.signal });
      if (!active()) return;
      items = data.items;
      showList();
      const result = data.total === 0 ? "No Lidarr follow-ups are retrying." : data.total > items.length
        ? `Showing ${items.length} of ${data.total} retrying follow-ups.` : "";
      notice.textContent = [message, result].filter(Boolean).join(" ");
    } catch {
      if (!active()) return;
      notice.textContent = message;
      error.textContent = "Couldn’t load the retry details. Close this window and try again.";
      error.hidden = false;
    }
  }
  function closeFromNavigation() {
    closingFromNavigation = true;
    dialog.close();
  }
  close.addEventListener("click", () => {
    if (confirmItem) {
      const name = confirmItem.name;
      showList();
      [...body.querySelectorAll("button")].find(button => button.getAttribute("aria-label") === "Remove from queue: " + name)?.focus();
    } else dialog.close();
  });
  dialog.addEventListener("cancel", event => {
    if (busy || confirmItem) event.preventDefault();
    if (!busy && confirmItem) close.click();
  });
  dialog.addEventListener("close", () => {
    signal.removeEventListener("abort", closeFromNavigation);
    request.abort();
    dialog.remove();
    if (closingFromNavigation) return;
    const trigger = document.querySelector<HTMLButtonElement>(triggerSelector);
    (trigger || document.querySelector<HTMLElement>("#settings-tab-jobs"))?.focus({ preventScroll: true });
  });
  remove.addEventListener("click", async () => {
    if (!confirmItem || !active() || busy) return;
    const { id } = confirmItem;
    busy = remove.disabled = close.disabled = true;
    clearError();
    let message = "";
    let failed = false;
    try {
      const result = await api<{ message: string }>(path + "/" + encodeURIComponent(id), {
        method: "DELETE", signal: request.signal,
      });
      message = result.message || "Follow-up removed.";
    } catch (reason) {
      if (!active()) return;
      error.textContent = reason instanceof Error ? reason.message : "Couldn’t remove this follow-up. Please try again.";
      error.hidden = false;
      failed = true;
    }
    if (!active()) return;
    busy = remove.disabled = close.disabled = false;
    showList();
    close.focus();
    void refreshMaintenance();
    await load(message, failed);
  });
  signal.addEventListener("abort", closeFromNavigation, { once: true });
  document.body.append(dialog);
  dialog.showModal();
  void load();
}
