import type { AnimeThemeLink } from "../types";
import type { ArtistDetail, ArtistIdentity, ReleaseDetail, ReleaseGroupDetail } from "./catalog";
import type { AnimeDetail, AnimeSeriesDetail } from "./anime-types";

export type LoadedDetail =
  | { kind: "artist"; data: ArtistDetail }
  | { kind: "release-group"; data: ReleaseGroupDetail }
  | { kind: "release"; data: ReleaseDetail }
  | { kind: "anime"; data: AnimeDetail }
  | { kind: "series"; data: AnimeSeriesDetail };

export type WatchableDetail = Extract<LoadedDetail, { kind: "artist" | "release-group" | "anime" }>;

export type DetailKind = LoadedDetail["kind"];
export type DetailReference = { kind: DetailKind; id: string };
export type DetailActionContext = {
  sessionGeneration: number;
  navigationGeneration: number;
  detail?: DetailReference;
};
export type DetailOrigin = {
  view: "discover" | "following" | "weekly" | "popular" | "library";
  scrollY: number;
  searchResultId?: string;
};

// Asynchronous views read the active detail and its abort signal at use time.
// The entry point owns session boundaries and navigation history.
export interface DetailView {
  readonly currentDetail: DetailReference | null;
  readonly currentAnime?: AnimeDetail;
  readonly generation: number;
  readonly signal: AbortSignal;
  captureDetailActionContext(): DetailActionContext;
  isCurrentDetailAction(context: DetailActionContext): boolean;
}

export interface DetailActions {
  showDetail(kind: DetailKind, id: string, addToHistory?: boolean, updateHistory?: boolean): void;
  addDetailPrefetch(element: Element, kind: DetailKind, id: string): void;
  openRequestDialog(artist: ArtistIdentity, message?: Element): Promise<void>;
  requestReleaseGroup(request: {
    id: string;
    button: HTMLButtonElement;
    animeContext?: AnimeThemeLink;
  }): Promise<void>;
}
