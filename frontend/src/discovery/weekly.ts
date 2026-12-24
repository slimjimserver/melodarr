import { $, isPlainPrimaryClick } from "../ui";
import { moveAlbums, navigateAlbums } from "./carousel";
import type { Cards, ShelfRelease } from "./cards";
import type { DiscoveryClient, DiscoverySession } from "./client";
import type { createLayout } from "./layout";

type Selection = { items: ShelfRelease[]; pending?: boolean; stale?: boolean };

export function createWeeklyAlbums(
  session: DiscoverySession, client: DiscoveryClient, cards: Cards, layout: ReturnType<typeof createLayout>,
) {
  const shelf = $("#weekly-shelf");
  const grid = $("#weekly");
  const list = $("#weekly-list");
  const previous = $("#weekly-previous");
  const next = $("#weekly-next");
  const open = $("#open-weekly");
  let request: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let due = 0;
  let returnPosition: { left: number; top: number } | undefined;
  let rendered: string[] = [];

  function controls() {
    if (!list.clientWidth || !shelf.contains(list)) return;
    const end = list.scrollWidth - list.clientWidth;
    previous.parentElement!.hidden = end <= 1;
    previous.disabled = list.scrollLeft <= 1;
    next.disabled = list.scrollLeft >= end - 1;
  }

  function display(data: Selection) {
    const items = data.items;
    const count = items.length;
    const summary = count
      ? count + (count === 1 ? " album" : " albums") + (data.stale ? " · Last saved selection" : "")
      : data.pending ? "Matching albums…" : "Albums are temporarily unavailable.";
    $("#weekly .weekly-source span").textContent = summary;
    $("#weekly-shelf .weekly-source span").textContent = summary;
    shelf.hidden = !count;
    // Retain focused cards, loaded artwork and scroll position across cache checks.
    items.forEach((item, index) => {
      const signature = JSON.stringify(item);
      if (rendered[index] === signature) return;
      const card = cards.followedReleaseCard(item);
      card.dataset.itemId = item.id;
      if (list.children[index]) list.children[index].replaceWith(card);
      else list.append(card);
      rendered[index] = signature;
    });
    while (list.children.length > count) list.lastElementChild!.remove();
    rendered.length = count;
    controls();
  }

  function visible() {
    return session.active && !document.hidden && (grid.classList.contains("active")
      || ($("#discover").classList.contains("active") && layout.ready()
        && !layout.hidden("recommendations") && !layout.hidden("weekly")));
  }

  async function refresh() {
    const controller = new AbortController();
    request = controller;
    try {
      const data = await client.getJson<Selection>("/api/discover/albums-of-the-week", 30_000, controller.signal);
      if (controller.signal.aborted) return;
      display(data);
      const active = data.items.some(item => item.availability === "queued" || item.availability === "downloading");
      due = Date.now() + (data.pending || active ? 15_000 : 300_000);
    } catch {
      if (controller.signal.aborted) return;
      if (!rendered.length) $("#weekly .weekly-source span").textContent = "Albums are temporarily unavailable.";
      due = Date.now() + 60_000;
    } finally {
      if (request === controller) {
        request = undefined;
        schedule();
      }
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (!visible() || request) return;
    if (due <= Date.now()) void refresh();
    else timer = setTimeout(schedule, due - Date.now());
  }

  // Both presentations use the very same list, including in-flight requests.
  function mount(asGrid: boolean) {
    if (grid.contains(list) === asGrid) return;
    list.classList.toggle("following-grid", asGrid);
    list.classList.toggle("recommendation-carousel", !asGrid);
    list.setAttribute("aria-labelledby", asGrid ? "weekly-grid-title" : "weekly-title");
    if (asGrid) {
      list.removeAttribute("aria-roledescription");
      list.removeAttribute("tabindex");
      grid.append(list);
    } else {
      list.setAttribute("aria-roledescription", "carousel");
      list.tabIndex = 0;
      shelf.append(list);
    }
  }

  function onView() {
    if (grid.classList.contains("active")) mount(true);
    else if ($("#discover").classList.contains("active") && grid.contains(list)
      && (location.pathname === "/" || location.pathname === "/discover")) {
      mount(false);
      const position = returnPosition;
      returnPosition = undefined;
      if (position) requestAnimationFrame(() => {
        if (!visible() || !shelf.contains(list)) return;
        list.scrollTo({ left: position.left, behavior: "instant" });
        open.focus({ preventScroll: true });
        window.scrollTo({ top: position.top, behavior: "instant" });
      });
    }
    schedule();
  }

  function reset() {
    clearTimeout(timer);
    request?.abort();
    request = returnPosition = undefined;
    due = 0;
    rendered = [];
    mount(false);
    shelf.hidden = true;
    list.replaceChildren();
    $("#weekly .weekly-source span").textContent = "Loading albums…";
  }

  function invalidate() {
    request?.abort();
    request = undefined;
    due = 0;
    schedule();
  }

  open.addEventListener("click", event => {
    if (isPlainPrimaryClick(event)) returnPosition = { left: list.scrollLeft, top: window.scrollY };
  }, { capture: true });
  previous.addEventListener("click", () => moveAlbums(list, -1));
  next.addEventListener("click", () => moveAlbums(list, 1));
  list.addEventListener("scroll", controls, { passive: true });
  new ResizeObserver(controls).observe(list);
  navigateAlbums(list);
  document.addEventListener("visibilitychange", schedule);
  return { reset, onView, invalidate };
}
