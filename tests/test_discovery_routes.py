from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch

import requests

from backend import api_cache
from backend.search import service
from backend.services import (
    musicbrainz,
)
from backend.storage import (
    db,
    save_service,
)
from tests.helpers import DatabaseTestCase, Response


class LastFmDiscoveryTests(DatabaseTestCase):
    @patch("backend.routes.discovery.recommendation_engine.lastfm_recommendations")
    def test_personal_recommendations_use_the_shared_key(
        self, lastfm_recommendations
    ):
        token = self.register()
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        with db() as connection:
            connection.execute(
                "UPDATE users SET lastfm_username = ?, lastfm_api_key = ? "
                "WHERE username = ?",
                (
                    "personal-listener",
                    "legacy-key-that-must-not-be-used",
                    "test-user",
                ),
            )
        lastfm_recommendations.return_value = (
            [{"id": "artist-id", "name": "Artist"}],
            [{"id": "album-id", "name": "Album"}],
        )

        response = self.client.get(
            "/api/recommendations/lastfm",
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(response.status_code, 200)
        lastfm_recommendations.assert_called_once_with(
            "personal-listener",
            "admin-shared-key",
        )
        self.assertEqual(response.get_json()["username"], "personal-listener")
        serialized = response.get_data(as_text=True)
        self.assertNotIn("admin-shared-key", serialized)
        self.assertNotIn("legacy-key-that-must-not-be-used", serialized)

    @patch("backend.routes.discovery.lastfm.get")
    def test_global_chart_uses_the_shared_key_without_a_personal_username(
        self, lastfm_get
    ):
        token = self.register()
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        lastfm_get.return_value = {"artists": {"artist": []}}

        response = self.client.get(
            "/api/charts/lastfm",
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(response.status_code, 200)
        lastfm_get.assert_called_once_with(
            "chart.gettopartists",
            "melodarr",
            "admin-shared-key",
            limit=20,
        )
        self.assertNotIn("admin-shared-key", response.get_data(as_text=True))


class DiscoveryRoutesTests(DatabaseTestCase):
    @patch("backend.routes.discovery.service.search_artists")
    def test_catalog_search_returns_only_approved_unavailable_messages(self, search):
        self.register()
        sentinel = "internal-catalog-detail-for-test"
        for detail, expected in (
            (service.MUSICBRAINZ_UNREACHABLE, service.MUSICBRAINZ_UNREACHABLE),
            (sentinel, "Catalog search could not be completed. Try again shortly."),
        ):
            for route in ("/api/search", "/api/v1/search"):
                with self.subTest(route=route, detail=detail):
                    search.side_effect = service.SearchUnavailable(detail)
                    response = self.client.get(route, query_string={"q": "test", "type": "artist"})
                    self.assertEqual(response.status_code, 502)
                    self.assertEqual(response.get_json(), {"error": expected})

    @patch("backend.services.musicbrainz.search")
    def test_musicbrainz_503_reports_an_unavailable_search_service(self, search):
        failure_response = Response(503, {
            "error": "Could not retrieve results from search:8983",
        })
        error = requests.HTTPError("HTTP 503")
        error.response = failure_response
        search.side_effect = error

        response = self.client.get(
            "/api/search?q=3%20doors%20down&type=artist",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            response.get_json()["error"],
            musicbrainz.SEARCH_UNAVAILABLE_MESSAGE,
        )
        self.assertNotIn("search:8983", response.get_data(as_text=True))

    @patch("backend.routes.discovery.animethemes.search")
    def test_anime_search_uses_the_anime_provider(self, search):
        search.return_value = [{
            "id": 2028,
            "slug": "naruto",
            "name": "Naruto",
            "year": 2002,
            "season": "Fall",
            "format": "TV",
            "coverArt": "",
        }]

        response = self.client.get(
            "/api/search?q=naruto&type=anime",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            "results": search.return_value,
            "type": "anime",
        })
        search.assert_called_once_with("naruto")

    @patch("backend.routes.discovery.animethemes.search")
    def test_anime_search_does_not_reflect_provider_exception(self, search):
        search.side_effect = ValueError("sentinel-secret-provider-detail")
        response = self.client.get(
            "/api/search?q=naruto&type=anime",
            headers={"X-CSRF-Token": self.register()},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.get_json(), {"error": "AnimeThemes search could not be completed."}
        )

    @patch("backend.services.plex.cached_library_index")
    @patch("backend.search.service.get_service")
    @patch("backend.services.musicbrainz.search")
    def test_artist_search_uses_the_detail_page_plexamp_link(
        self, search, get_service, plex_index
    ):
        artist_id = "b16c0872-31a7-4db9-8569-0e3146fcecfc"
        plexamp_url = (
            "https://listen.plex.tv/artist/635398caff6cd5445df237ef?"
            "source=server-1&key=%2Flibrary%2Fmetadata%2F214575"
        )
        search.return_value = {"artists": [{"id": artist_id, "name": "Ella Langley"}]}
        get_service.return_value = {"url": "http://plex", "token": "token"}
        plex_index.return_value = {"artistsByMbid": {
            artist_id: {
                "url": "https://app.plex.tv/artist",
                "plexampUrl": plexamp_url,
                "plexGuid": "plex://artist/635398caff6cd5445df237ef",
                "guids": [f"mbid://{artist_id}"],
                "key": "/library/metadata/214575",
            }
        }}

        response = self.client.get(
            "/api/search?q=ella%20langley&type=artist",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["results"][0]["plex"]["plexampUrl"], plexamp_url)

    @patch("backend.services.musicbrainz.search")
    def test_artist_search_returns_english_alias_with_canonical_name(self, search):
        search.return_value = {"artists": [{
            "id": "0f0caf6e-e815-4ad3-93db-fb37be9adcc8",
            "name": "ポルカドットスティングレイ",
            "sort-name": "POLKADOT STINGRAY",
            "aliases": [{
                "name": "POLKADOT STINGRAY",
                "locale": "en",
                "primary": True,
            }],
        }]}

        response = self.client.get(
            "/api/search?q=polkadot%20stingray&type=artist",
            headers={"X-CSRF-Token": self.register()},
        )

        artist = response.get_json()["results"][0]
        self.assertEqual(artist["name"], "ポルカドットスティングレイ")
        self.assertEqual(artist["romanizedName"], "POLKADOT STINGRAY")

    @patch("backend.services.musicbrainz.search")
    def test_album_links_match_release_group_for_local_and_expanded_search(self, search):
        self.register()
        save_service("plex", {"machineIdentifier": "server-1", "token": "secret"})
        owned = "42ef0ba4-111c-4b2b-86f2-a5831d72244e"
        other = "42ef0ba4-111c-4b2b-86f2-a5831d72244f"
        api_cache.set_cache_document("plex-library", "server-1", {"releaseGroups": [
            {"musicbrainzReleaseGroupId": owned, "key": "/library/metadata/33"},
            {"musicbrainzReleaseGroupId": owned, "key": "/library/metadata/44/children",
             "plexGuid": "plex://album/one"},
            {"musicbrainzReleaseGroupId": other, "url": "http://private-server:32400"},
        ]}, 600)
        link = {
            "url": "https://app.plex.tv/desktop/#!/server/server-1/details?key=%2Flibrary%2Fmetadata%2F44",
            "plexampUrl": "https://listen.plex.tv/album/one?source=server-1&key=%2Flibrary%2Fmetadata%2F44",
        }
        search.return_value = {"release-groups": [
            {"id": identity, "title": "Parachutes", "artist-credit": []} for identity in (owned, other)
        ]}
        with patch("backend.search.local.local_album_resolution", return_value={
            "results": [{"id": owned, "name": "Parachutes"}],
        }), patch("backend.search.local.local_album_can_short_circuit", return_value=True):
            response = self.client.get("/api/search?q=Parachutes&type=album")
        self.assertEqual(response.get_json()["results"][0]["plex"], link)
        search.assert_not_called()
        expanded = self.client.get("/api/search?q=Parachutes&type=album&musicbrainz=1")
        results = {result["id"]: result for result in expanded.get_json()["results"]}
        self.assertEqual(results[owned]["plex"], link)
        self.assertNotIn("plex", results[other])
        machine = self.client.get("/api/v1/search?q=Parachutes&type=album&musicbrainz=1")
        self.assertTrue(all("plex" not in result for result in machine.get_json()["results"]))

    @patch("backend.services.musicbrainz.search")
    def test_album_search_returns_english_alias_with_canonical_title(self, search):
        search.return_value = {"release-groups": [{
            "id": "42ef0ba4-111c-4b2b-86f2-a5831d72244e",
            "title": "極彩",
            "aliases": [{"name": "In Full Color", "locale": "en"}],
            "artist-credit": [],
        }]}

        response = self.client.get(
            "/api/search?q=full%20color&type=album",
            headers={"X-CSRF-Token": self.register()},
        )

        album = response.get_json()["results"][0]
        self.assertEqual(album["name"], "極彩")
        self.assertEqual(album["romanizedTitle"], "In Full Color")
        self.assertEqual(
            album["coverArt"],
            "/api/artwork/release-group/42ef0ba4-111c-4b2b-86f2-a5831d72244e?size=thumb",
        )

    @patch("backend.services.musicbrainz.search")
    def test_track_search_ranks_and_deduplicates_release_groups(self, search):
        artist_credit = [{"name": "Example Artist"}]
        search.side_effect = [
            {
                "recordings": [
                    {
                        "id": "recording-studio",
                        "score": "100",
                        "title": "Example Song",
                        "artist-credit": artist_credit,
                        "first-release-date": "2020-01-01",
                        "releases": [
                            {
                                "id": "release-compilation",
                                "title": "Big Compilation",
                                "status": "Official",
                                "date": "2020-06-01",
                                "artist-credit": [{"name": "Various Artists"}],
                                "release-group": {
                                    "id": "group-compilation",
                                    "primary-type": "Album",
                                    "secondary-types": ["Compilation"],
                                },
                            },
                            {
                                "id": "release-promo",
                                "title": "Example Song (Promo)",
                                "status": "Promotion",
                                "date": "2019-12-01",
                                "release-group": {
                                    "id": "group-single",
                                    "primary-type": "Single",
                                },
                            },
                            {
                                "id": "release-official",
                                "title": "Example Song (Digital Edition)",
                                "status": "Official",
                                "date": "2020-01-01",
                                "release-group": {
                                    "id": "group-single",
                                    "primary-type": "Single",
                                },
                            },
                            {
                                "id": "release-without-group",
                                "title": "Incomplete metadata",
                            },
                        ],
                    },
                    {
                        "id": "recording-live",
                        "score": 90,
                        "title": "Example Song (Live)",
                        "artist-credit": artist_credit,
                        "releases": [{
                            "id": "release-live",
                            "title": "Example Song Live",
                            "status": "Official",
                            "date": "2021-01-01",
                            "release-group": {
                                "id": "group-live",
                                "primary-type": "Album",
                                "secondary-types": ["Live"],
                            },
                        }],
                    },
                ],
            },
            {
                "release-groups": [
                    {
                        "id": "group-compilation",
                        "title": "Canonical Compilation",
                        "artist-credit": [{"name": "Various Artists"}],
                        "first-release-date": "2020-06-01",
                        "primary-type": "Album",
                        "secondary-types": ["Compilation"],
                    },
                    {
                        "id": "group-single",
                        "title": "Canonical Example Song",
                        "artist-credit": artist_credit,
                        "first-release-date": "2020-01-01",
                        "primary-type": "Single",
                    },
                    {
                        "id": "group-live",
                        "title": "Canonical Live Album",
                        "artist-credit": artist_credit,
                        "first-release-date": "2021-01-01",
                        "primary-type": "Album",
                        "secondary-types": ["Live"],
                    },
                ],
            },
        ]

        response = self.client.get(
            "/api/search?q=example%20song&type=track",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["type"], "track")
        self.assertEqual(
            [result["id"] for result in payload["results"]],
            ["group-single", "group-compilation", "group-live"],
        )
        self.assertEqual(
            payload["results"][0]["name"],
            "Canonical Example Song",
        )
        self.assertEqual(
            payload["results"][0]["matchedTrack"],
            "Example Song",
        )
        self.assertEqual(
            payload["results"][0]["coverArt"],
            "/api/artwork/release-group/group-single?size=thumb",
        )
        self.assertEqual(
            payload["results"][1]["secondaryTypes"],
            ["Compilation"],
        )
        recording_query, recording_type = search.call_args_list[0].args
        self.assertEqual(recording_type, "track")
        self.assertIn('recording:"example song"', recording_query)
        self.assertIn('recording:"example"', recording_query)
        self.assertIn('artist:"song"', recording_query)
        self.assertEqual(
            search.call_args_list[0].kwargs,
            {"plain_search": False, "limit": 50},
        )
        enrichment_query, enrichment_type = search.call_args_list[1].args
        self.assertEqual(enrichment_type, "album")
        self.assertEqual(search.call_args_list[1].kwargs, {})
        self.assertEqual(enrichment_query.count("rgid:group-single"), 1)
        self.assertEqual(enrichment_query.count("rgid:group-compilation"), 1)
        self.assertEqual(enrichment_query.count("rgid:group-live"), 1)

    @patch("backend.services.musicbrainz.search")
    def test_track_search_caps_unique_release_groups(self, search):
        releases = [
            {
                "id": f"release-{index}",
                "title": f"Release {index}",
                "status": "Official",
                "date": f"2020-{(index % 12) + 1:02d}-01",
                "release-group": {
                    "id": f"group-{index}",
                    "primary-type": "Album",
                },
            }
            for index in range(30)
        ]
        search.side_effect = [
            {
                "recordings": [{
                    "id": "recording",
                    "score": 100,
                    "title": "Song",
                    "artist-credit": [{"name": "Artist"}],
                    "releases": releases,
                }],
            },
            {"release-groups": []},
        ]

        response = self.client.get(
            "/api/search?q=song&type=track",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()["results"]), 25)
