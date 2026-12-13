"""Catalog search returns data and safe failures without a Flask request."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

import requests

from backend.search import local, planning, service
from backend.services import musicbrainz


class CatalogSearchTests(unittest.TestCase):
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
