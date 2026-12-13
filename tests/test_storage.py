from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import json
import os
import tempfile
from threading import Barrier, BrokenBarrierError, Thread
from unittest.mock import patch

from backend import storage as storage_module
from backend.storage import (
    db,
    get_plex_listens,
    get_service,
    insert_plex_listens,
    plex_listen_stats,
    prune_plex_listens,
    save_service,
    write_settings_file,
)
from tests.helpers import DatabaseTestCase


class PlexListenStorageTests(DatabaseTestCase):
    def test_listens_are_deduplicated_scoped_and_pruned(self):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
        listens = [
            {
                "server_id": "server-1",
                "history_key": "history-1",
                "user_id": user_id,
                "artist_rating_key": "artist-1",
                "album_rating_key": "album-1",
                "played_at": 1_000.0,
            },
            {
                "server_id": "server-1",
                "history_key": "history-2",
                "user_id": user_id,
                "artist_rating_key": "artist-2",
                "album_rating_key": None,
                "played_at": 2_000.0,
            },
        ]

        self.assertEqual(insert_plex_listens(listens), 2)
        self.assertEqual(insert_plex_listens(listens), 0)
        rows = get_plex_listens(user_id, 1_500, server_id="server-1")
        self.assertEqual([row["history_key"] for row in rows], ["history-2"])
        self.assertEqual(plex_listen_stats(user_id=user_id)["count"], 2)
        self.assertEqual(prune_plex_listens(1_500), 1)
        self.assertEqual(plex_listen_stats(user_id=user_id)["count"], 1)


class SettingsStorageTests(DatabaseTestCase):
    def test_upgrade_removes_legacy_ai_data_without_touching_user_data(self):
        with tempfile.TemporaryDirectory(prefix="melodarr-ai-removal-") as directory:
            database = os.path.join(directory, "melodarr.db")
            settings_path = os.path.join(directory, "settings.json")
            with (
                patch.object(storage_module, "DATABASE", database),
                patch.object(storage_module, "SETTINGS_FILE", settings_path),
            ):
                storage_module.init_db()
                with storage_module.db() as connection:
                    connection.execute("PRAGMA user_version = 0")
                    user_id = connection.execute(
                        "INSERT INTO users "
                        "(username, password_hash, role, created_at) "
                        "VALUES ('upgrade-user', 'hash', 'user', 1)"
                    ).lastrowid
                    connection.execute(
                        "INSERT INTO request_history "
                        "(user_id, kind, mbid, name, created_at) "
                        "VALUES (?, 'artist', 'artist-mbid', 'Kept Artist', 2)",
                        (user_id,),
                    )
                    connection.execute(
                        "INSERT INTO plex_listens "
                        "(server_id, history_key, user_id, artist_rating_key, "
                        "album_rating_key, played_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            "server-1",
                            "history-1",
                            user_id,
                            "artist-1",
                            "album-1",
                            3,
                        ),
                    )
                    connection.execute(
                        "CREATE TABLE listening_profiles "
                        "(user_id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
                    )
                    connection.execute(
                        "INSERT INTO listening_profiles (user_id, value) "
                        "VALUES (?, ?)",
                        (user_id, '{"private":"taste-data"}'),
                    )
                storage_module.write_settings_file({
                    "ai": {
                        "provider": "openai",
                        "apiKey": "legacy-ai-secret",
                    },
                    "lidarr": {"url": "http://lidarr:8686"},
                    "lastfm": {"apiKey": "shared-lastfm-key"},
                    "plex": {
                        "url": "http://plex:32400",
                        "token": "preserved-plex-token",
                        "machineIdentifier": "server-1",
                    },
                })

                storage_module.init_db()

                with storage_module.db() as connection:
                    profile_table = connection.execute(
                        "SELECT 1 FROM sqlite_master "
                        "WHERE type = 'table' AND name = 'listening_profiles'"
                    ).fetchone()
                    user = connection.execute(
                        "SELECT username FROM users WHERE id = ?", (user_id,)
                    ).fetchone()
                    request = connection.execute(
                        "SELECT name FROM request_history WHERE user_id = ?",
                        (user_id,),
                    ).fetchone()
                    listen = connection.execute(
                        "SELECT history_key FROM plex_listens WHERE user_id = ?",
                        (user_id,),
                    ).fetchone()
                settings = storage_module.load_settings_file()

            self.assertIsNone(profile_table)
            self.assertEqual(user["username"], "upgrade-user")
            self.assertEqual(request["name"], "Kept Artist")
            self.assertEqual(listen["history_key"], "history-1")
            self.assertNotIn("ai", settings)
            self.assertEqual(settings["lidarr"], {"url": "http://lidarr:8686"})
            self.assertEqual(settings["lastfm"], {"apiKey": "shared-lastfm-key"})
            self.assertEqual(settings["plex"], {
                "url": "http://plex:32400",
                "token": "preserved-plex-token",
                "machineIdentifier": "server-1",
            })
            self.assertNotIn("legacy-ai-secret", json.dumps(settings))

    def test_parallel_service_saves_preserve_unrelated_settings(self):
        write_barrier = Barrier(2)
        real_write = storage_module.write_settings_file
        errors = []

        def delayed_write(settings):
            try:
                write_barrier.wait(timeout=0.25)
            except BrokenBarrierError:
                pass
            real_write(settings)

        def save(name, values):
            try:
                save_service(name, values)
            except Exception as exc:
                errors.append(exc)

        with patch.object(
            storage_module,
            "write_settings_file",
            side_effect=delayed_write,
        ):
            threads = [
                Thread(target=save, args=("lidarr", {"url": "http://lidarr"})),
                Thread(target=save, args=("plex", {"url": "http://plex"})),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=2)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(get_service("lidarr"), {"url": "http://lidarr"})
        self.assertEqual(get_service("plex"), {"url": "http://plex"})


class StoragePerformanceTests(DatabaseTestCase):
    def test_request_history_queries_use_recency_indexes(self):
        with db() as connection:
            indexes = {
                row["name"] for row in connection.execute(
                    "PRAGMA index_list(request_history)"
                )
            }
            user_plan = [
                row["detail"] for row in connection.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT id, use_for_recommendations, kind, mbid, name, "
                    "artist_name, release_type, release_date, anime_slug, "
                    "anime_name, theme_id, theme_label, song_id, song_title, "
                    "created_at FROM request_history WHERE user_id = ? "
                    "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                    (1, 100, 200),
                )
            ]
            admin_plan = [
                row["detail"] for row in connection.execute(
                    """
                    EXPLAIN QUERY PLAN
                    SELECT
                        request_history.id AS request_id,
                        request_history.user_id,
                        request_history.kind,
                        request_history.mbid,
                        request_history.name,
                        request_history.artist_name,
                        request_history.release_type,
                        request_history.release_date,
                        request_history.anime_slug,
                        request_history.anime_name,
                        request_history.theme_id,
                        request_history.theme_label,
                        request_history.song_id,
                        request_history.song_title,
                        request_history.created_at,
                        users.username AS local_username,
                        users.role,
                        users.plex_id,
                        users.plex_username,
                        users.plex_email,
                        users.plex_avatar
                    FROM request_history
                    JOIN users ON users.id = request_history.user_id
                    ORDER BY request_history.created_at DESC, request_history.id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (100, 200),
                )
            ]

        self.assertIn("request_history_user_recent", indexes)
        self.assertIn("request_history_recent", indexes)
        self.assertTrue(any(
            "request_history_user_recent" in detail for detail in user_plan
        ))
        self.assertTrue(any(
            "request_history_recent" in detail for detail in admin_plan
        ))
        self.assertFalse(any(
            detail == "SCAN request_history" for detail in (*user_plan, *admin_plan)
        ))
        self.assertFalse(any(
            "USE TEMP B-TREE" in detail for detail in (*user_plan, *admin_plan)
        ))

    def test_settings_file_is_parsed_once_and_results_are_isolated(self):
        storage_module.write_settings_file({
            "lidarr": {"url": "http://lidarr:8686"},
            "plex": {"url": "http://plex:32400"},
        })
        storage_module._settings_cache_signature = ("stale",)
        storage_module._settings_cache_value = None

        with patch("backend.storage.json.load", wraps=json.load) as load:
            first = storage_module.load_settings_file()
            first["lidarr"]["url"] = "mutated"
            second = storage_module.load_settings_file()

        self.assertEqual(load.call_count, 1)
        self.assertEqual(second["lidarr"]["url"], "http://lidarr:8686")

    def test_same_size_external_settings_replacement_invalidates_memo(self):
        original = {
            "lidarr": {"url": "http://one.test"},
            "plex": {"url": "http://plex.test"},
        }
        replacement = {
            "lidarr": {"url": "http://two.test"},
            "plex": {"url": "http://plex.test"},
        }
        write_settings_file(original)
        primed = storage_module.load_settings_file()
        original_signature = storage_module._settings_cache_signature
        original_size = os.stat(storage_module.SETTINGS_FILE).st_size

        replacement_json = json.dumps(replacement, indent=2) + "\n"
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=os.path.dirname(storage_module.SETTINGS_FILE),
                delete=False,
            ) as file:
                file.write(replacement_json)
                temporary_path = file.name
            self.assertEqual(os.stat(temporary_path).st_size, original_size)
            os.replace(temporary_path, storage_module.SETTINGS_FILE)
            temporary_path = None
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)

        replacement_signature = storage_module._settings_file_signature()
        self.assertEqual(replacement_signature[1], original_signature[1])
        self.assertNotEqual(replacement_signature, original_signature)

        reloaded = storage_module.load_settings_file()
        self.assertEqual(primed, original)
        self.assertEqual(reloaded, replacement)

        reloaded["lidarr"]["url"] = "mutated"
        self.assertEqual(
            storage_module.load_settings_file()["lidarr"]["url"],
            "http://two.test",
        )
