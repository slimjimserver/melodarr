"""Public API, transactions and recovery for the compact local identity index."""

import json
import logging
import os
import sqlite3
import time

from .api_cache import cache_db
from .config import CACHE_DATABASE
from .search.identity import normalize_isrcs, normalize_text, valid_mbid
from .track_index import matching, metadata, plex, writes
from .track_index.matching import recording_search_matches
from .track_index.metadata import (
    SOURCE_ALIAS_FALLBACK,
    SOURCE_LIDARR,
    SOURCE_MUSICBRAINZ,
    SOURCE_MUSICBRAINZ_DISCOGRAPHY,
    SOURCE_MUSICBRAINZ_MASK,
    SOURCE_PLEX,
)
from .track_index.schema import PLEX_TRACK_COLUMNS, SCHEMA_VERSION, ensure_schema

__all__ = [
    "PLEX_TRACK_COLUMNS",
    "SCHEMA_VERSION",
    "SOURCE_ALIAS_FALLBACK",
    "SOURCE_LIDARR",
    "SOURCE_MUSICBRAINZ",
    "SOURCE_MUSICBRAINZ_DISCOGRAPHY",
    "SOURCE_MUSICBRAINZ_MASK",
    "SOURCE_PLEX",
    "artist_discography_albums",
    "artist_track_snapshot_info",
    "cache_aliases",
    "cached_musicbrainz_release",
    "cached_recording_metadata",
    "cached_recordings_by_isrc",
    "cached_release_groups",
    "discography_candidates",
    "exact_track_matches",
    "index_artist",
    "index_cached_release",
    "index_lidarr_artists",
    "index_lidarr_library",
    "index_plex_artists",
    "index_plex_library",
    "index_recording_document",
    "index_recording_search",
    "index_release",
    "index_release_group_page",
    "index_release_groups",
    "initialize",
    "normalize_isrcs",
    "normalize_text",
    "plex_isrc_tracks",
    "plex_recording_copy_counts",
    "plex_recording_mbids_by_rating_key",
    "plex_recording_tracks",
    "plex_recording_tracks_batch",
    "plex_tracks_by_artist",
    "plex_tracks_by_rating_key",
    "plex_tracks_by_title",
    "rebuild_from_cache",
    "recording_search_matches",
    "replace_artist_track_snapshot",
    "replace_musicbrainz_artist_discography",
    "resolve_artist",
    "search_artist_tracks",
    "search_release_groups",
    "stats",
    "valid_mbid",
]

logger = logging.getLogger(__name__)
_initialized = False


def initialize():
    """Create the compact index and import already-cached metadata once."""
    global _initialized
    if _initialized:
        return
    with cache_db() as connection:
        version = ensure_schema(connection)
    if version in {"5", "6", "7", "8"}:
        with cache_db() as connection:
            if version == "5":
                writes.backfill_title_keys(connection)
            writes.backfill_plex_tracks_and_release_refs(connection)
            connection.execute(
                "INSERT OR REPLACE INTO track_search_meta (key, value) "
                "VALUES ('schema-version', ?)",
                (SCHEMA_VERSION,),
            )
    elif version != SCHEMA_VERSION:
        rebuild_from_cache()
    _initialized = True


def rebuild_from_cache():
    """Rebuild identity rows from cached payloads without provider requests."""
    batch = metadata.IndexRows()
    legacy_releases = []
    with cache_db() as connection:
        rows = connection.execute(
            "SELECT cache_key, value FROM api_cache"
        ).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["value"])
        except (TypeError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        namespace = row["cache_key"].partition(":")[0]
        if namespace in {"musicbrainz-metadata", "musicbrainz-search"}:
            batch.harvest_musicbrainz(payload, row["cache_key"])
            if (
                isinstance(payload, dict)
                and payload.get("media")
                and not payload.get("release-group")
            ):
                legacy_releases.append((payload, row["cache_key"]))
        elif namespace in {"lidarr-library", "plex-library"}:
            batch.harvest_local_document(payload, namespace)

    for release, cache_key in legacy_releases:
        group = batch.infer_release_group(release)
        if group is None:
            continue
        batch.add_release({**release, "release-group": group}, cache_key)

    with cache_db() as connection:
        connection.execute("DELETE FROM track_search_artist_names")
        connection.execute("DELETE FROM track_search_relations")
        connection.execute("DELETE FROM track_search_title_keys")
        connection.execute("DELETE FROM track_search_release_group_refs")
        connection.execute("DELETE FROM track_search_release_groups")
        connection.execute("DELETE FROM track_search_release_group_artists")
        connection.execute("DELETE FROM track_search_artist_discography_groups")
        connection.execute("DELETE FROM track_search_plex_tracks")
        connection.execute("DELETE FROM track_search_plex_isrcs")
        connection.execute("DELETE FROM track_search_release_refs")
        connection.execute("DELETE FROM track_search_recording_refs")
        writes.backfill_plex_tracks_and_release_refs(connection)
        writes.upsert_rows(connection, batch)
        connection.execute(
            "INSERT OR REPLACE INTO track_search_meta (key, value) "
            "VALUES ('schema-version', ?)",
            (SCHEMA_VERSION,),
        )
    return stats()


def _index_writable():
    try:
        initialize()
        return True
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Local search index write skipped: %s", type(exc).__name__)
        return False


def index_artist(artist, source_mask=SOURCE_MUSICBRAINZ):
    if not _index_writable():
        return
    batch = metadata.IndexRows()
    batch.add_artist(artist, source_mask)
    with cache_db() as connection:
        writes.upsert_rows(connection, batch)


def index_release_group_page(
    page,
    cache_key,
    source_mask=SOURCE_MUSICBRAINZ,
):
    if not _index_writable():
        return
    batch = metadata.IndexRows()
    for group in (page or {}).get("release-groups") or []:
        batch.add_release_group(group, source_mask, cache_key)
    with cache_db() as connection:
        writes.upsert_rows(connection, batch)


def index_release_groups(
    groups,
    cache_key="",
    source_mask=SOURCE_MUSICBRAINZ,
):
    """Index MusicBrainz release-group candidates already fetched elsewhere."""
    index_release_group_page(
        {"release-groups": list(groups or [])},
        cache_key,
        source_mask=source_mask,
    )


def replace_musicbrainz_artist_discography(
    mbid,
    pages,
    obsolete_cache_keys=(),
):
    """Replace one complete artist snapshot and prune obsolete MB-only rows."""
    if not _index_writable():
        return
    artist_mbid = str(mbid or "").casefold()
    if not valid_mbid(artist_mbid):
        return

    batch = metadata.IndexRows()
    cache_keys = set(obsolete_cache_keys)
    for page, cache_key in pages:
        if cache_key:
            cache_keys.add(cache_key)
        for group in (page or {}).get("release-groups") or []:
            batch.add_release_group(group, SOURCE_MUSICBRAINZ_DISCOGRAPHY, cache_key)
    new_group_ids = set(batch.groups)

    with cache_db() as connection:
        old_rows = connection.execute(
            "SELECT release_group_mbid "
            "FROM track_search_artist_discography_groups "
            "WHERE artist_mbid = ?",
            (artist_mbid,),
        ).fetchall()
        old_group_ids = {row["release_group_mbid"] for row in old_rows}
        affected_group_ids = old_group_ids | new_group_ids
        affected_artist_ids = set()
        if affected_group_ids:
            placeholders = ",".join("?" for _group_id in affected_group_ids)
            affected_artist_ids = {
                row["artist_mbid"]
                for row in connection.execute(
                    "SELECT DISTINCT artist_mbid "
                    "FROM track_search_release_group_artists "
                    f"WHERE release_group_mbid IN ({placeholders})",
                    tuple(sorted(affected_group_ids)),
                ).fetchall()
            }

        connection.execute(
            "DELETE FROM track_search_artist_discography_groups "
            "WHERE artist_mbid = ?",
            (artist_mbid,),
        )
        connection.executemany(
            "INSERT INTO track_search_artist_discography_groups "
            "(artist_mbid, release_group_mbid) VALUES (?, ?)",
            (
                (artist_mbid, group_id)
                for group_id in sorted(new_group_ids)
            ),
        )
        if cache_keys:
            connection.executemany(
                "DELETE FROM track_search_release_group_refs "
                "WHERE cache_key = ?",
                ((cache_key,) for cache_key in sorted(cache_keys)),
            )
        writes.upsert_rows(connection, batch)

        stale_group_ids = old_group_ids - new_group_ids
        for group_id in sorted(stale_group_ids):
            retained = connection.execute(
                "SELECT 1 FROM track_search_artist_discography_groups "
                "WHERE release_group_mbid = ? LIMIT 1",
                (group_id,),
            ).fetchone()
            if retained:
                continue
            connection.execute(
                "UPDATE track_search_release_groups "
                "SET source_mask = source_mask & ? "
                "WHERE release_group_mbid = ?",
                (~SOURCE_MUSICBRAINZ_DISCOGRAPHY, group_id),
            )
            connection.execute(
                "DELETE FROM track_search_release_groups "
                "WHERE release_group_mbid = ? AND source_mask = 0",
                (group_id,),
            )
            connection.execute(
                "UPDATE track_search_release_group_artists "
                "SET source_mask = source_mask & ? "
                "WHERE release_group_mbid = ?",
                (~SOURCE_MUSICBRAINZ_DISCOGRAPHY, group_id),
            )
            connection.execute(
                "DELETE FROM track_search_release_group_artists "
                "WHERE release_group_mbid = ? AND source_mask = 0",
                (group_id,),
            )
        for affected_artist_id in sorted(affected_artist_ids):
            retained = connection.execute(
                "SELECT 1 FROM track_search_release_group_artists "
                "WHERE artist_mbid = ? AND source_mask & ? != 0 LIMIT 1",
                (affected_artist_id, SOURCE_MUSICBRAINZ_DISCOGRAPHY),
            ).fetchone()
            if retained:
                continue
            connection.execute(
                "UPDATE track_search_artist_names "
                "SET source_mask = source_mask & ? WHERE artist_mbid = ?",
                (~SOURCE_MUSICBRAINZ_DISCOGRAPHY, affected_artist_id),
            )
            connection.execute(
                "DELETE FROM track_search_artist_names "
                "WHERE artist_mbid = ? AND source_mask = 0",
                (affected_artist_id,),
            )


def index_release(release, cache_key):
    if not _index_writable():
        return
    batch = metadata.IndexRows()
    batch.add_release(release, cache_key)
    with cache_db() as connection:
        writes.add_release_ref(connection, release, cache_key)
        writes.add_recording_refs(connection, release, cache_key)
        writes.upsert_rows(connection, batch)


def index_recording_search(response):
    """Index recording-search release relationships for on-demand track lookup."""
    if not _index_writable():
        return
    batch = metadata.IndexRows()
    for recording in (response or {}).get("recordings") or []:
        if not isinstance(recording, dict):
            continue
        track = {
            "title": recording.get("title"),
            "artist-credit": recording.get("artist-credit") or [],
            "recording": recording,
        }
        for release in recording.get("releases") or []:
            if not isinstance(release, dict):
                continue
            batch.add_release(
                {
                    **release,
                    "artist-credit": (
                        release.get("artist-credit")
                        or recording.get("artist-credit")
                        or []
                    ),
                    "media": [{"tracks": [track]}],
                },
                "",
            )
    with cache_db() as connection:
        writes.upsert_rows(connection, batch)


def artist_track_snapshot_info(artist_mbid):
    """Read the completion marker for an artist's bulk track snapshot."""
    try:
        initialize()
        with cache_db() as connection:
            row = connection.execute(
                "SELECT indexed_at, release_count, recording_count, cache_keys "
                "FROM track_search_artist_snapshot_meta WHERE artist_mbid = ?",
                (str(artist_mbid or "").casefold(),),
            ).fetchone()
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Local artist track snapshot lookup failed: %s", exc)
        return None
    return dict(row) if row else None


def replace_artist_track_snapshot(
    artist_mbid, releases, *, release_count, recording_count, cache_keys=(),
):
    """Atomically replace all track-to-group links for one artist."""
    if not _index_writable():
        raise sqlite3.OperationalError("The local track index is unavailable.")
    artist_mbid = str(artist_mbid or "").casefold()
    if not valid_mbid(artist_mbid):
        raise ValueError("Invalid MusicBrainz artist ID.")
    rows = set()
    for release in releases:
        group_id = str((release.get("release-group") or {}).get("id") or "").casefold()
        if not valid_mbid(group_id):
            raise ValueError("MusicBrainz release lacks a release group.")
        for medium in release.get("media") or []:
            for track in medium.get("tracks") or []:
                recording = track.get("recording") or {}
                title = normalize_text(track.get("title") or recording.get("title"))
                if not title:
                    continue
                recording_id = str(recording.get("id") or "").casefold()
                if not valid_mbid(recording_id):
                    recording_id = ""
                keys = set()
                for entity in (track, recording):
                    keys.update(metadata.title_keys(entity.get("title")))
                    for alias in entity.get("aliases") or []:
                        if isinstance(alias, dict):
                            keys.update(metadata.title_keys(alias.get("name")))
                rows.update(
                    (artist_mbid, key, title, recording_id, group_id)
                    for key in keys
                )
    with cache_db() as connection:
        connection.execute(
            "DELETE FROM track_search_artist_snapshot_tracks WHERE artist_mbid = ?",
            (artist_mbid,),
        )
        connection.executemany(
            "INSERT INTO track_search_artist_snapshot_tracks "
            "(artist_mbid, search_key, normalized_title, recording_mbid, "
            "release_group_mbid) VALUES (?, ?, ?, ?, ?)",
            sorted(rows),
        )
        connection.execute(
            "INSERT OR REPLACE INTO track_search_artist_snapshot_meta "
            "(artist_mbid, indexed_at, release_count, recording_count, cache_keys) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                artist_mbid, time.time(), int(release_count),
                int(recording_count), json.dumps(list(cache_keys)),
            ),
        )


def index_cached_release(cache_key):
    """Backfill one cached MusicBrainz release without a provider request."""
    if not _index_writable() or not cache_key:
        return False
    try:
        with cache_db() as connection:
            row = connection.execute(
                "SELECT value FROM api_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row is None:
            return False
        release = json.loads(row["value"])
    except (
        OSError,
        sqlite3.Error,
        TypeError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as exc:
        logger.warning(
            "Cached release could not be added to the track index: %s",
            type(exc).__name__,
        )
        return False
    if not isinstance(release, dict):
        return False
    if not release.get("release-group"):
        normalized_title = normalize_text(release.get("title"))
        artist_mbids = {
            str(artist.get("id") or "").casefold()
            for artist in metadata.credit_artists(release)
            if valid_mbid(artist.get("id"))
        }
        if not normalized_title or not artist_mbids:
            return False
        placeholders = ",".join("?" for _artist in artist_mbids)
        with cache_db() as connection:
            candidates = connection.execute(
                "SELECT DISTINCT groups.* "
                "FROM track_search_release_groups AS groups "
                "JOIN track_search_release_group_artists AS artists "
                "ON artists.release_group_mbid = groups.release_group_mbid "
                "WHERE (groups.normalized_title = ? "
                "OR groups.normalized_romanized_title = ?) "
                f"AND artists.artist_mbid IN ({placeholders}) "
                "ORDER BY groups.release_group_mbid LIMIT 2",
                (normalized_title, normalized_title, *sorted(artist_mbids)),
            ).fetchall()
            if len(candidates) != 1:
                return False
            group_mbid = candidates[0]["release_group_mbid"]
            artist_rows = connection.execute(
                "SELECT * FROM track_search_release_group_artists "
                "WHERE release_group_mbid = ? ORDER BY artist_mbid",
                (group_mbid,),
            ).fetchall()
        release = {
            **release,
            "release-group": metadata.compact_group_payload(
                candidates[0],
                {
                    (row["release_group_mbid"], row["artist_mbid"]): row
                    for row in artist_rows
                },
            ),
        }
    index_release(release, cache_key)
    return True


def index_lidarr_library(payload):
    if not _index_writable():
        return
    batch = metadata.IndexRows()
    batch.harvest_local_document(payload, "lidarr-library")
    with cache_db() as connection:
        writes.clear_source(connection, SOURCE_LIDARR)
        writes.upsert_rows(connection, batch)


def index_lidarr_artists(payload):
    """Backward-compatible name for the complete compact Lidarr index update."""
    index_lidarr_library(payload)


def index_plex_library(payload, *, server_id=None, track_inventory=None):
    if not _index_writable():
        return
    batch = metadata.IndexRows()
    batch.harvest_local_document(payload, "plex-library")
    with cache_db() as connection:
        plex.write_plex_tracks(
            connection, server_id or payload.get("serverId") or "",
            payload.get("tracks", []) if track_inventory is None else track_inventory,
            replace=track_inventory is None,
        )
        writes.clear_source(connection, SOURCE_PLEX)
        writes.upsert_rows(connection, batch)


def index_plex_artists(payload):
    """Backward-compatible name for the complete compact Plex index update."""
    index_plex_library(payload)


def cache_aliases(artist, matched_name):
    """Persist a strong MusicBrainz alias resolution for later local use."""
    if not _index_writable():
        return
    batch = metadata.IndexRows()
    batch.add_artist(artist, SOURCE_ALIAS_FALLBACK)
    artist_mbid = str(artist.get("id") or "").casefold()
    name = normalize_text(matched_name)
    if name and valid_mbid(artist_mbid):
        key = (name, artist_mbid)
        batch.artist_names[key] = batch.artist_names.get(key, 0) | SOURCE_ALIAS_FALLBACK
    with cache_db() as connection:
        writes.upsert_rows(connection, batch)


def index_recording_document(payload, key):
    """Reference ISRC lookups and recording documents in the shared metadata cache."""
    if _index_writable():
        with cache_db() as connection:
            writes.add_recording_refs(connection, payload, key)


def cached_recordings_by_isrc(isrc):
    initialize()
    with cache_db() as connection:
        return matching.cached_recordings_by_isrc(connection, isrc)


def cached_recording_metadata(recording_mbid):
    initialize()
    with cache_db() as connection:
        return matching.cached_recording_metadata(connection, recording_mbid)


def cached_musicbrainz_release(release_mbid):
    initialize()
    with cache_db() as connection:
        return matching.cached_musicbrainz_release(connection, release_mbid)


def resolve_artist(name):
    """Resolve an exact normalized alias only when it identifies one MBID."""
    try:
        initialize()
        with cache_db() as connection:
            return matching.resolve_artist(connection, name)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Local artist lookup failed: %s", type(exc).__name__)
        return {"status": "miss", "mbid": ""}


def exact_track_matches(artist_mbid, title):
    normalized = normalize_text(title)
    if not normalized or not valid_mbid(artist_mbid):
        return []
    with cache_db() as connection:
        return matching.exact_track_matches(connection, artist_mbid, normalized)


def search_artist_tracks(artist_mbid, title):
    try:
        initialize()
        with cache_db() as connection:
            return matching.search_artist_tracks(connection, artist_mbid, title)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Local artist track lookup failed: %s", type(exc).__name__)
        return []


def search_release_groups(title, artist_mbid="", limit=250):
    try:
        initialize()
        with cache_db() as connection:
            return matching.search_release_groups(connection, title, artist_mbid, limit)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Local release-group lookup failed: %s", type(exc).__name__)
        return []


def discography_candidates(titles):
    try:
        initialize()
        with cache_db() as connection:
            return matching.discography_candidates(connection, titles)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Local discography lookup failed: %s", type(exc).__name__)
        return []


def artist_discography_albums(artist_mbid):
    with cache_db() as connection:
        return matching.artist_discography_albums(connection, artist_mbid)


def cached_release_groups(group_ids):
    wanted = {str(group_id).casefold() for group_id in group_ids if group_id}
    if not wanted:
        return {}
    with cache_db() as connection:
        return matching.cached_release_groups(connection, wanted)


def plex_recording_tracks(server_id, recording_mbid, *, section_ids=None):
    initialize()
    with cache_db() as connection:
        return plex.recording_tracks(connection, server_id, recording_mbid, section_ids=section_ids)


def plex_recording_mbids_by_rating_key(server_id, rating_keys):
    if not rating_keys:
        return {}
    initialize()
    with cache_db() as connection:
        return plex.recording_mbids_by_rating_key(connection, server_id, rating_keys)


def plex_tracks_by_rating_key(server_id, rating_keys, *, section_ids=None):
    if not rating_keys or (section_ids is not None and not section_ids):
        return {}
    initialize()
    with cache_db() as connection:
        return plex.tracks_by_rating_key(connection, server_id, rating_keys, section_ids=section_ids)


def plex_tracks_by_artist(server_id, artist, *, section_ids=None):
    initialize()
    with cache_db() as connection:
        return plex.tracks_by_artist(connection, server_id, artist, section_ids=section_ids)


def plex_tracks_by_title(server_id, titles_and_artists, *, section_ids=None):
    if not titles_and_artists or (section_ids is not None and not section_ids):
        return []
    initialize()
    with cache_db() as connection:
        return plex.tracks_by_title(connection, server_id, titles_and_artists, section_ids=section_ids)


def plex_recording_copy_counts(server_id, recording_mbids, *, section_ids=None):
    if not recording_mbids or (section_ids is not None and not section_ids):
        return {}
    initialize()
    with cache_db() as connection:
        return plex.recording_copy_counts(connection, server_id, recording_mbids, section_ids=section_ids)


def plex_recording_tracks_batch(server_id, recording_mbids, *, section_ids=None):
    if not recording_mbids or (section_ids is not None and not section_ids):
        return {}
    initialize()
    with cache_db() as connection:
        return plex.recording_tracks_batch(connection, server_id, recording_mbids, section_ids=section_ids)


def plex_isrc_tracks(server_id, isrc, *, section_ids=None):
    initialize()
    with cache_db() as connection:
        return plex.isrc_tracks(connection, server_id, isrc, section_ids=section_ids)


def _database_bytes():
    total = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            total += os.path.getsize(f"{CACHE_DATABASE}{suffix}")
        except OSError:
            pass
    return total


def stats():
    with cache_db() as connection:
        artist_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_artist_names"
        ).fetchone()[0]
        relation_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_relations"
        ).fetchone()[0]
        ref_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_release_group_refs"
        ).fetchone()[0]
        release_group_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_release_groups"
        ).fetchone()[0]
        release_group_artist_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_release_group_artists"
        ).fetchone()[0]
        artist_discography_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_artist_discography_groups"
        ).fetchone()[0]
        plex_track_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_plex_tracks"
        ).fetchone()[0]
        plex_isrc_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_plex_isrcs"
        ).fetchone()[0]
        release_ref_rows = connection.execute(
            "SELECT COUNT(*) FROM track_search_release_refs"
        ).fetchone()[0]
        index_bytes = None
        try:
            index_bytes = connection.execute("""
                SELECT COALESCE(SUM(pgsize), 0)
                FROM dbstat
                WHERE name LIKE 'track_search_%'
            """).fetchone()[0]
        except sqlite3.OperationalError:  # dbstat is optional in SQLite builds.
            pass
    return {
        "artistNameRows": artist_rows,
        "trackRelationRows": relation_rows,
        "releaseGroupRefRows": ref_rows,
        "releaseGroupRows": release_group_rows,
        "releaseGroupArtistRows": release_group_artist_rows,
        "artistDiscographyRows": artist_discography_rows,
        "plexTrackRows": plex_track_rows,
        "plexIsrcRows": plex_isrc_rows,
        "releaseRefRows": release_ref_rows,
        "indexRows": (
            artist_rows
            + relation_rows
            + ref_rows
            + release_group_rows
            + release_group_artist_rows
            + artist_discography_rows
            + plex_track_rows
            + plex_isrc_rows
            + release_ref_rows
        ),
        "indexBytes": index_bytes,
        "databaseBytes": _database_bytes(),
    }
