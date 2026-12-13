"""Anime artist, catalog job, and song mapping upgrades."""

import json


def _migrate_anime_song_mapping_schema(connection):
    """Upgrade pre-release registry tables without losing local corrections."""
    parent = connection.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE type = 'table' AND name = 'anime_song_mappings'"
    ).fetchone()
    if parent is None:
        return
    target = connection.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name = 'anime_song_mapping_targets'"
    ).fetchone()
    target_columns = {
        row["name"]
        for row in connection.execute(
            "PRAGMA table_info(anime_song_mapping_targets)"
        )
    } if target else set()
    if "'rejected'" in (parent["sql"] or "") and (
        not target or "mapping_scope" in target_columns
    ):
        return

    connection.execute("DROP INDEX IF EXISTS anime_song_mapping_one_preferred")
    connection.execute("""
        CREATE TABLE anime_song_mappings_v2 (
            song_id INTEGER PRIMARY KEY CHECK(song_id > 0),
            title_snapshot TEXT NOT NULL,
            artists_json TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('proposed', 'confirmed', 'rejected')),
            provenance TEXT NOT NULL,
            mapping_scope TEXT NOT NULL,
            schema_version INTEGER NOT NULL CHECK(schema_version > 0),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    connection.execute(
        "INSERT INTO anime_song_mappings_v2 "
        "(song_id, title_snapshot, artists_json, status, provenance, "
        "mapping_scope, schema_version, created_at, updated_at) "
        "SELECT song_id, title_snapshot, artists_json, status, provenance, "
        "mapping_scope, schema_version, created_at, updated_at "
        "FROM anime_song_mappings"
    )
    connection.execute("""
        CREATE TABLE anime_song_mapping_targets_v2 (
            song_id INTEGER NOT NULL
                REFERENCES anime_song_mappings_v2(song_id) ON DELETE CASCADE,
            release_group_mbid TEXT NOT NULL,
            recording_mbids_json TEXT NOT NULL DEFAULT '[]',
            artist_mbids_json TEXT NOT NULL DEFAULT '[]',
            release_group_title TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            primary_type TEXT NOT NULL,
            first_release_date TEXT NOT NULL,
            mapping_scope TEXT NOT NULL,
            is_preferred INTEGER NOT NULL DEFAULT 0
                CHECK(is_preferred IN (0, 1)),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY(song_id, release_group_mbid)
        )
    """)
    if target:
        target_scope = (
            "COALESCE(target.mapping_scope, parent.mapping_scope, 'unknown')"
            if "mapping_scope" in target_columns
            else "COALESCE(parent.mapping_scope, 'unknown')"
        )
        connection.execute(
            "INSERT INTO anime_song_mapping_targets_v2 "
            "(song_id, release_group_mbid, recording_mbids_json, "
            "artist_mbids_json, release_group_title, artist_name, "
            "primary_type, first_release_date, mapping_scope, is_preferred, "
            "created_at, updated_at) "
            "SELECT target.song_id, target.release_group_mbid, "
            "target.recording_mbids_json, target.artist_mbids_json, "
            "target.release_group_title, target.artist_name, "
            f"target.primary_type, target.first_release_date, {target_scope}, "
            "target.is_preferred, target.created_at, target.updated_at "
            "FROM anime_song_mapping_targets AS target "
            "JOIN anime_song_mappings AS parent "
            "ON parent.song_id = target.song_id"
        )
        connection.execute("DROP TABLE anime_song_mapping_targets")
    connection.execute("DROP TABLE anime_song_mappings")
    connection.execute(
        "ALTER TABLE anime_song_mappings_v2 RENAME TO anime_song_mappings"
    )
    connection.execute(
        "ALTER TABLE anime_song_mapping_targets_v2 "
        "RENAME TO anime_song_mapping_targets"
    )


def create_jobs(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS anime_automatic_matches (
        mapping_key TEXT PRIMARY KEY, payload TEXT NOT NULL,
        retry_at REAL, updated_at REAL NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS anime_recording_catalogs (
        artist_mbid TEXT PRIMARY KEY, recordings_json TEXT NOT NULL DEFAULT '{}',
        next_offset INTEGER NOT NULL DEFAULT 0, complete INTEGER NOT NULL DEFAULT 0,
        generation REAL NOT NULL, updated_at REAL NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS anime_artist_refresh_jobs (
        artist_id INTEGER PRIMARY KEY, artist_mbid TEXT NOT NULL, slug TEXT NOT NULL,
        due_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
        snapshot TEXT, updated_at REAL, failures INTEGER NOT NULL DEFAULT 0)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS anime_performance_jobs (
        anime_slug TEXT NOT NULL, theme_id INTEGER NOT NULL, song_id INTEGER NOT NULL,
        due_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
        failures INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(anime_slug, theme_id))""")

    # Retry negatives produced by the removed hard catalog cap. Reviewed
    # mappings and successful automatic evidence are not touched.
    for row in connection.execute(
        "SELECT mapping_key, payload FROM anime_automatic_matches "
        "WHERE payload LIKE '%artist-recording-browse-limit%'"
    ).fetchall():
        result = json.loads(row["payload"])
        if result.get("state") != "unmatched" or result.get("reason") != "artist-recording-browse-limit":
            continue
        song_id = str(result.get("sourceSongId") or "")
        if song_id.isdigit():
            connection.execute("UPDATE anime_performance_jobs SET due_at=0 WHERE song_id=?", (int(song_id),))
        connection.execute("DELETE FROM anime_automatic_matches WHERE mapping_key=?", (row["mapping_key"],))


def create_mappings(connection):
    _migrate_anime_song_mapping_schema(connection)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS anime_song_mappings (
            song_id INTEGER PRIMARY KEY CHECK(song_id > 0),
            title_snapshot TEXT NOT NULL,
            artists_json TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('proposed', 'confirmed', 'rejected')),
            provenance TEXT NOT NULL,
            mapping_scope TEXT NOT NULL,
            schema_version INTEGER NOT NULL CHECK(schema_version > 0),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS anime_song_mapping_targets (
            song_id INTEGER NOT NULL
                REFERENCES anime_song_mappings(song_id) ON DELETE CASCADE,
            release_group_mbid TEXT NOT NULL,
            recording_mbids_json TEXT NOT NULL DEFAULT '[]',
            artist_mbids_json TEXT NOT NULL DEFAULT '[]',
            release_group_title TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            primary_type TEXT NOT NULL,
            first_release_date TEXT NOT NULL,
            mapping_scope TEXT NOT NULL,
            is_preferred INTEGER NOT NULL DEFAULT 0
                CHECK(is_preferred IN (0, 1)),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY(song_id, release_group_mbid)
        )
    """)
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "anime_song_mapping_one_preferred "
        "ON anime_song_mapping_targets(song_id) WHERE is_preferred = 1"
    )
    connection.execute("""
        CREATE TABLE IF NOT EXISTS anime_mapping_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submitter_user_id INTEGER NOT NULL
                REFERENCES users(id) ON DELETE CASCADE,
            anime_slug TEXT NOT NULL,
            anime_name TEXT NOT NULL,
            theme_id INTEGER NOT NULL CHECK(theme_id > 0),
            theme_label TEXT NOT NULL,
            song_id INTEGER NOT NULL CHECK(song_id > 0),
            song_title TEXT NOT NULL,
            artists_json TEXT NOT NULL,
            target_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'approved', 'rejected')),
            reviewed_by_user_id INTEGER
                REFERENCES users(id) ON DELETE SET NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            reviewed_at REAL
        )
    """)
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "anime_mapping_proposal_one_pending_per_theme "
        "ON anime_mapping_proposals"
        "(submitter_user_id, anime_slug, theme_id) "
        "WHERE status = 'pending'"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS anime_mapping_proposals_review_queue "
        "ON anime_mapping_proposals(status, updated_at DESC)"
    )
    connection.execute("""
        CREATE TABLE IF NOT EXISTS anime_theme_release_group_links (
            anime_slug TEXT NOT NULL,
            anime_id INTEGER,
            anime_name TEXT NOT NULL,
            anime_series_json TEXT NOT NULL DEFAULT '[]',
            theme_id INTEGER NOT NULL CHECK(theme_id > 0),
            theme_label TEXT NOT NULL,
            theme_type TEXT NOT NULL,
            sequence INTEGER,
            song_id INTEGER CHECK(song_id IS NULL OR song_id > 0),
            song_title TEXT NOT NULL,
            release_group_mbid TEXT NOT NULL,
            recording_mbids_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY(anime_slug, theme_id, release_group_mbid)
        )
    """)
    theme_link_columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(anime_theme_release_group_links)")
    }
    if "anime_id" not in theme_link_columns:
        connection.execute(
            "ALTER TABLE anime_theme_release_group_links ADD COLUMN anime_id INTEGER"
        )
    if "anime_series_json" not in theme_link_columns:
        connection.execute(
            "ALTER TABLE anime_theme_release_group_links ADD COLUMN "
            "anime_series_json TEXT NOT NULL DEFAULT '[]'"
        )
    if "recording_mbids_json" not in theme_link_columns:
        connection.execute(
            "ALTER TABLE anime_theme_release_group_links ADD COLUMN "
            "recording_mbids_json TEXT NOT NULL DEFAULT '[]'"
        )
    if "is_preferred" not in theme_link_columns:
        connection.execute("ALTER TABLE anime_theme_release_group_links "
                           "ADD COLUMN is_preferred INTEGER NOT NULL DEFAULT 0")
    if "release_group_title" not in theme_link_columns:
        connection.execute(
            "ALTER TABLE anime_theme_release_group_links ADD COLUMN "
            "release_group_title TEXT NOT NULL DEFAULT ''"
        )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS anime_theme_links_release_group "
        "ON anime_theme_release_group_links"
        "(release_group_mbid, anime_name, theme_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS anime_theme_links_theme "
        "ON anime_theme_release_group_links(anime_slug, theme_id)"
    )
    connection.execute("""
        CREATE TABLE IF NOT EXISTS anime_artist_links (
            anime_slug TEXT NOT NULL,
            theme_id INTEGER NOT NULL,
            artist_mbid TEXT NOT NULL,
            animethemes_artist_id INTEGER NOT NULL,
            artist_slug TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            credited_as TEXT NOT NULL,
            verified INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(anime_slug, theme_id, artist_mbid, animethemes_artist_id)
        )
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS anime_artist_links_mbid "
        "ON anime_artist_links(artist_mbid)"
    )
