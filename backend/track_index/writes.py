"""Transactional updates and backfills for search keys and cache references."""

import json

from ..search.identity import normalize_isrcs, valid_mbid
from . import metadata, plex


def _insert_title_keys(connection, rows):
    connection.executemany(
        """
        INSERT OR IGNORE INTO track_search_title_keys
            (search_key, normalized_title, artist_mbid,
             recording_mbid, release_group_mbid)
        VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )


def backfill_title_keys(connection):
    rows = connection.execute(
        "SELECT normalized_title, artist_mbid, recording_mbid, "
        "release_group_mbid FROM track_search_relations"
    ).fetchall()
    _insert_title_keys(connection, (
        (search_key, *row)
        for row in rows
        for search_key in metadata.title_keys(row["normalized_title"])
    ))


def upsert_rows(connection, batch: metadata.IndexRows):
    connection.executemany(
        """
        INSERT INTO track_search_artist_names
            (normalized_name, artist_mbid, source_mask)
        VALUES (?, ?, ?)
        ON CONFLICT(normalized_name, artist_mbid) DO UPDATE SET
            source_mask = source_mask | excluded.source_mask
        """,
        ((name, mbid, source) for (name, mbid), source in batch.artist_names.items()),
    )
    connection.executemany(
        """
        INSERT INTO track_search_relations
            (normalized_title, artist_mbid, recording_mbid,
             release_group_mbid, source_mask)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(
            normalized_title, artist_mbid, recording_mbid, release_group_mbid
        ) DO UPDATE SET source_mask = source_mask | excluded.source_mask
        """,
        (
            (*key, source)
            for key, source in batch.relations.items()
        ),
    )
    connection.executemany(
        """
        INSERT OR IGNORE INTO track_search_release_group_refs
            (release_group_mbid, cache_key)
        VALUES (?, ?)
        """,
        batch.group_refs,
    )
    _insert_title_keys(connection, (
        (search_key, *key)
        for key in batch.relations
        for search_key in metadata.title_keys(key[0])
    ))
    _insert_title_keys(connection, batch.alternate_title_keys)
    connection.executemany(
        """
        INSERT INTO track_search_release_groups
            (release_group_mbid, title, normalized_title, romanized_title,
             normalized_romanized_title, artist_name, normalized_artist_name,
             primary_type, secondary_types, first_release_date,
             disambiguation, source_mask, metadata_quality)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(release_group_mbid) DO UPDATE SET
            title = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.title != '' THEN excluded.title ELSE title END,
            normalized_title = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.normalized_title != ''
                THEN excluded.normalized_title ELSE normalized_title END,
            romanized_title = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.romanized_title != ''
                THEN excluded.romanized_title ELSE romanized_title END,
            normalized_romanized_title = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.normalized_romanized_title != ''
                THEN excluded.normalized_romanized_title
                ELSE normalized_romanized_title END,
            artist_name = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.artist_name != ''
                THEN excluded.artist_name ELSE artist_name END,
            normalized_artist_name = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.normalized_artist_name != ''
                THEN excluded.normalized_artist_name ELSE normalized_artist_name END,
            primary_type = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.primary_type != ''
                THEN excluded.primary_type ELSE primary_type END,
            secondary_types = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.secondary_types != '[]'
                THEN excluded.secondary_types ELSE secondary_types END,
            first_release_date = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.first_release_date != ''
                THEN excluded.first_release_date ELSE first_release_date END,
            disambiguation = CASE
                WHEN excluded.metadata_quality >= metadata_quality
                     AND excluded.disambiguation != ''
                THEN excluded.disambiguation ELSE disambiguation END,
            source_mask = source_mask | excluded.source_mask,
            metadata_quality = MAX(metadata_quality, excluded.metadata_quality)
        """,
        (
            (
                row["release_group_mbid"],
                row["title"],
                row["normalized_title"],
                row["romanized_title"],
                row["normalized_romanized_title"],
                row["artist_name"],
                row["normalized_artist_name"],
                row["primary_type"],
                row["secondary_types"],
                row["first_release_date"],
                row["disambiguation"],
                row["source_mask"],
                row["metadata_quality"],
            )
            for row in batch.groups.values()
        ),
    )
    connection.executemany(
        """
        INSERT INTO track_search_release_group_artists
            (release_group_mbid, artist_mbid, credit_name,
             normalized_credit_name, source_mask)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(release_group_mbid, artist_mbid) DO UPDATE SET
            credit_name = CASE
                WHEN excluded.source_mask & 17 != 0
                     AND excluded.credit_name != '' THEN excluded.credit_name
                WHEN source_mask & 17 = 0 AND excluded.credit_name != ''
                THEN excluded.credit_name ELSE credit_name END,
            normalized_credit_name = CASE
                WHEN excluded.source_mask & 17 != 0
                     AND excluded.normalized_credit_name != ''
                THEN excluded.normalized_credit_name
                WHEN source_mask & 17 = 0
                     AND excluded.normalized_credit_name != ''
                THEN excluded.normalized_credit_name ELSE normalized_credit_name END,
            source_mask = source_mask | excluded.source_mask
        """,
        (
            (
                group_mbid,
                artist_mbid,
                row["credit_name"],
                row["normalized_credit_name"],
                row["source_mask"],
            )
            for (group_mbid, artist_mbid), row
            in batch.group_artists.items()
        ),
    )


def clear_source(connection, source_mask):
    for table in (
        "track_search_artist_names",
        "track_search_release_groups",
        "track_search_release_group_artists",
    ):
        connection.execute(
            f"UPDATE {table} SET source_mask = source_mask & ? "
            "WHERE source_mask & ? != 0",
            (~source_mask, source_mask),
        )
        connection.execute(f"DELETE FROM {table} WHERE source_mask = 0")


def add_release_ref(connection, release, cache_key):
    if isinstance(release, dict) and valid_mbid(release.get("id")) and "media" in release:
        connection.execute(
            "INSERT OR IGNORE INTO track_search_release_refs VALUES (?, ?)",
            (release["id"].casefold(), cache_key),
        )


def add_recording_refs(connection, payload, key):
    for recording in metadata.recording_entities(payload):
        codes = normalize_isrcs(recording.get("isrcs") or [payload.get("isrc")]) or [""]
        connection.executemany(
            "INSERT OR IGNORE INTO track_search_recording_refs VALUES (?, ?, ?)",
            ((code, recording["id"].casefold(), key) for code in codes),
        )


def backfill_plex_tracks_and_release_refs(connection):
    """Additive v8 migration: preserve all existing search and snapshot rows."""
    rows = connection.execute(
        "SELECT cache_key, value FROM api_cache WHERE "
        "cache_key LIKE 'musicbrainz-metadata:%' OR cache_key LIKE 'musicbrainz-search:%' OR cache_key LIKE 'plex-library:%'"
    )
    for row in rows:
        try:
            payload = json.loads(row["value"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if row["cache_key"].startswith(("musicbrainz-metadata:", "musicbrainz-search:")):
            add_release_ref(connection, payload, row["cache_key"])
            add_recording_refs(connection, payload, row["cache_key"])
        elif payload.get("serverId"):
            plex.write_plex_tracks(connection, payload["serverId"], payload.get("tracks", []), replace=True)
