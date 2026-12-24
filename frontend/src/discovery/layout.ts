import { $, showToast } from "../ui";
import type { DiscoverySession } from "./client";

const sections: Record<string, string> = {
  followed: "New from artists you follow",
  upcoming: "Upcoming releases",
  pending: "Your pending requests",
  recent: "Recently added to Plex",
  recommendations: "Recommended for you",
};
export const albumRows = {
  requests: "Similar to artists you follow",
  discovery: "Try something new",
};
const rows: Record<string, string> = {
  weekly: "Albums of the week",
  ...albumRows,
  charts: "Popular albums right now",
};
export interface Layout { order: string[]; hidden: string[] }
const defaults = (): Layout => ({ order: Object.keys(sections), hidden: [] });

export function createLayout(session: DiscoverySession, reload: () => void) {
  const container = $("#discover-sections");
  const customize = $<HTMLButtonElement>("#customize-discover");
  const dialog = $<HTMLDialogElement>("#discover-layout");
  const saveButton = $<HTMLButtonElement>("#layout-save");
  let layout = defaults();
  let draft = defaults();
  let saving: AbortController | undefined;

  function apply(value: Layout, ready = true) {
    layout = value;
    for (const [index, key] of layout.order.entries()) {
      const block = $<HTMLElement>('[data-section="' + key + '"]');
      block.hidden = layout.hidden.includes(key);
      if (container.children[index] !== block) container.insertBefore(block, container.children[index] || null);
    }
    document.querySelectorAll<HTMLElement>("[data-recommendation-row]").forEach(row => {
      row.hidden = layout.hidden.includes(row.dataset.recommendationRow!);
    });
    customize.disabled = !ready;
    container.hidden = !ready;
  }

  async function save(value: Layout) {
    if (saving || customize.disabled) return;
    const controller = new AbortController();
    saving = controller;
    saveButton.disabled = true;
    $("#layout-error").textContent = "";
    try {
      await session.api("/api/me/discover/layout", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(value), signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const refocus = document.activeElement?.classList.contains("hide-recommendation");
      apply(value);
      if (refocus) customize.focus({ preventScroll: true });
      if (dialog.open) dialog.close();
      else showToast("Section hidden. Restore it in Customize.");
      reload();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (dialog.open) $("#layout-error").textContent = error.message;
      else showToast(error.message, true);
    } finally {
      if (saving === controller) {
        saving = undefined;
        saveButton.disabled = false;
      }
    }
  }

  function decorateRow(row: HTMLElement, key?: string) {
    if (!key || !Object.hasOwn(rows, key)) return;
    row.dataset.recommendationRow = key;
    row.hidden = layout.hidden.includes(key);
    const button = document.createElement("button");
    button.className = "hide-recommendation";
    button.type = "button";
    button.textContent = "Hide";
    button.setAttribute("aria-label", "Hide " + rows[key]);
    button.addEventListener("click", () => {
      if (!saving) void save({ ...layout, hidden: [...layout.hidden, key] });
    });
    const heading = row.querySelector(".followed-heading");
    if (heading) heading.append(button);
    else row.prepend(button);
  }

  function toggle(key: string, text: string) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = !draft.hidden.includes(key);
    input.addEventListener("change", () => {
      draft.hidden = draft.hidden.filter(id => id !== key);
      if (!input.checked) draft.hidden.push(key);
    });
    label.append(input, text);
    return label;
  }

  function edit() {
    const editor = $("#layout-sections");
    editor.replaceChildren(...draft.order.map((key, index) => {
      const row = document.createElement("div");
      row.className = "section-option";
      row.append(toggle(key, sections[key]));
      for (const delta of [-1, 1]) {
        const direction = delta === -1 ? "up" : "down";
        const button = document.createElement("button");
        button.type = "button";
        button.className = "outline";
        button.textContent = delta === -1 ? "↑" : "↓";
        button.setAttribute("aria-label", "Move " + sections[key] + " " + direction);
        button.disabled = !draft.order[index + delta];
        button.addEventListener("click", () => {
          draft.order.splice(index, 1);
          draft.order.splice(index + delta, 0, key);
          edit();
          const target = editor.children[index + delta];
          const next = target.querySelectorAll("button")[delta === -1 ? 0 : 1];
          (next.disabled ? target.querySelector("input") : next)?.focus();
        });
        row.append(button);
      }
      return row;
    }));
    $("#layout-rows").replaceChildren(...Object.entries(rows).map(([key, text]) => toggle(key, text)));
  }

  customize.addEventListener("click", () => {
    if (saving) return;
    draft = structuredClone(layout);
    $("#layout-error").textContent = "";
    edit();
    dialog.showModal();
  });
  $("#layout-defaults").addEventListener("click", () => { draft = defaults(); edit(); });
  $("#layout-cancel").addEventListener("click", () => dialog.close());
  saveButton.addEventListener("click", () => void save(structuredClone(draft)));

  function reset() {
    saving?.abort();
    saving = undefined;
    saveButton.disabled = false;
    if (dialog.open) dialog.close();
    apply(defaults(), false);
  }
  return { apply, decorateRow, reset, ready: () => !customize.disabled, hidden: (key: string) => layout.hidden.includes(key) };
}
