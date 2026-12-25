/** Shared page and keyboard movement for album shelves. */
export function moveAlbums(list: HTMLElement, direction: number) {
  const first = list.firstElementChild;
  if (!first) return;
  const step = first.getBoundingClientRect().width + parseFloat(getComputedStyle(list).columnGap);
  const count = Math.max(1, Math.floor(list.clientWidth / step));
  list.scrollBy({
    left: direction * step * count,
    behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
  });
}

/** Read scroll geometry once, then avoid mutating controls that are already correct. */
export function syncAlbumControls(
  list: HTMLElement, container: HTMLElement, previous: HTMLButtonElement, next: HTMLButtonElement,
  hasMore = false, loading = false,
) {
  const width = list.clientWidth;
  const scrollWidth = list.scrollWidth;
  const left = list.scrollLeft;
  const end = scrollWidth - width;
  const hidden = list.hidden || (end <= 1 && !hasMore);
  const atStart = left <= 1;
  const atEnd = left >= end - 1 && (!hasMore || loading);
  if (container.hidden !== hidden) container.hidden = hidden;
  if (previous.disabled !== atStart) previous.disabled = atStart;
  if (next.disabled !== atEnd) next.disabled = atEnd;
  return { width, scrollWidth, left };
}

/** Rapid scrollbar movement only needs one control/pagination update per paint. */
export function observeAlbumScroll(list: HTMLElement, update: () => void) {
  let frame: number | undefined;
  const onScroll = () => {
    if (frame !== undefined) return;
    frame = requestAnimationFrame(() => {
      frame = undefined;
      if (list.isConnected) update();
    });
  };
  list.addEventListener("scroll", onScroll, { passive: true });
  return () => {
    list.removeEventListener("scroll", onScroll);
    if (frame !== undefined) cancelAnimationFrame(frame);
  };
}

export function navigateAlbums(list: HTMLElement) {
  list.addEventListener("keydown", event => {
    if (!list.classList.contains("recommendation-carousel")
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const current = (event.target as HTMLElement).closest("article");
    let target: Element | null | undefined;
    if (event.key === "ArrowRight") target = current ? current.nextElementSibling : list.firstElementChild;
    else if (event.key === "ArrowLeft") target = current?.previousElementSibling;
    else if (event.key === "Home") target = list.firstElementChild;
    else if (event.key === "End") target = list.lastElementChild;
    else return;
    event.preventDefault();
    target?.querySelector<HTMLElement>(".recommendation-open")?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
}
