from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import os
import tempfile
from contextlib import contextmanager
from unittest.mock import patch

from backend import config as backend_config
from backend import instance_settings
from backend import storage as storage_module
from backend.application import MAX_REQUEST_BODY_BYTES
from tests.helpers import DatabaseTestCase


class ApplicationFactoryTests(DatabaseTestCase):
    def test_factory_registers_every_application_route_once(self):
        rules = [rule for rule in self.app.url_map.iter_rules() if rule.endpoint != "static"]
        route_methods = {
            (rule.rule, method)
            for rule in rules
            for method in rule.methods
            if method not in {"HEAD", "OPTIONS"}
        }
        self.assertEqual(len(rules), 147)
        self.assertEqual(len(route_methods), 147)
        self.assertIn(("/api/settings/maintenance/lidarr-followups", "GET"), route_methods)
        self.assertIn(
            ("/api/settings/maintenance/lidarr-followups/<int:job_id>", "DELETE"), route_methods,
        )
        self.assertIn(("/api/requests/<int:request_id>", "DELETE"), route_methods)
        self.assertIn(("/api/admin/requests/delete", "POST"), route_methods)
        self.assertIn(("/discover/following", "GET"), route_methods)
        self.assertIn(("/discover/albums-of-the-week", "GET"), route_methods)
        self.assertIn(("/discover/popular-albums", "GET"), route_methods)
        self.assertIn(("/api/me/discover", "GET"), route_methods)
        self.assertIn(("/api/me/discover/layout", "PUT"), route_methods)
        self.assertIn(("/api/me/upcoming-releases", "GET"), route_methods)
        self.assertTrue({
            ("/api/me/followed-artists/<mbid>", method) for method in ("GET", "PUT", "DELETE")
        } <= route_methods)
        self.assertIn(("/api/me/followed-artists", "GET"), route_methods)
        self.assertIn(("/api/me/new-releases", "GET"), route_methods)
        self.assertIn(("/api/rooms/sessions", "GET"), route_methods)
        self.assertIn(("/api/rooms/<code>/diagnostics", "GET"), route_methods)
        self.assertIn(("/api/rooms/<code>/plex-artwork/<cache_key>", "GET"), route_methods)
        self.assertEqual(
            {route for route in route_methods if route[0].startswith("/api/discover")},
            {("/api/discover", "GET"), ("/api/discover/charts", "GET"),
             ("/api/discover/albums-of-the-week", "GET")},
        )
        self.assertIn(("/api/music/artist/<mbid>/similar", "GET"), route_methods)
        self.assertIn(("/api/music/artist/<mbid>/release-popularity", "GET"), route_methods)
        self.assertIn(("/api/music/recording/<mbid>/acquisition", "GET"), route_methods)
        self.assertIn(
            ("/api/music/release-groups/availability", "GET"),
            route_methods,
        )
        self.assertIn(("/api/v1/animethemes/resolve", "POST"), route_methods)
        self.assertIn(("/api/settings/musicbrainz", "POST"), route_methods)
        self.assertIn(("/api/settings/musicbrainz/test", "POST"), route_methods)
        self.assertIn(("/api/settings/melodarr", "POST"), route_methods)
        self.assertIn(
            ("/api/settings/melodarr/api-key/regenerate", "POST"),
            route_methods,
        )
        notification_routes = {
            ("/api/settings/notifications", "GET"),
            ("/api/settings/notifications", "PUT"),
            ("/api/settings/notifications/global", "PUT"),
            ("/api/settings/notifications/email", "PUT"),
            ("/api/settings/notifications/web-push", "PUT"),
            ("/api/settings/notifications/email/test", "POST"),
            ("/api/settings/notifications/web-push/test", "POST"),
            ("/api/account/notifications", "GET"),
            ("/api/account/notifications", "PUT"),
            ("/api/account/notifications/subscriptions", "POST"),
            ("/api/account/notifications/subscriptions/<int:subscription_id>", "DELETE"),
            ("/api/account/notifications/mutes/<kind>/<mbid>", "GET"),
            ("/api/account/notifications/mutes/<kind>/<mbid>", "PUT"),
            ("/service-worker.js", "GET"),
        }
        self.assertTrue(notification_routes <= route_methods)
        self.assertIn(("/settings/notifications", "GET"), route_methods)

    def test_factory_applies_test_configuration(self):
        self.assertTrue(self.app.config["TESTING"])
        self.assertEqual(self.app.config["SECRET_KEY"], "test-secret")
        self.assertEqual(
            self.app.config["MAX_CONTENT_LENGTH"],
            MAX_REQUEST_BODY_BYTES,
        )

    def test_anonymous_json_body_at_limit_is_accepted(self):
        prefix = b'{"username":"missing-user","password":"'
        suffix = b'"}'
        body = (
            prefix
            + (b"x" * (MAX_REQUEST_BODY_BYTES - len(prefix) - len(suffix)))
            + suffix
        )
        self.assertEqual(len(body), MAX_REQUEST_BODY_BYTES)

        response = self.client.post(
            "/api/auth/login",
            data=body,
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.get_json(),
            {"error": "Invalid username or password."},
        )

    def test_anonymous_oversized_json_body_returns_api_error(self):
        response = self.client.post(
            "/api/auth/login",
            json={
                "username": "missing-user",
                "password": "x" * MAX_REQUEST_BODY_BYTES,
            },
        )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.mimetype, "application/json")
        self.assertEqual(
            response.get_json(),
            {"error": "Request body is too large."},
        )

    def test_authenticated_oversized_json_body_returns_api_error(self):
        csrf_token = self.register()

        response = self.client.post(
            "/api/settings/melodarr",
            json={"applicationTitle": "x" * MAX_REQUEST_BODY_BYTES},
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.mimetype, "application/json")
        self.assertEqual(
            response.get_json(),
            {"error": "Request body is too large."},
        )

    def test_automation_api_key_uses_the_environment_configuration(self):
        with patch.dict(
            os.environ,
            {"MELODARR_AUTOMATION_API_KEY": "a" * 32},
        ):
            self.assertEqual(backend_config.load_automation_api_key(), "a" * 32)

        with patch.dict(
            os.environ,
            {"MELODARR_AUTOMATION_API_KEY": "too-short"},
        ):
            with self.assertRaisesRegex(RuntimeError, "at least 32 characters"):
                backend_config.load_automation_api_key()

    def test_first_start_api_key_is_generated_once_and_persisted(self):
        with tempfile.TemporaryDirectory(prefix="melodarr-api-key-") as directory:
            settings_path = os.path.join(directory, "settings.json")
            with patch.object(storage_module, "SETTINGS_FILE", settings_path):
                storage_module._settings_cache_signature = None
                storage_module._settings_cache_value = None
                first = instance_settings.ensure_instance_settings()
                second = instance_settings.ensure_instance_settings()

                self.assertGreaterEqual(len(first["apiKey"]), 32)
                self.assertEqual(first["apiKey"], second["apiKey"])
                self.assertEqual(
                    storage_module.get_service("melodarr")["apiKey"],
                    first["apiKey"],
                )
            storage_module._settings_cache_signature = None
            storage_module._settings_cache_value = None

    def test_environment_api_key_is_not_copied_to_persistent_settings(self):
        override = "environment-owned-api-key-0123456789"
        with tempfile.TemporaryDirectory(prefix="melodarr-api-key-") as directory:
            settings_path = os.path.join(directory, "settings.json")
            with patch.object(storage_module, "SETTINGS_FILE", settings_path):
                storage_module._settings_cache_signature = None
                storage_module._settings_cache_value = None
                result = instance_settings.ensure_instance_settings(override)

                self.assertEqual(result["apiKey"], override)
                self.assertTrue(result["apiKeyManagedByEnvironment"])
                self.assertNotIn(
                    "apiKey",
                    storage_module.get_service("melodarr"),
                )
            storage_module._settings_cache_signature = None
            storage_module._settings_cache_value = None

    def test_failed_secret_write_removes_partial_files_and_allows_retry(self):
        @contextmanager
        def disk_full(*args, **kwargs):
            with tempfile.NamedTemporaryFile(*args, **kwargs) as file:
                yield file
                raise OSError("disk full")

        with tempfile.TemporaryDirectory() as directory, patch.object(
            backend_config, "SECRET_KEY_FILE", os.path.join(directory, "session-secret.key")
        ), patch.dict(os.environ, {"MELODARR_SECRET_KEY": ""}):
            with patch.object(backend_config, "NamedTemporaryFile", disk_full), self.assertRaises(OSError):
                backend_config.load_session_secret()
            self.assertEqual(os.listdir(directory), [])
            self.assertEqual(backend_config.load_session_secret(), backend_config.load_session_secret())

    def test_empty_session_secret_file_is_replaced(self):
        with tempfile.TemporaryDirectory(prefix="melodarr-secret-") as directory:
            secret_path = os.path.join(directory, "session-secret.key")
            with open(secret_path, "w", encoding="utf-8") as file:
                file.write(" \n")

            with patch.object(
                backend_config,
                "SECRET_KEY_FILE",
                secret_path,
            ):
                secret = backend_config.load_session_secret()

            self.assertEqual(len(secret), 96)
            self.assertTrue(secret)
            with open(secret_path, encoding="utf-8") as file:
                self.assertEqual(file.read(), secret)

    def test_anime_and_series_bookmarks_serve_the_application(self):
        self.register()
        for url in ("/anime/switching-anime", "/series/fixture-series"):
            with self.subTest(url=url), self.client.get(url) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "text/html")
                self.assertEqual(response.data, self.client.get("/").data)

    def test_legacy_manifest_url_redirects_to_the_active_manifest(self):
        response = self.client.get("/manifest.webmanifest")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/static/site.webmanifest")

    def test_conventional_icon_urls_serve_canonical_brand_assets(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cases = (
            ("/favicon.ico", "melodarr.svg"),
            ("/apple-touch-icon.png", "melodarr-180.png"),
        )

        for url, filename in cases:
            with self.subTest(url=url):
                with self.client.get(url) as response:
                    with open(
                        os.path.join(project_root, "frontend", "icons", filename),
                        "rb",
                    ) as file:
                        expected = file.read()

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data, expected)
