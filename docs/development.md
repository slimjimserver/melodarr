# Development and migrations

Follow the [local development instructions](../README.md#local-development) to install dependencies and build the browser assets.

Outbound integrations: see [provider budgets](provider-budgets.md) for pacing, shared cooldowns and the client inventory.

## Where changes belong

| Area | Entry point and responsibilities |
| --- | --- |
| Server | `backend/application.py` builds Flask and initializes storage. `backend/app.py` runs the development server. Gunicorn calls the same worker launcher from `backend/gunicorn.conf.py`. |
| Workers | `backend/worker.py` starts jobs after storage is ready. The Flask routes and jobs share the events and queues in `backend/workers/`. |
| Search | `backend/routes/discovery.py` handles HTTP input and responses. `backend/search/service.py` coordinates planning, local matches, provider calls, and ranking. Rooms calls the service directly. |
| Local index | `backend/track_search_index.py` owns the public API and transactions. `backend/track_index/` contains the cache schema, metadata extraction, writes, matching, and Plex lookups. |
| Storage | `backend/storage/` exposes the connection helpers, settings, and feature-specific queries. Durable schema upgrades live in `backend/storage/migrations/`. |
| Browser | `frontend/src/app.ts` starts authentication and navigation. Modules under `app/` handle accounts, settings, and the session. `app/loader.ts` loads `discovery.ts` on demand and passes it the active session. |
| Discovery | `frontend/src/discovery/` contains the search, artist, anime, recommendations, personal layout and availability modules. `backend/discover_home.py` reads account-specific layout and album lists. `frontend/src/following.ts` handles the Following view. |
| Request progress | `backend/request_progress.py` projects local request stages and admin diagnostics. `frontend/src/app/history.ts` renders the shared progress control. |
| Health | `backend/health.py` holds bounded worker and request measurements. `backend/maintenance.py` combines them with saved status for `frontend/src/app/maintenance.ts`. |
| Styles | `frontend/src/style.css` lists imports in cascade order. esbuild bundles the files under `styles/` into one public stylesheet. |

## Matching external albums

Apple Music charts, Deezer editorial selections and Last.fm albums without a usable
MusicBrainz ID use [the same resolver](../backend/services/album_matching.py).
For a new provider, build an `Album` with the title, full artist credit, optional
ISO release date and an optional canonical album URL derived from validated provider
data. Pass the list to `match_albums` during refresh. The resolver sends URL keys
only to MusicBrainz. Each input gets a decision in source order, including duplicates.
Use `match.group` for the MusicBrainz release group and `match.trace` for diagnostics.
Keep display filtering, deduplication and refresh intervals in the provider.

Linked editions must resolve to one parent. Missing search results get a direct
ID lookup. An incomplete or conflicting link stops matching for that album.
For unlinked albums, the resolver compares full credits and titles against
release-group search and cached MusicBrainz discographies. Local matches also
require the same release day. An exact edition can identify a differently named
group. The final [scoring pass](../backend/services/album_scoring.py) recognizes
known edition labels and rejects close ties. Automatic matches require an Album
or EP. Test new cases in `tests/test_album_matching.py` with fixture services.

## Database upgrades

The application database uses SQLite's `PRAGMA user_version`. New databases and installations from before versioning start at 0. The first migration builds or upgrades the existing schema to version 1. Version 2 adds `discover_layouts`, with one optional row per user and cascading deletion. Version 3 records explicit unfollows per user in `artist_auto_follow_exclusions`. Version 4 adds the per-user Plex auto-follow listening-day threshold, defaulting to 5. Startup rejects newer schemas before initializing the cache. The rebuildable search index has its own schema version.

To add a migration, write an `upgrade(connection)` function in the next numbered module and append it to `MIGRATIONS` in `backend/storage/migrations/__init__.py`. Keep existing positions stable because the version records how many migrations have completed. Use the supplied connection and individual SQL statements. The runner owns the transaction, rechecks the version under a writer lock, and commits schema changes and the version together.

The legacy Rooms code upgrade needs foreign keys disabled for a table rebuild. It runs in its own transaction before the baseline migration and can safely run again. File writes such as legacy settings export are outside SQLite rollback. Keep them safe to retry and preserve the old rows until export succeeds.

Add tests for a new installation, an upgrade with existing data, a second startup, and failure followed by retry. For an actual downgrade, restore a compatible backup of the database and settings together. Changing the version number by hand skips required work.

## Verification

Run from the repository root with the Python environment active. Choose checks by what changed. A full suite includes its focused tests.

| What to verify | Command | Evidence |
| --- | --- | --- |
| Storage or startup | `python -m unittest tests.test_storage_migrations tests.test_worker_startup` | Upgrades preserve data and recover after failure. Storage initializes before workers start. |
| Backend across modules | `python -m unittest discover -s tests -t .` | The full Python suite passes with isolated storage. |
| TypeScript only | `pnpm --dir frontend run check` | Type checking passes without rebuilding assets. |
| Browser assets | `pnpm --dir frontend run build` | Type checking passes and the bundles and compressed files are regenerated. |
| One UI flow | `pnpm --dir frontend run test:browser release-artist-links.spec.ts` | Each resolved credit opens the correct artist. Substitute the relevant spec for other flows. |
| Shared UI behavior | `pnpm --dir frontend run test:browser` | The full Chromium suite passes against the built app. |
| Benchmark tooling | `pnpm --dir frontend run test:benchmark` | Request safeguards and network measurements pass their own tests. See the [fixture benchmark](../frontend/perf/README.md#setup-and-safe-first-run) for measurements. |

**Python fixtures.** Import `tests._test_environment` before backend modules so paths point to temporary storage when configuration loads. Shared Flask and service fixtures live in `tests/helpers.py`.

**Chromium setup.** The browser and benchmark suites run separately. Both need Chromium. Run `pnpm --dir frontend exec playwright install chromium` on first use or when Playwright needs a new revision.

**Browser fixtures.** Rebuild after changes to TypeScript, styles or static HTML. Playwright starts its own server on `127.0.0.1:4173`. The request history fixture uses the repository's `.venv` if present, otherwise `python` on PATH. Set `MELODARR_TEST_PYTHON` to select another interpreter.
