"""Durable SQLite startup, upgrade ordering, and recovery."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from tests._test_environment import TEST_ROOT

# isort: split

from backend import api_cache, application, storage
from backend.storage import migrations


class StorageMigrationTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=TEST_ROOT)))
        self.enterContext(patch.object(storage, "DATABASE", str(directory / "app.db")))
        self.enterContext(patch.object(storage, "SETTINGS_FILE", str(directory / "settings.json")))

    def version(self):
        with storage.db() as connection:
            return connection.execute("PRAGMA user_version").fetchone()[0]

    def test_invalid_database_closes_connection_even_when_setup_fails(self):
        Path(storage.DATABASE).write_bytes(b"invalid SQLite header" * 32)
        for open_database in (storage.db, api_cache.cache_db):
            with self.subTest(database=open_database.__name__), closing(
                sqlite3.connect(storage.DATABASE)
            ) as connection:
                with (
                    patch.object(sqlite3, "connect", return_value=connection),
                    self.assertRaisesRegex(sqlite3.DatabaseError, "not a database"),
                    open_database(),
                ):
                    self.fail("Invalid database reached the caller")
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")

    def test_interrupted_settings_write_removes_partial_copy_and_preserves_original(self):
        path = Path(storage.SETTINGS_FILE)
        original = {"plex": {"token": "existing"}}
        storage.write_settings_file(original)
        snapshot = path.read_bytes()

        def disk_full(settings, file, **kwargs):
            file.write(settings["plex"]["token"])
            raise OSError("disk full")

        with (
            patch.object(storage.json, "dump", side_effect=disk_full),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            storage.save_service("plex", {"token": "replacement"})
        self.assertEqual(path.read_bytes(), snapshot)
        self.assertEqual(storage.load_settings_file(), original)
        self.assertEqual(list(path.parent.iterdir()), [path])
        storage.save_service("plex", {"token": "replacement"})
        self.assertEqual(storage.get_service("plex"), {"token": "replacement"})

    def test_settings_replacement_after_read_invalidates_cached_credentials(self):
        path = Path(storage.SETTINGS_FILE)
        path.write_text('{"plex":{"token":"old"}}', encoding="utf-8")
        updated = path.with_suffix(".new")
        updated.write_text('{"plex":{"token":"new"}}', encoding="utf-8")

        @contextmanager
        def replace_after_read(*args, **kwargs):
            with open(*args, **kwargs) as source:
                yield source
            updated.replace(path)

        with patch.object(storage, "open", replace_after_read, create=True):
            self.assertEqual(storage.get_service("plex"), {"token": "old"})
        self.assertEqual(storage.get_service("plex"), {"token": "new"})

    def test_external_settings_replacement_during_save_takes_precedence(self):
        updated = Path(storage.SETTINGS_FILE).with_suffix(".new")
        updated.write_text('{"plex":{"token":"new"}}', encoding="utf-8")
        replace = storage.os.replace

        def replace_twice(source, target):
            replace(source, target)
            replace(updated, target)

        with patch.object(storage.os, "replace", side_effect=replace_twice):
            storage.save_service("plex", {"token": "old"})
        self.assertEqual(storage.get_service("plex"), {"token": "new"})

    def test_legacy_room_upgrade_allows_cleanup_of_unrelated_orphans(self):
        storage.init_db()
        with storage.db() as connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("PRAGMA user_version=0")
            schema = connection.execute(
                "SELECT sql FROM sqlite_master WHERE name='rooms'"
            ).fetchone()[0]
            connection.execute("DROP TABLE rooms")
            connection.execute(schema.replace("code TEXT NOT NULL", "code TEXT NOT NULL UNIQUE"))
            connection.execute(
                "INSERT INTO recommendation_cache (user_id, value, refreshed_at) VALUES (999, '{}', 1)"
            )
            connection.execute(
                "INSERT INTO room_guests VALUES ('guest','missing','token','csrf','Name',0)"
            )

        with self.assertRaisesRegex(RuntimeError, "Room code migration failed"):
            storage.init_db()
        self.assertEqual(self.version(), 0)
        with storage.db() as connection:
            self.assertIn("code TEXT NOT NULL UNIQUE", connection.execute(
                "SELECT sql FROM sqlite_master WHERE name='rooms'"
            ).fetchone()[0])
            connection.execute("DELETE FROM room_guests WHERE id='guest'")

        storage.init_db()
        storage.init_db()
        with storage.db() as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertIsNone(connection.execute("SELECT 1 FROM recommendation_cache").fetchone())
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='rooms_active_code'"
            ).fetchone())

    def test_existing_v1_user_can_save_a_layout_after_upgrade_and_restart(self):
        with patch.object(migrations, "MIGRATIONS", migrations.MIGRATIONS[:1]):
            storage.init_db()
        with storage.db() as connection:
            connection.execute(
                "INSERT INTO users (id, username, password_hash, role, created_at) "
                "VALUES (17, 'listener', 'hash', 'user', 1)"
            )
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE name='discover_layouts'"
            ).fetchone())
        storage.init_db()
        with storage.db() as connection:
            connection.execute("INSERT INTO discover_layouts VALUES (17, ?)", ('{"hidden":["charts"]}',))
        storage.init_db()
        with storage.db() as connection:
            saved = connection.execute(
                "SELECT username, layout_json FROM users JOIN discover_layouts ON users.id=user_id"
            ).fetchone()
            self.assertEqual(tuple(saved), ("listener", '{"hidden":["charts"]}'))
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_v3_accounts_default_to_five_days_and_keep_preference_after_restart(self):
        with patch.object(migrations, "MIGRATIONS", migrations.MIGRATIONS[:3]):
            storage.init_db()
        with storage.db() as connection:
            connection.execute("INSERT INTO users (id, username, password_hash, role, created_at) "
                               "VALUES (17, 'listener', 'hash', 'user', 1)")
        storage.init_db()
        with storage.db() as connection:
            existing = connection.execute("SELECT username, plex_auto_follow_days FROM users WHERE id=17").fetchone()
            self.assertEqual(tuple(existing), ("listener", 5))
            connection.execute("UPDATE users SET plex_auto_follow_days=10 WHERE id=17")
        storage.init_db()
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT plex_auto_follow_days FROM users WHERE id=17").fetchone()[0], 10)
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE users SET plex_auto_follow_days=31 WHERE id=17")
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_current_schema_skips_migrations_but_cleans_up_expired_flows(self):
        storage.init_db()
        self.assertEqual(self.version(), len(migrations.MIGRATIONS))
        with storage.db() as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            connection.execute(
                "INSERT INTO plex_auth_flows "
                "(flow_hash, pin_id, client_identifier, purpose, created_at, expires_at) "
                "VALUES ('expired', 1, 'client', 'login', 0, 1)"
            )

        unexpected = Mock(side_effect=AssertionError("Completed migration ran twice"))
        with patch.object(migrations, "MIGRATIONS", (unexpected,) * self.version()):
            storage.init_db()
        with storage.db() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM plex_auth_flows").fetchone())
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_failed_settings_export_preserves_unversioned_install_and_retries(self):
        with storage.db() as connection:
            connection.execute("CREATE TABLE settings (service TEXT PRIMARY KEY, value TEXT)")
            connection.execute(
                "INSERT INTO settings VALUES ('plex', ?)", ('{"machineIdentifier":"legacy"}',)
            )
            connection.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, "
                "role TEXT, lastfm_api_key TEXT, created_at REAL)"
            )
            connection.execute("INSERT INTO users VALUES (42, 'first', 'hash', 'admin', 'old-key', 1)")

        with (
            patch.object(storage, "write_settings_file", side_effect=OSError("disk full")),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            storage.init_db()
        self.assertEqual(self.version(), 0)
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT service FROM settings").fetchone()[0], "plex")
            self.assertEqual(connection.execute("SELECT lastfm_api_key FROM users").fetchone()[0], "old-key")
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='rooms'").fetchone())

        storage.init_db()
        self.assertEqual(self.version(), len(migrations.MIGRATIONS))
        self.assertEqual(storage.get_service("plex"), {"machineIdentifier": "legacy"})
        self.assertEqual(storage.get_lastfm_api_key(), "old-key")
        with storage.db() as connection:
            user = connection.execute("SELECT id, username, lastfm_api_key FROM users").fetchone()
            self.assertEqual(tuple(user), (42, "first", None))
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone())

    def test_pending_upgrades_rollback_schema_data_and_version_together(self):
        storage.init_db()
        current = self.version()

        def first(connection):
            connection.execute("CREATE TABLE example (value TEXT)")
            connection.execute("INSERT INTO example VALUES ('first')")

        def second(connection):
            connection.execute("INSERT INTO example VALUES ('second')")

        def interrupted(connection):
            second(connection)
            raise sqlite3.OperationalError("interrupted")

        previous = migrations.MIGRATIONS
        with (
            patch.object(migrations, "MIGRATIONS", (*previous, first, interrupted)),
            self.assertRaisesRegex(sqlite3.OperationalError, "interrupted"),
        ):
            storage.init_db()
        self.assertEqual(self.version(), current)
        with storage.db() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='example'").fetchone())

        with patch.object(migrations, "MIGRATIONS", (*previous, first, second)):
            storage.init_db()
            storage.init_db()
        self.assertEqual(self.version(), current + 2)
        with storage.db() as connection:
            rows = connection.execute("SELECT value FROM example ORDER BY rowid")
            self.assertEqual([row[0] for row in rows], ["first", "second"])

    def test_newer_database_is_refused_before_writes(self):
        future = len(migrations.MIGRATIONS) + 1
        with storage.db() as connection:
            connection.execute(f"PRAGMA user_version = {future}")
        with self.assertRaisesRegex(RuntimeError, "Unsupported Melodarr database version"):
            storage.init_db()
        self.assertEqual(self.version(), future)
        self.assertFalse(Path(storage.SETTINGS_FILE).exists())
        with storage.db() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master").fetchone())

    def test_newer_shared_database_is_refused_before_cache_or_index_writes(self):
        future = len(migrations.MIGRATIONS) + 1
        with storage.db() as connection:
            connection.execute(f"PRAGMA user_version = {future}")
        with (
            patch.object(api_cache, "DATABASE", storage.DATABASE),
            patch.object(api_cache, "CACHE_DATABASE", storage.DATABASE),
            self.assertRaisesRegex(RuntimeError, "Unsupported Melodarr database version"),
        ):
            application.initialize_storage()
        self.assertEqual(self.version(), future)
        with storage.db() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master").fetchone())

    def test_early_cache_upgrade_will_not_drop_a_future_database_table(self):
        future = len(migrations.MIGRATIONS) + 1
        with storage.db() as connection:
            connection.execute(f"PRAGMA user_version = {future}")
            connection.execute("CREATE TABLE api_cache (cache_key TEXT, value TEXT, expires_at REAL)")
            connection.execute("INSERT INTO api_cache VALUES ('future', 'preserved', 1)")
        with (
            patch.object(api_cache, "DATABASE", storage.DATABASE),
            patch.object(api_cache, "cache_db", side_effect=AssertionError("Unexpected cache write")),
            self.assertRaisesRegex(RuntimeError, "Unsupported Melodarr database version"),
        ):
            api_cache.migrate_legacy_cache()
        self.assertEqual(self.version(), future)
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT value FROM api_cache").fetchone()[0], "preserved")

    def test_simultaneous_installers_apply_each_migration_once(self):
        ready = Barrier(4)

        def install():
            # Exercise independent connections without the in-process settings
            # lock, as if separate processes were starting simultaneously.
            with storage.db() as connection:
                ready.wait(timeout=10)
                migrations.migrate(connection)
                return connection.execute("PRAGMA foreign_keys").fetchone()[0]

        upgrades = tuple(Mock(wraps=upgrade) for upgrade in migrations.MIGRATIONS)
        with patch.object(migrations, "MIGRATIONS", upgrades), ThreadPoolExecutor(max_workers=4) as pool:
            installers = [pool.submit(install) for _ in range(4)]
            self.assertEqual([task.result() for task in installers], [1] * 4)
        for upgrade in upgrades:
            upgrade.assert_called_once()
        self.assertEqual(self.version(), len(upgrades))
