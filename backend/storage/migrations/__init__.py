"""Ordered upgrades for the durable SQLite database, independent of cache versions."""

import sqlite3
import time

from ... import room_storage
from . import v001, v002, v003, v004

# Append upgrades here. Their one-based positions are persisted in user_version.
MIGRATIONS = (v001.upgrade, v002.upgrade, v003.upgrade, v004.upgrade)


def checked_version(connection: sqlite3.Connection) -> int:
    """Reject unsupported schemas before changing any durable tables."""
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if not 0 <= version <= len(MIGRATIONS):
        raise RuntimeError(
            f"Unsupported Melodarr database version {version}. "
            f"This build supports versions 0 through {len(MIGRATIONS)}."
        )
    return version


def _enable_wal(connection: sqlite3.Connection) -> None:
    # Two processes switching a fresh database to WAL can get SQLITE_BUSY
    # immediately during lock promotion, even with a configured busy timeout.
    timeout_ms = connection.execute("PRAGMA busy_timeout").fetchone()[0]
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                raise
            time.sleep(0.025)


def migrate(connection: sqlite3.Connection) -> None:
    """Run pending schema and data changes within the caller's transaction."""
    version = checked_version(connection)
    _enable_wal(connection)
    if version == len(MIGRATIONS):
        return
    if version == 0:
        # The old Rooms parent rebuild has to toggle foreign keys outside
        # the main transaction. It has its own lock, rollback, and FK check.
        room_storage.prepare_code_migration(connection)

    # Another process may have finished the upgrade while we waited. Read
    # the version under the writer lock before doing any schema or data work.
    connection.execute("BEGIN IMMEDIATE")
    version = checked_version(connection)
    for index in range(version, len(MIGRATIONS)):
        MIGRATIONS[index](connection)
        connection.execute(f"PRAGMA user_version = {index + 1}")
