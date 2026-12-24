/** Shared page and keyboard movement for album shelves. */
export function moveAlbums(list: HTMLElement, direction: number) {
  const first = list.firstElementChild;
  if (!first) return;
  const step = first.getBoundingClientRect().width + parseFloat(getComputedStyle(list).columnGap);
  const count = Math.max(1, Math.floor(list.clientWidth / step));
  list.scrollBy({ left: direction * step * count });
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
