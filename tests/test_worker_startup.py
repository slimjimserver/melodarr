from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import os
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend import worker
from backend.workers import anime_metadata as anime_metadata_worker
from backend.workers import artist_metadata as artist_metadata_worker
from backend.workers import lidarr_downloads as lidarr_download_worker
from backend.workers import lidarr_library as lidarr_library_worker
from backend.workers import lidarr_searches as lidarr_search_worker
from backend.workers import plex as plex_worker
from backend.workers import plex_history as plex_history_worker
from backend.workers import plex_metadata as plex_metadata_worker
from backend.workers import recommendations as recommendation_worker
from backend.workers import similar_artists as similar_artist_worker
from tests.helpers import _StopWorker


class WorkerEntrypointTests(unittest.TestCase):
    def test_refresh_request_wakes_sleeping_worker(self):
        recommendation_worker.refresh_requested.clear()
        recommendation_worker.request_refresh()
        self.assertTrue(recommendation_worker.refresh_requested.is_set())
        recommendation_worker.refresh_requested.clear()

    @patch("backend.worker.Thread")
    @patch("backend.worker.recommendation_worker.run")
    @patch("backend.worker.initialize_storage")
    def test_standalone_worker_initializes_storage_before_starting_jobs(
        self, initialize_storage, run, thread_class
    ):
        expected = {
            "room-reconciliation": (worker.rooms_worker.run, ()),
            "anime-musicbrainz-resolution": (anime_metadata_worker.run, ()),
            "anime-artist-enrichment": (worker.anime_artist_enrichment.run, ()),
            "musicbrainz-artist-revalidation": (artist_metadata_worker.run, ()),
            "lastfm-similar-artist-resolution": (similar_artist_worker.run, ()),
            "lidarr-search-followups": (lidarr_search_worker.run, ()),
            "lidarr-download-status": (lidarr_download_worker.run, ()),
            "lidarr-library-scan": (lidarr_library_worker.run, (worker.LIDARR_LIBRARY_STARTUP_DELAY,)),
            "plex-library-scans": (plex_worker.run, (worker.PLEX_LIBRARY_STARTUP_DELAY,)),
            "plex-musicbrainz-enrichment": (plex_metadata_worker.run, ()),
            "plex-listening-history": (plex_history_worker.run, (worker.PLEX_HISTORY_STARTUP_DELAY,)),
            "notification-deliveries": (worker.notification_worker.run, ()),
            "followed-artist-releases": (worker.followed_releases.run, ()),
            "weekly-albums": (worker.chart_worker.run_weekly_albums, ()),
            "album-chart-us": (worker.chart_worker.run, ("us",)),
            "album-chart-jp": (worker.chart_worker.run, ("jp",)),
        }
        started = {}

        def make_thread(*, name, target, args, daemon):
            initialize_storage.assert_called_once_with()
            self.assertTrue(daemon)
            self.assertNotIn(name, started)
            thread = Mock()
            started[name] = thread
            self.assertEqual((target, args), expected[name])
            return thread

        thread_class.side_effect = make_thread
        worker.main()
        self.assertEqual(started.keys(), expected.keys())
        for thread in started.values():
            thread.start.assert_called_once_with()
        run.assert_called_once_with(worker.RECOMMENDATION_STARTUP_DEADLINE)

    @patch("backend.worker.recommendation_worker.run")
    @patch("backend.worker.initialize_storage")
    @patch("backend.worker.Thread")
    def test_web_process_runs_jobs_without_reinitializing_storage(
        self, thread_class, initialize_storage, run
    ):
        worker.start_background_thread()
        thread_class.call_args.kwargs["target"]()
        initialize_storage.assert_not_called()
        run.assert_called_once_with(worker.RECOMMENDATION_STARTUP_DEADLINE)

    def test_development_server_starts_jobs_only_in_the_serving_process(self):
        for debug, reloader_child, expected in (
            ("0", False, 1), ("1", False, 0), ("1", True, 1),
        ):
            with (
                self.subTest(debug=debug, child=reloader_child),
                patch.dict(os.environ, FLASK_DEBUG=debug, PORT="5060"),
                patch("werkzeug.serving.is_running_from_reloader", return_value=reloader_child),
                patch("backend.application.create_app") as factory,
                patch("backend.worker.start_background_thread") as start,
            ):
                runpy.run_module("backend.app", run_name="__main__")
                factory.assert_called_once_with()
                self.assertEqual(start.call_count, expected)
                factory.return_value.run.assert_called_once_with(
                    host="0.0.0.0", port=5060, debug=debug == "1"
                )

    def test_legacy_script_uses_the_package_worker_and_app(self):
        with (
            patch("sys.path", list(sys.path)),
            patch.dict(os.environ, FLASK_DEBUG="0"),
            patch("backend.application.create_app") as factory,
            patch("backend.worker.start_background_thread") as start,
        ):
            runpy.run_path(str(Path(__file__).parents[1] / "backend/app.py"), run_name="__main__")
            factory.return_value.run.assert_called_once()
            start.assert_called_once_with()

    @patch("backend.workers.lidarr_library.time.time", return_value=100)
    @patch("backend.workers.lidarr_library._run_scan", side_effect=StopIteration)
    def test_lidarr_startup_delay_preserves_an_early_manual_wake(
        self, run_scan, current_time
    ):
        lidarr_library_worker.wake_requested.set()

        with self.assertRaises(StopIteration):
            lidarr_library_worker.run(initial_delay=10)

        run_scan.assert_called_once_with()
        lidarr_library_worker.wake_requested.clear()

    @patch(
        "backend.workers.recommendations.refresh_recommendation_cache",
        side_effect=_StopWorker,
    )
    @patch("backend.workers.recommendations.time.time", return_value=100)
    @patch("backend.workers.recommendations.refresh_requested.wait")
    def test_recommendations_wait_for_startup_deadline(
        self, wait, current_time, refresh
    ):
        recommendation_worker.refresh_requested.clear()

        with self.assertRaises(_StopWorker):
            recommendation_worker.run(initial_delay=120)

        wait.assert_called_once_with(120)

    @patch(
        "backend.workers.recommendations.refresh_recommendation_cache",
        side_effect=RuntimeError("unexpected refresh failure"),
    )
    @patch(
        "backend.workers.recommendations.refresh_requested.wait",
        side_effect=[False, _StopWorker],
    )
    def test_recommendation_worker_retries_after_unexpected_failure(
        self, wait, refresh
    ):
        recommendation_worker.refresh_requested.clear()
        recommendation_worker.running.clear()

        with self.assertLogs(
            "backend.workers.recommendations",
            level="ERROR",
        ):
            with self.assertRaises(_StopWorker):
                recommendation_worker.run()

        refresh.assert_called_once_with()
        self.assertEqual(wait.call_count, 2)
        self.assertFalse(recommendation_worker.running.is_set())

    @patch("backend.workers.plex_history.recommendation_worker.request_refresh")
    @patch("backend.workers.plex_history._run_sync", side_effect=StopIteration)
    def test_first_history_attempt_releases_recommendation_startup(
        self, run_sync, request_refresh
    ):
        with plex_history_worker.request_lock:
            plex_history_worker.sync_requested = True

        with self.assertRaises(StopIteration):
            plex_history_worker.run(initial_delay=60)

        run_sync.assert_called_once_with(full=False)
        request_refresh.assert_called_once_with()

    @patch("backend.worker.Thread")
    def test_background_worker_uses_one_daemon_thread(self, thread_class):
        thread = Mock()
        thread_class.return_value = thread
        result = worker.start_background_thread()
        self.assertIs(result, thread)
        thread_class.assert_called_once_with(
            target=worker.run_workers,
            name="recommendation-refresh",
            daemon=True,
        )
        thread.start.assert_called_once_with()
