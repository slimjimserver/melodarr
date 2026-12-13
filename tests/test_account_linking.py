from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch

import requests

from backend.storage import (
    db,
    save_service,
)
from tests.helpers import DatabaseTestCase, Response


class ListenBrainzLinkingTests(DatabaseTestCase):
    def link(self, token):
        return self.client.post(
            "/api/account/settings",
            json={"username": "bitemyear"},
            headers={"X-CSRF-Token": token},
        )

    def saved_username(self):
        with db() as connection:
            row = connection.execute(
                "SELECT listenbrainz_username FROM users WHERE username = ?",
                ("test-user",),
            ).fetchone()
        return row["listenbrainz_username"]

    @patch("backend.routes.account.recommendation_worker.request_refresh")
    @patch("backend.routes.account.listenbrainz.user_listen_count")
    def test_valid_username_is_saved_and_refresh_is_queued(
        self, listen_count, request_refresh
    ):
        listen_count.return_value = Response(200, {"payload": {"count": 10}})
        token = self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = ?", ("test-user",)
            ).fetchone()["id"]
            connection.execute(
                "INSERT INTO recommendation_cache (user_id, value, refreshed_at) "
                "VALUES (?, ?, ?)",
                (user_id, '{"artists": []}', 0),
            )

        response = self.link(token)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["validationDeferred"])
        self.assertEqual(self.saved_username(), "bitemyear")
        with db() as connection:
            cache = connection.execute(
                "SELECT 1 FROM recommendation_cache WHERE user_id = ?", (user_id,)
            ).fetchone()
        self.assertIsNone(cache)
        request_refresh.assert_called_once_with()

    @patch("backend.routes.account.listenbrainz.user_listen_count")
    def test_confirmed_missing_username_is_rejected(self, listen_count):
        listen_count.return_value = Response(404)
        response = self.link(self.register())
        self.assertEqual(response.status_code, 404)
        self.assertIsNone(self.saved_username())

    @patch("backend.routes.account.listenbrainz.user_listen_count")
    def test_transient_failure_defers_validation_and_saves(self, listen_count):
        private_url = (
            "https://api.listenbrainz.example/user/"
            "bitemyear/listen-count?token=sentinel-secret"
        )
        error = requests.HTTPError(f"HTTP 503 for url: {private_url}")
        error.response = Response(503)
        listen_count.side_effect = error
        with self.assertLogs(level="WARNING") as logs:
            response = self.link(self.register())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["validationDeferred"])
        self.assertEqual(self.saved_username(), "bitemyear")
        rendered = "\n".join(logs.output)
        self.assertIn("validation deferred", rendered)
        self.assertIn("HTTPError HTTP 503", rendered)
        for private_value in (
            "bitemyear",
            "sentinel-secret",
            private_url,
            "HTTP 503 for url",
        ):
            self.assertNotIn(private_value, rendered)


class LastFmLinkingTests(DatabaseTestCase):
    def saved_lastfm_fields(self):
        with db() as connection:
            return connection.execute(
                "SELECT lastfm_username, lastfm_api_key "
                "FROM users WHERE username = ?",
                ("test-user",),
            ).fetchone()

    @patch("backend.routes.account.recommendation_worker.request_refresh")
    @patch("backend.routes.account.lastfm.get")
    def test_user_saves_only_a_username_with_the_shared_key(
        self, lastfm_get, request_refresh
    ):
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        token = self.register()

        response = self.client.post(
            "/api/account/lastfm",
            json={"username": "personal-listener"},
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["message"],
            "Last.fm account saved.",
        )
        lastfm_get.assert_called_once_with(
            "user.getinfo",
            "personal-listener",
            "admin-shared-key",
        )
        saved = self.saved_lastfm_fields()
        self.assertEqual(saved["lastfm_username"], "personal-listener")
        self.assertIsNone(saved["lastfm_api_key"])
        account = self.client.get("/api/account/settings")
        self.assertEqual(account.get_json()["lastfmUsername"], "personal-listener")
        self.assertTrue(account.get_json()["lastfmConfigured"])
        self.assertNotIn("admin-shared-key", account.get_data(as_text=True))
        self.assertNotIn("apiKey", account.get_data(as_text=True))
        request_refresh.assert_called_once_with()

    @patch("backend.routes.account.lastfm.get")
    def test_username_requires_an_admin_configured_shared_key(self, lastfm_get):
        response = self.client.post(
            "/api/account/lastfm",
            json={"username": "personal-listener"},
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json(),
            {"error": "Last.fm is not configured. Ask an administrator to add the API key."},
        )
        self.assertIsNone(self.saved_lastfm_fields()["lastfm_username"])
        lastfm_get.assert_not_called()

    @patch("backend.routes.account.lastfm.get")
    def test_provider_error_is_not_reflected_when_linking(self, lastfm_get):
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        lastfm_get.side_effect = ValueError("sentinel-secret-provider-detail")

        with self.assertLogs(self.app.logger.name, level="WARNING") as logs:
            response = self.client.post(
                "/api/account/lastfm",
                json={"username": "personal-listener"},
                headers={"X-CSRF-Token": self.register()},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json(), {"error": "Unable to link Last.fm account."})
        self.assertNotIn("sentinel-secret-provider-detail", response.get_data(as_text=True))
        self.assertIsNone(self.saved_lastfm_fields()["lastfm_username"])
        self.assertIn("Last.fm account linking failed", logs.output[0])
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("sentinel-secret-provider-detail", logs.output[0])

    @patch("backend.routes.account.recommendation_worker.request_refresh")
    @patch("backend.routes.account.lastfm.get")
    def test_user_can_clear_their_username_without_supplying_a_key(
        self, lastfm_get, request_refresh
    ):
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        token = self.register()
        with db() as connection:
            connection.execute(
                "UPDATE users SET lastfm_username = ?, lastfm_api_key = ? "
                "WHERE username = ?",
                ("old-listener", "legacy-user-key", "test-user"),
            )

        response = self.client.post(
            "/api/account/lastfm",
            json={"username": " "},
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["message"],
            "Last.fm account removed.",
        )
        saved = self.saved_lastfm_fields()
        self.assertIsNone(saved["lastfm_username"])
        self.assertIsNone(saved["lastfm_api_key"])
        lastfm_get.assert_not_called()
        request_refresh.assert_called_once_with()
