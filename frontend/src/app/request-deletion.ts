import { requiredDescendant, showToast } from "../ui";
import { api, currentUser } from "./session";

export interface RequestEntry {
  id: number | string;
  label: string;
}

export function deleteRequestButton(entry: RequestEntry, refresh: () => void) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "request-delete";
  button.title = "Delete request";
  button.setAttribute("aria-label", "Delete request for " + entry.label);
  button.setAttribute("aria-haspopup", "dialog");
  button.innerHTML = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d="M4 7h16M10 11v6m4-6v6M9 7l1-3h4l1 3m-9 0 1 13h10l1-13"/></svg><span>Delete</span>`;
  button.addEventListener("click", () => confirmRequestDeletion([entry], refresh));
  return button;
}

export function confirmRequestDeletion(entries: RequestEntry[], refresh: () => void) {
  const user = currentUser;
  if (!user || !entries.length || document.querySelector(".request-delete-dialog[open]")) return;
  const ids = entries.map(entry => entry.id);
  const single = ids.length === 1;
  const action = single ? "Delete request" : `Delete ${ids.length} requests`;
  const dialog = document.createElement("dialog");
  dialog.className = "request-delete-dialog";
  dialog.setAttribute("aria-labelledby", "request-delete-title");
  dialog.setAttribute("aria-describedby", "request-delete-description");
  dialog.innerHTML = `<h2 id="request-delete-title"></h2>
    <ul></ul>
    <p id="request-delete-description">This permanently deletes ${single ? "this request" : "these requests"} from Melodarr. Music in Plex, Lidarr monitoring and downloads stay unchanged.</p>
    <p class="message error" role="alert" hidden></p>
    <div><button type="button" class="outline" autofocus>Cancel</button>
    <button type="button" class="confirm-delete"></button></div>`;
  requiredDescendant(dialog, "h2").textContent = action + "?";
  const list = requiredDescendant<HTMLUListElement>(dialog, "ul");
  for (const entry of entries) {
    const item = document.createElement("li");
    item.textContent = entry.label;
    list.append(item);
  }
  const error = requiredDescendant<HTMLElement>(dialog, "[role=alert]");
  const cancel = requiredDescendant<HTMLButtonElement>(dialog, ".outline");
  const confirm = requiredDescendant<HTMLButtonElement>(dialog, ".confirm-delete");
  confirm.textContent = action;
  const close = () => dialog.close();
  cancel.addEventListener("click", close);
  dialog.addEventListener("cancel", event => { if (confirm.disabled) event.preventDefault(); });
  dialog.addEventListener("close", () => {
    window.removeEventListener("melodarr-signed-out", close);
    window.removeEventListener("melodarr-view-changed", close);
    dialog.remove();
  });
  window.addEventListener("melodarr-signed-out", close);
  window.addEventListener("melodarr-view-changed", close);
  confirm.addEventListener("click", async () => {
    if (user !== currentUser || confirm.disabled) return;
    confirm.disabled = cancel.disabled = true;
    confirm.textContent = "Deleting…";
    error.hidden = true;
    try {
      if (single && typeof ids[0] === "number") {
        await api("/api/requests/" + ids[0], { method: "DELETE" });
      } else {
        await api("/api/admin/requests/delete", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids }),
        });
      }
    } catch (reason) {
      if (user !== currentUser || !dialog.open) return;
      error.textContent = reason.message || "Couldn’t delete the request. Please try again.";
      error.hidden = false;
      confirm.disabled = cancel.disabled = false;
      confirm.textContent = action;
      cancel.focus();
      return;
    }
    if (user !== currentUser) return;
    close();
    window.dispatchEvent(new Event("melodarr-requests-deleted"));
    refresh();
    showToast(single ? "Request deleted." : `${ids.length} requests deleted.`);
  });
  document.body.append(dialog);
  dialog.showModal();
  if (list.scrollHeight > list.clientHeight) list.tabIndex = 0;
}
