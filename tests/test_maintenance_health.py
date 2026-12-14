"""Privacy, outcome and timing checks for the administrator health dashboard."""

import json
from collections import deque
from unittest.mock import Mock, patch

import requests

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend import api_cache, health
from backend.services import musicbrainz
from backend.storage import db, save_service
from backend.workers import lidarr_library, plex_history, plex_metadata
from tests.helpers import DatabaseTestCase, Response

PATH = "/api/settings/maintenance"


class MaintenanceHealthTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(health, "_jobs", {}))
        self.enterContext(patch.object(health, "_requests", {
            provider: deque(maxlen=20) for provider in health.PROVIDERS
        }))

    def dashboard(self):
        with patch("requests.sessions.Session.request", side_effect=AssertionError("No live health probes")):
            response = self.client.get(PATH)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cache_control.no_store, True)
        return response.get_json()

    def test_health_is_admin_only_even_with_an_automation_key(self):
        self.app.config["AUTOMATION_API_KEY"] = "key"
        self.assertEqual(self.client.get(PATH, headers={"X-Api-Key": "key"}).status_code, 401)
        self.register()
        with db() as connection:
            connection.execute("UPDATE users SET role='user'")
        self.assertEqual(self.client.get(PATH).status_code, 403)

    def test_scan_failure_keeps_success_and_offers_safe_retry_information(self):
        self.register()
        save_service("lidarr", {"url": "http://private-host", "apiKey": "private-token"})
        with (
            patch.dict(lidarr_library.job_state),
            patch.object(lidarr_library.lidarr, "scan_library_availability",
                         side_effect=[{}, requests.Timeout("fixture outage"), {}]),
            patch.object(health, "time", side_effect=[100, 120, 200]),
            patch.dict(plex_history.job_state, lastError="secret-provider-message"),
            patch.dict(plex_metadata.job_state, phase="artist discographies · secret-artist"),
        ):
            lidarr_library._run_scan()
            with self.assertLogs(lidarr_library.logger, level="WARNING"):
                lidarr_library._run_scan()
            data = self.dashboard()
            jobs = {job["id"]: job for job in data["jobs"]}
            scan = jobs["lidarr-library"]
            self.assertTrue(scan["failed"])
            self.assertEqual(scan["lastSuccessfulAt"], 100)
            self.assertEqual(scan["lastFailedAt"], 120)
            self.assertEqual(scan["retryAt"], scan["nextExecutionAt"])
            self.assertTrue(jobs["plex-history"]["failed"])
            self.assertTrue(data["health"]["configured"]["lidarr"])
            self.assertFalse(data["health"]["configured"]["plex"])
            self.assertGreater(data["health"]["databaseBytes"], 0)
            self.assertGreaterEqual(data["health"]["artworkBytes"], 0)
            for value in ("secret-provider-message", "secret-artist", "private-host", "private-token"):
                self.assertNotIn(value, json.dumps(data))
            lidarr_library._run_scan()
            scan = next(job for job in self.dashboard()["jobs"] if job["id"] == "lidarr-library")
            self.assertFalse(scan["failed"])
            self.assertEqual(scan["lastSuccessfulAt"], 200)
            self.assertIsNone(scan["retryAt"])

    def test_delivery_summary_omits_personal_details_and_raw_errors(self):
        self.register()
        with db() as connection:
            user_id = connection.execute("SELECT id FROM users").fetchone()["id"]
            event = connection.execute("""
                INSERT INTO notification_events
                (release_mbid, generation, artist_mbid, artist_name, release_title, event_type, requester_username, created_at)
                VALUES ('private-release', 1, '', 'private-artist', 'private-title', 'request', 'private-user', 1)
            """).lastrowid
            connection.execute("""
                INSERT INTO notification_deliveries
                (event_id, user_id, channel, email_target, attempts, next_attempt_at, last_error, created_at, updated_at)
                VALUES (?, ?, 'email', 'private-address@example.org', 2, 20, 'private-error', 1, 2)
            """, (event, user_id))
        result = self.dashboard()["health"]
        self.assertNotIn("private-", json.dumps(result))
        self.assertEqual(result["deliveries"], [
            {"channel": "email", "status": "pending", "attempts": 2, "kind": "request", "retryAt": 20, "updatedAt": 2},
        ])
        workers = {job["id"]: job for job in result["workers"]}
        self.assertEqual(workers["notifications"]["retrying"], 1)
        self.assertEqual(workers["notifications"]["retryAt"], 20)
        for key in ("rooms", "anime-metadata", "artist-summary", "chart-us", "chart-jp", "lidarr-downloads"):
            self.assertIn("lastSuccessfulAt", workers[key])

    def test_provider_samples_are_bounded_and_cache_hits_do_not_add_samples(self):
        self.register()
        get = Mock(return_value=Response(payload={"name": "private-response"}))
        for _ in range(2):
            api_cache.cached_json_get("https://example.test/", namespace="lastfm:user:private-name",
                                      ttl=3600, request_get=get)
        get.assert_called_once()
        with (
            patch("requests.Session.get", return_value=Response(200)),
            patch.object(health, "perf_counter", side_effect=[0, 0.127]),
        ):
            musicbrainz._http_get("https://example.test/private-url")
        for _ in range(20):
            health.timed_request("Plex", lambda: Response(200))
        with self.assertRaises(requests.Timeout):
            health.timed_request("Plex", Mock(side_effect=requests.Timeout("private-exception")))
        rows = {item["name"]: item for item in self.dashboard()["health"]["providers"]}
        self.assertNotIn("private-", json.dumps(rows))
        self.assertEqual(rows["Last.fm"]["samples"], 1)
        self.assertEqual(rows["MusicBrainz"]["lastMs"], 127)
        self.assertEqual(rows["Plex"]["samples"], 20)
        self.assertEqual(rows["Plex"]["failures"], 1)
        self.assertIsNone(rows["Plex"]["status"])
        self.assertIsNone(rows["Wikipedia"]["averageMs"])
