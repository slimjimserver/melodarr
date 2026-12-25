from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch

import requests

from backend import storage, track_search_index
from backend.services import (
    anime_theme_links,
    musicbrainz,
)
from tests.helpers import DatabaseTestCase, Response, _release_group_fixture


class MusicRoutesTests(DatabaseTestCase):
    @patch("backend.services.deezer.get")
    @patch("backend.routes.music.deezer_artist.select", return_value={"deezer_artist_id": 399990})
    def test_deezer_album_popularity_matches_and_caches_the_verified_artists_albums(self, select, get):
        artist_id = "d1393ecb-431b-4fde-a6ea-d769f2f040cb"
        album_id = "42ef0ba4-111c-4b2b-86f2-a5831d72244e"
        duplicate_id = "f0387d06-86d9-40e6-9bb3-c82de9002006"
        track_search_index.replace_musicbrainz_artist_discography(artist_id, [({
            "release-groups": [
                _release_group_fixture(album_id, "Golden Hour", date="2018-03-30"),
                _release_group_fixture(duplicate_id, "Golden Hour", date="2020-03-30"),
            ],
        }, None)])
        get.side_effect = [
            {"next": "next page", "data": [
                {"id": 1, "record_type": "single", "title": "Golden Hour", "fans": 9000,
                 "release_date": "2018-03-30"},
                {"id": 2, "record_type": "album", "title": "Golden Hour", "fans": 8000},
            ]},
            {"data": [
                {"id": 3, "record_type": "album", "title": "Golden—Hour", "fans": 1300,
                 "release_date": "2018-03-30"},
                {"id": 4, "record_type": "album", "title": "Unmatched Album", "fans": 2900},
            ]},
        ]
        self.register()
        url = f"/api/music/artist/{artist_id}/release-popularity"
        for _ in range(2):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"fanCounts": {album_id: 1300}})
        self.assertEqual([call.args[0] for call in get.call_args_list], ["/artist/399990/albums"] * 2)
        self.assertEqual([call.kwargs["index"] for call in get.call_args_list], [0, 2])
        select.assert_called_with(artist_id)

    @patch("backend.routes.music._deezer_album_fan_counts", side_effect=requests.Timeout)
    def test_artist_release_popularity_handles_unavailable_deezer_rankings(self, counts):
        self.register()
        response = self.client.get("/api/music/artist/not-an-id/release-popularity")
        self.assertEqual(response.status_code, 400)
        counts.assert_not_called()

        response = self.client.get("/api/music/artist/d1393ecb-431b-4fde-a6ea-d769f2f040cb/release-popularity")
        self.assertEqual(response.status_code, 502)
        counts.assert_called_once()

    @staticmethod
    def spotify_relation_cases(kind):
        valid = f"https://open.spotify.com/{kind}/valid-id?si=example"
        return (
            ("valid", [valid], valid),
            ("no relation", [], ""),
            ("HTTP", [f"http://open.spotify.com/{kind}/valid-id"], ""),
            ("JavaScript", ["javascript:alert('spotify.com')"], ""),
            ("path spoof", ["https://attacker.example/path/spotify.com"], ""),
            ("domain suffix", ["https://spotify.com.attacker.example/"], ""),
            ("subdomain suffix", ["https://open.spotify.com.attacker.example/"], ""),
            ("query spoof", ["https://attacker.example/?next=https://open.spotify.com"], ""),
            ("username", [f"https://user@open.spotify.com/{kind}/valid-id"], ""),
            ("password", [f"https://user:pass@open.spotify.com/{kind}/valid-id"], ""),
            ("userinfo spoof", ["https://open.spotify.com@attacker.example/"], ""),
            ("malformed host", ["https://[invalid/"], ""),
            ("malformed port", [f"https://open.spotify.com:bad/{kind}/valid-id"], ""),
            ("out-of-range port", [f"https://open.spotify.com:99999/{kind}/valid-id"], ""),
            ("unexpected port", [f"https://open.spotify.com:444/{kind}/valid-id"], ""),
            ("control character", [f"https://open.spotify.com/{kind}/bad\nlink"], ""),
            ("non-string", [None], ""),
            ("later valid relation", ["https://attacker.example/path/spotify.com", valid], valid),
        )

    @patch("backend.routes.music.musicbrainz.search")
    def test_complete_artist_track_snapshot_still_searches_musicbrainz_on_miss(
        self, search,
    ):
        artist_id = "11111111-1111-4111-8111-111111111111"
        search.return_value = {"recordings": []}
        track_search_index.replace_artist_track_snapshot(
            artist_id, [], release_count=0, recording_count=0,
        )

        response = self.client.get(
            f"/api/music/artist/{artist_id}/tracks?q=Unknown",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["candidateCount"], 0)
        search.assert_called_once()

    @patch("backend.routes.music.track_search_index.cached_release_groups")
    @patch("backend.routes.music.musicbrainz.search")
    def test_snapshot_miss_can_find_guest_release_from_fresh_response(
        self, search, cached_groups,
    ):
        artist_id = "11111111-1111-4111-8111-111111111111"
        group_id = "22222222-2222-4222-8222-222222222222"
        track_search_index.replace_artist_track_snapshot(
            artist_id, [], release_count=0, recording_count=1,
        )
        search.return_value = {"recordings": [{
            "id": "33333333-3333-4333-8333-333333333333",
            "title": "Guest song",
            "artist-credit": [{
                "name": "Artist", "artist": {"id": artist_id},
            }],
            "releases": [{
                "id": "44444444-4444-4444-8444-444444444444",
                "release-group": {"id": group_id, "title": "Compilation"},
            }],
        }]}
        cached_groups.return_value = {
            group_id: {
                "id": group_id, "title": "Compilation",
                "primary-type": "Album", "secondary-types": [],
            },
        }

        response = self.client.get(
            f"/api/music/artist/{artist_id}/tracks?q=Guest%20song",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["candidateCount"], 1)
        self.assertEqual(response.get_json()["results"][0]["id"], group_id)

    @patch("backend.routes.music.track_search_index.index_release")
    @patch("backend.routes.music.musicbrainz.get")
    def test_release_tracklist_includes_local_romanization_without_extra_lookup(
        self, get, index_release
    ):
        get.return_value = {
            "id": "release-with-japanese-tracks",
            "title": "Example release",
            "artist-credit": [{"name": "ReoNa"}],
            "media": [{"tracks": [
                {"number": "1", "title": "じゃあな"},
                {"number": "2", "title": "more than words"},
                {"number": "3", "recording": {"title": "幸せ。"}},
            ]}],
        }

        response = self.client.get(
            "/api/music/release/release-with-japanese-tracks",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(track["title"], track["romanizedTitle"])
             for track in response.get_json()["tracks"]],
            [("じゃあな", "Jaana"), ("more than words", ""),
             ("幸せ。", "Shiawase.")],
        )
        get.assert_called_once()
        self.assertEqual(
            get.call_args.args[1],
            "recordings+artist-credits+release-groups+isrcs",
        )
        index_release.assert_called_once()

    @patch("backend.routes.music.track_search_index.cached_release_groups")
    @patch("backend.routes.music.track_search_index.search_artist_tracks")
    def test_artist_track_search_returns_cached_release_group_cards(
        self,
        search_tracks,
        cached_groups,
    ):
        artist_id = "11111111-1111-4111-8111-111111111111"
        album_id = "22222222-2222-4222-8222-222222222222"
        single_id = "33333333-3333-4333-8333-333333333333"
        search_tracks.return_value = [
            {
                "normalized_title": "honeymoon avenue",
                "release_group_mbid": album_id,
            },
            {
                "normalized_title": "honeymoon avenue",
                "release_group_mbid": single_id,
            },
        ]
        cached_groups.return_value = {
            album_id: {
                "id": album_id,
                "title": "Yours Truly",
                "primary-type": "Album",
                "secondary-types": [],
                "first-release-date": "2013-08-30",
            },
            single_id: {
                "id": single_id,
                "title": "Honeymoon Avenue",
                "primary-type": "Single",
                "secondary-types": [],
                "first-release-date": "2013",
            },
        }

        response = self.client.get(
            f"/api/music/artist/{artist_id}/tracks?q=Honeymoon%20Avenue",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["candidateCount"], 2)
        self.assertEqual(
            [(group["title"], group["type"]) for group in payload["results"]],
            [("Yours Truly", "Album"), ("Honeymoon Avenue", "Single")],
        )
        self.assertTrue(all(
            group["matchedTracks"] == ["honeymoon avenue"]
            for group in payload["results"]
        ))
        search_tracks.assert_called_once_with(artist_id, "Honeymoon Avenue")

    @patch("backend.routes.music.track_search_index.index_recording_search")
    @patch("backend.routes.music.track_search_index.cached_release_groups")
    @patch("backend.routes.music.track_search_index.search_artist_tracks")
    @patch("backend.routes.music.musicbrainz.search")
    def test_artist_track_search_populates_a_new_artist_on_demand(
        self,
        search,
        search_tracks,
        cached_groups,
        index_recording_search,
    ):
        artist_id = "020bfbb4-05c3-4c86-b372-17825c262094"
        album_id = "22222222-2222-4222-8222-222222222222"
        response = {"recordings": [{"id": "recording-id"}]}
        search.return_value = response
        search_tracks.side_effect = [
            [],
            [{
                "normalized_title": "like a stone",
                "release_group_mbid": album_id,
            }],
        ]
        cached_groups.return_value = {
            album_id: {
                "id": album_id,
                "title": "Audioslave",
                "primary-type": "Album",
                "secondary-types": [],
                "first-release-date": "2002-11-19",
            },
        }

        result = self.client.get(
            f"/api/music/artist/{artist_id}/tracks?q=Like%20a%20Stone",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()["results"][0]["title"], "Audioslave")
        recording_query, search_type = search.call_args.args
        self.assertIn('recording:"Like a Stone"', recording_query)
        self.assertIn(f"arid:{artist_id}", recording_query)
        self.assertEqual(search_type, "track")
        self.assertEqual(search.call_args.kwargs, {
            "priority": "interactive",
            "plain_search": False,
            "limit": 50,
        })
        index_recording_search.assert_called_once_with(response)
        self.assertEqual(search_tracks.call_count, 2)

    @patch("backend.routes.music.track_search_index.index_cached_release")
    @patch("backend.routes.music.detail_cache.cached_response")
    @patch("backend.routes.music.musicbrainz.get")
    def test_cached_release_response_backfills_the_track_index(
        self,
        get,
        cached_response,
        index_cached_release,
    ):
        cached_response.return_value = {"id": "release-id"}
        index_cached_release.side_effect = [False, False, True]

        response = self.client.get(
            "/api/music/release/release-id",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        get.assert_not_called()
        self.assertEqual(
            [item.args[0] for item in index_cached_release.call_args_list],
            [
                musicbrainz.metadata_cache_key(
                    "/release/release-id",
                    "recordings+artist-credits+release-groups+isrcs",
                ),
                musicbrainz.metadata_cache_key(
                    "/release/release-id",
                    "recordings+artist-credits+release-groups",
                ),
                musicbrainz.metadata_cache_key(
                    "/release/release-id",
                    "recordings+artist-credits",
                ),
            ],
        )

    @patch("backend.routes.music.deezer_artist.related_artists", return_value=None)
    @patch("backend.services.artist_discovery.listenbrainz.similar_artists", return_value=[])
    @patch("backend.services.artist_discovery.lastfm.get_public")
    @patch("backend.services.artist_discovery.get_lastfm_api_key", return_value="")
    def test_similar_artists_is_empty_when_public_providers_have_no_matches(
        self, get_api_key, get_public, listenbrainz_similar, deezer_related
    ):
        artist_id = "11111111-1111-1111-1111-111111111111"
        self.register()

        response = self.client.get(f"/api/music/artist/{artist_id}/similar")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            "artists": [],
            "configured": True,
            "provider": None,
            "offset": 0,
            "limit": 12,
            "total": 0,
            "nextOffset": None,
            "hasMore": False,
            "pending": 0,
        })
        get_api_key.assert_called_once_with()
        get_public.assert_not_called()
        listenbrainz_similar.assert_called_once_with(artist_id)
        deezer_related.assert_called_once_with(artist_id, priority="interactive")

    @patch("backend.routes.music.lidarr.cached_artist_availability")
    @patch("backend.services.artist_discovery.lastfm.get_public")
    @patch(
        "backend.services.artist_discovery.get_lastfm_api_key",
        return_value="shared-lastfm-key",
    )
    def test_similar_artists_returns_navigable_deduplicated_matches(
        self, get_api_key, get_public, artist_availability
    ):
        artist_id = "11111111-1111-1111-1111-111111111111"
        similar_id = "22222222-2222-2222-2222-222222222222"
        tracked_id = "33333333-3333-3333-3333-333333333333"
        get_public.return_value = {
            "similarartists": {
                "artist": [
                    {"mbid": artist_id, "name": "Current artist", "match": "1"},
                    {"mbid": similar_id, "name": "Neighbor", "match": "0.913"},
                    {"mbid": similar_id, "name": "Duplicate", "match": "0.8"},
                    {"mbid": "", "name": "Missing identifier", "match": "0.7"},
                    {"mbid": tracked_id, "name": "Tracked", "match": "0.5"},
                    {"mbid": "invalid", "name": "Invalid identifier", "match": "0.4"},
                ],
            },
        }
        artist_availability.return_value = {tracked_id: {"id": 42}}
        self.register()

        response = self.client.get(f"/api/music/artist/{artist_id}/similar")
        payload = response.get_json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertTrue(payload["configured"])
        self.assertEqual(payload["total"], 4)
        self.assertEqual(payload["pending"], 2)
        self.assertFalse(payload["hasMore"])
        self.assertIsNone(payload["nextOffset"])
        self.assertEqual([artist["id"] for artist in payload["artists"]], [
            similar_id,
            tracked_id,
        ])
        self.assertEqual(payload["artists"][0], {
            "id": similar_id,
            "name": "Neighbor",
            "type": "91% match",
            "rank": 0,
            "match": 0.913,
            "coverArt": f"/api/artwork/artist/{similar_id}?size=thumb",
            "availableInLidarr": False,
            "recommendationSource": "Similar on Last.fm",
        })
        self.assertTrue(payload["artists"][1]["availableInLidarr"])
        get_api_key.assert_called_once_with()
        get_public.assert_called_once_with(
            "artist.getsimilar",
            "shared-lastfm-key",
            mbid=artist_id,
            limit=50,
            autocorrect=1,
        )

    @patch("backend.routes.music.get_service")
    @patch("backend.routes.music.lidarr.cached_artist_availability")
    @patch("backend.routes.music._plex_artist")
    def test_artist_availability_returns_live_cached_service_links(
        self, plex_artist, artist_availability, get_service
    ):
        get_service.side_effect = lambda name: {"configured": name}
        plex_artist.return_value = {
            "url": "https://app.plex.tv/artist",
            "plexampUrl": "https://listen.plex.tv/artist/example",
        }
        artist_availability.return_value = {
            "artist-id": {"id": 42, "name": "Tracked Artist"},
        }
        self.register()

        response = self.client.get(
            "/api/music/artist/artist-id/availability"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.get_json(), {
            "id": "artist-id",
            "availableInPlex": True,
            "availableInLidarr": True,
            "plexUrl": "https://app.plex.tv/artist",
            "plexampUrl": "https://listen.plex.tv/artist/example",
            "releaseGroups": {},
            "settled": True,
        })

    @patch("backend.routes.music.get_service")
    @patch("backend.routes.music.lidarr.cached_library_availability")
    @patch("backend.routes.music.lidarr.cached_artist_availability")
    @patch("backend.routes.music._plex_release_group_inventory")
    @patch("backend.routes.music._plex_artist")
    def test_artist_availability_includes_incomplete_discography_groups(
        self,
        plex_artist,
        plex_inventory,
        artist_availability,
        album_availability,
        get_service,
    ):
        get_service.side_effect = lambda name: {"configured": name}
        plex_artist.return_value = {"url": "https://app.plex.tv/artist"}
        plex_inventory.return_value = {"group-id": [{"name": "Owned Album"}]}
        artist_availability.return_value = {"artist-id": {"id": 42}}
        album_availability.return_value = {
            "group-id": {"fullyAvailable": True},
        }
        self.register()

        response = self.client.get(
            "/api/music/artist/artist-id/availability"
            "?releaseGroup=group-id"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["releaseGroups"], {
            "group-id": {
                "availableInPlex": True,
                "availableInLidarr": True,
                "fullyAvailableInLidarr": True,
                "requestStatus": "available",
                "downloadStatus": None,
            },
        })

    def test_batch_release_group_availability_uses_live_cached_status(self):
        with (
            patch("backend.routes.music._plex_release_group_inventory") as plex_groups,
            patch("backend.routes.music.lidarr.cached_library_availability") as albums,
            patch("backend.routes.music._download_snapshot") as downloads,
            patch("backend.routes.music.pending_lidarr_search_mbids") as pending,
        ):
            plex_groups.return_value = {
                "owned": [{"name": "Owned", "url": "https://app.plex.tv/owned"}],
            }
            albums.return_value = {
                "loading": {"fullyAvailable": False},
                "owned": {"fullyAvailable": True},
            }
            downloads.return_value = {"loading": {
                "progress": 42, "status": "downloading", "downloadId": 99,
            }}
            pending.return_value = {"loading"}
            self.register()

            response = self.client.get(
                "/api/music/release-groups/availability"
                "?releaseGroup=loading&releaseGroup=owned&releaseGroup=loading"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        groups = response.get_json()["releaseGroups"]
        self.assertEqual(list(groups), ["loading", "owned"])
        self.assertEqual(groups["loading"]["requestStatus"], "downloading")
        self.assertEqual(groups["loading"]["downloadStatus"]["progress"], 42)
        self.assertFalse(groups["loading"]["fullyAvailableInLidarr"])
        self.assertEqual(groups["owned"]["requestStatus"], "available")
        self.assertEqual(groups["owned"]["plexReleases"][0]["url"], "https://app.plex.tv/owned")
        self.assertNotIn("downloadId", response.get_data(as_text=True))

    @patch("backend.routes.music.get_service")
    @patch("backend.routes.music.lidarr.cached_library_availability")
    @patch("backend.routes.music._plex_release_group_inventory")
    def test_release_group_availability_waits_for_lidarr_download_completion(
        self, plex_inventory, lidarr_availability, get_service
    ):
        get_service.side_effect = lambda name: {"configured": name}
        plex_inventory.return_value = {
            "group-id": [{
                "name": "Owned Album",
                "releaseType": "album",
                "musicbrainzReleaseId": "release-id",
                "url": "https://app.plex.tv/album",
                "plexampUrl": "https://listen.plex.tv/album/example",
            }],
        }
        lidarr_availability.return_value = {
            "group-id": {
                "fullyAvailable": False,
                "trackFileCount": 3,
                "totalTrackCount": 10,
            },
        }
        self.register()

        response = self.client.get(
            "/api/music/release-group/group-id/availability"
        )
        payload = response.get_json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertTrue(payload["availableInPlex"])
        self.assertTrue(payload["availableInLidarr"])
        self.assertFalse(payload["fullyAvailableInLidarr"])
        self.assertFalse(payload["settled"])
        self.assertEqual(payload["ownedReleaseIds"], ["release-id"])
        self.assertEqual(
            payload["plexReleases"][0]["url"],
            "https://app.plex.tv/album",
        )

    def test_monitored_album_without_exact_request_has_no_requested_status(self):
        headers = {"X-CSRF-Token": self.register()}
        with self.client.session_transaction() as session:
            user_id = session["user_id"]
        album_id = "11111111-1111-4111-8111-111111111111"
        other_id = "22222222-2222-4222-8222-222222222222"
        url = f"/api/music/release-group/{album_id}/availability"
        # Even an artist history row with the same ID cannot prove an album request.
        storage.record_request(user_id, "artist", album_id, "Artist")
        storage.record_request(user_id, "release-group", other_id, "Another album")
        with (
            patch("backend.routes.music._plex_release_group_inventory", return_value={}),
            patch("backend.routes.music.lidarr.cached_library_availability", return_value={
                album_id: {"monitored": True, "trackFileCount": 0},
            }),
            patch("backend.routes.music.lidarr.cached_download_availability", return_value={}),
        ):
            initial = self.client.get(url).get_json()
            self.assertTrue(initial["availableInLidarr"])
            self.assertIsNone(initial["requestStatus"])
            self.assertIsNone(initial["ownRequestId"])
            storage.record_request(user_id, "release-group", album_id.upper(), "Exact album")
            requested = self.client.get(url).get_json()
            self.assertEqual(requested["requestStatus"], "requested")
            self.assertIsNotNone(requested["ownRequestId"])
            response = self.client.delete(f"/api/requests/{requested['ownRequestId']}", headers=headers)
            self.assertEqual(response.status_code, 200)
            removed = self.client.get(url).get_json()
            self.assertIsNone(removed["requestStatus"])
            self.assertIsNone(removed["ownRequestId"])
            self.assertTrue(removed["availableInLidarr"])

    def test_release_group_availability_uses_safe_lifecycle_precedence(self):
        self.register()
        download = {
            "progress": 45,
            "status": "downloading",
            "trackedDownloadStatus": "ok",
            "trackedDownloadState": "downloading",
            "timeLeft": "00:05:00.1234567",
            "estimatedCompletionTime": "2026-08-05T20:56:32Z",
            "downloadId": 17,
            "title": "private title",
            "indexer": "private indexer",
            "downloadClient": "private client",
            "path": "private path",
        }
        with (
            patch("backend.routes.music._plex_release_group_inventory", return_value={}),
            patch("backend.routes.music.lidarr.cached_library_availability") as albums,
            patch("backend.routes.music.lidarr.cached_download_availability") as downloads,
            patch("backend.routes.music.pending_lidarr_search_mbids") as pending,
        ):
            albums.return_value = {"group-id": {"fullyAvailable": True}}
            downloads.return_value = {"group-id": download}
            pending.return_value = {"group-id"}
            available = self.client.get("/api/music/release-group/group-id/availability")
            available_payload = available.get_json()
            self.assertEqual(available_payload["requestStatus"], "available")
            self.assertIsNone(available_payload["downloadStatus"])

            albums.return_value = {"group-id": {"fullyAvailable": False}}
            pending.return_value = {"group-id"}
            downloading = self.client.get("/api/music/release-group/group-id/availability")
            downloading_payload = downloading.get_json()
            self.assertEqual(downloading_payload["requestStatus"], "downloading")
            self.assertEqual(set(downloading_payload["downloadStatus"]), {
                "progress", "status", "trackedDownloadStatus", "trackedDownloadState",
                "timeLeft", "estimatedCompletionTime",
            })
            serialized = downloading.get_data(as_text=True)
            for forbidden in ("downloadId", "private title", "private indexer", "private client", "private path"):
                self.assertNotIn(forbidden, serialized)

            downloads.return_value = {}
            queued = self.client.get("/api/music/release-group/group-id/availability")
            self.assertEqual(queued.get_json()["requestStatus"], "queued")

    @patch("backend.routes.music.musicbrainz.get")
    def test_completed_artist_payload_uses_shared_cache_and_etag(self, get):
        get.side_effect = [
            {
                "id": "etag-artist",
                "name": "Cached Artist",
                "relations": [],
                "genres": [],
            },
            {"release-groups": [], "release-group-count": 0},
        ]
        self.register()

        first = self.client.get("/api/music/artist/etag-artist")
        etag = first.headers.get("ETag")
        second = self.client.get(
            "/api/music/artist/etag-artist",
            headers={"If-None-Match": etag},
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.get_json()["name"], "Cached Artist")
        self.assertEqual(first.headers["Cache-Control"], "private, max-age=60")
        self.assertTrue(etag.startswith('W/"'))
        self.assertEqual(second.status_code, 304)
        self.assertEqual(second.data, b"")
        self.assertEqual(get.call_count, 2)

    @patch("backend.routes.music.lidarr.tracked_artist")
    @patch("backend.routes.music.musicbrainz.get")
    def test_artist_prefetch_miss_does_not_call_providers(self, get, tracked_artist):
        get.return_value = None

        response = self.client.get(
            "/api/music/artist/artist-id?prefetch=1",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        get.assert_called_once()
        self.assertTrue(get.call_args.kwargs["cache_only"])
        tracked_artist.assert_not_called()

    @patch("backend.routes.music.lidarr.albums_by_release_group")
    @patch("backend.routes.music.musicbrainz.get")
    def test_release_group_prefetch_miss_does_not_call_providers(
        self, get, albums_by_release_group
    ):
        get.return_value = None

        response = self.client.get(
            "/api/music/release-group/group-id?prefetch=1",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        get.assert_called_once()
        self.assertTrue(get.call_args.kwargs["cache_only"])
        albums_by_release_group.assert_not_called()

    @patch("backend.routes.music.musicbrainz.get")
    def test_release_prefetch_miss_does_not_call_musicbrainz(self, get):
        get.return_value = None

        response = self.client.get(
            "/api/music/release/release-id?prefetch=1",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        get.assert_called_once()
        self.assertTrue(get.call_args.kwargs["cache_only"])
        self.assertEqual(
            get.call_args.args[1],
            "recordings+artist-credits+release-groups+isrcs",
        )

    @patch("backend.routes.music.musicbrainz.get")
    def test_artist_detail_returns_english_alias(self, get):
        get.side_effect = [
            {
                "id": "artist-id",
                "name": "ポルカドットスティングレイ",
                "aliases": [{
                    "name": "POLKADOT STINGRAY",
                    "locale": "en",
                    "primary": True,
                }],
                "relations": [],
                "genres": [],
            },
            {"release-groups": [], "release-group-count": 0},
        ]

        response = self.client.get(
            "/api/music/artist/artist-id",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.get_json()["romanizedName"], "POLKADOT STINGRAY")
        self.assertEqual(get.call_args_list[0].args[1], "aliases+url-rels+genres")

    @patch("backend.routes.music.musicbrainz.get")
    def test_artist_discography_returns_romanized_release_titles(self, get):
        get.side_effect = [
            {
                "id": "artist-id",
                "name": "ポルカドットスティングレイ",
                "relations": [],
                "genres": [],
            },
            {
                "release-groups": [{
                    "id": "group-id",
                    "title": "極彩",
                    "aliases": [{"name": "In Full Color", "locale": "en"}],
                    "primary-type": "Album",
                }],
                "release-group-count": 1,
            },
        ]

        response = self.client.get(
            "/api/music/artist/artist-id",
            headers={"X-CSRF-Token": self.register()},
        )

        group = response.get_json()["sections"]["Album"][0]
        self.assertEqual(group["title"], "極彩")
        self.assertEqual(group["romanizedTitle"], "In Full Color")
        self.assertEqual(get.call_args_list[1].args[1], "aliases")

    @patch("backend.routes.music.musicbrainz.get")
    def test_release_group_preserves_ordered_credit_names_and_artist_ids(self, get):
        group_id = "1e63494b-40cc-4844-bd82-f422a488fabc"
        first = "11111111-1111-4111-8111-111111111111"
        second = "22222222-2222-4222-8222-222222222222"
        third = "33333333-3333-4333-8333-333333333333"
        get.side_effect = [
            {"id": group_id, "title": "Fire Away (Frost Children remix)", "artist-credit": [
                {"name": "Madeon", "artist": {"id": first, "name": "Canonical name"}},
                {"name": "Slayyyter", "artist": {"id": second}},
                {"artist": {"id": third, "name": "Frost Children"}},
                {"name": "Guest · Duo"},
                {"name": "Unmatched", "artist": {"id": "not-an-mbid"}},
            ]},
            {"releases": [], "release-count": 0},
        ]
        self.register()
        response = self.client.get(f"/api/music/release-group/{group_id}")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["artistCredits"], [
            {"name": "Madeon", "id": first},
            {"name": "Slayyyter", "id": second},
            {"name": "Frost Children", "id": third},
            {"name": "Guest · Duo", "id": ""},
            {"name": "Unmatched", "id": ""},
        ])
        self.assertEqual(payload["artist"], "Madeon · Slayyyter · Frost Children · Guest · Duo · Unmatched")
        self.assertEqual(payload["artistId"], first)
        self.assertEqual(get.call_count, 2)

    @patch("backend.routes.music.musicbrainz.get")
    def test_release_group_detail_returns_romanized_title(self, get):
        get.side_effect = [
            {
                "id": "group-id",
                "title": "極彩",
                "aliases": [{"name": "In Full Color", "locale": "en"}],
                "artist-credit": [],
                "relations": [],
            },
            {"releases": [], "release-count": 0},
        ]
        anime_theme_links.sync_anime_theme_mapping(
            {"slug": "anime", "name": "Example Anime"},
            {
                "id": 99,
                "label": "Opening 1",
                "type": "OP",
                "sequence": 1,
                "song": {"id": 100, "title": "Theme Song"},
            },
            {"state": "resolved", "releaseGroups": [{"id": "group-id"}]},
        )

        response = self.client.get(
            "/api/music/release-group/group-id",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.get_json()["romanizedTitle"], "In Full Color")
        self.assertEqual(response.get_json()["animeThemes"], [{
            "animeSlug": "anime",
            "animeName": "Example Anime",
            "animePath": "/anime/anime#theme-99",
            "themeId": 99,
            "themeLabel": "Opening 1",
            "themeType": "OP",
            "sequence": 1,
            "songId": 100,
            "songTitle": "Theme Song",
        }])
        self.assertEqual(
            get.call_args_list[0].args[1], "aliases+artist-credits+url-rels"
        )

    @patch("backend.routes.music.musicbrainz.get")
    def test_artist_detail_only_returns_valid_spotify_relation(self, get):
        csrf = self.register()
        for index, (case, resources, expected) in enumerate(
            self.spotify_relation_cases("artist")
        ):
            with self.subTest(case=case):
                artist_id = f"spotify-artist-{index}"
                get.side_effect = [
                    {
                        "id": artist_id,
                        "name": "Spotify Artist",
                        "relations": [{"url": {"resource": url}} for url in resources],
                        "genres": [],
                    },
                    {"release-groups": [], "release-group-count": 0},
                ]
                response = self.client.get(
                    f"/api/music/artist/{artist_id}",
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["spotify"], expected)

    @patch("backend.routes.music.musicbrainz.get")
    def test_release_group_detail_only_returns_valid_spotify_relation(self, get):
        csrf = self.register()
        for index, (case, resources, expected) in enumerate(
            self.spotify_relation_cases("album")
        ):
            with self.subTest(case=case):
                group_id = f"spotify-group-{index}"
                get.side_effect = [
                    {
                        "id": group_id,
                        "title": "Spotify Album",
                        "artist-credit": [],
                        "relations": [{"url": {"resource": url}} for url in resources],
                    },
                    {"releases": [], "release-count": 0},
                ]
                response = self.client.get(
                    f"/api/music/release-group/{group_id}",
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["spotify"], expected)

    @patch("backend.routes.music.musicbrainz.get")
    @patch("backend.routes.music.lidarr.cached_artist_availability")
    def test_artist_detail_marks_artist_already_tracked_in_lidarr(
        self, artist_availability, get
    ):
        artist_availability.return_value = {
            "artist-id": {"id": 42, "name": "Tracked Artist"}
        }
        get.side_effect = [
            {
                "id": "artist-id",
                "name": "Tracked Artist",
                "relations": [],
                "genres": [],
            },
            {"release-groups": [], "release-group-count": 0},
        ]

        response = self.client.get(
            "/api/music/artist/artist-id",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["availableInLidarr"])

    @patch("backend.routes.music.plex.cached_library_snapshot")
    @patch("backend.routes.music.lidarr.albums_by_artist")
    @patch("backend.routes.music.lidarr.tracked_artist")
    @patch("backend.routes.music.get_service")
    @patch("backend.routes.music.musicbrainz.get")
    def test_cold_artist_uses_lidarr_while_musicbrainz_cache_is_empty(
        self,
        get,
        get_service,
        tracked_artist,
        albums_by_artist,
        plex_snapshot,
    ):
        get.return_value = None
        get_service.side_effect = lambda name: (
            {"url": "http://lidarr", "apiKey": "key"}
            if name == "lidarr"
            else {"url": "http://plex"}
        )
        tracked_artist.return_value = {
            "id": 42,
            "foreignArtistId": "artist-id",
            "artistName": "Fast Artist",
            "artistType": "Group",
        }
        albums_by_artist.return_value = [{
            "foreignAlbumId": "group-id",
            "title": "Fast Album",
            "albumType": "Album",
            "releaseDate": "2025-04-03T00:00:00Z",
        }]
        plex_snapshot.return_value = {"artists": [], "releaseGroups": []}

        response = self.client.get(
            "/api/music/artist/artist-id",
            headers={"X-CSRF-Token": self.register()},
        )

        payload = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["provisional"])
        self.assertEqual(payload["metadataSource"], "Lidarr")
        self.assertEqual(payload["sections"]["Album"][0]["id"], "group-id")
        self.assertTrue(all(call.kwargs["cache_only"] for call in get.call_args_list))
        albums_by_artist.assert_called_once_with(42, get_service("lidarr"))

    @patch("backend.routes.music.lidarr.tracked_artist")
    @patch("backend.routes.music.musicbrainz.get")
    def test_artist_completion_skips_lidarr_and_populates_musicbrainz(
        self, get, tracked_artist
    ):
        get.side_effect = [
            None,
            {
                "id": "artist-id",
                "name": "Complete Artist",
                "relations": [],
                "genres": [],
            },
            {"release-groups": [], "release-group-count": 0},
        ]

        response = self.client.get(
            "/api/music/artist/artist-id?complete=1",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["provisional"])
        self.assertEqual(response.get_json()["metadataSource"], "MusicBrainz")
        tracked_artist.assert_not_called()
        self.assertTrue(get.call_args_list[0].kwargs["cache_only"])
        self.assertFalse(get.call_args_list[1].kwargs["cache_only"])

    @patch("backend.routes.music.plex.cached_library_snapshot")
    @patch("backend.routes.music.lidarr.albums_by_release_group")
    @patch("backend.routes.music.get_service")
    @patch("backend.routes.music.musicbrainz.get")
    def test_cold_release_group_uses_lidarr_before_musicbrainz(
        self, get, get_service, albums_by_release_group, plex_snapshot
    ):
        artist_id = "11111111-1111-4111-8111-111111111111"
        get.return_value = None
        get_service.side_effect = lambda name: (
            {"url": "http://lidarr", "apiKey": "key"}
            if name == "lidarr"
            else {"url": "http://plex"}
        )
        albums_by_release_group.return_value = Response(payload=[{
            "foreignAlbumId": "group-id",
            "title": "Fast Album",
            "albumType": "Album",
            "artist": {
                "foreignArtistId": artist_id,
                "artistName": "Fast Artist",
            },
            "releases": [{"foreignReleaseId": "release-id"}],
        }])
        plex_snapshot.return_value = {"artists": [], "releaseGroups": []}
        anime_theme_links.sync_anime_theme_mapping(
            {"slug": "anime", "name": "Example Anime"},
            {
                "id": 99,
                "label": "Opening 1",
                "type": "OP",
                "sequence": 1,
                "song": {"id": 100, "title": "Theme Song"},
            },
            {"state": "resolved", "releaseGroups": [{"id": "group-id"}]},
        )

        response = self.client.get(
            "/api/music/release-group/group-id",
            headers={"X-CSRF-Token": self.register()},
        )

        payload = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["provisional"])
        self.assertEqual(payload["artistId"], artist_id)
        self.assertEqual(payload["artistCredits"], [{"name": "Fast Artist", "id": artist_id}])
        self.assertEqual(payload["releases"][0]["id"], "release-id")
        self.assertEqual(payload["animeThemes"][0]["animePath"], "/anime/anime#theme-99")
        self.assertTrue(all(call.kwargs["cache_only"] for call in get.call_args_list))

    @patch("backend.routes.music.musicbrainz.get")
    def test_clicked_artist_uses_critical_priority_for_every_discography_page(
        self, get
    ):
        get.side_effect = [
            {
                "id": "artist-id",
                "name": "Large Artist",
                "relations": [],
                "genres": [],
            },
            {"release-groups": [], "release-group-count": 0},
        ]

        response = self.client.get(
            "/api/music/artist/artist-id",
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(get.call_args_list[0].kwargs["priority"], "critical")
        self.assertEqual(get.call_args_list[1].kwargs["priority"], "critical")

    @patch("backend.routes.music.plex.cached_library_snapshot")
    @patch("backend.routes.music.get_service")
    @patch("backend.routes.music.musicbrainz.get")
    def test_artist_discography_marks_release_groups_owned_in_plex(
        self, get, get_service, library_snapshot
    ):
        get.side_effect = [
            {"id": "artist-id", "name": "Artist", "relations": [], "genres": []},
            {
                "release-groups": [{
                    "id": "group-id",
                    "title": "Owned Album",
                    "primary-type": "Album",
                }],
                "release-group-count": 1,
            },
        ]
        get_service.return_value = {"url": "http://plex"}
        library_snapshot.return_value = {
            "releaseGroups": [{
                "name": "Owned Album",
                "musicbrainzReleaseId": "release-id",
                "musicbrainzReleaseGroupId": "group-id",
                "url": "https://app.plex.tv/album",
            }]
        }

        response = self.client.get(
            "/api/music/artist/artist-id",
            headers={"X-CSRF-Token": self.register()},
        )

        group = response.get_json()["sections"]["Album"][0]
        self.assertTrue(group["availableInPlex"])
        self.assertEqual(group["plexReleases"][0]["releaseId"], "release-id")

    @patch("backend.routes.music.lidarr.cached_library_availability")
    @patch("backend.routes.music.plex.cached_library_snapshot")
    @patch("backend.routes.music.get_service")
    @patch("backend.routes.music.musicbrainz.get")
    def test_release_group_marks_the_exact_plex_edition(
        self, get, get_service, library_snapshot, lidarr_availability
    ):
        get.side_effect = [
            {
                "id": "group-id",
                "title": "Owned Album",
                "artist-credit": [{
                    "name": "Artist",
                    "artist": {"id": "artist-id"},
                }],
                "relations": [],
            },
            {
                "releases": [{
                    "id": "release-id",
                    "title": "Owned Album",
                    "media": [],
                }],
                "release-count": 1,
            },
        ]
        get_service.return_value = {"url": "http://plex"}
        library_snapshot.return_value = {
            "releaseGroups": [{
                "name": "Owned Album",
                "musicbrainzReleaseId": "release-id",
                "musicbrainzReleaseGroupId": "group-id",
                "url": "https://app.plex.tv/album",
            }]
        }
        lidarr_availability.return_value = {
            "group-id": {"fullyAvailable": True}
        }

        response = self.client.get(
            "/api/music/release-group/group-id",
            headers={"X-CSRF-Token": self.register()},
        )

        payload = response.get_json()
        self.assertTrue(payload["availableInPlex"])
        self.assertTrue(payload["releases"][0]["availableInPlex"])
        self.assertTrue(payload["availableInLidarr"])
        self.assertTrue(payload["fullyAvailableInLidarr"])

    @patch("backend.routes.music.artist_metadata_worker.refresh_artist_metadata")
    @patch("backend.routes.music.musicbrainz.get")
    def test_refresh_artist_uses_atomic_critical_refresh(
        self, get, refresh_artist_metadata
    ):
        artist_id = "11111111-1111-1111-1111-111111111111"
        get.side_effect = [
            {"id": artist_id, "name": "Fresh Artist", "relations": [], "genres": []},
            {"release-groups": [], "release-group-count": 0},
        ]
        csrf_token = self.register()

        response = self.client.post(
            f"/api/music/artist/{artist_id}/refresh",
            json={},
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["name"], "Fresh Artist")
        self.assertEqual(get.call_count, 2)
        refresh_artist_metadata.assert_called_once_with(artist_id, "critical")
        self.assertTrue(all(call.kwargs["cache_only"] for call in get.call_args_list))
        self.assertTrue(all(call.kwargs["priority"] == "critical" for call in get.call_args_list))

    @patch("backend.routes.music.artist_metadata_worker.request_revalidation")
    def test_artist_revalidation_route_queues_background_check(self, request_check):
        artist_id = "11111111-1111-1111-1111-111111111111"
        request_check.return_value = {
            "status": "queued",
            "polling": True,
            "lastRefreshAt": None,
        }
        csrf_token = self.register()

        response = self.client.post(
            f"/api/music/artist/{artist_id}/revalidate",
            json={},
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["status"], "queued")
        request_check.assert_called_once_with(artist_id)

    @patch("backend.routes.music.artist_metadata_worker.status")
    def test_artist_revalidation_status_is_read_only(self, status):
        artist_id = "11111111-1111-1111-1111-111111111111"
        status.return_value = {
            "status": "refreshing",
            "polling": True,
            "lastRefreshAt": None,
        }
        self.register()

        response = self.client.get(
            f"/api/music/artist/{artist_id}/revalidation",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "refreshing")
        status.assert_called_once_with(artist_id)

    @patch("backend.routes.music.artist_metadata_worker.request_revalidation")
    def test_artist_revalidation_rejects_invalid_mbid(self, request_check):
        csrf_token = self.register()

        response = self.client.post(
            "/api/music/artist/not-an-mbid/revalidate",
            json={},
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 400)
        request_check.assert_not_called()
