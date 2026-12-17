import { $, showToast } from "../ui";
import type { ArtistIdentity } from "./catalog";
import type { DiscoveryClient } from "./client";
import type { DetailView } from "./details";

interface LidarrOptions {
  rootFolders: { path: string }[];
  tags: { id: number; label: string }[];
  artistDefaults?: { monitor: string; searchForMissingAlbums: boolean };
}

const monitoring = new Map([
  ["all", "Lidarr will monitor all albums."],
  ["missing", "Lidarr will monitor missing albums."],
  ["future", "Lidarr will monitor future albums."],
  ["none", "Lidarr won’t monitor any albums when adding this artist."],
]);

export function createArtistRequestDialog(
  client: DiscoveryClient,
  view: DetailView,
  onAdded: (artistId: string) => void,
) {
  const dialog = $<HTMLDialogElement>("#request-dialog");
  const form = $<HTMLFormElement>("#request-form");
  const advanced = $<HTMLDetailsElement>("#request-dialog details");
  const folder = $<HTMLSelectElement>("#request-root-folder");
  const search = $<HTMLSelectElement>("#request-search");
  const copy = $("#request-copy");
  const tagMode = $<HTMLSelectElement>("#request-tag-mode");
  const tags = $<HTMLSelectElement>("#request-tags");
  const message = $("#request-message");
  const submit = $<HTMLButtonElement>('#request-form button[type="submit"]');
  const cancel = $("#request-form .dialog-actions .close-dialog");
  let active: { artistId: string; lookup: AbortController } | undefined;

  function updatePreview(defaults: LidarrOptions["artistDefaults"]) {
    const monitor = monitoring.get(defaults?.monitor ?? "") ?? "Lidarr will use the server’s album monitoring settings.";
    const shouldSearch = search.value ? search.value === "true" : defaults?.searchForMissingAlbums;
    const action = shouldSearch === undefined
      ? "Your server decides whether to search for missing albums."
      : shouldSearch ? "It will search for missing albums." : "It won’t search for missing albums.";
    copy.textContent = `${monitor} ${action}`;
  }

  function reset() {
    active?.lookup.abort();
    active = undefined;
    dialog.close();
  }

  function updateTags() {
    const custom = tagMode.value === "custom";
    $("#request-tag-list").hidden = !custom;
    tags.disabled = !custom;
  }

  function setSubmitting(busy: boolean) {
    submit.disabled = busy;
    submit.textContent = busy ? "Adding artist…" : "Add artist";
    cancel.textContent = busy ? "Dismiss" : "Cancel";
    advanced.inert = busy;
  }

  async function openRequestDialog(artist: ArtistIdentity, status: Element = $("#detail-message")) {
    reset();
    const request = { artistId: artist.id, lookup: new AbortController() };
    active = request;
    const loading = document.createTextNode(" Loading Lidarr options…");
    status.append(loading);
    try {
      const options = await client.getJson<LidarrOptions>("/api/lidarr/options", 30_000, request.lookup.signal);
      if (request !== active) return;
      form.reset();
      advanced.open = false;
      setSubmitting(false);
      message.textContent = "";
      $("#dialog-artist").textContent = artist.name;
      updatePreview(options.artistDefaults);
      search.onchange = () => updatePreview(options.artistDefaults);
      folder.replaceChildren(new Option("Use server default", ""),
        ...options.rootFolders.map(item => new Option(item.path, item.path)));
      tags.replaceChildren(...options.tags.map(item => new Option(item.label, String(item.id))));
      $('#request-tag-mode option[value="custom"]').disabled = !options.tags.length;
      updateTags();
      dialog.showModal();
    } catch (error) {
      if (request !== active) return;
      status.textContent = error.name === "AbortError"
        ? "Lidarr took too long to respond. Try requesting the artist again."
        : error.message;
    } finally {
      loading.remove();
    }
  }

  window.addEventListener("melodarr-view-changed", reset);
  dialog.querySelectorAll(".close-dialog").forEach(button => button.addEventListener("click", reset));
  dialog.addEventListener("cancel", reset);
  tagMode.addEventListener("change", updateTags);
  tags.addEventListener("invalid", () => { advanced.open = true; });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const request = active;
    if (!request || !dialog.open || submit.disabled) return;
    // Omission means inherit. An explicit false or empty tag list overrides the server.
    const body = {
      mbid: request.artistId,
      ...(folder.value && { rootFolderPath: folder.value }),
      ...(search.value && { searchForMissingAlbums: search.value === "true" }),
      ...(tagMode.value && { tags: tags.disabled ? [] : [...tags.selectedOptions].map(option => Number(option.value)) }),
    };
    message.textContent = "";
    setSubmitting(true);
    try {
      // Dismissing the dialog cannot undo a POST. Only the originating dialog may
      // consume the response, even if another one opens for the very same artist.
      const result = await client.postJson<{ message: string }>("/api/request", body, view.signal);
      if (request !== active || !dialog.open) return;
      reset();
      showToast(result.message);
      onAdded(request.artistId);
    } catch (error) {
      if (request !== active || !dialog.open) return;
      setSubmitting(false);
      message.textContent = error.message;
      message.focus();
    }
  });

  return { openRequestDialog, reset };
}
