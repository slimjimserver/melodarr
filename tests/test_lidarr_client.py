from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import json
import unittest
from datetime import timedelta, timezone
from unittest.mock import patch

import requests

from backend.http_security import RedirectRejected
from backend.services import (
    lidarr,
)
from tests.helpers import Response


class LidarrDownloadStatusTests(unittest.TestCase):
    @patch("backend.services.lidarr._request")
    def test_queue_fetches_paginated_records(self, request):
        request.side_effect = [
            Response(200, {"records": [{"albumId": 1}] * 1000, "totalRecords": 1001}),
            Response(200, {"records": [{"albumId": 2}], "totalRecords": 1001}),
        ]

        records = lidarr.queue_records({"url": "http://lidarr", "apiKey": "key"})

        self.assertEqual(len(records), 1001)
        self.assertEqual(request.call_args_list[0].kwargs["params"]["page"], 1)
        self.assertEqual(request.call_args_list[1].kwargs["params"]["page"], 2)

    @patch("backend.services.lidarr._request")
    def test_queue_continues_after_a_short_page_when_total_records_remain(self, request):
        request.side_effect = [
            Response(200, {"records": [{"albumId": 1}] * 100, "totalRecords": 101}),
            Response(200, {"records": [{"albumId": 2}], "totalRecords": 101}),
        ]

        records = lidarr.queue_records({"url": "http://lidarr", "apiKey": "key"})

        self.assertEqual(len(records), 101)
        self.assertEqual(request.call_args_list[1].kwargs["params"]["page"], 2)

    def test_duplicate_queue_records_use_weighted_progress_and_stable_state(self):
        snapshot = lidarr.normalize_download_snapshot([
            {"album": {"foreignAlbumId": "GROUP"}, "size": 100, "sizeleft": 25,
             "status": "Downloading", "timeleft": "2 minutes", "downloadId": 1,
             "title": "private", "indexer": "private", "downloadClient": "private",
             "outputPath": "private"},
            {"album": {"foreignAlbumId": "group"}, "size": 300, "sizeleft": 300,
             "status": "Queued", "timeleft": "3 minutes"},
        ])

        self.assertEqual(snapshot["albums"]["group"]["progress"], 19)
        self.assertEqual(snapshot["albums"]["group"]["status"], "queued")
        self.assertNotIn("id", snapshot["albums"]["group"])
        serialized = json.dumps(snapshot)
        for forbidden in ("downloadId", "private", "indexer", "downloadClient", "outputPath"):
            self.assertNotIn(forbidden, serialized)

    def test_equal_remaining_duplicates_choose_all_safe_fields_stably(self):
        records = [
            {"album": {"foreignAlbumId": "group"}, "size": 100, "sizeleft": 50,
             "status": "downloading", "trackedDownloadStatus": "alpha",
             "trackedDownloadState": "first", "timeleft": "2 minutes",
             "estimatedCompletionTime": "tomorrow"},
            {"album": {"foreignAlbumId": "group"}, "size": 100, "sizeleft": 50,
             "status": "downloading", "trackedDownloadStatus": "beta",
             "trackedDownloadState": "second", "timeleft": "2 minutes",
             "estimatedCompletionTime": "tomorrow"},
        ]

        forward = lidarr.normalize_download_snapshot(records)
        reversed_snapshot = lidarr.normalize_download_snapshot(list(reversed(records)))

        self.assertEqual(forward, reversed_snapshot)
        self.assertEqual(forward["albums"]["group"]["trackedDownloadStatus"], "beta")

    def test_public_download_status_sanitizes_values_without_mutating_cache(self):
        value = {
            "progress": 150.6,
            "status": {"title": "private status"},
            "trackedDownloadStatus": ["private tracked status"],
            "trackedDownloadState": ("private tracked state",),
            "timeLeft": {"path": "private time"},
            "estimatedCompletionTime": {"downloadId": "private eta"},
        }

        safe = lidarr.public_download_status(value)

        self.assertEqual(safe, {"progress": 100})
        self.assertEqual(value["status"], {"title": "private status"})
        self.assertEqual(lidarr.public_download_status({"progress": -1}), {"progress": 0})
        self.assertEqual(lidarr.public_download_status({"progress": True}), {})
        self.assertEqual(lidarr.public_download_status({"progress": float("nan")}), {})
        self.assertEqual(lidarr.public_download_status({"progress": "50"}), {})
        serialized = json.dumps(safe)
        for forbidden in ("private status", "private tracked", "private time", "private eta"):
            self.assertNotIn(forbidden, serialized)

    def test_public_download_status_formats_eta_in_the_container_timezone(self):
        with patch(
            "backend.services.lidarr._container_timezone",
            return_value=timezone(timedelta(hours=-4)),
        ):
            safe = lidarr.public_download_status({
                "progress": 59,
                "timeLeft": "00:24:06.4120410",
                "estimatedCompletionTime": "2026-08-05T20:56:32Z",
            })

        self.assertEqual(safe["timeLeft"], "00:24:06")
        self.assertEqual(
            safe["estimatedCompletionTime"],
            "08/05/2026 04:56 PM",
        )
        self.assertEqual(
            lidarr.public_download_status({"timeLeft": "1.02:03:04.5"}),
            {"timeLeft": "26:03:04"},
        )

    @patch("backend.services.lidarr.set_cache_document")
    @patch("backend.services.lidarr.cached_library_index", return_value={"albums": {}})
    @patch("backend.services.lidarr.queue_records", return_value=[])
    def test_successful_empty_poll_clears_snapshot(self, records, index, set_document):
        lidarr.refresh_download_snapshot({"url": "http://lidarr", "apiKey": "key"})

        self.assertEqual(set_document.call_args.args[2], {"albums": {}})

    @patch("backend.services.lidarr.set_cache_document")
    @patch("backend.services.lidarr.cached_library_index", return_value={"albums": {}})
    @patch("backend.services.lidarr.queue_records", side_effect=requests.RequestException())
    def test_failed_poll_keeps_the_prior_snapshot_until_expiry(self, records, index, set_document):
        with self.assertRaises(requests.RequestException):
            lidarr.refresh_download_snapshot({"url": "http://lidarr", "apiKey": "key"})

        set_document.assert_not_called()

    @patch("backend.services.lidarr.get_cache_document", return_value=["invalid"])
    def test_malformed_cached_download_document_degrades_to_empty(self, get_document):
        self.assertEqual(lidarr.cached_download_availability(), {})


class LidarrClientTests(unittest.TestCase):
    def test_invalid_library_scan_keeps_prior_availability_until_a_complete_retry(self):
        artists = [{"id": 1, "foreignArtistId": "artist"}]
        albums = {"records": [{"foreignAlbumId": "album"}], "totalRecords": 1}
        with (
            patch.object(lidarr, "_request") as request,
            patch.object(lidarr, "set_cache_document") as save,
            patch.object(lidarr.track_search_index, "index_lidarr_library") as index,
            patch("backend.notifications.observe_availability") as notify,
            patch.object(lidarr, "invalidate_document"),
            patch.object(lidarr, "invalidate_detail_payloads"),
        ):
            for invalid in ({"error": "private"}, None, {"records": [], "totalRecords": 1}, [None]):
                for responses in ((invalid, albums), (artists, invalid)):
                    with self.subTest(responses=responses):
                        request.side_effect = [Response(payload=value) for value in responses]
                        with self.assertRaises(ValueError):
                            lidarr.scan_library_availability()
            save.assert_not_called()
            index.assert_not_called()
            notify.assert_not_called()

            request.side_effect = [Response(payload=artists), Response(payload=albums)]
            snapshot = lidarr.scan_library_availability()
            self.assertIn("artist", snapshot["artists"])
            self.assertIn("album", snapshot["albums"])
            save.assert_called_once()
            index.assert_called_once_with(snapshot)
            notify.assert_called_once_with(snapshot["albums"])

            request.side_effect = [Response(payload={"records": []}), Response(payload=[])]
            self.assertEqual(lidarr.scan_library_availability(), {"artists": {}, "albums": {}})

    def test_connection_normalizes_url_and_retains_saved_key(self):
        result = lidarr.connection(
            {"hostname": "lidarr", "port": "8686", "apiKey": ""},
            {"apiKey": "saved-key"},
        )
        self.assertEqual(result, {
            "url": "http://lidarr:8686",
            "apiKey": "saved-key",
        })

    def test_connection_rejects_embedded_http_credentials(self):
        for hostname in (
            "http://user:password@lidarr:8686",
            "https://user@lidarr:8686",
            "user:password@lidarr:8686",
        ):
            with self.subTest(hostname=hostname):
                with self.assertRaisesRegex(
                    ValueError, "Lidarr URL must not contain a username or password"
                ):
                    lidarr.connection({"hostname": hostname, "apiKey": "key"})

    def test_cached_options_reject_legacy_url_with_embedded_credentials(self):
        with patch("backend.services.lidarr.cached_json_get") as cached_get:
            with self.assertRaisesRegex(ValueError, "username or password"):
                lidarr.options({
                    "url": "http://user:password@lidarr:8686", "apiKey": "key",
                })
        cached_get.assert_not_called()

    @patch("backend.services.lidarr.requests.request")
    def test_authenticated_request_rejects_redirect(self, request):
        request.return_value = Response(
            302,
            headers={"Location": "https://other.test/lidarr"},
        )

        with self.assertRaises(RedirectRejected):
            lidarr.system_status(
                {"url": "http://lidarr:8686", "apiKey": "private-key"}
            )

        request.assert_called_once()
        self.assertFalse(request.call_args.kwargs["allow_redirects"])
        self.assertEqual(
            request.call_args.kwargs["headers"],
            {"X-Api-Key": "private-key"},
        )

    @patch("backend.services.lidarr.requests.request")
    def test_artist_lookup_uses_authenticated_v1_endpoint(self, request):
        response = Response()
        request.return_value = response
        result = lidarr.lookup_artist(
            "artist-id",
            {"url": "http://lidarr:8686", "apiKey": "key"},
        )
        self.assertIs(result, response)
        request.assert_called_once_with(
            "GET",
            "http://lidarr:8686/api/v1/artist/lookup",
            allow_redirects=False,
            headers={"X-Api-Key": "key"},
            timeout=15,
            params={"term": "mbid:artist-id"},
        )

    @patch("backend.services.lidarr.requests.request")
    def test_monitor_albums_uses_album_monitor_endpoint(self, request):
        response = Response()
        request.return_value = response

        result = lidarr.monitor_albums(
            [33],
            config={"url": "http://lidarr:8686", "apiKey": "key"},
        )

        self.assertIs(result, response)
        request.assert_called_once_with(
            "PUT",
            "http://lidarr:8686/api/v1/album/monitor",
            allow_redirects=False,
            headers={"X-Api-Key": "key"},
            timeout=15,
            json={"albumIds": [33], "monitored": True},
        )

    @patch("backend.services.lidarr.library_artists")
    def test_tracked_artist_matches_musicbrainz_id_locally(self, artists):
        artists.return_value = [
            {"id": 1, "foreignArtistId": "other-id"},
            {"id": 2, "foreignArtistId": "artist-id"},
        ]

        result = lidarr.tracked_artist("artist-id", {"url": "http://lidarr"})

        self.assertEqual(result["id"], 2)

    @patch("backend.services.lidarr.requests.request")
    def test_artist_albums_use_local_artist_filter(self, request):
        request.return_value = Response(payload=[{"foreignAlbumId": "group-id"}])
        config = {"url": "http://lidarr:8686", "apiKey": "key"}

        result = lidarr.albums_by_artist(42, config)

        self.assertEqual(result[0]["foreignAlbumId"], "group-id")
        request.assert_called_once_with(
            "GET",
            "http://lidarr:8686/api/v1/album",
            allow_redirects=False,
            headers={"X-Api-Key": "key"},
            timeout=20,
            params={"artistId": 42},
        )

    @patch("backend.services.lidarr._metadata_artist")
    @patch("backend.services.lidarr.lookup_artist")
    def test_artist_image_prefers_configured_lidarr(self, lookup, metadata_artist):
        lookup.return_value = Response(payload=[{
            "foreignArtistId": "artist-id",
            "images": [
                {"coverType": "Fanart", "remoteUrl": "https://images/fanart.jpg"},
                {"coverType": "Poster", "remoteUrl": "https://images/poster.jpg"},
            ],
        }])

        result = lidarr.artist_image_url("artist-id", {"url": "http://lidarr"})

        self.assertEqual(result, "https://images/poster.jpg")
        metadata_artist.assert_not_called()

    @patch("backend.services.lidarr.cached_json_get")
    @patch("backend.services.lidarr.lookup_artist", side_effect=ValueError)
    def test_artist_image_uses_public_metadata_without_local_lidarr(
        self, _lookup, cached_get
    ):
        cached_get.return_value = {
            "images": [
                {"CoverType": "Fanart", "remoteUrl": "https://images/fanart.jpg"},
                {"CoverType": "Poster", "remoteUrl": "https://images/poster.jpg"},
            ]
        }

        result = lidarr.artist_image_url("artist id")

        self.assertEqual(result, "https://images/poster.jpg")
        self.assertEqual(
            cached_get.call_args.args[0],
            "https://api.lidarr.audio/api/v0.4/artist/artist%20id",
        )
        self.assertEqual(
            cached_get.call_args.kwargs["namespace"], "lidarr-artist-metadata"
        )

    @patch("backend.services.lidarr.cached_json_get")
    @patch("backend.services.lidarr.lookup_artist", side_effect=ValueError)
    def test_artist_image_handles_public_metadata_failure(self, _lookup, cached_get):
        cached_get.side_effect = requests.ConnectionError("metadata unavailable")

        self.assertIsNone(lidarr.artist_image_url("artist-id"))
