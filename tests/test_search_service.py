"""Catalog search returns data and safe failures without a Flask request."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

import requests

from backend.search import local, planning, providers, service
from backend.services import musicbrainz


class CatalogSearchTests(unittest.TestCase):
    def test_rooms_use_known_artist_catalog_without_a_second_provider_search(self):
        query = "Catalog artist"
        tracks = [{"id": "group", "matchedTrack": "A song"}]
        with (
            patch.object(service.track_search_index, "resolve_artist", return_value={
                "status": "unique", "mbid": "artist-id",
            }),
            patch.object(providers, "popular_artist_track_results", return_value=tracks) as popular,
            patch.object(service, "search_tracks", side_effect=AssertionError("Unnecessary track search")),
        ):
            result = service.search_room_tracks(query, planning.track_search_plan(query))
        popular.assert_called_once_with("artist-id", query)
        self.assertEqual(result["source"], "artist_tracks")
        self.assertEqual(result["results"], tracks)

    def test_room_artist_fallback_is_limited_to_unqualified_queries(self):
        with (
            patch.object(service.track_search_index, "resolve_artist", return_value={"status": "miss"}) as lookup,
            patch.object(service, "search_tracks", side_effect=service.SearchUnavailable) as tracks,
            patch.object(providers, "find_exact_search_artist", return_value="artist-id") as find,
            patch.object(providers, "popular_artist_track_results", return_value=[{"id": "group"}]),
        ):
            for query in ("Yellow - Coldplay", "USIR10300005"):
                with self.subTest(query=query), self.assertRaises(service.SearchUnavailable):
                    service.search_room_tracks(query, planning.track_search_plan(query))
            lookup.assert_not_called()
            find.assert_not_called()
            query = "Coldplay"
            plan = planning.track_search_plan(query)
            result = service.search_room_tracks(query, plan, force_musicbrainz=True)
            self.assertEqual(result["source"], "artist_tracks")
            tracks.assert_called_with(query, plan, force_musicbrainz=True, artist_tracks_on_miss=True)
            find.assert_called_once_with(query)

    def test_local_track_match_returns_plain_data_without_contacting_providers(self):
        query = "Yellow - Coldplay"
        plan = planning.track_search_plan(query)
        results = [{"id": "local-group", "matchedTrack": "Yellow"}]
        with (
            patch.object(local, "local_track_resolution", return_value={"plan": plan, "results": results}),
            patch.object(musicbrainz, "search", side_effect=AssertionError("Unexpected catalog request")),
        ):
            payload = service.search_tracks(query, plan)

        self.assertEqual(payload, {
            "type": "track",
            "results": results,
            "source": "local",
            "candidateCount": 1,
        })

    def test_failed_literal_retry_keeps_the_original_safe_provider_message(self):
        query = "Yellow"
        plan = planning.track_search_plan(query)
        response = requests.Response()
        response.status_code = 503
        failures = [
            requests.HTTPError("private provider details", response=response),
            requests.Timeout("private connection details"),
        ]
        with (
            patch.object(local, "local_track_resolution", return_value={"plan": plan, "results": []}),
            patch.object(musicbrainz, "search", side_effect=failures) as search,
            self.assertRaises(service.SearchUnavailable) as error,
        ):
            service.search_tracks(query, plan)

        self.assertEqual(search.call_count, 2)
        self.assertEqual(str(error.exception), musicbrainz.SEARCH_UNAVAILABLE_MESSAGE)
