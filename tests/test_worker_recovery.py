"""Recovery from transient Room storage failures and malformed Lidarr commands."""

import sqlite3
import unittest
from unittest.mock import Mock, call, patch

from tests._test_environment import TEST_ROOT  # noqa: F401
from tests.helpers import DatabaseTestCase, Response, _StopWorker

# isort: split
# The test environment must be installed before importing backend configuration.
from backend import storage
from backend.workers import lidarr_searches as searches
from backend.workers import rooms as room_worker


class RoomWorkerRecoveryTests(unittest.TestCase):
    def test_active_room_read_retries_with_bounded_backoff_and_resumes_sync(self):
        failure = sqlite3.OperationalError("private database error")
        with (
            patch.object(room_worker, "_next_cleanup_at", float("inf")),
            patch.object(room_worker.storage, "db") as db,
            patch.object(room_worker.rooms, "reconcile") as reconcile,
            patch.object(room_worker, "Event") as event,
            self.assertLogs(room_worker.logger, level="WARNING") as logs,
        ):
            execute = db.return_value.__enter__.return_value.execute
            execute.side_effect = [failure] * 6 + [[("ACTIVE",)], failure]
            wait = event.return_value.wait
            wait.side_effect = [False] * 7 + [_StopWorker]
            with self.assertRaises(_StopWorker):
                room_worker.run()
        reconcile.assert_called_once_with("ACTIVE", initiate=True)
        self.assertEqual([c.args[0] for c in wait.call_args_list], [5, 10, 20, 40, 60, 60, 5, 5])
        self.assertNotIn("private database error", " ".join(logs.output))


class LidarrWorkerRecoveryTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.command = self.enterContext(patch.object(searches.lidarr, "command"))
        self.start = self.enterContext(patch.object(searches.lidarr, "start_command"))
        self.monitor = self.enterContext(patch.object(searches.lidarr, "monitor_albums"))
        self.poll = self.enterContext(patch.object(searches.lidarr_downloads, "request_poll"))

    def enqueue(self, album, refresh=None):
        mbid = f"aaaaaaaa-bbbb-cccc-dddd-{album:012d}"
        storage.enqueue_lidarr_search(None, mbid, album, 44, f"Album {album}")
        if refresh:
            storage.set_lidarr_refresh_command([storage.pending_lidarr_search(mbid)["id"]], refresh)
        return storage.pending_lidarr_search(mbid)

    def test_bad_status_defers_only_that_command_then_recovers(self):
        first, second, third = self.enqueue(1, 55), self.enqueue(2, 55), self.enqueue(3, 56)
        self.command.side_effect = [
            Response(payload={"status": None}),
            Response(payload={"status": "completed"}),
            Response(payload={"status": "completed"}),
        ]
        self.start.side_effect = [Response(201, {"id": n}) for n in (60, 61, 62)]
        with patch("time.time", return_value=1000), self.assertLogs(searches.logger, level="WARNING"):
            searches.process_jobs([first, second, third])
            for job in (first, second):
                deferred = storage.pending_lidarr_search(job["mbid"])
                self.assertEqual(deferred["refresh_command_id"], 55)
                self.assertEqual(deferred["attempts"], 1)
                self.assertEqual(deferred["next_attempt_at"], 1005)
                self.assertIsNone(deferred["search_command_id"])
            self.assertEqual(storage.pending_lidarr_search(third["mbid"])["search_command_id"], 60)
            searches.process_jobs(storage.due_lidarr_searches())
            self.monitor.assert_called_once_with([3])
        with patch("time.time", return_value=1005):
            searches.process_jobs(storage.due_lidarr_searches())
        self.assertEqual(self.command.call_args_list, [call(55), call(56), call(55)])
        self.assertEqual(self.poll.call_count, 3)
        self.assertEqual({storage.pending_lidarr_search(job["mbid"])["search_command_id"]
                          for job in (first, second)}, {61, 62})

    def test_malformed_refresh_id_does_not_block_next_album(self):
        first, second = self.enqueue(1), self.enqueue(2)
        self.start.side_effect = [Response(201, {"id": []}), Response(201, {"id": 55})]
        with self.assertLogs(searches.logger, level="WARNING"):
            searches.process_jobs([first, second])
        retry = storage.pending_lidarr_search(first["mbid"])
        self.assertIsNone(retry["refresh_command_id"])
        self.assertEqual(retry["attempts"], 1)
        self.assertEqual(storage.pending_lidarr_search(second["mbid"])["refresh_command_id"], 55)

    def test_invalid_json_defers_that_refresh_without_persisting_provider_details(self):
        first, second = self.enqueue(1, 55), self.enqueue(2, 56)
        malformed = Mock()
        malformed.json.side_effect = ValueError("private provider response")
        self.command.side_effect = [malformed, Response(payload={"status": "completed"})]
        self.start.return_value = Response(201, {"id": 60})
        with self.assertLogs(searches.logger, level="WARNING") as logs:
            searches.process_jobs([first, second])
        self.assertNotIn("private provider response", " ".join(logs.output))
        self.assertEqual(storage.pending_lidarr_search(first["mbid"])["last_error"], "Invalid Lidarr command JSON.")
        self.assertEqual(storage.pending_lidarr_search(second["mbid"])["search_command_id"], 60)

    def test_invalid_command_ids_cannot_be_saved_as_successful_commands(self):
        for value in (None, False, True, 0, -1, 2**63, 1.5, "1", {}):
            with self.subTest(value=value):
                self.start.return_value = Response(201, {"id": value})
                with self.assertRaisesRegex(ValueError, "Invalid Lidarr command ID"):
                    searches._start_command({"name": "AlbumSearch", "albumIds": [1]})

    def test_malformed_search_id_does_not_block_another_album_on_same_refresh(self):
        first, second = self.enqueue(1, 55), self.enqueue(2, 55)
        self.command.return_value = Response(payload={"status": "completed"})
        self.start.side_effect = [Response(201, None), Response(201, {"id": 66})]
        with self.assertLogs(searches.logger, level="WARNING"):
            searches.process_jobs([first, second])
        retry = storage.pending_lidarr_search(first["mbid"])
        self.assertEqual(retry["refresh_command_id"], 55)
        self.assertIsNone(retry["search_command_id"])
        self.assertEqual(retry["attempts"], 1)
        self.assertEqual(storage.pending_lidarr_search(second["mbid"])["search_command_id"], 66)
        self.poll.assert_called_once_with()
