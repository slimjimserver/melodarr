from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import json
import os
import time
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from backend import config as backend_config
from backend.api_cache import (
    cache_db,
)
from backend.config import ARTWORK_CACHE_DIRECTORY
from backend.services import (
    musicbrainz,
)
from backend.storage import (
    db,
    defer_lidarr_search,
    due_lidarr_searches,
    enqueue_lidarr_search,
    get_lastfm_api_key,
    get_service,
    init_db,
    write_settings_file,
)
from tests.helpers import DatabaseTestCase


class SettingsMaintenanceTests(DatabaseTestCase):
    def test_lidarr_retry_details_are_admin_only_and_sanitize_errors(self):
        path = "/api/settings/maintenance/lidarr-followups"
        self.assertEqual(self.client.get(path).status_code, 401)
        mbid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        enqueue_lidarr_search(None, mbid, 12, 4, "Creep")
        with db() as connection:
            job = connection.execute("SELECT id FROM pending_lidarr_searches WHERE mbid = ?", (mbid,)).fetchone()
        defer_lidarr_search(job["id"], "https://lidarr.invalid/?apikey=private")
        self.register()
        data = self.client.get(path).get_json()
        self.assertEqual(data["total"], 1)
        item = data["items"][0]
        self.assertEqual(item["name"], "Creep")
        self.assertNotIn("private", str(data))
        self.assertEqual(item["attempts"], 1)
        self.assertTrue(item["canRemove"])
        self.assertGreater(item["nextAttemptAt"], time.time())
        other = self.app.test_client()
        with db() as connection:
            connection.execute(
                "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                ("listener", generate_password_hash("listener-password"), "user", time.time()),
            )
        login = other.post("/api/auth/login", json={"username": "listener", "password": "listener-password"})
        self.assertEqual(login.status_code, 200)
        self.assertEqual(other.get(path).status_code, 403)
        self.assertEqual(
            other.delete(f"{path}/{item['id']}", headers={"X-CSRF-Token": login.get_json()["csrfToken"]}).status_code,
            403,
        )

    def test_lidarr_retry_removal_is_scoped_and_requires_backoff(self):
        path = "/api/settings/maintenance/lidarr-followups"
        token = self.register()
        headers = {"X-CSRF-Token": token}
        for album in (12, 13, 14):
            enqueue_lidarr_search(None, f"aaaaaaaa-bbbb-4ccc-8ddd-{album:012d}", album, 4, f"Album {album}")
        with db() as connection:
            ids = [row[0] for row in connection.execute("SELECT id FROM pending_lidarr_searches ORDER BY id")]
            connection.execute("UPDATE pending_lidarr_searches SET last_error = 'missing_album' WHERE id IN (?, ?)",
                               ids[:2])
            connection.execute("UPDATE pending_lidarr_searches SET next_attempt_at = ? WHERE id = ?",
                               (time.time() + 300, ids[0]))
            connection.execute("UPDATE pending_lidarr_searches SET next_attempt_at = ? WHERE id = ?",
                               (time.time() - 1, ids[1]))
        self.assertEqual(self.client.delete(f"{path}/{ids[0]}").status_code, 403)
        self.assertEqual(self.client.delete(f"{path}/{ids[1]}", headers=headers).status_code, 409)
        self.assertEqual(self.client.delete(f"{path}/{ids[2]}", headers=headers).status_code, 409)
        self.assertEqual(self.client.delete(f"{path}/{ids[0]}", headers=headers).status_code, 200)
        self.assertEqual(self.client.delete(f"{path}/{ids[0]}", headers=headers).status_code, 404)
        with db() as connection:
            self.assertEqual(
                [row[0] for row in connection.execute("SELECT id FROM pending_lidarr_searches ORDER BY id")],
                ids[1:],
            )
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM automation_request_history WHERE mbid = ?",
                ("aaaaaaaa-bbbb-4ccc-8ddd-000000000012",),
            ).fetchone()[0], 1)
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM pending_lidarr_search_requesters WHERE job_id = ?", (ids[0],),
            ).fetchone()[0], 0)

    def test_lidarr_run_now_cannot_pick_up_a_removable_backoff_row(self):
        path = "/api/settings/maintenance/lidarr-followups"
        headers = {"X-CSRF-Token": self.register()}
        mbid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        enqueue_lidarr_search(None, mbid, 12, 4, "Creep")
        deadline = time.time() + 60
        with db() as connection:
            connection.execute(
                "UPDATE pending_lidarr_searches SET last_error = 'missing_album', next_attempt_at = ? WHERE mbid = ?",
                (deadline, mbid),
            )
        with patch("backend.routes.settings.lidarr_search_worker.request_work") as wake:
            self.assertEqual(self.client.post("/api/settings/jobs/lidarr-followups/run", headers=headers).status_code, 200)
            wake.assert_called_once_with()
        item = self.client.get(path).get_json()["items"][0]
        self.assertTrue(item["canRemove"])
        self.assertEqual(due_lidarr_searches(), [])
        with patch("backend.storage.lidarr.time.time", return_value=deadline):
            self.assertEqual([row["id"] for row in due_lidarr_searches()], [item["id"]])
            self.assertEqual(self.client.delete(f"{path}/{item['id']}", headers=headers).status_code, 409)

    def test_invalid_application_urls_cannot_replace_a_working_link(self):
        headers = {"X-CSRF-Token": self.register()}
        original = "https://[::1]:5056/music"
        response = self.client.post(
            "/api/settings/melodarr", headers=headers,
            json={"applicationTitle": "Music", "applicationUrl": original},
        )
        self.assertEqual(response.status_code, 200)
        for url in ("https://:5056", "https://music.test:wrong", "https://music.test:65536"):
            with self.subTest(url=url):
                for path, method, fields in (
                    ("/api/settings/melodarr", self.client.post, {"applicationTitle": "Music"}),
                    ("/api/settings/notifications/global", self.client.put, {"enabled": False}),
                ):
                    rejected = method(path, headers=headers, json={**fields, "applicationUrl": url})
                    self.assertEqual(rejected.status_code, 400, path)
                self.assertEqual(get_service("melodarr")["applicationUrl"], original)

    def test_admin_can_view_and_save_melodarr_instance_settings(self):
        token = self.register()

        initial = self.client.get("/api/settings")
        self.assertEqual(initial.status_code, 200)
        melodarr = initial.get_json()["melodarr"]
        self.assertEqual(melodarr["applicationTitle"], "Melodarr")
        self.assertEqual(melodarr["version"], backend_config.APPLICATION_VERSION)
        self.assertEqual(
            melodarr["apiKey"],
            self.app.config["AUTOMATION_API_KEY"],
        )

        without_csrf = self.client.post(
            "/api/settings/melodarr",
            json={
                "applicationTitle": "Family Music",
                "applicationUrl": "https://music.example.com",
            },
        )
        self.assertEqual(without_csrf.status_code, 403)

        saved = self.client.post(
            "/api/settings/melodarr",
            json={
                "applicationTitle": "Family Music",
                "applicationUrl": "https://music.example.com/",
            },
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()["melodarr"]["applicationTitle"], "Family Music")
        self.assertEqual(
            saved.get_json()["melodarr"]["applicationUrl"],
            "https://music.example.com",
        )
        self.assertEqual(
            get_service("melodarr")["applicationUrl"],
            "https://music.example.com",
        )
        self.assertEqual(
            self.client.get("/api/settings/notifications").get_json()["applicationUrl"],
            "https://music.example.com",
        )

    def test_regenerating_api_key_immediately_replaces_resolver_access(self):
        token = self.register()
        old_key = self.app.config["AUTOMATION_API_KEY"]

        rotated = self.client.post(
            "/api/settings/melodarr/api-key/regenerate",
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(rotated.status_code, 200)
        new_key = rotated.get_json()["melodarr"]["apiKey"]
        self.assertNotEqual(new_key, old_key)
        self.assertEqual(get_service("melodarr")["apiKey"], new_key)
        with self.client.session_transaction() as session:
            session.clear()
        payload = {"releaseGroupId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"}
        old_access = self.client.post(
            "/api/v1/animethemes/resolve",
            json=payload,
            headers={"X-Api-Key": old_key},
        )
        new_access = self.client.post(
            "/api/v1/animethemes/resolve",
            json=payload,
            headers={"X-Api-Key": new_key},
        )
        self.assertEqual(old_access.status_code, 401)
        self.assertEqual(new_access.status_code, 200)
        self.assertEqual(new_access.get_json(), {"series": []})

    def test_environment_managed_api_key_cannot_be_regenerated_in_ui(self):
        token = self.register()
        self.app.config["AUTOMATION_API_KEY_MANAGED_BY_ENVIRONMENT"] = True
        original = self.app.config["AUTOMATION_API_KEY"]

        response = self.client.post(
            "/api/settings/melodarr/api-key/regenerate",
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.app.config["AUTOMATION_API_KEY"], original)
        self.assertIn("MELODARR_AUTOMATION_API_KEY", response.get_json()["error"])

    def test_melodarr_settings_validate_title_url_and_payload_shape(self):
        token = self.register()
        headers = {"X-CSRF-Token": token}

        blank_title = self.client.post(
            "/api/settings/melodarr",
            json={"applicationTitle": " ", "applicationUrl": ""},
            headers=headers,
        )
        credential_url = self.client.post(
            "/api/settings/melodarr",
            json={
                "applicationTitle": "Melodarr",
                "applicationUrl": "https://user:secret@example.com",
            },
            headers=headers,
        )
        extra_field = self.client.post(
            "/api/settings/melodarr",
            json={
                "applicationTitle": "Melodarr",
                "applicationUrl": "",
                "apiKey": "caller-must-not-set-this",
            },
            headers=headers,
        )

        self.assertEqual(blank_title.status_code, 400)
        self.assertEqual(credential_url.status_code, 400)
        self.assertEqual(extra_field.status_code, 400)

    def test_legacy_user_key_is_promoted_and_per_user_copies_are_scrubbed(self):
        self.register()
        with db() as connection:
            connection.execute("PRAGMA user_version = 0")
            connection.execute(
                "UPDATE users SET lastfm_api_key = ? WHERE username = ?",
                ("legacy-admin-key", "test-user"),
            )
            connection.execute(
                "INSERT INTO users "
                "(username, password_hash, role, lastfm_api_key, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    "legacy-listener",
                    generate_password_hash("listener-password"),
                    "user",
                    "legacy-user-key",
                    time.time(),
                ),
            )
        write_settings_file({})

        init_db()

        self.assertEqual(get_lastfm_api_key(), "legacy-admin-key")
        with db() as connection:
            remaining = connection.execute(
                "SELECT COUNT(*) AS total FROM users "
                "WHERE lastfm_api_key IS NOT NULL"
            ).fetchone()["total"]
        self.assertEqual(remaining, 0)

    @patch("backend.routes.settings.recommendation_worker.request_refresh")
    @patch("backend.routes.settings.lastfm.get")
    def test_admin_can_save_replace_and_clear_the_shared_lastfm_key(
        self, lastfm_get, request_refresh
    ):
        token = self.register()
        initial = self.client.get("/api/settings")
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.get_json()["lastfm"], {"configured": False})

        saved = self.client.post(
            "/api/settings/lastfm",
            json={"apiKey": "first-shared-key"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(
            saved.get_json()["message"],
            "Last.fm API key saved.",
        )
        self.assertEqual(get_service("lastfm"), {"apiKey": "first-shared-key"})
        lastfm_get.assert_called_once_with(
            "chart.gettopartists",
            "melodarr",
            "first-shared-key",
            limit=1,
            force_refresh=True,
            cache_response=False,
        )

        configured = self.client.get("/api/settings")
        self.assertEqual(
            configured.get_json()["lastfm"],
            {"configured": True},
        )
        self.assertNotIn("first-shared-key", configured.get_data(as_text=True))
        self.assertNotIn("first-shared-key", saved.get_data(as_text=True))

        replaced = self.client.post(
            "/api/settings/lastfm",
            json={"apiKey": "replacement-shared-key"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(replaced.status_code, 200)
        self.assertEqual(
            get_service("lastfm"),
            {"apiKey": "replacement-shared-key"},
        )
        self.assertNotIn(
            "replacement-shared-key",
            replaced.get_data(as_text=True),
        )

        cleared = self.client.post(
            "/api/settings/lastfm",
            json={"apiKey": "   "},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(
            cleared.get_json()["message"],
            "Last.fm API key removed.",
        )
        self.assertFalse(get_service("lastfm"))
        self.assertEqual(
            self.client.get("/api/settings").get_json()["lastfm"],
            {"configured": False},
        )
        self.assertEqual(lastfm_get.call_count, 2)
        self.assertEqual(request_refresh.call_count, 3)

    @patch("backend.routes.settings.lastfm.get")
    def test_shared_lastfm_key_is_validated_and_never_returned(
        self, lastfm_get
    ):
        token = self.register()
        lastfm_get.side_effect = ValueError("Invalid Last.fm API key.")

        invalid = self.client.post(
            "/api/settings/lastfm",
            json={"apiKey": "invalid-shared-key"},
            headers={"X-CSRF-Token": token},
        )
        missing = self.client.post(
            "/api/settings/lastfm",
            json={},
            headers={"X-CSRF-Token": token},
        )
        wrong_type = self.client.post(
            "/api/settings/lastfm",
            json={"apiKey": ["not", "a", "string"]},
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(wrong_type.status_code, 400)
        self.assertFalse(get_service("lastfm"))
        self.assertNotIn(
            "invalid-shared-key",
            invalid.get_data(as_text=True),
        )

    @patch("backend.routes.settings.lastfm.get")
    def test_shared_lastfm_validation_does_not_reflect_provider_text(self, lastfm_get):
        lastfm_get.side_effect = ValueError("sentinel-secret-provider-detail")
        token = self.register()
        with self.assertLogs(self.app.logger.name, level="WARNING") as logs:
            response = self.client.post(
                "/api/settings/lastfm",
                json={"apiKey": "candidate-key"},
                headers={"X-CSRF-Token": token},
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.get_json(), {"error": "Unable to validate the Last.fm API key."}
        )
        self.assertNotIn("sentinel-secret-provider-detail", logs.output[0])
        self.assertFalse(get_service("lastfm"))

    def test_only_administrators_can_manage_the_shared_lastfm_key(self):
        admin_token = self.register()
        with db() as connection:
            connection.execute(
                "INSERT INTO users "
                "(username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                (
                    "ordinary-user",
                    generate_password_hash("listener-password"),
                    "user",
                    time.time(),
                ),
            )
        self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": admin_token},
        )
        login = self.client.post(
            "/api/auth/login",
            json={
                "username": "ordinary-user",
                "password": "listener-password",
            },
        )
        response = self.client.post(
            "/api/settings/lastfm",
            json={"apiKey": "user-supplied-key"},
            headers={"X-CSRF-Token": login.get_json()["csrfToken"]},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_service("lastfm"))

    @patch("backend.routes.settings.musicbrainz.test_connection")
    def test_admin_can_save_and_test_self_hosted_musicbrainz(self, test_connection):
        token = self.register()
        initial = self.client.get("/api/settings")
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.get_json()["musicbrainz"], {
            "baseUrl": "https://musicbrainz.org/ws/2",
            "userAgent": backend_config.USER_AGENT,
            "requestIntervalMs": 1100,
        })

        proposed = {
            "baseUrl": "http://192.168.1.10:5000/ws/2/",
            "userAgent": "Melodarr Self Hosted/1.0",
            "requestIntervalMs": 0,
        }
        saved = self.client.post(
            "/api/settings/musicbrainz",
            json=proposed,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(saved.status_code, 200)
        expected = {**proposed, "baseUrl": proposed["baseUrl"].rstrip("/")}
        self.assertEqual(saved.get_json()["musicbrainz"], expected)
        self.assertEqual(get_service("musicbrainz"), expected)
        self.assertEqual(
            self.client.get("/api/settings").get_json()["musicbrainz"],
            expected,
        )

        test_connection.return_value = {
            "message": "Connected to MusicBrainz WS2.",
            "baseUrl": expected["baseUrl"],
            "latencyMs": 12,
            "recording": {
                "id": musicbrainz.TEST_RECORDING_ID,
                "title": "Intro",
            },
        }
        tested = self.client.post(
            "/api/settings/musicbrainz/test",
            json=proposed,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(tested.status_code, 200)
        self.assertEqual(tested.get_json()["latencyMs"], 12)
        test_connection.assert_called_once_with(proposed)

    def test_invalid_musicbrainz_settings_are_not_saved(self):
        token = self.register()
        valid = {
            "baseUrl": "http://musicbrainz.local:5000/ws/2",
            "userAgent": "Melodarr Test/1.0",
            "requestIntervalMs": 0,
        }
        invalid_values = (
            {**valid, "baseUrl": "ftp://musicbrainz.local/ws/2"},
            {**valid, "userAgent": "   "},
            {**valid, "requestIntervalMs": -1},
            {**valid, "requestIntervalMs": 1.5},
        )

        for values in invalid_values:
            with self.subTest(values=values):
                response = self.client.post(
                    "/api/settings/musicbrainz",
                    json=values,
                    headers={"X-CSRF-Token": token},
                )
                self.assertEqual(response.status_code, 400)
        self.assertIsNone(get_service("musicbrainz"))

    @patch("backend.routes.settings.plex_history_worker.request_full_sync")
    @patch("backend.routes.settings.lidarr_library_worker.request_scan")
    @patch("backend.routes.settings.plex_metadata_worker.request_enrichment")
    @patch("backend.routes.settings.plex_worker.request_full_scan")
    @patch("backend.routes.settings.plex_worker.request_recent_scan")
    @patch("backend.routes.settings.lidarr_search_worker.request_work")
    @patch("backend.routes.settings.recommendation_worker.request_refresh")
    def test_jobs_are_listed_and_can_be_manually_queued(
        self, request_refresh, request_work, request_recent, request_full,
        request_enrichment, request_lidarr_scan, request_history,
    ):
        token = self.register()
        response = self.client.get("/api/settings/maintenance")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [job["id"] for job in response.get_json()["jobs"]],
            [
                "recommendations",
                "followed-releases",
                "lidarr-followups",
                "lidarr-library",
                "plex-recent",
                "plex-full",
                "plex-metadata",
                "plex-history",
            ],
        )
        job_rows = response.get_json()["jobs"]
        self.assertEqual(
            [job["name"] for job in job_rows],
            [
                "Recommendation Refresh",
                "Followed Artist Releases",
                "Lidarr Search Follow-Ups",
                "Lidarr Library Scan",
                "Plex Recently Added Scan",
                "Plex Full Library Scan",
                "Plex MusicBrainz Enrichment",
                "Plex Listening History",
            ],
        )
        jobs = {job["id"]: job for job in job_rows}
        self.assertEqual(jobs["followed-releases"]["artists"], 0)
        catalog_refresh = self.client.post(
            "/api/settings/jobs/followed-releases/run", headers={"X-CSRF-Token": token},
        )
        self.assertEqual(catalog_refresh.status_code, 200)
        self.assertEqual(catalog_refresh.get_json()["queued"], 0)
        self.assertEqual(backend_config.LIDARR_LIBRARY_SCAN_INTERVAL, 2 * 60)
        self.assertEqual(backend_config.PLEX_RECENT_SCAN_INTERVAL, 3 * 60)
        self.assertEqual(jobs["lidarr-library"]["schedule"], "Every 2 minutes")
        self.assertEqual(jobs["plex-recent"]["schedule"], "Every 3 minutes")
        self.assertEqual(jobs["plex-history"]["schedule"], "Every 24 hours")

        recommendation = self.client.post(
            "/api/settings/jobs/recommendations/run",
            headers={"X-CSRF-Token": token},
        )
        lidarr = self.client.post(
            "/api/settings/jobs/lidarr-followups/run",
            headers={"X-CSRF-Token": token},
        )
        lidarr_library = self.client.post(
            "/api/settings/jobs/lidarr-library/run",
            headers={"X-CSRF-Token": token},
        )
        recent = self.client.post(
            "/api/settings/jobs/plex-recent/run",
            headers={"X-CSRF-Token": token},
        )
        full = self.client.post(
            "/api/settings/jobs/plex-full/run",
            headers={"X-CSRF-Token": token},
        )
        enrichment = self.client.post(
            "/api/settings/jobs/plex-metadata/run",
            headers={"X-CSRF-Token": token},
        )
        history = self.client.post(
            "/api/settings/jobs/plex-history/run",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(recommendation.status_code, 200)
        self.assertEqual(lidarr.status_code, 200)
        self.assertEqual(lidarr_library.status_code, 200)
        self.assertEqual(recent.status_code, 200)
        self.assertEqual(full.status_code, 200)
        self.assertEqual(enrichment.status_code, 200)
        self.assertEqual(history.status_code, 200)
        request_refresh.assert_called_once_with()
        request_work.assert_called_once_with()
        request_lidarr_scan.assert_called_once_with()
        request_recent.assert_called_once_with()
        request_full.assert_called_once_with()
        request_enrichment.assert_called_once_with()
        request_history.assert_called_once_with()

    def test_raw_plex_tokens_are_not_accepted_by_settings(self):
        token = self.register()
        response = self.client.post(
            "/api/settings/plex",
            json={"url": "http://plex:32400", "token": "manually-copied-token"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 405)

    @patch("backend.routes.settings.plex_worker.request_full_scan")
    def test_flushing_plex_library_cache_queues_a_full_scan(self, request_full_scan):
        token = self.register()
        with cache_db() as connection:
            connection.executemany(
                "INSERT INTO api_cache (cache_key, value, expires_at) VALUES (?, ?, ?)",
                [
                    ("plex-library:test", "{}", time.time() + 60),
                    ("plex-guid:test", "{}", time.time() + 60),
                ],
            )
        response = self.client.post(
            "/api/settings/cache/plex-library/flush",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200)
        with cache_db() as connection:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM api_cache WHERE cache_key LIKE 'plex-library:%' "
                "OR cache_key LIKE 'plex-guid:%'"
            ).fetchone())
        request_full_scan.assert_called_once_with()

    @patch("backend.routes.settings.recommendation_worker.request_refresh")
    def test_cache_stats_and_targeted_flushes(self, request_refresh):
        token = self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
            connection.execute(
                "INSERT INTO recommendation_cache (user_id, value, refreshed_at) "
                "VALUES (?, ?, ?)",
                (user_id, json.dumps({"artists": [1]}), time.time()),
            )
        with cache_db() as connection:
            connection.execute(
                "INSERT INTO api_cache (cache_key, value, expires_at) VALUES (?, ?, ?)",
                ("musicbrainz-metadata:test", json.dumps({"name": "cached"}), time.time() + 60),
            )
        os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
        artwork_path = os.path.join(ARTWORK_CACHE_DIRECTORY, "maintenance-test.jpg")
        with open(artwork_path, "wb") as file:
            file.write(b"artwork")

        caches = self.client.get("/api/settings/maintenance").get_json()["caches"]
        self.assertEqual(
            [cache["id"] for cache in caches],
            [
                "musicbrainz-search",
                "musicbrainz-metadata",
                "musicbrainz-artist-revalidation",
                "listenbrainz-metadata",
                "lastfm",
                "lidarr-options",
                "lidarr-library",
                "lidarr-artist-metadata",
                "plex-library",
                "plex-guid",
                "recommendations",
                "artwork",
            ],
        )
        self.assertEqual(
            [cache["name"] for cache in caches],
            [
                "MusicBrainz Search",
                "MusicBrainz Metadata",
                "MusicBrainz Artist Revalidation",
                "ListenBrainz Metadata",
                "Last.fm",
                "Lidarr Options",
                "Lidarr Library Availability",
                "Lidarr Artist Metadata",
                "Plex Library Inventory",
                "Plex GUID Mappings",
                "Assembled Recommendations",
                "Artwork Files",
            ],
        )
        by_id = {cache["id"]: cache for cache in caches}
        self.assertEqual(by_id["musicbrainz-metadata"]["entries"], 1)
        self.assertEqual(by_id["recommendations"]["entries"], 1)
        self.assertGreaterEqual(by_id["artwork"]["entries"], 1)

        for cache_id in ("musicbrainz-metadata", "recommendations", "artwork"):
            response = self.client.post(
                f"/api/settings/cache/{cache_id}/flush",
                headers={"X-CSRF-Token": token},
            )
            self.assertEqual(response.status_code, 200)

        with cache_db() as connection:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM api_cache WHERE cache_key LIKE 'musicbrainz-metadata:%'"
            ).fetchone())
        with db() as connection:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM recommendation_cache"
            ).fetchone())
        self.assertFalse(os.path.exists(artwork_path))
        request_refresh.assert_called_once_with()
