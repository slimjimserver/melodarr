import type { AppElement, JsonObject } from "./types";

export function $<T extends Element = AppElement>(selector: string): T {
  const element = document.querySelector<T>(selector);
  if (!element) throw new Error(`Required element not found: ${selector}`);
  return element;
}

export function requiredDescendant<T extends Element>(parent: ParentNode, selector: string): T {
  const element = parent.querySelector<T>(selector);
  if (!element) throw new Error(`Required descendant not found: ${selector}`);
  return element;
}

export function isPlainPrimaryClick(event: MouseEvent) {
  return (
    event.button === 0
    && !event.metaKey
    && !event.ctrlKey
    && !event.shiftKey
    && !event.altKey
    && !event.defaultPrevented
  );
}

export function normalizeSearch(value: string) {
  return value
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLocaleLowerCase()
    .trim();
}

export function isMobileDevice() {
  return /Android|iPhone|iPad|iPod/i.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

export function mobilePlexDestination(plexUrl: string, plexampUrl: string) {
  return isMobileDevice() && plexampUrl
    ? { url: plexampUrl, label: "Open in Plexamp", openInNewTab: false }
    : { url: plexUrl, label: "Open in Plex", openInNewTab: true };
}

export function resetPageScroll() {
  window.scrollTo({ top: 0, left: 0, behavior: "auto" });
}

export function focusMainContent() {
  $<HTMLElement>("#main-content").focus();
}

export function setMessage(element: Element, message: string, isError = false) {
  element.textContent = message;
  element.classList.add("message");
  element.classList.toggle("error", isError);
  if (element instanceof HTMLElement && element.classList.contains("service-state")) {
    element.dataset.state = isError ? "warning" : "idle";
  }
}

export async function copyInputValue(input: HTMLInputElement) {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(input.value);
      return true;
    } catch {
      // Fall through to the synchronous copy path for denied permissions.
    }
  }
  try {
    input.select();
    input.setSelectionRange(0, input.value.length);
    return document.execCommand("copy");
  } catch {
    return false;
  }
}

/**
 * Announce the result of an action next to the reader's thumb.
 *
 * Request buttons can sit hundreds of rows down a discography, where a message
 * written into the page heading is never seen.
 */
export function showToast(message: string, isError = false) {
  if (!message) return;
  const container = document.querySelector("#toasts");
  if (!container) return;
  const toast = document.createElement("div");
  toast.className = `toast${isError ? " error" : ""}`;
  toast.setAttribute("role", isError ? "alert" : "status");
  toast.textContent = message;
  container.append(toast);
  window.setTimeout(() => {
    toast.classList.add("leaving");
    toast.addEventListener("animationend", () => toast.remove(), { once: true });
  }, isError ? 7_000 : 4_500);
}

/** Build a shimmering stand-in with the same shape as the pending content. */
export function skeletonBlock(className: string, count = 1) {
  const fragment = document.createDocumentFragment();
  for (let index = 0; index < count; index += 1) {
    const block = document.createElement("div");
    block.className = `skeleton ${className}`;
    fragment.append(block);
  }
  return fragment;
}

/** Give intentionally empty surfaces the same clear hierarchy as loaded content. */
export function emptyState(title: string, copy: string) {
  const state = document.createElement("section");
  state.className = "empty-state";
  const heading = document.createElement("h2");
  heading.textContent = title;
  const description = document.createElement("p");
  description.textContent = copy;
  state.append(heading, description);
  return state;
}

export function setServiceState(element: HTMLElement, text: string, state: "ready" | "idle" | "warning") {
  element.textContent = text;
  element.classList.remove("message", "error");
  element.dataset.state = state;
}

export function applyApplicationIdentity(title?: string) {
  const applicationTitle = String(title || "Melodarr").trim() || "Melodarr";
  document.title = `${applicationTitle} — Music requests`;
  document.querySelectorAll<HTMLElement>(".brand span, .setup-brand span").forEach((element) => {
    element.textContent = applicationTitle;
  });
  document.querySelector<HTMLAnchorElement>(".brand")?.setAttribute(
    "aria-label",
    `${applicationTitle} home`,
  );
}

export function addSelectOptions(select: HTMLSelectElement, options: JsonObject[], labelKey: string, valueKey: string, selected: Array<string | number | undefined> = []) {
  const selectedValues = new Set(selected.map(String));
  select.replaceChildren();

  options.forEach((option) => {
    const label = option[labelKey] || option.path;
    const value = option[valueKey];
    select.add(new Option(label, value, false, selectedValues.has(String(value))));
  });
}

export function populateOptionPicker(
  picker: HTMLElement,
  options: JsonObject[],
  labelKey: string,
  valueKey: string,
  selected: Array<string | number | undefined> = [],
) {
  const selectedValues = new Set(selected.map(String));
  picker.replaceChildren();

  options.forEach((option) => {
    const value = String(option[valueKey]);
    const choice = document.createElement("label");
    choice.className = "option-choice";

    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = value;
    input.checked = selectedValues.has(value);

    const label = document.createElement("span");
    label.textContent = String(option[labelKey] || option.path || value);
    choice.append(input, label);
    picker.append(choice);
  });
}

export function selectedOptionPickerValues(selector: string) {
  return [...document.querySelectorAll<HTMLInputElement>(`${selector} input:checked`)]
    .map((input) => input.value);
}

export function tableCell(row: HTMLTableRowElement, value: string) {
  const cell = document.createElement("td");
  cell.textContent = value;
  row.append(cell);
  return cell;
}
