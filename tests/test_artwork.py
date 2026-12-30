from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import io
import os
import tempfile
import time
from threading import Event, Thread
from unittest.mock import patch

import requests
from PIL import Image

from backend import artwork_cache
from backend.config import ARTWORK_CACHE_DIRECTORY
from tests.helpers import DatabaseTestCase, Response, encoded_image


class ArtworkCacheTests(DatabaseTestCase):
    @patch("backend.artwork_cache.requests.get")
    def test_oversized_authenticated_artwork_does_not_redirect_or_poison_cache(self, get):
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"}, chunks=(b"too-large",),
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(artwork_cache, "ARTWORK_CACHE_DIRECTORY", directory),
            patch.object(artwork_cache, "ARTWORK_MAX_DOWNLOAD_BYTES", 4),
            self.app.test_request_context(),
        ):
            result = self.app.make_response(artwork_cache.cached_artwork(
                "plex-artist-oversized", "http://plex:32400/thumbnail",
                headers={"X-Plex-Token": "private-token"},
            ))
            self.assertEqual(result.status_code, 502)
            self.assertNotIn("Location", result.headers)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            self.assertEqual(os.listdir(directory), [])

    @patch("backend.artwork_cache.requests.get")
    def test_authenticated_artwork_rejects_provider_redirect(self, get):
        get.return_value = Response(
            307,
            headers={"Location": "https://other.test/private-artwork"},
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(artwork_cache, "ARTWORK_CACHE_DIRECTORY", directory),
            self.app.test_request_context(),
        ):
            result = self.app.make_response(artwork_cache.cached_artwork(
                "plex-artist-redirect",
                "http://plex:32400/thumbnail",
                headers={"X-Plex-Token": "private-token"},
            ))

        self.assertEqual(result.status_code, 502)
        self.assertNotIn("Location", result.headers)
        get.assert_called_once()
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(
            get.call_args.kwargs["headers"],
            {"X-Plex-Token": "private-token"},
        )

    def artwork_url(self, mbid):
        return f"/api/artwork/release-group/{mbid}"

    @patch("backend.artwork_cache.trim_artwork_cache")
    @patch(
        "backend.artwork_cache._estimated_artwork_cache_size",
        return_value=artwork_cache.ARTWORK_CACHE_HIGH_WATER_BYTES + 1,
    )
    @patch("backend.artwork_cache.time.monotonic", return_value=100.0)
    def test_artwork_trim_runs_at_most_once_per_interval(
        self, monotonic, estimated_size, trim
    ):
        original_last_trim = artwork_cache._last_trim_at
        artwork_cache._last_trim_at = None
        try:
            self.assertTrue(artwork_cache.maybe_trim_artwork_cache())
            self.assertFalse(artwork_cache.maybe_trim_artwork_cache())
            trim.assert_called_once_with()

            monotonic.return_value += artwork_cache.ARTWORK_CACHE_TRIM_INTERVAL + 1
            self.assertTrue(artwork_cache.maybe_trim_artwork_cache())
            self.assertEqual(trim.call_count, 2)
        finally:
            artwork_cache._last_trim_at = original_last_trim

    @patch("backend.artwork_cache.trim_artwork_cache")
    @patch("backend.artwork_cache._estimated_artwork_cache_size")
    def test_artwork_trim_skips_directory_scan_below_high_water(
        self, estimated_size, trim
    ):
        estimated_size.return_value = artwork_cache.ARTWORK_CACHE_HIGH_WATER_BYTES

        self.assertFalse(artwork_cache.maybe_trim_artwork_cache())

        trim.assert_not_called()

    def test_artwork_size_estimate_updates_without_repeated_scans(self):
        cache_key = "release-group-size-accounting"
        os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
        final_path = os.path.join(ARTWORK_CACHE_DIRECTORY, f"{cache_key}.jpg")

        with patch(
            "backend.artwork_cache._scan_evictable_entries",
            return_value=[(0, 100, "existing.jpg")],
        ) as scan:
            self.assertEqual(artwork_cache._estimated_artwork_cache_size(), 100)

            with tempfile.NamedTemporaryFile(
                "wb", dir=ARTWORK_CACHE_DIRECTORY, delete=False
            ) as file:
                first_temporary = file.name
                file.write(b"12345")
            artwork_cache._replace_cache_file(first_temporary, final_path)
            self.assertEqual(artwork_cache._estimated_artwork_cache_size(), 105)

            with tempfile.NamedTemporaryFile(
                "wb", dir=ARTWORK_CACHE_DIRECTORY, delete=False
            ) as file:
                second_temporary = file.name
                file.write(b"12")
            artwork_cache._replace_cache_file(second_temporary, final_path)
            self.assertEqual(artwork_cache._estimated_artwork_cache_size(), 102)

        scan.assert_called_once_with()

    @patch("backend.artwork_cache.requests.get")
    def test_concurrent_cache_misses_share_one_download(self, get):
        cache_key = "release-group-concurrent-download"
        download_started = Event()
        release_download = Event()

        def fetch(*args, **kwargs):
            download_started.set()
            self.assertTrue(release_download.wait(2))
            return Response(
                headers={"Content-Type": "image/jpeg"},
                chunks=(b"shared-image",),
            )

        get.side_effect = fetch
        responses = []

        def request_artwork():
            with self.app.test_request_context():
                response = artwork_cache.cached_artwork(
                    cache_key, "https://images.example/shared.jpg"
                )
                response.direct_passthrough = False
                responses.append((response.status_code, response.get_data()))
                response.close()

        first = Thread(target=request_artwork)
        second = Thread(target=request_artwork)
        first.start()
        self.assertTrue(download_started.wait(2))
        second.start()
        time.sleep(0.05)
        self.assertEqual(get.call_count, 1)
        release_download.set()
        first.join(2)
        second.join(2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(get.call_count, 1)
        self.assertEqual(responses, [(200, b"shared-image"), (200, b"shared-image")])
        self.assertNotIn(cache_key, artwork_cache._key_locks)

    def test_concurrent_variant_misses_share_one_resize(self):
        cache_key = "release-group-concurrent-resize"
        os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
        original_path = os.path.join(ARTWORK_CACHE_DIRECTORY, f"{cache_key}.jpg")
        with open(original_path, "wb") as file:
            file.write(encoded_image(1000))

        resize_started = Event()
        release_resize = Event()
        actual_build = artwork_cache.build_artwork_variant

        def build_variant(*args, **kwargs):
            resize_started.set()
            self.assertTrue(release_resize.wait(2))
            return actual_build(*args, **kwargs)

        responses = []

        def request_artwork():
            with self.app.test_request_context():
                response = artwork_cache.cached_artwork(
                    cache_key, None, size="thumb"
                )
                response.direct_passthrough = False
                responses.append((response.status_code, response.get_data()))
                response.close()

        with patch(
            "backend.artwork_cache.build_artwork_variant",
            side_effect=build_variant,
        ) as build:
            first = Thread(target=request_artwork)
            second = Thread(target=request_artwork)
            first.start()
            self.assertTrue(resize_started.wait(2))
            second.start()
            time.sleep(0.05)
            self.assertEqual(build.call_count, 1)
            release_resize.set()
            first.join(2)
            second.join(2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(build.call_count, 1)
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(responses[0], responses[1])
        self.assertNotIn(cache_key, artwork_cache._key_locks)

    @patch("backend.artwork_cache.requests.get")
    def test_downloaded_artwork_is_served_from_disk_on_next_request(self, get):
        mbid = "33333333-3333-3333-3333-333333333333"
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(b"cover-", b"bytes"),
        )
        self.register()

        first = self.client.get(self.artwork_url(mbid))
        second = self.client.get(self.artwork_url(mbid))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data, b"cover-bytes")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.data, b"cover-bytes")
        get.assert_called_once()
        self.assertTrue(os.path.isfile(os.path.join(
            ARTWORK_CACHE_DIRECTORY,
            f"release-group-{mbid}.jpg",
        )))
        first.close()
        second.close()

    @patch("backend.routes.artwork.lidarr.artist_image_url")
    @patch("backend.artwork_cache.requests.get")
    def test_large_artist_artwork_reuses_disk_cache_without_lidarr_lookup(
        self, get, artist_image_url
    ):
        mbid = "66666666-6666-6666-6666-666666666666"
        artist_image_url.return_value = "https://images.example/artist.jpg"
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(b"artist-image",),
        )
        self.register()

        thumbnail = self.client.get(f"/api/artwork/artist/{mbid}")
        large = self.client.get(f"/api/artwork/artist/{mbid}/large")

        self.assertEqual(thumbnail.status_code, 200)
        self.assertEqual(large.status_code, 200)
        artist_image_url.assert_called_once_with(mbid)
        get.assert_called_once()
        thumbnail.close()
        large.close()

    @patch("backend.artwork_cache.requests.get")
    def test_missing_artwork_uses_negative_cache(self, get):
        mbid = "44444444-4444-4444-4444-444444444444"
        get.return_value = Response(404)
        self.register()

        first = self.client.get(self.artwork_url(mbid))
        second = self.client.get(self.artwork_url(mbid))

        self.assertEqual(first.status_code, 404)
        self.assertEqual(second.status_code, 404)
        get.assert_called_once()
        self.assertTrue(os.path.isfile(os.path.join(
            ARTWORK_CACHE_DIRECTORY,
            f"release-group-{mbid}.miss",
        )))

    def test_negative_cache_removes_expired_markers_and_caps_fresh_entries(self):
        with tempfile.TemporaryDirectory(prefix="melodarr-artwork-misses-") as directory:
            timestamps = {
                "expired.miss": 899,
                "oldest.miss": 920,
                "middle.miss": 940,
                "newest.miss": 960,
            }
            for name, modified_at in timestamps.items():
                path = os.path.join(directory, name)
                with open(path, "w", encoding="utf-8"):
                    pass
                os.utime(path, (modified_at, modified_at))
            image_path = os.path.join(directory, "cover.jpg")
            with open(image_path, "wb") as file:
                file.write(b"image")

            with (
                patch.object(artwork_cache, "ARTWORK_CACHE_DIRECTORY", directory),
                patch.object(artwork_cache, "ARTWORK_MISS_TTL", 100),
                patch.object(artwork_cache, "ARTWORK_MISS_CACHE_MAX_ENTRIES", 2),
            ):
                removed = artwork_cache.trim_artwork_miss_cache(now=1000)

            self.assertEqual(removed, 2)
            self.assertEqual(
                sorted(name for name in os.listdir(directory) if name.endswith(".miss")),
                ["middle.miss", "newest.miss"],
            )
            self.assertTrue(os.path.isfile(image_path))

    @patch("backend.artwork_cache.requests.get")
    def test_expired_negative_cache_is_renewed_by_one_upstream_404(self, get):
        get.return_value = Response(404)
        cache_key = "release-group-renewed-miss"
        with tempfile.TemporaryDirectory(prefix="melodarr-artwork-renew-") as directory:
            miss_file = os.path.join(directory, f"{cache_key}.miss")
            with open(miss_file, "w", encoding="utf-8"):
                pass
            os.utime(miss_file, (800, 800))

            with (
                patch.object(artwork_cache, "ARTWORK_CACHE_DIRECTORY", directory),
                patch.object(artwork_cache, "ARTWORK_MISS_TTL", 100),
                patch.object(artwork_cache.time, "time", return_value=1000),
                self.app.test_request_context(),
            ):
                first = artwork_cache.cached_artwork(
                    cache_key, "https://images.example/renewed.jpg"
                )
                second = artwork_cache.cached_artwork(
                    cache_key, "https://images.example/renewed.jpg"
                )

            self.assertEqual(first, ("", 404))
            self.assertEqual(second, ("", 404))
            get.assert_called_once_with(
                "https://images.example/renewed.jpg",
                headers=None,
                allow_redirects=False,
                stream=True,
                timeout=20,
            )
            self.assertEqual(os.path.getmtime(miss_file), 1000)

    @patch("backend.artwork_cache.requests.get")
    def test_successful_refresh_removes_expired_negative_cache_marker(self, get):
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(b"new-artwork",),
        )
        cache_key = "release-group-recovered-artwork"
        with tempfile.TemporaryDirectory(prefix="melodarr-artwork-success-") as directory:
            miss_file = os.path.join(directory, f"{cache_key}.miss")
            with open(miss_file, "w", encoding="utf-8"):
                pass
            os.utime(miss_file, (800, 800))

            with (
                patch.object(artwork_cache, "ARTWORK_CACHE_DIRECTORY", directory),
                patch.object(artwork_cache, "ARTWORK_MISS_TTL", 100),
                patch.object(artwork_cache.time, "time", return_value=1000),
                self.app.test_request_context(),
            ):
                response = artwork_cache.cached_artwork(
                    cache_key, "https://images.example/recovered.jpg"
                )
                response.direct_passthrough = False
                self.assertEqual(response.get_data(), b"new-artwork")
                response.close()

            self.assertFalse(os.path.exists(miss_file))
            self.assertTrue(
                os.path.isfile(os.path.join(directory, f"{cache_key}.jpg"))
            )

    @patch("backend.artwork_cache.ARTWORK_MAX_DOWNLOAD_BYTES", 5)
    @patch("backend.artwork_cache.requests.get")
    def test_oversized_artwork_falls_back_to_provider_redirect(self, get):
        mbid = "55555555-5555-5555-5555-555555555555"
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(b"123456",),
        )
        self.register()

        with self.assertLogs(level="WARNING") as logs:
            response = self.client.get(self.artwork_url(mbid))

        self.assertEqual(response.status_code, 302)
        self.assertIn(
            f"/release-group/{mbid}/front-500",
            response.headers["Location"],
        )
        self.assertFalse(os.path.exists(os.path.join(
            ARTWORK_CACHE_DIRECTORY,
            f"release-group-{mbid}.jpg",
        )))
        self.assertIn("too large to cache", logs.output[0])


class ArtworkVariantTests(DatabaseTestCase):
    def artwork_url(self, mbid, size=None):
        url = f"/api/artwork/release-group/{mbid}"
        return f"{url}?size={size}" if size else url

    def test_normalized_size_returns_application_owned_literals(self):
        class RequestSize(str):
            pass

        for name in ("thumb", "card", "large"):
            with self.subTest(size=name):
                request_size = RequestSize(name)
                result = artwork_cache.normalized_size(request_size)
                self.assertEqual(result, name)
                self.assertIs(type(result), str)
                self.assertIsNot(result, request_size)

        for value in (
            None, "", "unknown", "../", "../../etc/passwd",
            "thumb/../large", "thumb/card", "..\\..\\etc\\passwd",
            "thumb\\..\\large",
        ):
            with self.subTest(size=value):
                self.assertIsNone(artwork_cache.normalized_size(value))

    @patch("backend.artwork_cache.requests.get")
    def test_canonical_sizes_create_only_named_variants(self, get):
        mbid = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        cache_key = f"release-group-{mbid}"
        original = encoded_image(1000)
        os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
        with open(os.path.join(ARTWORK_CACHE_DIRECTORY, f"{cache_key}.jpg"), "wb") as file:
            file.write(original)
        self.register()

        for size, edge in (("thumb", 128), ("card", 384), ("large", 640)):
            with self.subTest(size=size):
                response = self.client.get(self.artwork_url(mbid), query_string={"size": size})
                self.assertEqual(response.status_code, 200)
                with Image.open(io.BytesIO(response.data)) as image:
                    self.assertEqual(image.format, "WEBP")
                    self.assertEqual(max(image.size), edge)
                self.assertTrue(os.path.isfile(os.path.join(
                    ARTWORK_CACHE_DIRECTORY, f"{cache_key}@{size}.webp"
                )))
                response.close()

        get.assert_not_called()

    @patch("backend.artwork_cache.requests.get")
    @patch("backend.artwork_cache.variant_cache_file")
    def test_unsupported_sizes_never_reach_variant_filename(self, variant_file, get):
        mbid = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        cache_key = f"release-group-{mbid}"
        original = encoded_image(300)
        os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
        with open(os.path.join(ARTWORK_CACHE_DIRECTORY, f"{cache_key}.jpg"), "wb") as file:
            file.write(original)
        self.register()
        base_url = self.artwork_url(mbid)
        original_files = set(os.listdir(ARTWORK_CACHE_DIRECTORY))

        requests_to_check = [
            (base_url, None),
            *((base_url, {"size": size}) for size in (
                "unknown", "../", "../../etc/passwd", "thumb/../large",
                "thumb/card", "..\\..\\etc\\passwd", "thumb\\..\\large",
            )),
            (f"{base_url}?size=..%2F", None),
            (f"{base_url}?size=..%2F..%2Fetc%2Fpasswd", None),
            (f"{base_url}?size=thumb%2F..%2Flarge", None),
            (f"{base_url}?size=..%5C..%5Cetc%5Cpasswd", None),
            (f"{base_url}?size=..%252F..%252Fetc%252Fpasswd", None),
        ]
        for url, query in requests_to_check:
            with self.subTest(url=url, query=query):
                response = self.client.get(url, query_string=query)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, original)
                response.close()

        variant_file.assert_not_called()
        get.assert_not_called()
        self.assertEqual(set(os.listdir(ARTWORK_CACHE_DIRECTORY)), original_files)

    @patch("backend.artwork_cache.requests.get")
    def test_requested_size_is_downscaled_to_webp_once(self, get):
        mbid = "77777777-7777-7777-7777-777777777777"
        original = encoded_image(1000)
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(original,),
        )
        self.register()

        first = self.client.get(self.artwork_url(mbid, "thumb"))
        second = self.client.get(self.artwork_url(mbid, "thumb"))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data, second.data)
        # One upstream download serves every variant of the same artwork.
        get.assert_called_once()
        self.assertLess(len(first.data), len(original))
        with Image.open(io.BytesIO(first.data)) as image:
            self.assertEqual(image.format, "WEBP")
            self.assertEqual(max(image.size), 128)
        first.close()
        second.close()

    @patch("backend.artwork_cache.requests.get")
    def test_variants_and_original_use_separate_cache_files(self, get):
        mbid = "88888888-8888-8888-8888-888888888888"
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(encoded_image(1000),),
        )
        self.register()

        thumb = self.client.get(self.artwork_url(mbid, "thumb"))
        large = self.client.get(self.artwork_url(mbid, "large"))
        original = self.client.get(self.artwork_url(mbid))

        get.assert_called_once()
        for name in (
            f"release-group-{mbid}.jpg",
            f"release-group-{mbid}@thumb.webp",
            f"release-group-{mbid}@large.webp",
        ):
            self.assertTrue(
                os.path.isfile(os.path.join(ARTWORK_CACHE_DIRECTORY, name)), name
            )
        self.assertNotEqual(thumb.data, large.data)
        self.assertNotEqual(thumb.data, original.data)
        thumb.close()
        large.close()
        original.close()

    @patch("backend.artwork_cache.requests.get")
    def test_unsupported_size_serves_the_original_image(self, get):
        mbid = "99999999-9999-9999-9999-999999999999"
        original = encoded_image(300)
        get.return_value = Response(
            headers={"Content-Type": "image/jpeg"},
            chunks=(original,),
        )
        self.register()

        response = self.client.get(self.artwork_url(mbid, "enormous"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, original)
        response.close()

    def test_stale_cleanup_keeps_variants_of_current_plex_artists(self):
        with tempfile.TemporaryDirectory(
            prefix="melodarr-stale-artwork-"
        ) as artwork_directory, patch.object(
            artwork_cache,
            "ARTWORK_CACHE_DIRECTORY",
            artwork_directory,
        ):
            kept = artwork_cache.plex_artist_artwork_key(
                "server-1", "100", "/thumb/100/new"
            )
            old_version = artwork_cache.plex_artist_artwork_key(
                "server-1", "100", "/thumb/100/old"
            )
            removed = artwork_cache.plex_artist_artwork_key(
                "server-1", "200", "/thumb/200"
            )
            names = [
                f"{kept}.jpg",
                f"{kept}@thumb.webp",
                f"{kept}@card.webp",
                f"{old_version}.jpg",
                f"{old_version}@card.webp",
                f"{removed}.jpg",
                f"{removed}@thumb.webp",
            ]
            for name in names:
                with open(os.path.join(artwork_directory, name), "wb") as file:
                    file.write(b"image")

            deleted = artwork_cache.remove_stale_plex_artist_artwork({kept})

            self.assertEqual(deleted, 4)
            for name in names[:3]:
                self.assertTrue(
                    os.path.isfile(os.path.join(artwork_directory, name)), name
                )
            for name in names[3:]:
                self.assertFalse(
                    os.path.exists(os.path.join(artwork_directory, name)), name
                )

    @patch("backend.routes.artwork.cached_artwork")
    @patch("backend.routes.artwork.plex.cached_library_index")
    @patch("backend.routes.artwork.get_service")
    def test_plex_artist_route_uses_current_thumbnail_cache_key(
        self,
        get_service_mock,
        cached_library_index,
        cached_artwork,
    ):
        get_service_mock.return_value = {
            "url": "http://plex:32400",
            "token": "token",
            "machineIdentifier": "server-1",
        }
        cached_library_index.return_value = {
            "artistsByRatingKey": {
                "100": {"thumb": "/library/metadata/100/thumb/200"}
            }
        }
        cached_artwork.return_value = ("", 204)
        self.register()

        response = self.client.get(
            "/api/artwork/plex-artist/100?v=browser-version&size=card"
        )

        self.assertEqual(response.status_code, 204)
        cached_artwork.assert_called_once_with(
            artwork_cache.plex_artist_artwork_key(
                "server-1",
                "100",
                "/library/metadata/100/thumb/200",
            ),
            "http://plex:32400/photo/:/transcode?"
            "url=%2Flibrary%2Fmetadata%2F100%2Fthumb%2F200"
            "&width=640&height=640&minSize=0&upscale=0&format=jpeg",
            headers={"X-Plex-Token": "token"},
            size="card",
        )

    @patch("backend.routes.artwork.plex.cached_library_index")
    @patch("backend.routes.artwork.get_service")
    @patch("backend.artwork_cache.requests.get")
    def test_plex_artwork_failure_stays_on_proxy_and_next_request_recovers(
        self, get, get_service_mock, library_index
    ):
        get_service_mock.return_value = {
            "url": "http://plex:32400", "token": "private-token",
        }
        library_index.return_value = {
            "artistsByRatingKey": {
                "101": {"thumb": "/library/metadata/101/thumb/201"},
            },
        }
        get.side_effect = [
            requests.Timeout("Plex temporarily unavailable"),
            Response(headers={"Content-Type": "image/jpeg"}, chunks=(encoded_image(640),)),
        ]
        self.register()
        url = "/api/artwork/plex-artist/101?size=card"
        failed = self.client.get(url)
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn("Location", failed.headers)
        self.assertEqual(failed.headers["Cache-Control"], "no-store")

        recovered = self.client.get(url)
        cached = self.client.get(url)
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(cached.data, recovered.data)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.kwargs["headers"], {"X-Plex-Token": "private-token"})
        self.assertIn("/photo/:/transcode?", get.call_args.args[0])
        with Image.open(io.BytesIO(recovered.data)) as image:
            self.assertEqual(image.size, (384, 384))
        recovered.close()
        cached.close()
