import gzip
import os
from unittest.mock import patch

from tests._test_environment import TEST_DATA

# isort: split

from tests.helpers import (
    DatabaseTestCase,
    Response,
    encoded_image,
)


class CompressionTests(DatabaseTestCase):
    def test_precompressed_static_asset_is_served_without_runtime_compression(self):
        source_path = os.path.join(TEST_DATA.name, "precompressed.js")
        with open(f"{source_path}.br", "wb") as file:
            file.write(b"build-time-brotli")

        with patch("backend.application.safe_join", return_value=source_path):
            response = self.client.get(
                "/static/app.js?v=123456abcdef",
                headers={"Accept-Encoding": "br, gzip"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"build-time-brotli")
        self.assertEqual(response.headers["Content-Encoding"], "br")
        self.assertIn("immutable", response.headers["Cache-Control"])
        self.assertIn("Accept-Encoding", response.headers["Vary"])
        response.close()

    def test_stable_asset_urls_revalidate_after_a_deployment(self):
        for path in ("/static/site.webmanifest", "/static/index.html", "/favicon.ico"):
            for encoding in ("identity", "br, gzip"):
                with self.subTest(path=path, encoding=encoding), self.client.get(
                    path, headers={"Accept-Encoding": encoding}
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.cache_control.no_cache)
                    self.assertFalse(response.cache_control.immutable)
                    self.assertNotIn("Expires", response.headers)

    @patch("backend.routes.library.plex.cached_library_snapshot")
    @patch("backend.routes.library.get_service")
    def test_large_json_is_gzipped_only_when_the_client_accepts_it(
        self, get_service_mock, cached_snapshot
    ):
        get_service_mock.return_value = {"url": "http://plex:32400", "token": "token"}
        cached_snapshot.return_value = {
            "artists": [
                {"name": f"Artist {index}", "section": "Music", "url": "u"}
                for index in range(400)
            ],
            "releaseGroups": [],
            "scannedAt": 1,
        }
        self.register()

        compressed = self.client.get(
            "/api/library", headers={"Accept-Encoding": "gzip"}
        )
        plain = self.client.get("/api/library", headers={"Accept-Encoding": ""})

        self.assertEqual(compressed.headers.get("Content-Encoding"), "gzip")
        self.assertIsNone(plain.headers.get("Content-Encoding"))
        self.assertIn("Accept-Encoding", compressed.headers.get("Vary", ""))
        self.assertIn("Accept-Encoding", plain.headers.get("Vary", ""))
        self.assertEqual(
            gzip.decompress(compressed.data),
            plain.data,
        )
        self.assertLess(len(compressed.data), len(plain.data))

    def test_small_responses_are_not_compressed(self):
        response = self.client.get(
            "/api/auth/status", headers={"Accept-Encoding": "gzip"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.headers.get("Content-Encoding"))

    @patch("backend.routes.library.plex.cached_library_snapshot")
    @patch("backend.routes.library.get_service")
    def test_gzip_with_zero_quality_is_not_used(
        self, get_service_mock, cached_snapshot
    ):
        get_service_mock.return_value = {
            "url": "http://plex:32400",
            "token": "token",
        }
        cached_snapshot.return_value = {
            "artists": [{"name": "Artist"} for _ in range(400)],
            "releaseGroups": [],
        }
        self.register()

        response = self.client.get(
            "/api/library",
            headers={"Accept-Encoding": "gzip;q=0"},
        )

        self.assertIsNone(response.headers.get("Content-Encoding"))

    @patch("backend.artwork_cache.requests.get")
    def test_streamed_artwork_is_never_recompressed(self, get):
        mbid = "12121212-1212-1212-1212-121212121212"
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(encoded_image(600),),
        )
        self.register()

        response = self.client.get(
            f"/api/artwork/release-group/{mbid}?size=card",
            headers={"Accept-Encoding": "gzip"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.headers.get("Content-Encoding"))
        response.close()
