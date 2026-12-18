import type { AnimeAssociation } from "./anime-types";

export interface ArtistIdentity {
  id: string;
  name: string;
  disambiguation?: string;
  romanizedName?: string;
  coverArt?: string;
}

export interface ReleaseTitle {
  title?: string;
  name?: string;
  romanizedTitle?: string;
}

export interface PlexLink {
  url: string;
  plexampUrl?: string;
}

export interface PlexArtist extends PlexLink {
  plexGuid?: string;
  guids?: string[];
  key?: string;
}

export interface MusicAvailability {
  availableInPlex?: boolean;
  availableInLidarr?: boolean;
  fullyAvailableInLidarr?: boolean;
  availabilityPending?: boolean;
  requestStatus?: "available" | "queued" | "requested" | "downloading" | null;
  plexUrl?: string;
  plexampUrl?: string;
  plexReleases?: { url?: string; plexampUrl?: string }[];
  downloadStatus?: {
    progress?: number;
    status?: string;
    trackedDownloadStatus?: string;
    timeLeft?: string;
    estimatedCompletionTime?: string;
  } | null;
}

export interface ReleaseGroup extends ReleaseTitle, MusicAvailability {
  id: string;
  type?: string;
  artist?: string;
  date?: string;
  preferred?: boolean;
  localOnly?: boolean;
  animeNames?: string[];
  secondaryTypes?: string[];
  disambiguation?: string;
  coverArt?: string;
}

export interface FollowedRelease extends ReleaseGroup {
  artist: string;
  date: string;
  type: string;
  availability: "available" | "missing" | "partial" | "requested" | "queued" | "downloading" | "upcoming";
}

export interface ArtistDetail extends ArtistIdentity, MusicAvailability {
  type?: string;
  country?: string;
  gender?: string;
  area?: string;
  lifeSpan?: { begin?: string };
  spotify?: string;
  deezer?: string;
  metadataSource?: string;
  provisional?: boolean;
  libraryOnly?: boolean;
  coverArtLarge?: string;
  sections?: Record<string, ReleaseGroup[]>;
  // These lists are populated on demand by the artist page.
  animeReleaseGroups?: ReleaseGroup[];
  trackSearchGroups?: ReleaseGroup[];
  summaryReleaseGroups?: ReleaseGroup[];
}

export interface ReleaseDetail extends ReleaseTitle {
  id: string;
  title: string;
  country?: string;
  artist?: string;
  date?: string;
  tracks: { number: number | string; title?: string; romanizedTitle?: string; artist?: string }[];
}

export interface ReleaseGroupDetail extends ReleaseGroup {
  artistId?: string;
  artist: string;
  artistCredits?: ArtistIdentity[];
  spotify?: string;
  deezer?: string;
  provisional?: boolean;
  coverArtLarge?: string;
  animeThemes?: AnimeAssociation[];
  ownedReleaseIds?: string[];
  releases: Array<Omit<ReleaseDetail, "tracks"> & {
    coverArt?: string;
    format?: string;
    status?: string;
    trackCount?: number;
    disambiguation?: string;
    availableInPlex?: boolean;
  }>;
}
