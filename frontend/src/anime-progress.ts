export type AnimeProgress = {
  state: "matching" | "refreshing" | "queued" | "retrying";
  pendingThemes: number;
  retryAt?: number;
};

export function animeProgressText(progress: AnimeProgress) {
  const count = progress.pendingThemes;
  const themes = count === 1 ? "1 theme" : count + " themes";
  switch (progress.state) {
    case "matching": return "Matching themes… " + count + " remaining";
    case "refreshing": return "Checking for themes…";
    case "queued": return count ? themes + " queued" : "Artist check queued";
    case "retrying": return "Waiting to retry";
  }
}
