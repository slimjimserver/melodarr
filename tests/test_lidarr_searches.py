from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from backend import storage as storage_module
from backend.storage import (
    db,
    enqueue_lidarr_search,
    insert_plex_listens,
    set_lidarr_refresh_command,
)
from backend.workers import lidarr_searches as lidarr_search_worker
from tests.helpers import DatabaseTestCase, Response


class LidarrSearchWorkerTests(unittest.TestCase):
    @patch("backend.workers.lidarr_searches.set_lidarr_refresh_command")
    @patch("backend.workers.lidarr_searches.lidarr.start_command")
    def test_job_starts_and_persists_album_refresh(self, start_command, set_refresh):
        start_command.return_value = Response(201, {"id": 55})
        job = {
            "id": 1,
            "name": "Queued Album",
            "album_id": 33,
            "artist_id": 44,
            "refresh_command_id": None,
            "search_command_id": None,
        }

        lidarr_search_worker.process_job(job)

        start_command.assert_called_once_with({
            "name": "RefreshAlbum",
            "albumId": 33,
        })
        set_refresh.assert_called_once_with([1], 55)

    @patch("backend.workers.lidarr_searches.set_lidarr_refresh_command")
    @patch("backend.workers.lidarr_searches.lidarr.start_command")
    def test_same_artist_jobs_refresh_each_album(self, start_command, set_refresh):
        start_command.side_effect = [
            Response(201, {"id": 55}),
            Response(201, {"id": 56}),
        ]
        jobs = [
            {
                "id": job_id,
                "name": f"Queued Album {job_id}",
                "album_id": album_id,
                "artist_id": 44,
                "refresh_command_id": None,
                "search_command_id": None,
            }
            for job_id, album_id in ((1, 33), (2, 34))
        ]

        lidarr_search_worker.process_jobs(jobs)

        self.assertEqual(start_command.call_count, 2)
        start_command.assert_any_call({"name": "RefreshAlbum", "albumId": 33})
        start_command.assert_any_call({"name": "RefreshAlbum", "albumId": 34})
        self.assertEqual(set_refresh.call_args_list[0].args, ([1], 55))
        self.assertEqual(set_refresh.call_args_list[1].args, ([2], 56))

    @patch("backend.workers.lidarr_searches.set_lidarr_refresh_command")
    @patch("backend.workers.lidarr_searches.lidarr.start_command")
    def test_legacy_artist_refresh_job_is_forced_to_album(
        self, start_command, set_refresh
    ):
        start_command.return_value = Response(201, {"id": 56})
        job = {
            "id": 1,
            "name": "Existing Artist Album",
            "album_id": 33,
            "artist_id": 44,
            "refresh_type": "artist",
            "refresh_command_id": None,
            "search_command_id": None,
        }

        lidarr_search_worker.process_job(job)

        start_command.assert_called_once_with({
            "name": "RefreshAlbum",
            "albumId": 33,
        })
        set_refresh.assert_called_once_with([1], 56)

    @patch("backend.workers.lidarr_searches.lidarr_downloads.request_poll")
    @patch("backend.workers.lidarr_searches.set_lidarr_search_command")
    @patch("backend.workers.lidarr_searches.lidarr.start_command")
    @patch("backend.workers.lidarr_searches.lidarr.monitor_albums")
    @patch("backend.workers.lidarr_searches.lidarr.command")
    def test_completed_refresh_queues_album_search(
        self, command, monitor_albums, start_command, set_search, request_poll
    ):
        operations = []
        command.return_value = Response(200, {"status": "completed"})
        monitor_albums.side_effect = lambda album_ids: (
            operations.append(("monitor", album_ids)) or Response(200)
        )
        start_command.side_effect = lambda values: (
            operations.append(("search", values)) or Response(201, {"id": 66})
        )
        job = {
            "id": 1,
            "name": "Queued Album",
            "album_id": 33,
            "artist_id": 44,
            "refresh_command_id": 55,
            "search_command_id": None,
        }

        lidarr_search_worker.process_job(job)

        command.assert_called_once_with(55)
        monitor_albums.assert_called_once_with([33])
        start_command.assert_called_once_with({
            "name": "AlbumSearch",
            "albumIds": [33],
        })
        self.assertEqual([name for name, _ in operations], ["monitor", "search"])
        set_search.assert_called_once_with(1, 66)
        request_poll.assert_called_once_with()

    @patch("backend.workers.lidarr_searches.defer_lidarr_search")
    @patch("backend.workers.lidarr_searches.lidarr.start_command")
    @patch("backend.workers.lidarr_searches.lidarr.monitor_albums")
    @patch("backend.workers.lidarr_searches.lidarr.command")
    def test_failed_monitor_update_defers_without_searching(
        self, command, monitor_albums, start_command, defer_search
    ):
        command.return_value = Response(200, {"status": "completed"})
        monitor_albums.return_value = Response(500, text="monitor failed")
        job = {
            "id": 1,
            "name": "Unmonitored Album",
            "album_id": 33,
            "artist_id": 44,
            "refresh_command_id": 55,
            "search_command_id": None,
        }

        with patch.object(lidarr_search_worker.lidarr, "album_by_id", return_value=Response(200)) as lookup:
            lidarr_search_worker.process_job(job)
        lookup.assert_called_once_with(33)
        monitor_albums.assert_called_once_with([33])
        start_command.assert_not_called()
        defer_search.assert_called_once()
        self.assertNotEqual(defer_search.call_args.args[1], "missing_album")

        defer_search.reset_mock()
        with patch.object(lidarr_search_worker.lidarr, "album_by_id", return_value=Response(404)):
            lidarr_search_worker.process_job(job)
        defer_search.assert_called_once_with(1, "missing_album", reset_refresh=False)
        start_command.assert_not_called()

    @patch("backend.workers.lidarr_searches.set_lidarr_search_command")
    @patch("backend.workers.lidarr_searches.lidarr.start_command")
    @patch("backend.workers.lidarr_searches.lidarr.monitor_albums")
    @patch("backend.workers.lidarr_searches.lidarr.command")
    def test_shared_refresh_is_polled_once_then_searches_every_album(
        self, command, monitor_albums, start_command, set_search
    ):
        command.return_value = Response(200, {"status": "completed"})
        monitor_albums.return_value = Response(200)
        start_command.side_effect = [
            Response(201, {"id": 66}),
            Response(201, {"id": 67}),
        ]
        jobs = [
            {
                "id": job_id,
                "name": f"Queued Album {job_id}",
                "album_id": album_id,
                "artist_id": 44,
                "refresh_command_id": 55,
                "search_command_id": None,
            }
            for job_id, album_id in ((1, 33), (2, 34))
        ]

        lidarr_search_worker.process_jobs(jobs)

        command.assert_called_once_with(55)
        self.assertEqual(monitor_albums.call_count, 2)
        monitor_albums.assert_any_call([33])
        monitor_albums.assert_any_call([34])
        self.assertEqual(start_command.call_count, 2)
        start_command.assert_any_call({"name": "AlbumSearch", "albumIds": [33]})
        start_command.assert_any_call({"name": "AlbumSearch", "albumIds": [34]})
        self.assertEqual(set_search.call_args_list[0].args, (1, 66))
        self.assertEqual(set_search.call_args_list[1].args, (2, 67))

    @patch("backend.workers.lidarr_searches.schedule_lidarr_search_poll")
    @patch("backend.workers.lidarr_searches.lidarr.start_command")
    @patch("backend.workers.lidarr_searches.lidarr.command")
    def test_running_refresh_is_polled_without_starting_album_search(
        self, command, start_command, schedule_poll
    ):
        command.return_value = Response(200, {"status": "started"})
        job = {
            "id": 1,
            "name": "Slow Refresh Album",
            "album_id": 33,
            "artist_id": 44,
            "refresh_command_id": 55,
            "search_command_id": None,
        }

        lidarr_search_worker.process_job(job)

        command.assert_called_once_with(55)
        start_command.assert_not_called()
        schedule_poll.assert_called_once_with(1)


class LidarrSearchQueueTests(DatabaseTestCase):
    def test_enqueue_persists_follow_up_and_request_history_together(self):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]

        inserted = enqueue_lidarr_search(
            user_id,
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            33,
            44,
            "Queued Album",
            artist_name="Queue Artist",
            release_type="Album",
            release_date="2026-07-23",
        )

        self.assertTrue(inserted)
        with db() as connection:
            job = connection.execute(
                "SELECT * FROM pending_lidarr_searches WHERE album_id = 33"
            ).fetchone()
            history = connection.execute(
                "SELECT * FROM request_history WHERE mbid = ?",
                ("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",),
            ).fetchone()
        self.assertEqual(job["artist_id"], 44)
        self.assertEqual(job["refresh_type"], "album")
        self.assertEqual(history["name"], "Queued Album")
        self.assertEqual(history["artist_name"], "Queue Artist")
        self.assertEqual(history["release_type"], "Album")
        self.assertEqual(history["release_date"], "2026-07-23")

        with db() as connection:
            second_user_id = connection.execute(
                "INSERT INTO users (username, password_hash, role, created_at) "
                "VALUES (?, ?, 'user', ?)",
                (
                    "second-listener",
                    generate_password_hash("listener-password"),
                    time.time(),
                ),
            ).lastrowid

        duplicate = enqueue_lidarr_search(
            second_user_id,
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            33,
            44,
            "Queued Album",
        )

        self.assertFalse(duplicate)
        with db() as connection:
            history_user_ids = [
                row["user_id"]
                for row in connection.execute(
                    "SELECT user_id FROM request_history WHERE mbid = ? "
                    "ORDER BY id",
                    ("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",),
                )
            ]
            queued_jobs = connection.execute(
                "SELECT COUNT(*) FROM pending_lidarr_searches WHERE mbid = ?",
                ("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",),
            ).fetchone()[0]
        self.assertEqual(history_user_ids, [user_id, second_user_id])
        self.assertEqual(queued_jobs, 1)

    def test_one_refresh_command_is_persisted_for_an_exact_job_batch(self):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
        for index in (1, 2):
            enqueue_lidarr_search(
                user_id,
                f"aaaaaaaa-bbbb-cccc-dddd-{index:012d}",
                30 + index,
                44,
                f"Queued Album {index}",
            )
        with db() as connection:
            job_ids = [
                row["id"]
                for row in connection.execute(
                    "SELECT id FROM pending_lidarr_searches ORDER BY id"
                )
            ]

        set_lidarr_refresh_command(job_ids, 55)

        with db() as connection:
            command_ids = {
                row["refresh_command_id"]
                for row in connection.execute(
                    "SELECT refresh_command_id FROM pending_lidarr_searches"
                )
            }
        self.assertEqual(command_ids, {55})

    def test_main_database_connections_enforce_foreign_keys(self):
        with db() as connection:
            self.assertEqual(
                connection.execute("PRAGMA foreign_keys").fetchone()[0],
                1,
            )

    def test_stale_worker_writes_do_not_resurrect_deleted_user_data(self):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
            connection.execute("DELETE FROM users WHERE id = ?", (user_id,))

        self.assertFalse(
            storage_module.save_recommendation_cache(user_id, {"private": True})
        )
        self.assertEqual(
            insert_plex_listens([
                {
                    "server_id": "server-1",
                    "history_key": "stale-history",
                    "user_id": user_id,
                    "artist_rating_key": "artist-1",
                    "album_rating_key": None,
                    "played_at": time.time(),
                }
            ]),
            0,
        )
        with db() as connection:
            for table in (
                "recommendation_cache",
                "plex_listens",
            ):
                self.assertEqual(
                    connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                    0,
                )

    def test_legacy_queue_migration_recovers_every_requester(self):
        with tempfile.TemporaryDirectory(prefix="melodarr-queue-migration-") as directory:
            database = os.path.join(directory, "melodarr.db")
            settings = os.path.join(directory, "settings.json")
            connection = sqlite3.connect(database)
            connection.executescript("""
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE request_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    kind TEXT NOT NULL,
                    mbid TEXT NOT NULL,
                    name TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE pending_lidarr_searches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    mbid TEXT NOT NULL UNIQUE,
                    album_id INTEGER NOT NULL,
                    artist_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    refresh_command_id INTEGER,
                    search_command_id INTEGER,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at REAL NOT NULL,
                    last_error TEXT,
                    created_at REAL NOT NULL
                );
                CREATE TABLE recommendation_cache (
                    user_id INTEGER PRIMARY KEY REFERENCES users(id),
                    value TEXT NOT NULL,
                    refreshed_at REAL NOT NULL
                );
                INSERT INTO recommendation_cache
                    (user_id, value, refreshed_at)
                    VALUES (999, '{"orphaned":true}', 1);
            """)
            connection.executemany(
                "INSERT INTO users "
                "(id, username, password_hash, role, created_at) "
                "VALUES (?, ?, 'hash', 'user', 1)",
                ((1, "first-user"), (2, "second-user")),
            )
            connection.executemany(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'release-group', 'shared-mbid', 'Shared Album', 1)",
                ((1,), (2,)),
            )
            connection.execute(
                "INSERT INTO pending_lidarr_searches "
                "(user_id, mbid, album_id, artist_id, name, "
                "next_attempt_at, created_at) "
                "VALUES (1, 'shared-mbid', 10, 20, 'Shared Album', 1, 1)"
            )
            connection.commit()
            connection.close()

            with (
                patch.object(storage_module, "DATABASE", database),
                patch.object(storage_module, "SETTINGS_FILE", settings),
            ):
                storage_module.init_db()
                with storage_module.db() as migrated:
                    columns = {
                        row["name"]
                        for row in migrated.execute(
                            "PRAGMA table_info(pending_lidarr_searches)"
                        )
                    }
                    requester_ids = [
                        row["user_id"]
                        for row in migrated.execute(
                            "SELECT user_id FROM pending_lidarr_search_requesters "
                            "ORDER BY user_id"
                        )
                    ]
                    violations = migrated.execute(
                        "PRAGMA foreign_key_check"
                    ).fetchall()
                    orphaned_recommendations = migrated.execute(
                        "SELECT COUNT(*) FROM recommendation_cache"
                    ).fetchone()[0]

            self.assertNotIn("user_id", columns)
            self.assertEqual(requester_ids, [1, 2])
            self.assertEqual(violations, [])
            self.assertEqual(orphaned_recommendations, 0)
