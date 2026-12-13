from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

import requests

from backend import recommendations as recommendation_engine
from backend.storage import (
    save_service,
)
from tests.helpers import Response


class RecommendationAssemblyTests(unittest.TestCase):
    def setUp(self):
        # These tests isolate legacy provider assembly and worker behavior.
        # Personal feed integration has its own database-backed suite.
        enrichment = patch("backend.recommendation_feed.build_personal_feed",
                           side_effect=lambda _user, payload, _shared=None: payload)
        enrichment.start()
        self.addCleanup(enrichment.stop)

    @patch("backend.recommendations.plex.cached_library_index")
    @patch("backend.recommendations.get_plex_listens")
    def test_plex_profile_applies_recency_play_counts_and_snapshot_tags(
        self, get_listens, cached_index
    ):
        now = 400 * 24 * 60 * 60
        get_listens.return_value = [
            {
                "artist_rating_key": "artist-1",
                "album_rating_key": "album-1",
                "played_at": now - 10 * 24 * 60 * 60,
            },
            {
                "artist_rating_key": "artist-1",
                "album_rating_key": "album-1",
                "played_at": now - 200 * 24 * 60 * 60,
            },
            {
                "artist_rating_key": "missing",
                "album_rating_key": None,
                "played_at": now,
            },
        ]
        cached_index.return_value = {
            "artistsByRatingKey": {
                "artist-1": {
                    "musicbrainzId": "artist-mbid",
                    "name": "Known Artist",
                    "genres": ["Alternative"],
                    "styles": ["Indie Rock"],
                    "moods": ["Energetic"],
                },
            },
            "releaseGroupsByRatingKey": {
                "album-1": {
                    "genres": ["Alternative"],
                    "styles": ["Garage Rock"],
                    "moods": ["Reflective"],
                },
            },
        }

        seeds, tags = recommendation_engine.plex_taste_profile(
            7,
            {
                "url": "http://plex:32400",
                "machineIdentifier": "server-1",
            },
            now=now,
        )

        self.assertEqual(len(seeds), 1)
        self.assertEqual(seeds[0]["id"], "artist-mbid")
        self.assertEqual(seeds[0]["playCount"], 2)
        self.assertAlmostEqual(seeds[0]["score"], 1.35)
        self.assertEqual(tags["alternative"], 1.0)
        self.assertGreater(tags["indie rock"], tags["energetic"])
        get_listens.assert_called_once_with(
            7,
            now - 365 * 24 * 60 * 60,
            server_id="server-1",
        )

    @patch("backend.recommendations._musicbrainz_lookup")
    @patch("backend.recommendations.resolve_lastfm_album_mbid")
    @patch("backend.recommendations.lastfm.get_public")
    @patch("backend.recommendations.plex_taste_profile")
    def test_plex_recommendations_use_similar_tags_and_existing_album_path(
        self, taste_profile, get_public, resolve_album, musicbrainz_lookup
    ):
        taste_profile.return_value = (
            [{"id": "seed-mbid", "name": "Seed", "score": 3.0}],
            {"alternative": 1.0},
        )

        def public(method, _api_key, **_kwargs):
            if method == "tag.getsimilar":
                return {"similartags": {"tag": [{"name": "indie"}]}}
            if method == "artist.getsimilar":
                return {"similarartists": {"artist": [{
                    "mbid": "candidate-mbid",
                    "name": "Candidate",
                    "match": "0.8",
                }]}}
            if method == "artist.gettoptags":
                return {"toptags": {"tag": [{"name": "indie"}]}}
            if method == "artist.gettopalbums":
                return {"topalbums": {"album": [{
                    "mbid": "album-mbid",
                    "name": "Candidate Album",
                    "artist": {"name": "Candidate"},
                }]}}
            self.fail(f"Unexpected Last.fm method {method}")

        get_public.side_effect = public
        resolve_album.return_value = "release-group-mbid"
        musicbrainz_lookup.return_value = {
            "title": "Candidate Album",
            "first-release-date": "2025",
            "primary-type": "Album",
        }

        artists, albums = recommendation_engine.plex_history_recommendations(
            7,
            {"url": "http://plex"},
            "shared-key",
        )

        self.assertEqual([artist["id"] for artist in artists], ["candidate-mbid"])
        self.assertEqual([album["id"] for album in albums], ["release-group-mbid"])
        methods = [call.args[0] for call in get_public.call_args_list]
        self.assertIn("tag.getsimilar", methods)
        self.assertIn("artist.getsimilar", methods)
        self.assertIn("artist.gettopalbums", methods)
        self.assertNotIn("tag.gettopartists", methods)
        self.assertNotIn("tag.gettopalbums", methods)

    @patch("backend.recommendations._recommendation_exclusions")
    @patch("backend.recommendations.lastfm_top_tags")
    @patch("backend.recommendations.lastfm.get")
    @patch("backend.recommendations.lastfm_recommendations")
    @patch("backend.recommendations.plex_history_recommendations")
    @patch("backend.recommendations.get_lastfm_api_key")
    @patch("backend.recommendations.get_service")
    def test_linked_lastfm_and_plex_results_are_blended_then_deduplicated(
        self,
        get_service,
        get_api_key,
        plex_recommendations,
        lastfm_recommendations,
        lastfm_get,
        lastfm_top_tags,
        exclusions,
    ):
        get_service.side_effect = lambda name: (
            {"url": "http://plex", "machineIdentifier": "server-1"}
            if name == "plex"
            else None
        )
        get_api_key.return_value = "shared-key"
        exclusions.return_value = recommendation_engine._empty_exclusions()
        plex_recommendations.return_value = (
            [{"id": "same-artist", "name": "Shared Artist", "score": 0.8}],
            [{"id": "same-album", "name": "Shared Album", "score": 0.7}],
        )
        lastfm_recommendations.return_value = (
            [{"id": "same-artist", "name": "Shared Artist", "score": 0.9}],
            [{"id": "same-album", "name": "Shared Album", "score": 0.6}],
        )
        lastfm_get.return_value = {"artists": {"artist": []}}
        lastfm_top_tags.return_value = []

        payload = recommendation_engine.build_recommendation_cache({
            "id": 7,
            "username": "listener",
            "plex_id": "global-plex-id",
            "listenbrainz_username": None,
            "lastfm_username": "lastfm-listener",
        })

        self.assertEqual(len(payload["artists"]), 1)
        self.assertEqual(len(payload["albums"]), 1)
        self.assertEqual(payload["artists"][0]["score"], 0.9)
        self.assertEqual(
            payload["artists"][0]["recommendationSource"],
            "Plex history · Last.fm + Last.fm",
        )
        self.assertEqual(payload["providerStatus"], {
            "listenbrainz": "disabled",
            "lastfm": "ok",
            "plexHistory": "ok",
        })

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

    @patch("backend.recommendations._musicbrainz_lookup")
    @patch("backend.recommendations.lastfm_album_mbid")
    @patch("backend.recommendations.lastfm.get")
    def test_tag_backfill_filters_library_and_reranks_for_recency(
        self, lastfm_get, album_mbid, musicbrainz_lookup
    ):
        def get(method, *_args, **_kwargs):
            if method == "user.gettopalbums":
                return {"topalbums": {"album": []}}
            if method == "tag.gettopalbums":
                return {"albums": {"album": [
                    {"mbid": "old", "name": "Old", "artist": {"name": "Candidate"}},
                    {"mbid": "new", "name": "New", "artist": {"name": "Candidate"}},
                    {"mbid": "owned", "name": "Owned", "artist": {"name": "Owned Artist"}},
                ]}}
            self.fail(f"Unexpected Last.fm method {method}")

        lastfm_get.side_effect = get
        album_mbid.side_effect = lambda album, *_args: album["mbid"]
        musicbrainz_lookup.side_effect = lambda path: {
            "title": path.rsplit("/", 1)[-1].title(),
            "first-release-date": "1980" if path.endswith("old") else "2025",
            "primary-type": "Album",
        }

        albums = recommendation_engine.lastfm_tag_recommendations(
            "pop",
            "user",
            "key",
            excluded_album_names={("Owned Artist", "Owned")},
        )

        self.assertEqual([album["id"] for album in albums], ["new", "old"])

    @patch("backend.recommendations.plex.library_snapshot")
    @patch("backend.recommendations.lidarr.library_albums")
    @patch("backend.recommendations.lidarr.library_artists")
    @patch("backend.recommendations.get_service")
    @patch("backend.recommendations.get_request_history")
    def test_exclusions_combine_requests_lidarr_and_plex(
        self,
        get_request_history,
        get_service,
        library_artists,
        library_albums,
        library_snapshot,
    ):
        get_request_history.return_value = [
            {"kind": "artist", "mbid": "requested-artist", "name": "Requested"},
            {"kind": "release-group", "mbid": "requested-album", "name": "Album"},
        ]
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

        exclusions = recommendation_engine._recommendation_exclusions({"id": 7})

        self.assertEqual(
            exclusions["artist_ids"],
            {"requested-artist", "lidarr-artist", "plex-artist"},
        )
        self.assertEqual(
            exclusions["album_ids"],
            {"requested-album", "lidarr-album", "plex-album"},
        )
        self.assertEqual(
            exclusions["album_names"], {("Plex Artist", "Plex Album")}
        )
        self.assertEqual(
            exclusions["artist_names"],
            {"Requested", "Lidarr Artist", "Plex Artist"},
        )

    @patch("backend.recommendations.lastfm_top_tags")
    @patch("backend.recommendations.lastfm.get")
    @patch("backend.recommendations.lastfm_recommendations")
    @patch("backend.recommendations.listenbrainz_recommendations")
    def test_combined_cache_labels_sources_and_builds_tag_rows(
        self,
        listenbrainz_recommendations,
        lastfm_recommendations,
        lastfm_get,
        lastfm_top_tags,
    ):
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        listenbrainz_recommendations.return_value = (
            [{"id": "lb-artist", "name": "LB Artist"}],
            [{"id": "lb-album", "name": "LB Album"}],
        )
        personalized_albums = [
            {
                "id": f"lf-album-{index}",
                "name": f"LF Album {index}",
                "tasteTags": (
                    ["ambient", "country"] if index >= 12
                    else ["indie"]
                ),
            }
            for index in range(32)
        ]
        lastfm_recommendations.return_value = (
            [{"id": "lf-artist", "name": "LF Artist"}],
            personalized_albums,
        )
        lastfm_top_tags.return_value = [
            {"name": "ambient", "count": 100},
            {"name": "country", "count": 80},
        ]

        def get(method, *_args, **_kwargs):
            if method == "chart.gettopartists":
                return {"artists": {"artist": [{
                    "mbid": "chart-artist",
                    "name": "Chart Artist",
                }]}}
            self.fail(f"Unexpected Last.fm method {method}")

        lastfm_get.side_effect = get
        payload = recommendation_engine.build_recommendation_cache({
            "listenbrainz_username": "listener",
            "lastfm_username": "lastfm-user",
            "lastfm_api_key": "key",
        })

        self.assertEqual(
            [item["recommendationSource"] for item in payload["artists"]],
            ["ListenBrainz", "Last.fm"],
        )
        self.assertEqual(payload["chartArtists"][0]["recommendationSource"], "Popular on Last.fm")
        self.assertEqual(payload["tagRows"][0]["tag"], "ambient")
        self.assertEqual(payload["tagRows"][0]["albums"][0]["id"], "lf-album-12")
        self.assertEqual(
            payload["tagRows"][0]["albums"][0]["recommendationSource"],
            "Last.fm taste · ambient",
        )
        tag_album_ids = [
            album["id"]
            for row in payload["tagRows"]
            for album in row["albums"]
        ]
        self.assertEqual(len(payload["tagRows"][0]["albums"]), 10)
        self.assertEqual(len(payload["tagRows"][1]["albums"]), 10)
        self.assertEqual(len(tag_album_ids), 20)
        self.assertEqual(len(tag_album_ids), len(set(tag_album_ids)))
        self.assertEqual(payload["providerStatus"], {
            "listenbrainz": "ok",
            "lastfm": "ok",
            "plexHistory": "disabled",
        })

    @patch("backend.recommendations.lastfm_top_tags")
    @patch("backend.recommendations.lastfm.get")
    @patch("backend.recommendations.lastfm_recommendations")
    @patch("backend.recommendations.listenbrainz_recommendations")
    def test_listenbrainz_timeout_does_not_block_lastfm(
        self,
        listenbrainz_recommendations,
        lastfm_recommendations,
        lastfm_get,
        lastfm_top_tags,
    ):
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        listenbrainz_recommendations.side_effect = requests.Timeout("timed out")
        lastfm_recommendations.return_value = (
            [{"id": "lf-artist", "name": "LF Artist"}],
            [{"id": "lf-album", "name": "LF Album"}],
        )
        lastfm_get.return_value = {"artists": {"artist": []}}
        lastfm_top_tags.return_value = []

        with self.assertLogs("backend.recommendations", level="WARNING") as logs:
            payload = recommendation_engine.build_recommendation_cache({
                "listenbrainz_username": "offline-listener",
                "lastfm_username": "lastfm-user",
                "lastfm_api_key": "key",
            })

        self.assertEqual(payload["artists"][0]["name"], "LF Artist")
        self.assertEqual(payload["albums"][0]["name"], "LF Album")
        self.assertEqual(payload["providerStatus"], {
            "listenbrainz": "unavailable",
            "lastfm": "ok",
            "plexHistory": "disabled",
        })
        rendered = "\n".join(logs.output)
        self.assertIn("ListenBrainz recommendations unavailable", rendered)
        self.assertIn("user id unknown", rendered)
        self.assertIn("Timeout", rendered)
        self.assertNotIn("offline-listener", rendered)
        self.assertNotIn("lastfm-user", rendered)

    @patch("backend.recommendations.save_recommendation_cache")
    @patch("backend.recommendations.build_recommendation_cache")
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
        build_cache.side_effect = [error, {"artists": []}]
        with self.assertLogs("backend.recommendations", level="WARNING") as logs:
            retry_required = recommendation_engine.refresh_recommendation_cache()
        save_cache.assert_called_once_with(2, {"artists": []})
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
    @patch("backend.recommendations.build_recommendation_cache")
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
        build_cache.return_value = {"providerStatus": {}}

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
    @patch("backend.recommendations.build_recommendation_cache")
    @patch("backend.recommendations.recommendation_users")
    def test_partial_provider_cache_is_saved_and_requests_retry(
        self, recommendation_users, build_cache, save_cache
    ):
        recommendation_users.return_value = [{"id": 1, "username": "listener"}]
        payload = {
            "artists": [{"id": "lastfm-artist"}],
            "providerStatus": {
                "listenbrainz": "unavailable",
                "lastfm": "ok",
            },
        }
        build_cache.return_value = payload

        retry_required = recommendation_engine.refresh_recommendation_cache()

        save_cache.assert_called_once_with(1, payload)
        self.assertTrue(retry_required)
