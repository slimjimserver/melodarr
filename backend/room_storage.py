"""Additive, idempotent Rooms migration used by the existing init_db runner."""

import re


def prepare_code_migration(connection):
    """Relax legacy code uniqueness before init_db opens a write transaction.

    Rebuild the parent without renaming it first: child foreign keys keep their
    original target. Foreign keys are disabled only for this atomic rebuild,
    checked before commit, and restored even when the migration fails.
    """
    if connection.in_transaction:
        raise RuntimeError("Room code migration must precede the startup transaction.")
    connection.execute("PRAGMA foreign_keys=OFF")
    try:
        connection.execute("BEGIN IMMEDIATE")
        # Inspect the schema only after obtaining the lock. A second process
        # starting concurrently must see the first process's rebuilt parent.
        _rebuild_legacy_codes(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys=ON")


def _rebuild_legacy_codes(connection):
    schema = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='rooms'"
    ).fetchone()
    if not schema or not re.search(
        r"code\s+TEXT\s+NOT\s+NULL\s+UNIQUE", schema[0], re.IGNORECASE
    ):
        return
    dependent_sql = [
        row[0]
        for row in connection.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name='rooms' "
            "AND type IN ('index','trigger') AND sql IS NOT NULL"
        )
    ]
    replacement = re.sub(
        r"code\s+TEXT\s+NOT\s+NULL\s+UNIQUE",
        "code TEXT NOT NULL",
        schema[0],
        flags=re.IGNORECASE,
    )
    replacement = re.sub(
        r"CREATE TABLE(?: IF NOT EXISTS)?\s+[\"`\[]?rooms[\"`\]]?",
        "CREATE TABLE rooms_code_migration",
        replacement,
        count=1,
        flags=re.IGNORECASE,
    )
    connection.execute(replacement)
    connection.execute("INSERT INTO rooms_code_migration SELECT * FROM rooms")
    connection.execute("DROP TABLE rooms")
    connection.execute("ALTER TABLE rooms_code_migration RENAME TO rooms")
    for statement in dependent_sql:
        connection.execute(statement)
    connection.execute(
        "CREATE UNIQUE INDEX rooms_active_code ON rooms(code) WHERE status='active'"
    )
    # This transaction only rebuilds the Rooms parent. The baseline upgrade
    # removes known unrelated orphans before checking the entire database.
    for child, _, parent, _ in connection.execute("PRAGMA foreign_key_check"):
        if child.lower() == "rooms" or parent.lower() == "rooms":
            raise RuntimeError("Room code migration failed its foreign key check.")


def migrate(connection):
    statements = (
        """CREATE TABLE IF NOT EXISTS rooms (
            id TEXT PRIMARY KEY, code TEXT NOT NULL,
            host_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            status TEXT NOT NULL CHECK(status IN ('active','closed')),
            created_at REAL NOT NULL, closed_at REAL,
            server_id TEXT NOT NULL, client_id TEXT NOT NULL, session_key TEXT NOT NULL,
            queue_id TEXT NOT NULL, current_item_id TEXT NOT NULL,
            next_item_id TEXT NOT NULL DEFAULT '', up_next TEXT NOT NULL DEFAULT '{}',
            handoff_item_id TEXT NOT NULL, trim_ids TEXT NOT NULL DEFAULT '[]',
            now_playing TEXT NOT NULL DEFAULT '{}', handoff TEXT NOT NULL DEFAULT '{}',
            playback_state TEXT NOT NULL DEFAULT 'playing',
            warning INTEGER NOT NULL DEFAULT 0, sync_error TEXT,
            dirty INTEGER NOT NULL DEFAULT 1, write_pending INTEGER NOT NULL DEFAULT 0,
            write_intent TEXT NOT NULL DEFAULT '{}',
            version INTEGER NOT NULL DEFAULT 1)""",
        "CREATE UNIQUE INDEX IF NOT EXISTS rooms_active_host ON rooms(host_user_id) WHERE status='active'",
        "CREATE UNIQUE INDEX IF NOT EXISTS rooms_active_queue ON rooms(server_id,queue_id) WHERE status='active'",
        """CREATE TABLE IF NOT EXISTS room_guests (
            id TEXT PRIMARY KEY, room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL UNIQUE, csrf_token TEXT NOT NULL, name TEXT NOT NULL,
            created_at REAL NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS room_guests_room ON room_guests(room_id)",
        """CREATE TABLE IF NOT EXISTS room_choices (
            id TEXT PRIMARY KEY, room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            recording_mbid TEXT NOT NULL, title TEXT NOT NULL, artist TEXT NOT NULL,
            release_group_mbid TEXT, expires_at REAL NOT NULL, plex_choice_rating_key TEXT)""",
        "CREATE INDEX IF NOT EXISTS room_choices_room ON room_choices(room_id,expires_at)",
        """CREATE TABLE IF NOT EXISTS room_entries (
            id TEXT PRIMARY KEY, room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            position INTEGER NOT NULL, recording_mbid TEXT,
            title TEXT NOT NULL, artist TEXT NOT NULL, album TEXT NOT NULL DEFAULT '', release_group_mbid TEXT,
            requester TEXT, guest_id TEXT REFERENCES room_guests(id),
            created_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'requested',
            playback TEXT NOT NULL DEFAULT 'upcoming' CHECK(playback IN ('upcoming','playing','played')),
            rating_key TEXT, queue_item_id TEXT, add_before TEXT,
            removed INTEGER NOT NULL DEFAULT 0, error TEXT, deferred_until TEXT,
            plex_choice_rating_key TEXT)""",
        "CREATE INDEX IF NOT EXISTS room_entries_order ON room_entries(room_id,position)",
        """CREATE TABLE IF NOT EXISTS room_rate_limits (
            identity TEXT NOT NULL, action TEXT NOT NULL, window INTEGER NOT NULL,
            count INTEGER NOT NULL, PRIMARY KEY(identity,action,window))""",
        "CREATE INDEX IF NOT EXISTS rooms_closed_retention ON rooms(closed_at,id) WHERE status='closed'",
        "CREATE INDEX IF NOT EXISTS room_choices_expiration ON room_choices(expires_at,id)",
        "CREATE INDEX IF NOT EXISTS room_rate_limits_window ON room_rate_limits(window)",
        "CREATE UNIQUE INDEX IF NOT EXISTS rooms_active_code ON rooms(code) WHERE status='active'",
    )
    for statement in statements:
        connection.execute(statement)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(rooms)")}
    for name in ("invite_nonce", "invite_hash"):
        if name not in columns:
            connection.execute(f"ALTER TABLE rooms ADD COLUMN {name} TEXT")
    for name, default in (("next_item_id", "''"), ("up_next", "'{}'")):
        if name not in columns:
            connection.execute(
                f"ALTER TABLE rooms ADD COLUMN {name} TEXT NOT NULL DEFAULT {default}"
            )
    if "write_pending" not in columns:
        connection.execute(
            "ALTER TABLE rooms ADD COLUMN write_pending INTEGER NOT NULL DEFAULT 0"
        )
        # Old dirty Rooms with entries may contain interrupted host edits. Keep
        # that saved intent separate from ordinary observation errors henceforth.
        connection.execute(
            "UPDATE rooms SET write_pending=1 WHERE dirty=1 AND EXISTS "
            "(SELECT 1 FROM room_entries WHERE room_id=rooms.id)"
        )
    if "write_intent" not in columns:
        connection.execute(
            "ALTER TABLE rooms ADD COLUMN write_intent TEXT NOT NULL DEFAULT '{}'"
        )
    for name in ("device_name", "device_product", "device_platform"):
        if name not in columns:
            connection.execute(
                f"ALTER TABLE rooms ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
            )
    entry_columns = {
        row[1]: row for row in connection.execute("PRAGMA table_info(room_entries)")
    }
    if entry_columns["recording_mbid"][3] or entry_columns["requester"][3]:
        # SQLite cannot relax NOT NULL with ALTER COLUMN. Rebuild only this
        # child table inside init_db's transaction, preserving every saved ID,
        # acquisition, tombstone, and append journal. No table references it.
        connection.execute("SAVEPOINT room_entries_materialized")
        try:
            connection.execute("ALTER TABLE room_entries RENAME TO room_entries_legacy")
            connection.execute(statements[7])
            names = ",".join(entry_columns)
            connection.execute(
                f"INSERT INTO room_entries ({names}) SELECT {names} FROM room_entries_legacy"
            )
            connection.execute("DROP TABLE room_entries_legacy")
            connection.execute(statements[8])
        except Exception:
            connection.execute("ROLLBACK TO room_entries_materialized")
            raise
        finally:
            connection.execute("RELEASE room_entries_materialized")
    elif "album" not in entry_columns:
        connection.execute(
            "ALTER TABLE room_entries ADD COLUMN album TEXT NOT NULL DEFAULT ''"
        )
    if "deferred_until" not in entry_columns and not (
        entry_columns["recording_mbid"][3] or entry_columns["requester"][3]
    ):
        connection.execute("ALTER TABLE room_entries ADD COLUMN deferred_until TEXT")
    for table in ("room_choices", "room_entries"):
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if "plex_choice_rating_key" not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN plex_choice_rating_key TEXT")
