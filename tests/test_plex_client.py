from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

from backend.api_cache import (
    cache_db,
    clear_cache,
    init_cache_db,
)
from backend.http_security import RedirectRejected
from backend.services import (
    plex,
    plex_auth,
)
from tests.helpers import Response


class PlexAuthenticationClientTests(unittest.TestCase):
    @patch("backend.services.plex_auth.requests.post")
    def test_pin_creation_builds_the_plex_authorization_url(self, post):
        post.return_value = Response(payload={
            "id": 42,
            "code": "ABCD",
            "expiresAt": "2026-07-28T18:00:00Z",
        })

        result = plex_auth.create_pin("client-id")

        self.assertEqual(result["id"], 42)
        self.assertIn("https://app.plex.tv/auth/#!?", result["authorizationUrl"])
        self.assertIn("clientID=client-id", result["authorizationUrl"])
        self.assertIn("code=ABCD", result["authorizationUrl"])
        post.assert_called_once()

    @patch("backend.services.plex_auth.requests.get")
    def test_authenticated_account_request_rejects_redirect(self, get):
        get.return_value = Response(
            301,
            headers={"Location": "https://other.test/account"},
        )

        with self.assertRaises(RedirectRejected):
            plex_auth.get_account("account-token", "client-id")

        get.assert_called_once()
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(
            get.call_args.kwargs["headers"]["X-Plex-Token"],
            "account-token",
        )

    @patch("backend.services.plex_auth.requests.get")
    def test_poll_pin_treats_a_null_token_as_pending(self, get):
        get.return_value = Response(payload={"id": 42, "authToken": None})

        token = plex_auth.poll_pin(42, "client-id")

        self.assertEqual(token, "")

    @patch("backend.services.plex_auth.requests.get")
    def test_resource_discovery_normalizes_owned_server_connections(self, get):
        get.return_value = Response(
            content=(
                b'<MediaContainer>'
                b'<Device name="Music Plex" product="Plex Media Server" '
                b'clientIdentifier="server-1" provides="server" owned="1" '
                b'accessToken="server-token">'
                b'<Connection uri="https://server-1.plex.direct:32400" '
                b'protocol="https" address="server-1.plex.direct" port="32400" '
                b'local="1"/>'
                b'<Connection uri="http://192.168.1.10:32400" protocol="http" '
                b'address="192.168.1.10" port="32400" local="1"/>'
                b'</Device>'
                b'</MediaContainer>'
            ),
            headers={"Content-Type": "application/xml"},
        )

        servers = plex_auth.get_resources("account-token", "client-id")

        self.assertEqual(servers[0]["clientIdentifier"], "server-1")
        self.assertTrue(servers[0]["owned"])
        self.assertTrue(servers[0]["connections"][0]["secure"])
        self.assertFalse(servers[0]["connections"][1]["secure"])
        self.assertEqual(
            servers[0]["connections"][1]["uri"],
            "http://192.168.1.10:32400",
        )
        self.assertEqual(servers[0]["accessToken"], "server-token")
        self.assertEqual(
            get.call_args.args[0],
            "https://plex.tv/api/resources",
        )
        self.assertEqual(get.call_args.kwargs["params"], {"includeHttps": "1"})


class PlexClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_cache_db()

    @patch("backend.services.plex.requests.get")
    def test_identity_parses_machine_identifier(self, get):
        get.return_value = Response(
            content=b'<MediaContainer machineIdentifier="server-1"/>'
        )
        result = plex.machine_identifier({"url": "http://plex:32400", "token": "token"})
        self.assertEqual(result, "server-1")

    @patch("backend.services.plex.requests.get")
    def test_identity_rejects_same_origin_redirect(self, get):
        get.return_value = Response(
            307,
            headers={"Location": "http://plex:32400/identity/"},
        )

        with self.assertRaises(RedirectRejected):
            plex.machine_identifier({
                "url": "http://plex:32400",
                "token": "server-token",
            })

        get.assert_called_once()
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(
            get.call_args.kwargs["headers"]["X-Plex-Token"],
            "server-token",
        )

    @patch("backend.services.plex.requests.get")
    def test_music_library_filters_sorts_and_builds_links(self, get):
        clear_cache("plex-library")
        clear_cache("plex-guid")
        get.side_effect = [
            Response(payload={
                "MediaContainer": {
                    "Directory": [
                        {"key": "movies", "type": "movie", "title": "Movies"},
                        {"key": "music", "type": "artist", "title": "Music"},
                    ]
                }
            }),
            Response(payload={
                "MediaContainer": {
                    "Metadata": [
                        {"title": "Zulu", "key": "/library/metadata/2", "thumb": "/z"},
                        {
                            "title": "alpha",
                            "titleSort": "The Alpha",
                            "key": "/library/metadata/1/children",
                            "thumb": "/a",
                            "guid": "plex://artist/artist-1",
                            "Genre": [
                                {"tag": "Alternative"},
                                {"tag": " alternative "},
                            ],
                            "Style": {"tag": "Indie Rock"},
                            "Mood": [{"tag": "Energetic"}],
                        },
                    ]
                }
            }),
            Response(payload={
                "MediaContainer": {
                    "Metadata": [{
                        "title": "An EP",
                        "parentTitle": "alpha",
                        "subtype": "ep",
                        "key": "/library/metadata/3",
                        "guid": "plex://album/album-3",
                        "Guid": [{
                            "id": "mbid://11111111-1111-1111-1111-111111111111"
                        }],
                        "Genre": [{"tag": "Rock"}],
                        "Style": [{"tag": "Garage Rock"}],
                        "Mood": [{"tag": "Rowdy"}],
                    }]
                }
            }),
        ]
        config = {
            "url": "http://plex:32400",
            "token": "token",
            "machineIdentifier": "server-1",
        }
        get.side_effect = list(get.side_effect) + [Response(payload={"MediaContainer": {"Metadata": []}})]
        artists = plex.music_library(config)
        releases = plex.library_release_groups(config)
        self.assertEqual([artist["name"] for artist in artists], ["alpha", "Zulu"])
        self.assertEqual(artists[0]["sortName"], "The Alpha")
        self.assertEqual(artists[0]["genres"], ["Alternative"])
        self.assertEqual(artists[0]["styles"], ["Indie Rock"])
        self.assertEqual(artists[0]["moods"], ["Energetic"])
        self.assertIn("key=%2Flibrary%2Fmetadata%2F1", artists[0]["url"])
        self.assertNotIn("%2Fchildren", artists[0]["url"])
        self.assertEqual(
            artists[0]["plexampUrl"],
            "https://listen.plex.tv/artist/artist-1?"
            "source=server-1&key=%2Flibrary%2Fmetadata%2F1",
        )
        self.assertEqual([release["name"] for release in releases], ["An EP"])
        self.assertEqual(releases[0]["releaseType"], "ep")
        self.assertEqual(releases[0]["genres"], ["Rock"])
        self.assertEqual(releases[0]["styles"], ["Garage Rock"])
        self.assertEqual(releases[0]["moods"], ["Rowdy"])
        self.assertEqual(
            releases[0]["plexampUrl"],
            "https://listen.plex.tv/album/album-3?"
            "source=server-1&key=%2Flibrary%2Fmetadata%2F3",
        )
        self.assertEqual(
            releases[0]["musicbrainzReleaseId"],
            "11111111-1111-1111-1111-111111111111",
        )
        plex.apply_release_group_mappings(config, {
            "11111111-1111-1111-1111-111111111111":
                "22222222-2222-2222-2222-222222222222",
        })
        enriched = plex.library_release_groups(config)[0]
        self.assertTrue(enriched["releaseGroupResolved"])
        self.assertEqual(
            enriched["musicbrainzReleaseGroupId"],
            "22222222-2222-2222-2222-222222222222",
        )
        self.assertEqual(get.call_count, 4)
        self.assertEqual(get.call_args_list[1].kwargs["params"]["type"], 8)
        self.assertEqual(get.call_args_list[2].kwargs["params"]["type"], 9)
        self.assertEqual(get.call_args_list[2].kwargs["params"]["includeGuids"], 1)

        with cache_db() as connection:
            guid_rows = connection.execute(
                "SELECT COUNT(*) AS count FROM api_cache "
                "WHERE cache_key LIKE 'plex-guid:%'"
            ).fetchone()["count"]
        self.assertEqual(guid_rows, 2)

    @patch("backend.services.plex.requests.get")
    def test_recent_scan_rejects_albums_returned_for_the_artist_query(self, get):
        get.side_effect = [
            Response(payload={"MediaContainer": {"Metadata": [{
                "type": "album",
                "title": "Album incorrectly returned as an artist",
                "ratingKey": "20",
            }]}}),
            Response(payload={"MediaContainer": {"Metadata": [{
                "type": "album",
                "title": "A New Album",
                "parentTitle": "A New Artist",
                "parentRatingKey": "10",
                "parentKey": "/library/metadata/10/children",
                "ratingKey": "20",
            }]}}),
            Response(payload={"MediaContainer": {"Metadata": [{
                "type": "artist",
                "title": "A New Artist",
                "ratingKey": "10",
                "key": "/library/metadata/10/children",
            }]}}),
        ]

        fixtures = list(get.side_effect)
        get.side_effect = fixtures[:2] + [Response(payload={"MediaContainer": {"Metadata": []}})] * 2 + fixtures[2:]
        result = plex._scan_sections(
            {
                "url": "http://plex:32400",
                "token": "token",
                "machineIdentifier": "server-1",
            },
            [{"id": "music", "title": "Music"}],
            recently_added=True,
        )

        self.assertEqual(
            [artist["name"] for artist in result["artists"]],
            ["A New Artist"],
        )
        self.assertEqual(
            [release["name"] for release in result["releaseGroups"]],
            ["A New Album"],
        )

    @patch("backend.services.plex.requests.get")
    def test_recent_album_hydrates_parent_artist_missing_from_recent_feed(self, get):
        get.side_effect = [
            Response(payload={"MediaContainer": {"Metadata": []}}),
            Response(payload={"MediaContainer": {"Metadata": [{
                "title": "A New Album",
                "parentTitle": "A New Artist",
                "parentRatingKey": "10",
                "parentKey": "/library/metadata/10/children",
                "parentGuid": "plex://artist/new-artist",
                "ratingKey": "20",
                "guid": "plex://album/new-album",
                "Guid": [{
                    "id": "mbid://11111111-1111-1111-1111-111111111111",
                }],
            }]}}),
            Response(payload={"MediaContainer": {"Metadata": [{
                "title": "A New Artist",
                "ratingKey": "10",
                "key": "/library/metadata/10/children",
                "guid": "plex://artist/new-artist",
            }]}}),
        ]

        fixtures = list(get.side_effect)
        get.side_effect = fixtures[:2] + [Response(payload={"MediaContainer": {"Metadata": []}})] * 2 + fixtures[2:]
        result = plex._scan_sections(
            {
                "url": "http://plex:32400",
                "token": "token",
                "machineIdentifier": "server-1",
            },
            [{"id": "music", "title": "Music"}],
            recently_added=True,
        )

        self.assertEqual([artist["name"] for artist in result["artists"]], [
            "A New Artist",
        ])
        self.assertEqual(result["artists"][0]["ratingKey"], "10")
        self.assertEqual(
            result["releaseGroups"][0]["artistRatingKey"],
            "10",
        )
        self.assertIn("/library/metadata/10", get.call_args_list[4].args[0])
        self.assertNotIn("/children", get.call_args_list[4].args[0])

    @patch("backend.services.plex.set_cache_document")
    @patch("backend.services.plex.upsert_cache_documents")
    @patch("backend.services.plex.get_cache_document")
    def test_release_mapping_also_matches_its_unmatched_parent_artist(
        self, get_document, upsert_documents, set_document
    ):
        payload = {
            "artists": [{
                "name": "A New Artist",
                "ratingKey": "10",
                "plexGuid": "plex://artist/new-artist",
                "guids": ["plex://artist/new-artist"],
                "musicbrainzId": "",
            }],
            "releaseGroups": [{
                "name": "A New Album",
                "artistName": "A New Artist",
                "artistRatingKey": "10",
                "ratingKey": "20",
                "musicbrainzReleaseId": "release-1",
            }],
        }
        get_document.return_value = payload

        changed = plex.apply_release_group_mappings(
            {"url": "http://plex", "machineIdentifier": "server-1"},
            {"release-1": "release-group-1"},
            artist_mappings={"release-1": "artist-1"},
        )

        self.assertEqual(changed, 1)
        self.assertEqual(payload["artists"][0]["musicbrainzId"], "artist-1")
        self.assertEqual(
            payload["releaseGroups"][0]["musicbrainzReleaseGroupId"],
            "release-group-1",
        )
        saved_guid_inventory = upsert_documents.call_args.args[1]
        self.assertEqual(
            saved_guid_inventory["server-1:artist:10"]["musicbrainzId"],
            "artist-1",
        )
        set_document.assert_called_once()

    def test_cached_plex_urls_are_repaired_without_rescanning(self):
        payload = plex._normalize_snapshot_urls(
            {"url": "http://plex", "machineIdentifier": "server-1"},
            {
                "artists": [{
                    "key": "/library/metadata/65537/children",
                    "ratingKey": "65537",
                    "thumb": "/library/metadata/65537/thumb/100",
                    "url": "https://app.plex.tv/old-link",
                    "artwork": "/api/artwork/plex-artist/65537",
                    "plexGuid": "",
                    "guids": ["plex://artist/artist-65537"],
                }],
                "releaseGroups": [],
            },
        )

        url = payload["artists"][0]["url"]
        self.assertIn("key=%2Flibrary%2Fmetadata%2F65537", url)
        self.assertNotIn("%2Fchildren", url)
        self.assertEqual(
            payload["artists"][0]["plexampUrl"],
            "https://listen.plex.tv/artist/artist-65537?"
            "source=server-1&key=%2Flibrary%2Fmetadata%2F65537",
        )
        artwork = payload["artists"][0]["artwork"]
        self.assertRegex(
            artwork,
            r"^/api/artwork/plex-artist/65537\?v=[0-9a-f]{16}$",
        )
        changed = plex._normalize_snapshot_urls(
            {"url": "http://plex", "machineIdentifier": "server-1"},
            {
                "artists": [{
                    "ratingKey": "65537",
                    "thumb": "/library/metadata/65537/thumb/200",
                }],
                "releaseGroups": [],
            },
        )
        self.assertNotEqual(artwork, changed["artists"][0]["artwork"])

    @patch("backend.services.plex.requests.get")
    def test_full_scan_only_reads_selected_music_sections(self, get):
        clear_cache("plex-library")
        clear_cache("plex-guid")
        get.side_effect = [
            Response(payload={
                "MediaContainer": {
                    "Directory": [
                        {"key": "1", "type": "artist", "title": "Music"},
                        {"key": "2", "type": "artist", "title": "Other Music"},
                    ]
                }
            }),
            Response(payload={
                "MediaContainer": {
                    "Metadata": [
                        {"title": "Selected Artist", "key": "/library/metadata/1"},
                    ]
                }
            }),
            Response(payload={"MediaContainer": {"Metadata": []}}),
        ]

        get.side_effect = list(get.side_effect) + [Response(payload={"MediaContainer": {"Metadata": []}})]
        result = plex.full_library_scan({
            "url": "http://plex:32400",
            "token": "token",
            "machineIdentifier": "server-2",
            "librarySectionIds": ["2"],
        })

        self.assertEqual(
            [artist["name"] for artist in result["artists"]],
            ["Selected Artist"],
        )
        self.assertIn("/library/sections/2/all", get.call_args_list[1].args[0])
        self.assertIn("/library/sections/2/all", get.call_args_list[2].args[0])
        self.assertEqual(get.call_args_list[1].kwargs["params"]["type"], 8)
        self.assertEqual(get.call_args_list[2].kwargs["params"]["type"], 9)
        self.assertEqual(get.call_count, 4)

    def test_unchanged_recent_scan_skips_snapshot_and_guid_writes(self):
        artist = {
            "name": "Cached Artist",
            "ratingKey": "1",
            "musicbrainzId": "artist-1",
        }
        release = {
            "name": "Cached Album",
            "ratingKey": "2",
            "musicbrainzReleaseId": "release-1",
            "releaseGroupResolved": False,
        }
        cached = {
            "snapshotVersion": plex.SNAPSHOT_VERSION,
            "artists": [artist],
            "releaseGroups": [release],
            "sectionIds": ["music"],
            "scannedAt": 1,
        }
        with (
            patch("backend.services.plex.get_cache_document", return_value=cached),
            patch(
                "backend.services.plex.selected_music_sections",
                return_value=[{"id": "music", "title": "Music"}],
            ),
            patch(
                "backend.services.plex._scan_sections",
                return_value={"artists": [dict(artist)], "releaseGroups": [dict(release)]},
            ),
            patch("backend.services.plex._save_snapshot") as save_snapshot,
        ):
            result = plex.recently_added_scan({
                "url": "http://plex",
                "machineIdentifier": "server-1",
            })

        self.assertFalse(result["changed"])
        self.assertEqual(result["artistMbids"], [])
        self.assertEqual(result["releaseMbids"], ["release-1"])
        save_snapshot.assert_not_called()

    def test_recent_scan_writes_only_changed_guid_documents(self):
        cached_artist = {
            "name": "Cached Artist",
            "ratingKey": "1",
            "musicbrainzId": "artist-1",
            "thumb": "/old",
        }
        updated_artist = {**cached_artist, "thumb": "/new"}
        cached = {
            "snapshotVersion": plex.SNAPSHOT_VERSION,
            "artists": [cached_artist],
            "releaseGroups": [],
            "sectionIds": ["music"],
            "scannedAt": 1,
        }
        with (
            patch("backend.services.plex.get_cache_document", return_value=cached),
            patch(
                "backend.services.plex.selected_music_sections",
                return_value=[{"id": "music", "title": "Music"}],
            ),
            patch(
                "backend.services.plex._scan_sections",
                return_value={"artists": [updated_artist], "releaseGroups": []},
            ),
            patch("backend.services.plex._save_snapshot") as save_snapshot,
        ):
            result = plex.recently_added_scan({
                "url": "http://plex",
                "machineIdentifier": "server-1",
            })

        self.assertTrue(result["changed"])
        self.assertEqual(result["artistMbids"], ["artist-1"])
        self.assertEqual(result["releaseMbids"], [])
        self.assertEqual(
            save_snapshot.call_args.kwargs["guid_inventory"],
            {"artists": [updated_artist], "releaseGroups": []},
        )

    def test_unchanged_full_scan_returns_no_artist_enrichment_targets(self):
        artist = {
            "name": "Cached Artist",
            "ratingKey": "1",
            "musicbrainzId": "artist-1",
        }
        cached = {
            "snapshotVersion": plex.SNAPSHOT_VERSION,
            "artists": [artist],
            "releaseGroups": [],
            "sectionIds": ["music"],
            "scannedAt": 1,
        }
        with (
            patch("backend.services.plex.get_cache_document", return_value=cached),
            patch(
                "backend.services.plex.selected_music_sections",
                return_value=[{"id": "music", "title": "Music"}],
            ),
            patch(
                "backend.services.plex._scan_sections",
                return_value={"artists": [dict(artist)], "releaseGroups": []},
            ),
            patch("backend.services.plex._save_snapshot") as save_snapshot,
        ):
            result = plex.full_library_scan({
                "url": "http://plex",
                "machineIdentifier": "server-1",
            })

        self.assertFalse(result["changed"])
        self.assertEqual(result["artistMbids"], [])
        self.assertEqual(result["releaseMbids"], [])
        save_snapshot.assert_called_once()
