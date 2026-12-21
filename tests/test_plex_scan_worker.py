from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

from backend import artwork_cache
from backend.workers import plex as plex_worker


class PlexScanWorkerTests(unittest.TestCase):
    @patch("backend.workers.plex.remove_stale_plex_artist_artwork")
    @patch("backend.workers.plex.plex_metadata.request_enrichment")
    @patch("backend.workers.plex.plex.full_library_scan")
    @patch("backend.workers.plex.get_service")
    def test_full_scan_retains_only_current_thumbnail_versions(
        self,
        get_service,
        full_library_scan,
        request_enrichment,
        remove_stale_artwork,
    ):
        get_service.return_value = {
            "url": "http://plex",
            "machineIdentifier": "server-1",
        }
        full_library_scan.return_value = {
            "artists": [{
                "ratingKey": "100",
                "thumb": "/library/metadata/100/thumb/200",
            }],
            "artistMbids": [],
            "releaseMbids": [],
            "changed": True,
        }

        plex_worker._run_scan("full")

        remove_stale_artwork.assert_called_once_with({
            artwork_cache.plex_artist_artwork_key(
                "server-1",
                "100",
                "/library/metadata/100/thumb/200",
            )
        })
        request_enrichment.assert_not_called()

    @patch("backend.workers.plex.plex_metadata.request_enrichment")
    @patch("backend.workers.plex.plex.recently_added_scan")
    @patch("backend.workers.plex.get_service")
    def test_unchanged_recent_scan_does_not_queue_enrichment(
        self, get_service, recently_added_scan, request_enrichment
    ):
        get_service.return_value = {"url": "http://plex"}
        recently_added_scan.return_value = {
            "artists": [],
            "artistMbids": [],
            "releaseMbids": [],
            "changed": False,
        }

        plex_worker._run_scan("recent")

        request_enrichment.assert_not_called()

    @patch("backend.workers.plex.plex_metadata.request_enrichment")
    @patch("backend.workers.plex.plex.recently_added_scan")
    @patch("backend.workers.plex.get_service")
    def test_recent_scan_queues_only_returned_enrichment_targets(
        self, get_service, recently_added_scan, request_enrichment
    ):
        get_service.return_value = {"url": "http://plex"}
        recently_added_scan.return_value = {
            "artists": [],
            "artistMbids": ["artist-2"],
            "releaseMbids": ["release-2"],
            "changed": True,
        }

        plex_worker._run_scan("recent")

        request_enrichment.assert_called_once_with(
            artist_ids=["artist-2"],
            release_ids=["release-2"],
        )
