import type { AnimeThemeLink } from "../types";
import type { ReleaseGroup } from "./catalog";

export interface AnimeAssociation extends AnimeThemeLink {
  year?: number | null;
  season?: string;
  releaseGroups?: ReleaseGroup[];
}

export interface AnimeProposal {
  id?: string | number;
  status?: string;
  releaseGroupId?: string;
  release_group_id?: string;
  releaseGroupMbid?: string;
  release_group_mbid?: string;
  mbid?: string;
  releaseGroupTitle?: string;
  release_group_title?: string;
  releaseGroup?: { id: string; title?: string; releaseGroupTitle?: string };
  musicBrainzUrl?: string;
  username?: string;
  submittedBy?: { username?: string; displayName?: string };
  requester?: { username?: string };
  user?: { username?: string };
}

export interface AnimeMapping {
  state?: string;
  status?: string;
  reason?: string;
  mappingSource?: string;
  mappingStatus?: string;
  matchMethod?: string;
  provenance?: string;
  registryProvenance?: string;
  registryStatus?: string;
  recordingId?: string;
  recordingTitle?: string;
  artistLinks?: Record<string, string>;
  recommendedReleaseGroupId?: string;
  recommended?: { id: string };
  preferredReleaseGroupId?: string;
  releaseGroups?: ReleaseGroup[];
  candidates?: ReleaseGroup[];
  recordingCandidates?: { releaseGroups?: ReleaseGroup[] }[];
  myProposal?: AnimeProposal | null;
  proposals?: AnimeProposal[];
}

type EpisodeRange = Partial<Record<"start" | "from" | "begin" | "end" | "to" | "stop" | "label", string | number>>;
export type Episode = EpisodeRange | string | number;

export interface AnimeSong {
  id?: string | number;
  title?: string;
  artists?: Array<string | { id: string | number; name: string }>;
}

export interface AnimeTheme {
  id: string | number;
  type?: string;
  label?: string;
  sequence?: string | number | null;
  notes?: string | string[];
  episodes?: Episode | Episode[];
  song?: AnimeSong;
  mapping?: AnimeMapping;
  myProposal?: AnimeProposal | null;
  proposals?: AnimeProposal[];
  resolutionUnavailable?: boolean;
}

export interface MappingChange {
  theme?: Partial<AnimeTheme>;
  mapping?: AnimeMapping | null;
  myProposal?: AnimeProposal | null;
  proposal?: AnimeProposal;
  proposals?: AnimeProposal[];
  message?: string;
}

export interface AnimeResolution {
  mappings?: Record<string, AnimeMapping>;
  status?: string;
  polling?: boolean;
}

export interface AnimeResource {
  name?: string;
  site?: string;
  url?: string;
  link?: string;
}

interface AnimeSeriesLink {
  name?: string;
  title?: string;
  slug?: string;
}

export interface AnimeTitle {
  id?: string | number;
  slug: string;
  name: string;
  coverArt?: string;
  format?: string;
  season?: string;
  year?: number | null;
  themeCount?: number;
}

export interface AnimeDetail extends AnimeTitle {
  series?: AnimeSeriesLink | string | (AnimeSeriesLink | string)[];
  themes?: AnimeTheme[];
  resources?: AnimeResource[] | Record<string, string | AnimeResource>;
  resolutionUnavailable?: boolean;
}

export interface AnimeSeriesDetail {
  slug: string;
  name: string;
  anime?: AnimeTitle[];
}
