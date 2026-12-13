"""Request history, acquisition, and shared Lidarr queue upgrades."""


def _create_pending_lidarr_searches_table(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS pending_lidarr_searches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mbid TEXT NOT NULL UNIQUE,
            album_id INTEGER NOT NULL,
            artist_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            refresh_type TEXT NOT NULL DEFAULT 'album'
                CHECK(refresh_type IN ('artist', 'album')),
            refresh_command_id INTEGER,
            search_command_id INTEGER,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            last_error TEXT,
            created_at REAL NOT NULL
        )
    """)


def _migrate_requester_sources(connection, table, identity, reference, *, timestamp=False):
    """Upgrade user-only associations while preserving their FKs/timestamps.

    Names are internal schema constants. User associations retain their composite
    PK. A partial unique index makes the NULL-user automation origin idempotent.
    """
    columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
    legacy = None
    if columns and "source" not in columns:
        legacy = f"{table}_user_legacy"
        connection.execute(f"ALTER TABLE {table} RENAME TO {legacy}")
    connection.execute(
        f"CREATE TABLE IF NOT EXISTS {table} ("
        f"{identity} {'TEXT' if timestamp else 'INTEGER'} NOT NULL REFERENCES {reference} ON DELETE CASCADE, "
        "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, "
        + ("requested_at REAL NOT NULL, " if timestamp else "")
        + "source TEXT NOT NULL DEFAULT 'user' "
        "CHECK ((source = 'user' AND user_id IS NOT NULL) OR (source = 'automation' AND user_id IS NULL)), "
        f"PRIMARY KEY({identity}, user_id))"
    )
    if legacy:
        copied = f"{identity}, user_id" + (", requested_at" if timestamp else "")
        parent, parent_key = reference.rstrip(")").split("(")
        connection.execute(
            f"INSERT INTO {table} ({copied}) SELECT {copied} FROM {legacy} "
            "WHERE user_id IN (SELECT id FROM users) "
            f"AND {identity} IN (SELECT {parent_key} FROM {parent})"
        )
        connection.execute(f"DROP TABLE {legacy}")
    connection.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_automation "
        f"ON {table}({identity}) WHERE source = 'automation'"
    )


def _migrate_pending_lidarr_searches(connection):
    """Separate shared queue work from the users who requested it."""
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name = 'pending_lidarr_searches'"
    ).fetchone()
    legacy_table = None
    if exists:
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(pending_lidarr_searches)"
            )
        }
        if "refresh_type" not in columns:
            connection.execute(
                "ALTER TABLE pending_lidarr_searches ADD COLUMN "
                "refresh_type TEXT NOT NULL DEFAULT 'album'"
            )
            columns.add("refresh_type")
        if "user_id" in columns:
            legacy_table = "pending_lidarr_searches_legacy"
            connection.execute(
                "ALTER TABLE pending_lidarr_searches "
                f"RENAME TO {legacy_table}"
            )
            _create_pending_lidarr_searches_table(connection)
            connection.execute(
                "INSERT INTO pending_lidarr_searches "
                "(id, mbid, album_id, artist_id, name, refresh_type, "
                "refresh_command_id, search_command_id, attempts, "
                "next_attempt_at, last_error, created_at) "
                "SELECT id, mbid, album_id, artist_id, name, refresh_type, "
                "refresh_command_id, search_command_id, attempts, "
                f"next_attempt_at, last_error, created_at FROM {legacy_table}"
            )
    else:
        _create_pending_lidarr_searches_table(connection)

    _migrate_requester_sources(
        connection, "pending_lidarr_search_requesters", "job_id", "pending_lidarr_searches(id)",
    )
    if legacy_table:
        connection.execute(
            "INSERT OR IGNORE INTO pending_lidarr_search_requesters "
            "(job_id, user_id) "
            f"SELECT legacy.id, legacy.user_id FROM {legacy_table} AS legacy "
            "JOIN users ON users.id = legacy.user_id"
        )
    # Older releases retained every requester's private history even though the
    # queue row named only its first requester. Recover all of those associations.
    connection.execute(
        "INSERT OR IGNORE INTO pending_lidarr_search_requesters "
        "(job_id, user_id) "
        "SELECT jobs.id, history.user_id "
        "FROM pending_lidarr_searches AS jobs "
        "JOIN request_history AS history "
        "ON history.kind = 'release-group' AND history.mbid = jobs.mbid "
        "JOIN users ON users.id = history.user_id"
    )
    connection.execute(
        "DELETE FROM pending_lidarr_searches "
        "WHERE NOT EXISTS ("
        "SELECT 1 FROM pending_lidarr_search_requesters AS requesters "
        "WHERE requesters.job_id = pending_lidarr_searches.id)"
    )
    if legacy_table:
        connection.execute(f"DROP TABLE {legacy_table}")


def create_history(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS request_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('artist', 'release-group')),
            mbid TEXT NOT NULL,
            name TEXT NOT NULL,
            artist_name TEXT,
            release_type TEXT,
            release_date TEXT,
            anime_slug TEXT,
            anime_name TEXT,
            theme_id INTEGER,
            theme_label TEXT,
            song_id INTEGER,
            song_title TEXT,
            created_at REAL NOT NULL
        )
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS request_history_user_recent "
        "ON request_history(user_id, created_at DESC, id DESC)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS request_history_recent "
        "ON request_history(created_at DESC, id DESC)"
    )
    connection.execute("""
        CREATE TABLE IF NOT EXISTS automation_request_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL CHECK(source = 'automation'),
            user_id INTEGER CHECK(user_id IS NULL),
            kind TEXT NOT NULL CHECK(kind IN ('artist', 'release-group')),
            mbid TEXT NOT NULL,
            name TEXT NOT NULL,
            artist_name TEXT,
            release_type TEXT,
            release_date TEXT,
            created_at REAL NOT NULL,
            UNIQUE(kind, mbid)
        )
    """)
    request_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(request_history)")
    }
    request_optional_columns = {
        "use_for_recommendations": "INTEGER NOT NULL DEFAULT 1 CHECK(use_for_recommendations IN (0, 1))",
        "artist_name": "TEXT",
        "release_type": "TEXT",
        "release_date": "TEXT",
        "anime_slug": "TEXT",
        "anime_name": "TEXT",
        "theme_id": "INTEGER",
        "theme_label": "TEXT",
        "song_id": "INTEGER",
        "song_title": "TEXT",
    }
    for column, column_type in request_optional_columns.items():
        if column not in request_columns:
            connection.execute(
                f"ALTER TABLE request_history ADD COLUMN {column} {column_type}"
            )


def create_acquisitions(connection):
    _migrate_pending_lidarr_searches(connection)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS recording_acquisitions (
            recording_mbid TEXT NOT NULL PRIMARY KEY,
            release_group_mbid TEXT NOT NULL,
            recording_title TEXT NOT NULL DEFAULT '',
            target_title TEXT NOT NULL DEFAULT '',
            artist_name TEXT NOT NULL DEFAULT '',
            primary_type TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS recording_acquisitions_release_group "
        "ON recording_acquisitions(release_group_mbid)"
    )
    _migrate_requester_sources(
        connection, "recording_acquisition_requesters", "recording_mbid",
        "recording_acquisitions(recording_mbid)", timestamp=True,
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS recording_acquisition_requesters_user "
        "ON recording_acquisition_requesters(user_id, recording_mbid)"
    )
    # Release-group requests always use RefreshAlbum. Convert work queued
    # by versions that conditionally selected RefreshArtist as well.
    connection.execute(
        "UPDATE pending_lidarr_searches SET refresh_type = 'album' "
        "WHERE refresh_type != 'album'"
    )
