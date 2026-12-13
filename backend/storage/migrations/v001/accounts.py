"""Account, Plex, recommendation, and service settings upgrades."""

import json

from .... import storage


def create_accounts(connection):
    # AI recommendations were removed. This intentionally deletes only the
    # obsolete derived profiles; every account, request, and library table
    # remains untouched.
    connection.execute("DROP TABLE IF EXISTS listening_profiles")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
            plex_id TEXT,
            plex_username TEXT,
            plex_email TEXT,
            plex_avatar TEXT,
            listenbrainz_username TEXT,
            lastfm_username TEXT,
            lastfm_api_key TEXT,
            created_at REAL NOT NULL
        )
    """)
    user_columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
    if "listenbrainz_username" not in user_columns:
        connection.execute("ALTER TABLE users ADD COLUMN listenbrainz_username TEXT")
    if "lastfm_username" not in user_columns:
        connection.execute("ALTER TABLE users ADD COLUMN lastfm_username TEXT")
    if "lastfm_api_key" not in user_columns:
        connection.execute("ALTER TABLE users ADD COLUMN lastfm_api_key TEXT")
    for column in ("plex_id", "plex_username", "plex_email", "plex_avatar"):
        if column not in user_columns:
            connection.execute(f"ALTER TABLE users ADD COLUMN {column} TEXT")
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS users_plex_id_unique "
        "ON users(plex_id) WHERE plex_id IS NOT NULL"
    )
    plex_flow_schema = connection.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE type = 'table' AND name = 'plex_auth_flows'"
    ).fetchone()
    if plex_flow_schema and "'link'" not in (plex_flow_schema["sql"] or ""):
        # PIN authorizations last at most fifteen minutes and are safe to
        # invalidate while widening the purpose constraint on upgrade.
        connection.execute("DROP TABLE plex_auth_flows")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS plex_auth_flows (
            flow_hash TEXT PRIMARY KEY,
            pin_id INTEGER NOT NULL,
            client_identifier TEXT NOT NULL,
            purpose TEXT NOT NULL CHECK(purpose IN ('login', 'server', 'link')),
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            auth_token TEXT,
            account_json TEXT,
            resources_json TEXT,
            selection_json TEXT,
            libraries_json TEXT
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS account_invitations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_hash TEXT NOT NULL UNIQUE,
            created_by INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            used_at REAL
        )
    """)


def create_recommendations(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS recommendation_preferences (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            mode TEXT NOT NULL DEFAULT 'balanced' CHECK(mode IN ('familiar', 'balanced', 'discovery')),
            artists_json TEXT NOT NULL DEFAULT '[]',
            revision INTEGER NOT NULL DEFAULT 0
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS recommendation_feedback (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('artist', 'release-group')),
            mbid TEXT NOT NULL,
            action TEXT NOT NULL CHECK(action IN ('dismiss', 'more')),
            item_json TEXT NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY(user_id, kind, mbid)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS recommendation_exposures (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('artist', 'release-group')),
            mbid TEXT NOT NULL,
            day INTEGER NOT NULL,
            item_json TEXT NOT NULL,
            shown_at REAL NOT NULL,
            opened INTEGER NOT NULL DEFAULT 0,
            listened INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(user_id, kind, mbid, day)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS recommendation_cache (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            value TEXT NOT NULL,
            refreshed_at REAL NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS plex_listens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            server_id TEXT NOT NULL,
            history_key TEXT NOT NULL,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            artist_rating_key TEXT NOT NULL,
            album_rating_key TEXT,
            played_at REAL NOT NULL,
            UNIQUE(server_id, history_key)
        )
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS plex_listens_user_played "
        "ON plex_listens(user_id, played_at)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS plex_listens_server_played "
        "ON plex_listens(server_id, played_at)"
    )


def move_settings_to_json(connection):
    """Save the shared settings before removing any legacy credentials."""
    legacy_lastfm_api_key = ""
    legacy_lastfm_row = connection.execute(
        """
        SELECT lastfm_api_key
        FROM users
        WHERE NULLIF(TRIM(lastfm_api_key), '') IS NOT NULL
        ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, created_at, id
        LIMIT 1
        """
    ).fetchone()
    if legacy_lastfm_row:
        legacy_lastfm_api_key = str(
            legacy_lastfm_row["lastfm_api_key"] or ""
        ).strip()
    legacy_settings = {}
    has_legacy_settings = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'settings'"
    ).fetchone()
    if has_legacy_settings:
        legacy_settings = {
            row["service"]: json.loads(row["value"])
            for row in connection.execute("SELECT service, value FROM settings")
        }

    settings = storage.load_settings_file()
    settings_changed = settings is None
    if settings is None:
        settings = legacy_settings
    # Remove only the retired AI provider configuration and credentials.
    if "ai" in settings:
        del settings["ai"]
        settings_changed = True
    lastfm_config = settings.get("lastfm")
    if (
        legacy_lastfm_api_key
        and (
            not isinstance(lastfm_config, dict)
            or not str(lastfm_config.get("apiKey") or "").strip()
        )
    ):
        settings["lastfm"] = {"apiKey": legacy_lastfm_api_key}
        settings_changed = True
    if settings_changed:
        storage.write_settings_file(settings)

    # Legacy releases stored an application API key on every user. Once a
    # shared copy has safely reached settings.json, scrub those duplicates.
    if storage.get_lastfm_api_key():
        connection.execute(
            "UPDATE users SET lastfm_api_key = NULL "
            "WHERE lastfm_api_key IS NOT NULL"
        )

    # The JSON file is safely written before removing the old table, so an
    # upgrade retains existing configurations without leaving credentials in
    # the database.
    if has_legacy_settings:
        connection.execute("DROP TABLE settings")
