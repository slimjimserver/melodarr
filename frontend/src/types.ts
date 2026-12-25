export type JsonObject = Record<string, any>;
export type AppForm = HTMLFormElement & {
  username: HTMLInputElement;
  password: HTMLInputElement;
  remember: HTMLInputElement;
  listenbrainzUsername: HTMLInputElement;
  lastfmUsername: HTMLInputElement;
  invitationLink: HTMLInputElement;
};
export type MelodarrSettingsForm = HTMLFormElement & {
  applicationTitle: HTMLInputElement;
  applicationUrl: HTMLInputElement;
  apiKey: HTMLInputElement;
};
export interface AppElement extends HTMLElement {
  value: string;
  placeholder: string;
  checked: boolean;
  disabled: boolean;
  open: boolean;
  selectedOptions: HTMLCollectionOf<HTMLOptionElement>;
  hostname: HTMLInputElement;
  port: HTMLInputElement;
  useSsl: HTMLInputElement;
  externalUrl: HTMLInputElement;
  monitor: HTMLSelectElement;
  monitorNewItems: HTMLSelectElement;
  searchForMissingAlbums: HTMLInputElement;
  remember: HTMLInputElement;
  reset(): void;
  close(): void;
  showModal(): void;
  src: string;
  alt: string;
  fetchPriority: string;
}
export type AccountPage = "profile" | "requests" | "general" | "linked-accounts" | "notifications" | "invitations";
export type AppView = "discover" | "following" | "weekly" | "popular" | "detail" | "library" | "settings" | "account" | "rooms";
export type SettingsPage = "services" | "notifications" | "requests" | "users" | "jobs";
export type ThemeName = "midnight" | "warm";

export interface CurrentUser {
  id?: number;
  username: string;
  role: "admin" | "user";
  csrfToken?: string;
  authProvider?: "local" | "plex";
  plexLinked?: boolean;
  plexUsername?: string;
  plexEmail?: string;
  listenbrainzUsername?: string;
  lastfmUsername?: string;
  lastfmConfigured?: boolean;
  applicationTitle?: string;
  version?: string;
}

export interface AdminUserIdentity {
  id: number;
  username: string;
  localUsername?: string;
  userType: "plex" | "local";
  role: "admin" | "user";
  plexUsername?: string;
  plexEmail?: string;
  plexAvatar?: string;
}

export interface AdminUser extends AdminUserIdentity {
  requestCount: number;
  joinedAt: number | string;
  listenbrainzUsername?: string;
  lastfmUsername?: string;
  lastfmConfigured?: boolean;
}

export type RequestStage = "requested" | "lidarr" | "searching" | "downloading" | "plex" | "available";

export interface RequestProgress {
  stage: RequestStage;
  steps: RequestStage[];
  detail: string;
  diagnostics?: {
    plex: string;
    library: string;
    tracks?: string;
    command?: string;
    attempts?: number;
    retryAt?: number;
  };
}

export interface AdminRequest {
  id: number | string;
  source: "user" | "automation";
  kind: "artist" | "release-group";
  mbid: string;
  name: string;
  artist_name?: string;
  release_type?: string;
  release_date?: string;
  created_at: number | string;
  availableInPlex: boolean;
  requestStatus?: "requested" | "queued" | "downloading" | "available";
  downloadStatus?: { progress?: number };
  progress?: RequestProgress;
  plexUrl?: string;
  plexampUrl?: string;
  animeSlug?: string;
  animeName?: string;
  themeId?: string | number;
  themeLabel?: string;
  songId?: string | number;
  songTitle?: string;
  anime_slug?: string;
  anime_name?: string;
  theme_id?: string | number;
  theme_label?: string;
  song_id?: string | number;
  song_title?: string;
  animeThemes?: AnimeThemeLink[];
  requester: AdminUserIdentity | {
    id: null;
    username: string;
    userType: "automation";
  };
}

export interface AnimeThemeLink {
  animeSlug?: string;
  animeName?: string;
  animePath?: string;
  themeId?: string | number;
  themeLabel?: string;
  themeType?: string;
  sequence?: string | number | null;
  songId?: string | number | null;
  songTitle?: string;
}

export interface AdminRequestPagination {
  page: number;
  pageSize: number;
  total: number;
  totalPages: number;
}

export type LastfmSettingsForm = HTMLFormElement & {
  apiKey: HTMLInputElement;
};

export type MusicBrainzSettingsForm = HTMLFormElement & {
  baseUrl: HTMLInputElement;
  userAgent: HTMLInputElement;
  requestIntervalMs: HTMLInputElement;
};

interface PlexConnection extends JsonObject {
  uri: string;
  local: boolean;
  secure: boolean;
}

export interface PlexServer extends JsonObject {
  id: string;
  name: string;
  connections: PlexConnection[];
}

export interface LidarrDefaults extends JsonObject {
  rootFolderPath?: string;
  qualityProfileId?: number;
  metadataProfileId?: number;
  tags?: number[];
  monitor?: string;
  monitorNewItems?: string;
  searchForMissingAlbums?: boolean;
}
