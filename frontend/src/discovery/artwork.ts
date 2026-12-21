import { $ } from "../ui";

type ArtworkItem = { image: HTMLImageElement; source: string; fallback: HTMLElement };
type ArtworkJob = { guard: ReturnType<typeof setTimeout> };

const artworkQueue: ArtworkItem[] = [];
const deferredArtwork = new WeakMap<Element, Omit<ArtworkItem, "image">>();
const activeArtworkLoads = new Map<HTMLImageElement, ArtworkJob>();
// Melodarr now serves downscaled variants rather than the provider's
// full-size originals, so more covers can be in flight without a single view
// occupying every web-request thread.
const maxArtworkRequests = 6;

function discardDetachedArtwork() {
  for (let index = artworkQueue.length - 1; index >= 0; index -= 1) {
    if (!artworkQueue[index].image.isConnected) artworkQueue.splice(index, 1);
  }
  activeArtworkLoads.forEach((job, image) => {
    if (image.isConnected) return;
    clearTimeout(job.guard);
    activeArtworkLoads.delete(image);
    image.removeAttribute("src");
  });
}

function pumpArtworkQueue() {
  discardDetachedArtwork();
  while (activeArtworkLoads.size < maxArtworkRequests && artworkQueue.length) {
    const { image, source, fallback } = artworkQueue.shift()!;
    if (!image.isConnected) continue;
    const job = {} as ArtworkJob;
    const finished = () => {
      if (activeArtworkLoads.get(image) !== job) return;
      clearTimeout(job.guard);
      activeArtworkLoads.delete(image);
      pumpArtworkQueue();
    };
    job.guard = setTimeout(finished, 45_000);
    activeArtworkLoads.set(image, job);
    image.addEventListener("load", finished, { once: true });
    image.addEventListener("error", () => {
      if (fallback && image.isConnected) image.replaceWith(fallback);
      finished();
    }, { once: true });
    // The queue already controls when an image starts, so native lazy
    // loading must not defer it again after a view is hidden and restored.
    image.loading = "eager";
    image.src = source;
  }
}

const artworkObserver = "IntersectionObserver" in window
  ? new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        artworkObserver?.unobserve(entry.target);
        const artwork = deferredArtwork.get(entry.target);
        deferredArtwork.delete(entry.target);
        if (artwork) {
          artworkQueue.push({ image: entry.target as HTMLImageElement, ...artwork });
          pumpArtworkQueue();
        }
      });
    }, { rootMargin: "300px" })
  : null;

export function loadArtworkWhenNear(image: HTMLImageElement, source: string, fallback: HTMLElement) {
  deferredArtwork.set(image, { source, fallback });
  if (artworkObserver) {
    artworkObserver.observe(image);
  } else {
    setTimeout(() => {
      artworkQueue.push({ image, source, fallback });
      pumpArtworkQueue();
    }, 0);
  }
}

new MutationObserver((records) => {
  if (!records.some((record) => record.removedNodes.length)) return;
  artworkObserver && records.forEach((record) => record.removedNodes.forEach((node) => {
    if (!(node instanceof Element)) return;
    if (node.matches("img") && !node.isConnected) {
      artworkObserver.unobserve(node);
      deferredArtwork.delete(node);
    }
    node.querySelectorAll("img").forEach((image) => {
      if (image.isConnected) return;
      artworkObserver.unobserve(image);
      deferredArtwork.delete(image);
    });
  }));
  pumpArtworkQueue();
}).observe(document.body, { childList: true, subtree: true });

export function resetDetailCover(showSkeleton = false) {
  const cover = $("#detail-cover");
  const image = $("#detail-cover-image");
  image.onload = null;
  image.onerror = null;
  image.hidden = true;
  image.removeAttribute("src");
  image.alt = "";
  cover.hidden = !showSkeleton;
  cover.classList.toggle("skeleton", showSkeleton);
}

export function loadDetailCover(source: string, alt: string) {
  const cover = $("#detail-cover");
  const image = $("#detail-cover-image");
  resetDetailCover(true);
  image.fetchPriority = "high";
  image.onload = () => {
    image.hidden = false;
    cover.classList.remove("skeleton");
  };
  image.onerror = () => resetDetailCover();
  image.alt = alt;
  image.src = source;
}

export function createCarouselArtwork(item: { coverArt?: string }) {
  const artwork = document.createElement("div");
  artwork.className = "recommendation-art";
  const fallback = document.createElement("div");
  fallback.className = "recommendation-fallback";
  if (item.coverArt) {
    const image = document.createElement("img");
    image.alt = "";
    image.loading = "lazy";
    image.decoding = "async";
    image.fetchPriority = "low";
    image.width = 154;
    image.height = 154;
    const artworkUrl = new URL(item.coverArt, window.location.origin);
    if (artworkUrl.origin === window.location.origin && /^\/api\/artwork\/(artist|release-group)\//.test(artworkUrl.pathname)) {
      artworkUrl.searchParams.set("size", window.devicePixelRatio >= 2 ? "large" : "card");
    }
    loadArtworkWhenNear(image, artworkUrl.href, fallback);
    artwork.append(image);
  } else {
    artwork.append(fallback);
  }
  return artwork;
}
