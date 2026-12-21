# Request-history search aliases

Search reads only the authorized account's request rows and local catalog data.
Request-supplied anime names remain on their request rows and are searchable
there. A submitted anime slug can reference existing catalog aliases, but does
not establish that the accompanying name is a reusable catalog alias.

Shared anime aliases are written only from AnimeThemes catalog documents or
established local anime-theme mapping records. The alias writer requires an
explicit catalog flag for anime names; request snapshot names are not passed
to that writer. No network lookup is needed for capture, search, or backfill.

On the first startup with this fix, the `catalog-only-anime-aliases-v1`
migration removes all old shared anime aliases and reconstructs them from
local anime-theme mapping records and cached AnimeThemes detail documents.
The old table cannot distinguish catalog aliases from request-supplied names,
so names whose trusted source is no longer available are conservatively
discarded. Request-row names and artist/release-group aliases are retained.
The migration and its completion marker share the database transaction;
subsequent startups preserve newly captured trusted aliases even after cache
cleanup. The migration does not call upstream services.

Release-group artist associations use explicit artist identifiers before
cached/local release-group credits. Name inference runs only when neither
source establishes an identity, and requires exactly one local candidate.

Requests pagination accepts positive ASCII decimal numbers without leading
zeroes, signs, whitespace, separators, or exponents. Existing SQLite offset
bounds still apply.

## Request progress

Open the status badge on any request in **Requests** or **Settings → Requests**
to see its current step and an explanation. Album requests can move through
Requested, Added to Lidarr, Searching, Downloading, Waiting for Plex and
Available. Artist requests show artist tracking and Plex availability.

Each page reads local snapshots and pending jobs in batches. The timeline
shows the current step, earlier steps supported by those records, and
applicable next steps. For example, an album already in Plex can be available
without a recorded download. A complete Lidarr import waits for a Plex match
only when Plex is configured.

On both pages, **Request status** filters the full history before pagination.
**Available** includes artists and release groups matched in the latest local
Plex library snapshot, even during a new search or download. When Plex is
unconfigured, a complete Lidarr import also qualifies a release group.
**Requested** includes all other stages, including Waiting for Plex.

The account and administrator history responses include `progress.stage`,
`progress.steps` and `progress.detail`. The existing `requestStatus` and
`downloadStatus` fields retain their meanings. Administrators also receive
selected `progress.diagnostics` fields for library and Plex matches, imported
track counts, active jobs and retry schedules. Provider errors and internal
command identifiers stay on the server.
