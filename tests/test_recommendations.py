from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

import requests

from backend import recommendations as recommendation_engine
from tests.helpers import Response


class RecommendationAssemblyTests(unittest.TestCase):
    @patch("backend.recommendations.listenbrainz.recording_metadata")
    @patch("backend.recommendations.listenbrainz.recording_recommendations")
    def test_listenbrainz_deduplicates_using_highest_recording_score(
        self, recording_recommendations, recording_metadata
    ):
        recording_recommendations.return_value = [
            {"recording_mbid": "recording-1", "score": 0.4},
            {"recording_mbid": "recording-2", "score": 0.9},
        ]
        common_artist = {
            "artist_mbid": "artist-1",
            "name": "Test Artist",
            "type": "Person",
        }
        common_release = {
            "release_group_mbid": "group-1",
            "name": "Test Album",
            "album_artist_name": "Test Artist",
            "year": 2026,
            "type": "Album",
        }
        recording_metadata.return_value = {
            "recording-1": {
                "artist": {"artists": [common_artist]},
                "release": common_release,
            },
            "recording-2": {
                "artist": {"artists": [common_artist]},
                "release": common_release,
            },
        }

        artists, albums = recommendation_engine.listenbrainz_recommendations("listener")

        self.assertEqual(len(artists), 1)
        self.assertEqual(len(albums), 1)
        self.assertEqual(artists[0]["score"], 0.9)
        self.assertEqual(albums[0]["score"], 0.9)
        self.assertEqual(artists[0]["coverArt"], "/api/artwork/artist/artist-1?size=thumb")
        self.assertEqual(
            albums[0]["coverArt"], "/api/artwork/release-group/group-1?size=thumb"
        )

    @patch("backend.recommendations.listenbrainz.recording_metadata")
    @patch("backend.recommendations.listenbrainz.recording_recommendations")
    def test_listenbrainz_excludes_library_artists_and_requested_albums(
        self, recording_recommendations, recording_metadata
    ):
        recording_recommendations.return_value = [
            {"recording_mbid": "owned-recording", "score": 0.9},
            {"recording_mbid": "new-recording", "score": 0.8},
        ]
        recording_metadata.return_value = {
            "owned-recording": {
                "artist": {"artists": [{
                    "artist_mbid": "owned-artist",
                    "name": "Owned Artist",
                }]},
                "release": {
                    "release_group_mbid": "owned-artist-album",
                    "name": "Owned Artist Album",
                    "album_artist_name": "Owned Artist",
                },
            },
            "new-recording": {
                "artist": {"artists": [{
                    "artist_mbid": "new-artist",
                    "name": "New Artist",
                }]},
                "release": {
                    "release_group_mbid": "requested-album",
                    "name": "Requested Album",
                    "album_artist_name": "New Artist",
                },
            },
        }

        artists, albums = recommendation_engine.listenbrainz_recommendations(
            "listener",
            excluded_artist_ids={"owned-artist"},
            excluded_artist_names={"Owned Artist"},
            excluded_album_names={("New Artist", "Requested Album")},
        )

        self.assertEqual([artist["id"] for artist in artists], ["new-artist"])
        self.assertEqual([album["id"] for album in albums], ["owned-artist-album"])

    @patch("backend.recommendations._search_release_group")
    @patch("backend.recommendations._musicbrainz_lookup")
    def test_lastfm_release_mbid_is_normalized_to_release_group(
        self, musicbrainz_lookup, search_release_group
    ):
        musicbrainz_lookup.return_value = {
            "release-group": {"id": "release-group-id"}
        }
        result = recommendation_engine.resolve_lastfm_album_mbid(
            "release-id", "Album", "Artist"
        )
        self.assertEqual(result, "release-group-id")
        musicbrainz_lookup.assert_called_once_with(
            "/release/release-id", "release-groups"
        )
        search_release_group.assert_not_called()

    @patch("backend.recommendations.resolve_lastfm_album_mbid")
    @patch("backend.recommendations.lastfm.get")
    def test_failed_musicbrainz_album_lookup_skips_only_that_album(
        self, lastfm_get, resolve_album
    ):
        def get(method, *_args, **_kwargs):
            if method == "user.gettopartists":
                return {"topartists": {"artist": [{"mbid": "seed"}]}}
            if method == "artist.getsimilar":
                return {"similarartists": {"artist": [{
                    "mbid": "recommended-artist",
                    "name": "Recommended Artist",
                }]}}
            if method == "user.gettopalbums":
                return {"topalbums": {"album": []}}
            if method == "user.gettoptags":
                return {"toptags": {"tag": []}}
            if method == "artist.gettoptags":
                return {"toptags": {"tag": []}}
            if method == "artist.gettopalbums":
                return {"topalbums": {"album": [{
                    "mbid": "release-id",
                    "name": "Unavailable Album",
                    "artist": {"name": "Recommended Artist"},
                }]}}
            self.fail(f"Unexpected Last.fm method {method}")

        lastfm_get.side_effect = get
        resolve_album.side_effect = requests.HTTPError("MusicBrainz 503")
        with self.assertLogs("backend.recommendations", level="WARNING") as logs:
            artists, albums = recommendation_engine.lastfm_recommendations("user", "key")
        self.assertEqual(len(artists), 1)
        self.assertEqual(albums, [])
        self.assertIn("Skipping Last.fm album", logs.output[0])

    @patch("backend.recommendations._musicbrainz_lookup")
    @patch("backend.recommendations.resolve_lastfm_album_mbid")
    @patch("backend.recommendations.lastfm.get")
    def test_lastfm_weights_recent_taste_and_softly_boosts_new_releases(
        self, lastfm_get, resolve_album, musicbrainz_lookup
    ):
        def get(method, *_args, **kwargs):
            if method == "user.gettopartists":
                period = kwargs["period"]
                seed = (
                    {"mbid": "recent-seed", "name": "Recent Seed", "playcount": "100"}
                    if period == "1month"
                    else {"mbid": "old-seed", "name": "Old Seed", "playcount": "100"}
                )
                return {"topartists": {"artist": [seed]}}
            if method == "artist.getsimilar":
                if kwargs.get("mbid") == "recent-seed":
                    artists = [{
                        "mbid": "recent-match",
                        "name": "Recent Match",
                        "match": "0.8",
                    }]
                else:
                    artists = [{
                        "mbid": "owned-match",
                        "name": "Owned Match",
                        "match": "0.9",
                    }]
                return {"similarartists": {"artist": artists}}
            if method == "user.gettopalbums":
                return {"topalbums": {"album": []}}
            if method == "user.gettoptags":
                return {"toptags": {"tag": [{"name": "indie"}]}}
            if method == "artist.gettoptags":
                return {"toptags": {"tag": [{"name": "indie"}]}}
            if method == "artist.gettopalbums":
                return {"topalbums": {"album": [
                    {
                        "mbid": "old-album",
                        "name": "Old Album",
                        "artist": {"name": "Recent Match"},
                    },
                    {
                        "mbid": "new-album",
                        "name": "New Album",
                        "artist": {"name": "Recent Match"},
                    },
                ]}}
            self.fail(f"Unexpected Last.fm method {method}")

        lastfm_get.side_effect = get
        resolve_album.side_effect = lambda mbid, *_args: mbid
        musicbrainz_lookup.side_effect = lambda path: {
            "id": path.rsplit("/", 1)[-1],
            "title": "Old Album" if path.endswith("old-album") else "New Album",
            "first-release-date": "1980" if path.endswith("old-album") else "2025",
            "primary-type": "Album",
        }

        artists, albums = recommendation_engine.lastfm_recommendations(
            "user",
            "key",
            excluded_artist_ids={"owned-match"},
        )

        self.assertEqual([artist["id"] for artist in artists], ["recent-match"])
        self.assertEqual([album["id"] for album in albums], ["new-album", "old-album"])
        self.assertEqual(albums[0]["tasteTags"], ["indie"])

    @patch("backend.recommendations.plex.library_snapshot")
    @patch("backend.recommendations.lidarr.library_albums")
    @patch("backend.recommendations.lidarr.library_artists")
    @patch("backend.recommendations.get_service")
    def test_shared_exclusions_track_lidarr_artists_and_owned_albums(
        self,
        get_service,
        library_artists,
        library_albums,
        library_snapshot,
    ):
        get_service.side_effect = lambda service: {"service": service}
        library_artists.return_value = [{
            "foreignArtistId": "lidarr-artist",
            "artistName": "Lidarr Artist",
        }]
        library_albums.return_value = [{"foreignAlbumId": "lidarr-album", "statistics": {"totalTrackCount": 10, "trackFileCount": 10}}]
        library_snapshot.return_value = {
            "artists": [{
                "name": "Plex Artist",
                "musicbrainzId": "plex-artist",
            }],
            "releaseGroups": [{
                "name": "Plex Album",
                "artistName": "Plex Artist",
                "musicbrainzReleaseId": "plex-release",
                "musicbrainzReleaseGroupId": "plex-album",
            }],
        }

        exclusions = recommendation_engine._service_recommendation_exclusions()
        self.assertEqual(exclusions["lidarr_artist_ids"], {"lidarr-artist"})
        self.assertEqual(exclusions["album_ids"], {"lidarr-album", "plex-album"})
        self.assertEqual(exclusions["album_names"], {("Plex Artist", "Plex Album")})

    @patch("backend.recommendations.save_recommendation_cache")
    @patch("backend.recommendation_feed.build_personal_feed")
    @patch("backend.recommendations.recommendation_users")
    def test_refresh_continues_when_one_user_fails(
        self, recommendation_users, build_cache, save_cache
    ):
        api_key = "sentinel-lastfm-api-key"
        linked_username = "sentinel-lastfm-username"
        melodarr_username = "sentinel-melodarr-username"
        private_url = (
            "https://ws.audioscrobbler.example/2.0/?"
            f"api_key={api_key}&user={linked_username}"
        )
        error = requests.HTTPError(f"HTTP 503 for url: {private_url}")
        error.response = Response(503)
        recommendation_users.return_value = [
            {
                "id": 1,
                "username": melodarr_username,
                "lastfm_username": linked_username,
            },
            {"id": 2, "username": "working"},
        ]
        build_cache.side_effect = [error, {"candidates": []}]
        with self.assertLogs("backend.recommendations", level="WARNING") as logs:
            retry_required = recommendation_engine.refresh_recommendation_cache()
        save_cache.assert_called_once_with(2, {"candidates": []})
        self.assertTrue(retry_required)
        rendered = "\n".join(logs.output)
        self.assertIn("user id 1", rendered)
        self.assertIn("HTTPError HTTP 503", rendered)
        for private_value in (
            api_key,
            linked_username,
            melodarr_username,
            private_url,
            "HTTP 503 for url",
        ):
            self.assertNotIn(private_value, rendered)

    @patch("backend.recommendations.save_recommendation_cache")
    @patch("backend.recommendation_feed.build_personal_feed")
    @patch("backend.recommendations._service_recommendation_exclusions")
    @patch("backend.recommendations.recommendation_users")
    def test_refresh_collects_service_exclusions_once_for_all_users(
        self,
        recommendation_users,
        service_exclusions,
        build_cache,
        save_cache,
    ):
        recommendation_users.return_value = [
            {
                "id": 1,
                "username": "first",
                "listenbrainz_username": "first-listener",
                "lastfm_username": None,
                "lastfm_api_key": None,
            },
            {
                "id": 2,
                "username": "second",
                "listenbrainz_username": "second-listener",
                "lastfm_username": None,
                "lastfm_api_key": None,
            },
        ]
        shared = recommendation_engine._empty_exclusions()
        service_exclusions.return_value = shared
        build_cache.return_value = {"catalogStatus": "ok"}

        retry_required = recommendation_engine.refresh_recommendation_cache()

        self.assertFalse(retry_required)
        service_exclusions.assert_called_once_with()
        self.assertEqual(build_cache.call_count, 2)
        self.assertTrue(all(
            call.kwargs["shared_exclusions"] is shared
            for call in build_cache.call_args_list
        ))
        self.assertEqual(save_cache.call_count, 2)

    @patch("backend.recommendations.save_recommendation_cache")
    @patch("backend.recommendation_feed.build_personal_feed")
    @patch("backend.recommendations.recommendation_users")
    def test_partial_provider_cache_is_saved_and_requests_retry(
        self, recommendation_users, build_cache, save_cache
    ):
        recommendation_users.return_value = [{"id": 1, "username": "listener"}]
        payload = {"candidates": [{"id": "album"}], "catalogStatus": "partial"}
        build_cache.return_value = payload

        retry_required = recommendation_engine.refresh_recommendation_cache()

        save_cache.assert_called_once_with(1, payload)
        self.assertTrue(retry_required)
