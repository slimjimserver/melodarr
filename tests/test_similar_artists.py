"""Focused regression tests for paged similar-artist enrichment."""

if __package__:
    from ._test_environment import TEST_ROOT
else:  # Support unittest discovery with tests/ as the top-level directory.
    from _test_environment import TEST_ROOT

from typing import ClassVar
from unittest.mock import patch

import requests

from backend.workers import similar_artists as similar_artist_worker
from tests.test_backend import DatabaseTestCase


class SimilarArtistWorkerTests(DatabaseTestCase):
    candidate: ClassVar[dict[str, str]] = {
        "name": "Exact Artist",
        "url": "https://www.last.fm/music/Exact+Artist",
    }
    artist_id = "22222222-2222-2222-2222-222222222222"

    @patch("backend.workers.similar_artists.musicbrainz.search")
    def test_exact_artist_is_persisted_at_background_priority(self, search):
        search.return_value = {
            "artists": [{"id": self.artist_id, "name": "Exact Artist"}],
        }

        self.assertEqual(
            similar_artist_worker.request_resolutions([self.candidate]),
            1,
        )
        self.assertTrue(similar_artist_worker.process_one())

        self.assertEqual(
            similar_artist_worker.cached_resolution(self.candidate),
            {"id": self.artist_id, "name": "Exact Artist"},
        )
        self.assertIsNone(
            similar_artist_worker.cached_resolution(
                {
                    **self.candidate,
                    "url": "https://www.last.fm/music/A+Different+Exact+Artist",
                }
            )
        )
        search.assert_called_once_with(
            'artist:"Exact Artist"',
            "artist",
            priority="background",
        )

    @patch("backend.workers.similar_artists.musicbrainz.search")
    def test_ambiguous_exact_name_is_negative_cached(self, search):
        search.return_value = {
            "artists": [
                {"id": self.artist_id, "name": "Exact Artist"},
                {
                    "id": "33333333-3333-3333-3333-333333333333",
                    "name": "Exact Artist",
                },
            ]
        }

        similar_artist_worker.request_resolutions([self.candidate])
        similar_artist_worker.process_one()

        self.assertEqual(
            similar_artist_worker.cached_resolution(self.candidate),
            {"id": "", "name": "Exact Artist"},
        )
        self.assertEqual(
            similar_artist_worker.request_resolutions([self.candidate]),
            0,
        )

    @patch("backend.workers.similar_artists.musicbrainz.search")
    def test_transport_failure_is_not_negative_cached(self, search):
        search.side_effect = requests.Timeout("offline")
        similar_artist_worker.request_resolutions([self.candidate])

        similar_artist_worker.process_one()

        self.assertIsNone(similar_artist_worker.cached_resolution(self.candidate))
        self.assertEqual(
            similar_artist_worker.request_resolutions([self.candidate]),
            1,
        )

    @patch(
        "backend.workers.similar_artists.cached_resolution",
        return_value=None,
    )
    def test_queue_has_fixed_backpressure(self, cached_resolution):
        candidates = [
            {"name": f"Artist {index}", "url": f"https://last.fm/{index}"}
            for index in range(300)
        ]

        queued = similar_artist_worker.request_resolutions(candidates)

        self.assertEqual(queued, similar_artist_worker.MAX_QUEUED_CANDIDATES)
        self.assertEqual(
            len(similar_artist_worker.queued_candidates),
            similar_artist_worker.MAX_QUEUED_CANDIDATES,
        )


class SimilarArtistPaginationTests(DatabaseTestCase):
    artist_id = "11111111-1111-1111-1111-111111111111"

    @patch("backend.routes.music.lidarr.cached_artist_availability", return_value={})
    @patch("backend.routes.music.similar_artist_worker.request_resolutions")
    @patch("backend.routes.music.similar_artist_worker.cached_resolution")
    @patch("backend.routes.music.lastfm.get_public")
    @patch(
        "backend.routes.music.get_lastfm_api_key",
        return_value="shared-lastfm-key",
    )
    def test_pending_raw_slice_keeps_stable_offset_and_rank(
        self,
        get_api_key,
        get_public,
        cached_resolution,
        request_resolutions,
        artist_availability,
    ):
        items = [
            {
                "mbid": f"{index + 2:08x}-1111-1111-1111-111111111111",
                "name": f"Artist {index}",
                "match": str(1 - index / 100),
                "url": f"https://last.fm/{index}",
            }
            for index in range(15)
        ]
        items[5]["mbid"] = ""
        get_public.return_value = {"similarartists": {"artist": items}}
        cached_resolution.return_value = None
        self.register()

        pending = self.client.get(
            f"/api/music/artist/{self.artist_id}/similar?offset=0&limit=12"
        ).get_json()

        self.assertEqual(pending["pending"], 1)
        self.assertTrue(pending["hasMore"])
        self.assertIsNone(pending["nextOffset"])
        self.assertEqual(
            [artist["rank"] for artist in pending["artists"]],
            [*range(5), *range(6, 12)],
        )

        cached_resolution.return_value = {
            "id": "99999999-1111-1111-1111-111111111111",
            "name": "Artist 5",
        }
        settled = self.client.get(
            f"/api/music/artist/{self.artist_id}/similar?offset=0&limit=12"
        ).get_json()

        self.assertEqual(settled["pending"], 0)
        self.assertEqual(settled["nextOffset"], 12)
        self.assertEqual(
            [artist["rank"] for artist in settled["artists"]],
            list(range(12)),
        )
        self.assertTrue(
            all(call.kwargs["limit"] == 50 for call in get_public.call_args_list)
        )


class SimilarArtistProviderTests(DatabaseTestCase):
    artist_id = "11111111-1111-1111-1111-111111111111"
    first_id = "22222222-2222-2222-2222-222222222222"
    second_id = "33333333-3333-3333-3333-333333333333"

    @patch("backend.routes.music.deezer_artist.related_artists")
    @patch("backend.routes.music.listenbrainz.similar_artists")
    @patch("backend.routes.music.lastfm.get_public")
    @patch("backend.routes.music.get_lastfm_api_key", return_value="shared-lastfm-key")
    def test_lastfm_forbidden_falls_back_to_listenbrainz_and_pins_pagination(
        self, get_key, lastfm_get, listenbrainz_similar, deezer_related,
    ):
        forbidden = requests.Response()
        forbidden.status_code = 403
        lastfm_get.side_effect = requests.HTTPError(response=forbidden)
        listenbrainz_similar.return_value = [
            {"artist_mbid": self.first_id, "name": "First Artist", "score": 3000},
            {"artist_mbid": self.second_id, "name": "Second Artist", "score": 2000},
        ]
        self.register()
        url = f"/api/music/artist/{self.artist_id}/similar"

        first = self.client.get(f"{url}?limit=1").get_json()
        second = self.client.get(f"{url}?offset=1&limit=1&provider=listenbrainz").get_json()

        self.assertEqual(first["provider"], "listenbrainz")
        self.assertEqual(first["nextOffset"], 1)
        self.assertEqual(first["artists"][0]["id"], self.first_id)
        self.assertEqual(first["artists"][0]["type"], "Similar artist")
        self.assertEqual(first["artists"][0]["recommendationSource"], "Similar on ListenBrainz")
        self.assertEqual(second["provider"], "listenbrainz")
        self.assertEqual(second["artists"][0]["id"], self.second_id)
        self.assertEqual(second["pending"], 0)
        get_key.assert_called_once_with()
        lastfm_get.assert_called_once()
        deezer_related.assert_not_called()

    @patch("backend.services.deezer_artist.musicbrainz.lookup_urls")
    @patch("backend.services.deezer_artist.deezer.related_artists")
    @patch("backend.services.deezer_artist.select", return_value={"deezer_artist_id": 42})
    @patch("backend.routes.music.listenbrainz.similar_artists", return_value=[])
    def test_deezer_fallback_resolves_exact_links_in_one_batch_and_caches_them(
        self, listenbrainz_similar, select, deezer_related, lookup_urls,
    ):
        deezer_related.return_value = [{"id": 51}, {"id": 52}, {"id": 53}]
        resources = [f"https://www.deezer.com/artist/{id_}" for id_ in (51, 52, 53)]
        first = {"id": self.first_id, "name": "First Artist"}
        second = {"id": self.second_id, "name": "Second Artist"}
        lookup_urls.return_value = {"urls": [
            {"resource": resources[2], "relations": [{"artist": second}]},
            {"resource": resources[1], "relations": [{"artist": first}, {"artist": second}]},
            {"resource": resources[0], "relations": [{"artist": first}]},
        ]}
        self.register()
        url = f"/api/music/artist/{self.artist_id}/similar"

        payload = self.client.get(url).get_json()
        cached = self.client.get(f"{url}?provider=deezer").get_json()

        self.assertEqual(payload, cached)
        self.assertEqual(payload["provider"], "deezer")
        self.assertEqual([artist["id"] for artist in payload["artists"]], [self.first_id, self.second_id])
        self.assertTrue(all(artist["recommendationSource"] == "Similar on Deezer" for artist in payload["artists"]))
        listenbrainz_similar.assert_called_once_with(self.artist_id)
        select.assert_called_with(self.artist_id)
        deezer_related.assert_called_once_with(42, 40)
        self.assertEqual(list(lookup_urls.call_args.args[0]), resources)
        self.assertEqual(lookup_urls.call_args.kwargs, {"inc": "artist-rels", "priority": "interactive"})
