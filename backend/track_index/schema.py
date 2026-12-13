"""Version and schema for the disposable track search index."""

# Version 5 tracks complete artist-discography membership separately from
# opportunistic MusicBrainz search results. This lets a refreshed artist page
# replace and prune its compact index without discarding independently known
# Lidarr, Plex, or MusicBrainz-search records.
# Version 6 adds alternate track-title keys without changing canonical titles.
# Version 7 adds independently replaceable, complete artist track snapshots.
# Version 8 adds Plex track availability and references into the shared MB cache.
# Version 9 adds references into canonical ISRC/recording documents, not copies.
SCHEMA_VERSION = "9"
PLEX_TRACK_COLUMNS = {
    "ratingKey": "rating_key", "key": "plex_key", "plexGuid": "plex_guid",
    "title": "title", "trackArtist": "track_artist", "albumArtist": "album_artist",
    "albumTitle": "album_title", "durationMs": "duration_ms",
    "trackNumber": "track_number", "discNumber": "disc_number", "year": "year",
    "librarySectionId": "section_id", "librarySectionTitle": "section_title",
    "artistRatingKey": "artist_rating_key", "albumRatingKey": "album_rating_key",
    "musicbrainzTrackId": "track_mbid", "musicbrainzRecordingId": "recording_mbid",
    "musicbrainzReleaseId": "release_mbid", "musicbrainzReleaseGroupId": "release_group_mbid",
    "mappingSource": "mapping_source", "mappingConfidence": "mapping_confidence",
}


def ensure_schema(connection):
    """Create missing index tables and report the previous format version."""
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_artist_names (
            normalized_name TEXT NOT NULL,
            artist_mbid TEXT NOT NULL,
            source_mask INTEGER NOT NULL,
            PRIMARY KEY (normalized_name, artist_mbid)
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_artist_mbid
        ON track_search_artist_names (artist_mbid)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_relations (
            normalized_title TEXT NOT NULL,
            artist_mbid TEXT NOT NULL,
            recording_mbid TEXT NOT NULL,
            release_group_mbid TEXT NOT NULL,
            source_mask INTEGER NOT NULL,
            PRIMARY KEY (
                normalized_title,
                artist_mbid,
                recording_mbid,
                release_group_mbid
            )
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_artist_title
        ON track_search_relations (artist_mbid, normalized_title)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_title_keys (
            search_key TEXT NOT NULL,
            normalized_title TEXT NOT NULL,
            artist_mbid TEXT NOT NULL,
            recording_mbid TEXT NOT NULL,
            release_group_mbid TEXT NOT NULL,
            PRIMARY KEY (
                search_key, normalized_title, artist_mbid,
                recording_mbid, release_group_mbid
            )
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_title_key_artist
        ON track_search_title_keys (artist_mbid, search_key)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_artist_snapshot_tracks (
            artist_mbid TEXT NOT NULL,
            search_key TEXT NOT NULL,
            normalized_title TEXT NOT NULL,
            recording_mbid TEXT NOT NULL,
            release_group_mbid TEXT NOT NULL,
            PRIMARY KEY (artist_mbid, search_key, normalized_title,
                         recording_mbid, release_group_mbid)
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_artist_snapshot_meta (
            artist_mbid TEXT PRIMARY KEY,
            indexed_at REAL NOT NULL,
            release_count INTEGER NOT NULL,
            recording_count INTEGER NOT NULL,
            cache_keys TEXT NOT NULL
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_release_group_refs (
            release_group_mbid TEXT NOT NULL,
            cache_key TEXT NOT NULL,
            PRIMARY KEY (release_group_mbid, cache_key)
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_release_groups (
            release_group_mbid TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            normalized_title TEXT NOT NULL,
            romanized_title TEXT NOT NULL,
            normalized_romanized_title TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            normalized_artist_name TEXT NOT NULL,
            primary_type TEXT NOT NULL,
            secondary_types TEXT NOT NULL,
            first_release_date TEXT NOT NULL,
            disambiguation TEXT NOT NULL,
            source_mask INTEGER NOT NULL,
            metadata_quality INTEGER NOT NULL
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_group_title
        ON track_search_release_groups (normalized_title)
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_group_romanized
        ON track_search_release_groups (normalized_romanized_title)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_release_group_artists (
            release_group_mbid TEXT NOT NULL,
            artist_mbid TEXT NOT NULL,
            credit_name TEXT NOT NULL,
            normalized_credit_name TEXT NOT NULL,
            source_mask INTEGER NOT NULL,
            PRIMARY KEY (release_group_mbid, artist_mbid)
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_group_artist
        ON track_search_release_group_artists
            (artist_mbid, release_group_mbid)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_artist_discography_groups (
            artist_mbid TEXT NOT NULL,
            release_group_mbid TEXT NOT NULL,
            PRIMARY KEY (artist_mbid, release_group_mbid)
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_discography_group
        ON track_search_artist_discography_groups (release_group_mbid)
    """)
    row = connection.execute(
        "SELECT value FROM track_search_meta WHERE key = 'schema-version'"
    ).fetchone()
    numeric = {"duration_ms", "track_number", "disc_number", "year"}
    columns = ", ".join(
        f"{column} {'INTEGER' if column in numeric else 'TEXT'}"
        for column in PLEX_TRACK_COLUMNS.values()
    )
    connection.execute(
        f"CREATE TABLE IF NOT EXISTS track_search_plex_tracks ("
        f"server_id TEXT NOT NULL, {columns}, "
        "PRIMARY KEY (server_id, rating_key)) WITHOUT ROWID"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_track_search_plex_recording "
        "ON track_search_plex_tracks (server_id, recording_mbid)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_track_search_plex_title "
        "ON track_search_plex_tracks (server_id, title COLLATE NOCASE)"
    )
    # This index is additive. Existing Plex snapshots need no provider refresh.
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_track_search_plex_artist
        ON track_search_plex_tracks (
            server_id, COALESCE(NULLIF(track_artist, ''), album_artist) COLLATE NOCASE,
            rating_key
        ) WHERE plex_key != ''
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_plex_isrcs (
            server_id TEXT NOT NULL, rating_key TEXT NOT NULL, isrc TEXT NOT NULL,
            PRIMARY KEY (server_id, rating_key, isrc)
        ) WITHOUT ROWID
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_track_search_plex_isrc "
        "ON track_search_plex_isrcs (server_id, isrc, rating_key)"
    )
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_release_refs (
            release_mbid TEXT NOT NULL, cache_key TEXT NOT NULL,
            PRIMARY KEY (release_mbid, cache_key)
        ) WITHOUT ROWID
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS track_search_recording_refs (
            isrc TEXT NOT NULL, recording_mbid TEXT NOT NULL, cache_key TEXT NOT NULL,
            PRIMARY KEY (isrc, recording_mbid, cache_key)
        ) WITHOUT ROWID
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_track_search_recording_ref "
        "ON track_search_recording_refs (recording_mbid)"
    )
    return row["value"] if row else None
