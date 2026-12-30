"""MusicBrainz-to-AnimeThemes series resolver endpoint tests."""

# Test storage isolation must be installed before Flask or backend imports.
from tests._test_environment import TEST_ROOT

# isort: split

import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
from flask import Flask

from backend import api_cache, provider_limits, storage
from backend.routes.anime import blueprint
from backend.security import verify_csrf_token
from backend.services import (
    anime_mapping_registry,
    anime_musicbrainz,
    anime_theme_links,
    animethemes,
)

GROUP = "d65f7448-6d69-48b9-bc11-fb8a0b6f6e5f"
OTHER_GROUP = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
RECORDING = "2b31e1c4-561b-305a-a94c-0c47f6378447"
OTHER_RECORDING = "11111111-2222-4333-8444-555555555555"
API_KEY = "test-automation-api-key-0123456789"
POSTER = "https://images.example.com/original.jpg"
SMALL_POSTER = "https://images.example.com/small.webp"
SEQUEL_POSTER = "https://images.example.com/sequel.jpg"
BANNER = "https://images.example.com/banner.jpg"


def covers(*items):
    return {"nodes": [{"facet": facet, "link": url} for facet, url in items]}


def anime(slug="sword_art_online", anime_id=1234, series=None):
    return {
        "id": anime_id,
        "slug": slug,
        "name": "Sword Art Online Season 1",
        "series": series
        if series is not None
        else [{"id": 123, "name": "Sword Art Online", "slug": "sword_art_online"}],
    }


def theme(theme_id=10, song_id=20):
    return {
        "id": theme_id,
        "label": "Opening 1",
        "type": "OP",
        "sequence": 1,
        "song": {"id": song_id, "title": "crossing field", "artists": []},
    }


def provider_response(entity, *, errors=None):
    response = Mock(status_code=200)
    payload = {"data": {"entity": entity}}
    if errors:
        payload["errors"] = errors
    response.json.return_value = payload
    return response


def series_page(*titles, series_id=123, next_cursor=None):
    return {
        "id": series_id,
        "anime": {
            "nodes": [{"title": {"romaji": romaji, "english": english}, "images": covers()} for romaji, english in titles],
            "pageInfo": {"hasNextPage": next_cursor is not None, "endCursor": next_cursor},
        },
    }


def detail_series_page(*titles, next_cursor=None):
    """A full series-detail page, as opposed to a title-only response."""
    page = series_page(*titles, next_cursor=next_cursor)
    page.update(slug="sword_art_online", title={"romaji": "Sword Art Online"})
    for index, node in enumerate(page["anime"]["nodes"]):
        node.update(id=index + 1, slug=f"season_{index + 1}", animethemes=[])
    return page


class AnimeThemesSeriesResolverTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=TEST_ROOT)
        self.addCleanup(directory.cleanup)
        patcher = patch.object(
            storage, "DATABASE", os.path.join(directory.name, "db.sqlite")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enterContext(patch.object(api_cache, "CACHE_DATABASE", os.path.join(directory.name, "metadata.sqlite")))
        api_cache.init_cache_db()
        self.now = 1700000000.
        for name in ("time", "monotonic"):
            self.enterContext(patch.object(provider_limits, name, side_effect=lambda: self.now))
        self.enterContext(patch.object(provider_limits, "sleep", side_effect=self.advance))
        self.upstream = self.enterContext(patch("backend.services._animethemes_graphql.requests.post"))
        self.upstream.return_value = provider_response(None)
        storage.init_db()

        app = Flask(__name__)
        app.config.update(
            AUTOMATION_API_KEY=API_KEY,
            TESTING=True,
            SECRET_KEY="test-secret",
        )
        app.before_request(verify_csrf_token)
        app.register_blueprint(blueprint)
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["csrf_token"] = "test-csrf-token"
        user = patch("backend.security.current_user", return_value={"id": 1})
        user.start()
        self.addCleanup(user.stop)

    def advance(self, delay):
        self.now += delay

    def seed(
        self,
        *,
        source_anime=None,
        source_theme=None,
        group_id=GROUP,
        recording_ids=None,
    ):
        source_anime = source_anime or anime()
        source_theme = source_theme or theme()
        anime_mapping_registry.upsert_mapping(
            source_theme["song"]["id"],
            title=source_theme["song"]["title"],
            artists=["LiSA"],
            status="confirmed",
            provenance="manual-confirmation",
            targets=[
                {
                    "releaseGroupId": group_id,
                    "recordingIds": recording_ids or [],
                    "releaseGroupTitle": "crossing field",
                    "artistName": "LiSA",
                    "preferred": True,
                }
            ],
            preferred_release_group_mbid=group_id,
        )
        mapping = anime_musicbrainz.registered_mapping(source_theme)
        anime_theme_links.sync_anime_theme_mapping(source_anime, source_theme, mapping)

    def post(self, payload, *, headers=None, include_csrf=True):
        request_headers = {}
        if include_csrf:
            request_headers["X-CSRF-Token"] = "test-csrf-token"
        request_headers.update(headers or {})
        return self.client.post(
            "/api/v1/animethemes/resolve",
            headers=request_headers,
            json=payload,
        )

    def clear_session(self):
        with self.client.session_transaction() as session:
            session.clear()

    def test_release_group_match(self):
        self.seed()
        response = self.post({"releaseGroupId": GROUP})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "series": [
                    {
                        "animeThemesSeriesId": 123,
                        "englishName": None,
                        "posterUrl": None,
                        "matchedBy": "releaseGroup",
                        "name": "Sword Art Online",
                        "slug": "sword_art_online",
                    }
                ]
            },
        )

    def test_series_english_name_uses_exact_romaji_across_all_members_and_is_cached_by_id(self):
        name = "Kusuriya no Hitorigoto"
        english = "The Apothecary Diaries"
        self.seed(source_anime=anime(series=[{"id": 123, "name": name, "slug": "kusuriya"}]))
        first = series_page((name + " 2nd Season", "Wrong season"), next_cursor="page-two")
        first["anime"]["nodes"][0]["images"] = covers(("Large Cover", SEQUEL_POSTER))
        second = series_page((" Kusuriya\t NO\u00a0HiToRiGoTo  ", english))
        second["anime"]["nodes"][0]["images"] = covers(
            ("Banner", BANNER), ("Small Cover", SMALL_POSTER), ("Large Cover", POSTER),
        )
        first["anime"]["nodes"].extend(second["anime"]["nodes"])
        first["anime"]["pageInfo"] = second["anime"]["pageInfo"]
        self.upstream.return_value = provider_response(first)
        result = self.post({"releaseGroupId": GROUP}).get_json()["series"]
        self.assertEqual(result, [{
            "animeThemesSeriesId": 123, "name": name, "englishName": english, "posterUrl": POSTER,
            "slug": "kusuriya", "matchedBy": "releaseGroup",
        }])
        self.upstream.assert_called_once()
        self.assertNotIn("after", self.upstream.call_args.kwargs["json"]["variables"])
        # Different snapshot slug and evidence, same franchise: use the ID cache.
        self.seed(
            source_anime=anime("other_season", 5678, [{"id": 123, "name": name, "slug": "other_slug"}]),
            source_theme=theme(11, 21), group_id=OTHER_GROUP, recording_ids=[RECORDING],
        )
        row = self.post({"recordingIds": [RECORDING]}).get_json()["series"][0]
        self.assertEqual((row["englishName"], row["posterUrl"], row["slug"], row["matchedBy"]), (english, POSTER, "other_slug", "recording"))
        self.upstream.assert_called_once()

    def test_cached_complete_series_detail_resolve_without_another_provider_call(self):
        self.seed()
        first = detail_series_page(("Sword Art Online II", "Wrong season"), next_cursor="next")
        first["anime"]["nodes"][0]["images"] = covers(("Large Cover", SEQUEL_POSTER))
        second = detail_series_page(("  SWORD art  online", "Cached franchise"))
        second["anime"]["nodes"][0]["images"] = covers(("Small Cover", SMALL_POSTER), ("Large Cover", POSTER))
        first["anime"]["nodes"].extend(second["anime"]["nodes"])
        first["anime"]["pageInfo"] = second["anime"]["pageInfo"]
        self.upstream.return_value = provider_response(first)
        detail = animethemes.series_detail("sword_art_online")
        self.assertEqual(len(detail["anime"]), 2)
        self.assertEqual(detail["anime"][1]["coverArt"], POSTER)
        self.upstream.assert_called_once()
        self.upstream.reset_mock()
        self.upstream.side_effect = AssertionError("Unexpected provider request")
        row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertEqual((row["name"], row["englishName"], row["posterUrl"]), ("Sword Art Online", "Cached franchise", POSTER))
        self.upstream.assert_not_called()

    def test_cached_standalone_anime_detail_resolves_without_another_provider_call(self):
        self.seed(source_anime=anime(series=[]))
        empty = {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}
        self.upstream.return_value = provider_response({
            "id": 1234, "slug": "sword_art_online", "title": {"romaji": "Standalone", "english": "Cached anime"},
            "resources": empty, "series": empty, "animethemes": [],
            "images": covers(("Small Cover", SMALL_POSTER), ("Large Cover", POSTER)),
        })
        detail = animethemes.detail("sword_art_online")
        self.assertEqual(detail["name"], "Standalone")
        self.assertEqual(detail["coverArt"], POSTER)
        self.upstream.reset_mock()
        self.upstream.side_effect = AssertionError("Unexpected provider request")
        row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertEqual((row["englishName"], row["posterUrl"], row["fallback"]), ("Cached anime", POSTER, "anime"))
        self.upstream.assert_not_called()

    def test_incomplete_cached_membership_uses_compact_query_not_just_a_cached_prefix(self):
        self.seed()
        # A persisted pre-migration detail prefix cannot establish full membership.
        from backend.services import _animethemes_legacy_cache as old
        import json
        key = api_cache.cache_key("animethemes-series", old.URL, old._params(
            old._entity_query("series", old._SERIES_DETAIL_FIELDS), {"slug": "sword_art_online"}))
        row = detail_series_page(("Sword Art Online", "Partial title"), next_cursor="not-cached")
        row["name"] = "Sword Art Online"
        with api_cache.cache_db() as db:
            db.execute("INSERT OR REPLACE INTO api_cache (cache_key,value,expires_at) VALUES (?,?,?)",
                       (key, json.dumps({"data": {"entity": row}}), 9999999999))
        self.upstream.reset_mock()
        self.upstream.side_effect = [provider_response(series_page(("Sword Art Online", "Complete lookup")))]
        for _ in range(2):
            self.assertEqual(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"], "Complete lookup")
        self.upstream.assert_called_once()
        query = self.upstream.call_args.kwargs["json"]["query"]
        self.assertNotIn("synopsis", query)
        self.assertIn("facet: facetLocalized link", query)

    def test_expired_or_incomplete_cached_titles_do_not_supply_a_result(self):
        self.seed()
        for cause in ("expired", "missing-field", "wrong-id"):
            with self.subTest(cause=cause):
                api_cache.clear_cache("animethemes-series")
                cached_page = detail_series_page(("Sword Art Online", "Not authoritative"))
                if cause == "missing-field":
                    del cached_page["anime"]["nodes"][0]["title"]["english"]
                elif cause == "wrong-id":
                    cached_page["id"] = 999
                self.upstream.side_effect = [provider_response(cached_page)]
                animethemes.series_detail("sword_art_online")
                if cause == "expired":
                    with api_cache.cache_db() as db:
                        db.execute("UPDATE api_cache SET expires_at = 0 WHERE cache_key LIKE 'animethemes-series:%'")
                self.upstream.reset_mock()
                self.upstream.side_effect = [provider_response(series_page(("Sword Art Online", "Refreshed title")))]
                self.assertEqual(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"], "Refreshed title")
                self.upstream.assert_called_once()

    def test_no_exact_romaji_match_is_cached_as_null(self):
        self.seed()
        page = series_page(
            ("Sword Art Online II", "Wrong season"), ("Another title", "Sword Art Online"),
            ("Sword-Art Online", "Wrong punctuation"), (None, "Sword Art Online"),
        )
        for node in page["anime"]["nodes"]:
            node["images"] = covers(("Large Cover", SEQUEL_POSTER))
        self.upstream.return_value = provider_response(page)
        for _ in range(2):
            row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
            self.assertIsNone(row["englishName"])
            self.assertIsNone(row["posterUrl"])
            self.assertEqual(row["name"], "Sword Art Online")
        self.upstream.assert_called_once()

    def test_no_english_title_does_not_borrow_a_sequel_title(self):
        self.seed()
        self.upstream.return_value = provider_response(series_page(
            ("Sword Art Online", "  "), ("Sword Art Online II", "Another Title"),
        ))
        self.assertIsNone(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"])

    def test_poster_independent_of_english_title_and_small_cover_is_valid(self):
        self.seed()
        page = series_page(("Sword Art Online", None), ("Sword Art Online II", "Wrong season"))
        page["anime"]["nodes"][0]["images"] = covers(("Banner", BANNER), ("Small Cover", SMALL_POSTER))
        page["anime"]["nodes"][1]["images"] = covers(("Large Cover", SEQUEL_POSTER))
        self.upstream.return_value = provider_response(page)
        for _ in range(2):
            row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
            self.assertIsNone(row["englishName"])
            self.assertEqual(row["posterUrl"], SMALL_POSTER)
        self.upstream.assert_called_once()

    def test_no_suitable_poster_does_not_borrow_sequel_or_use_other_facets(self):
        self.seed()
        page = series_page(("Sword Art Online", "English"), ("Sword Art Online II", "Sequel"))
        page["anime"]["nodes"][0]["images"] = covers(
            ("Banner", BANNER), ("Background", BANNER), ("Thumbnail", SMALL_POSTER),
            ("Large Cover", "javascript:alert(1)"),
        )
        page["anime"]["nodes"][1]["images"] = covers(("Large Cover", SEQUEL_POSTER))
        self.upstream.return_value = provider_response(page)
        for _ in range(2):
            row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
            self.assertEqual(row["englishName"], "English")
            self.assertIsNone(row["posterUrl"])
        self.upstream.assert_called_once()

    def test_conflicting_exact_posters_are_not_guessed(self):
        self.seed()
        page = series_page(("Sword Art Online", "English"), ("SWORD ART ONLINE", "English"))
        page["anime"]["nodes"][0]["images"] = covers(("Large Cover", POSTER))
        page["anime"]["nodes"][1]["images"] = covers(("Large Cover", SEQUEL_POSTER))
        self.upstream.return_value = provider_response(page)
        row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertEqual(row["englishName"], "English")
        self.assertIsNone(row["posterUrl"])

    def test_pre_poster_cache_keeps_title_on_failure_and_refreshes_artwork(self):
        self.seed()
        api_cache.set_cache_document(
            "animethemes-series:english-name", 123,
            {"nameKey": "sword art online", "englishName": "Previously cached title"}, 86400,
        )
        page = series_page(("Sword Art Online", "Previously cached title"))
        page["anime"]["nodes"][0]["images"] = covers(("Large Cover", POSTER))
        self.upstream.side_effect = [requests.Timeout(), provider_response(page)]
        first = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertEqual((first["englishName"], first["posterUrl"]), ("Previously cached title", None))
        self.advance(16)
        for _ in range(2):
            row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
            self.assertEqual((row["englishName"], row["posterUrl"]), ("Previously cached title", POSTER))
        self.assertEqual(self.upstream.call_count, 2)

    def test_malformed_artwork_preserves_title_and_retries(self):
        self.seed()
        incomplete = series_page(("Sword Art Online", "English"))
        incomplete["anime"]["nodes"][0]["images"] = {"nodes": None}
        corrected = series_page(("Sword Art Online", "English"))
        corrected["anime"]["nodes"][0]["images"] = covers(("Large Cover", POSTER))
        self.upstream.side_effect = [provider_response(incomplete), requests.Timeout(), provider_response(corrected)]
        for _ in range(2):
            row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
            self.assertEqual((row["englishName"], row["posterUrl"]), ("English", None))
        self.advance(16)
        for _ in range(2):
            row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
            self.assertEqual((row["englishName"], row["posterUrl"]), ("English", POSTER))
        self.assertEqual(self.upstream.call_count, 3)

    def test_failed_artwork_refresh_retains_titles_from_complete_raw_cache(self):
        self.seed()
        detail = detail_series_page(("Sword Art Online", "Cached title"))
        del detail["anime"]["nodes"][0]["images"]
        self.upstream.side_effect = [provider_response(detail), requests.Timeout()]
        animethemes.series_detail("sword_art_online")
        row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertEqual((row["englishName"], row["posterUrl"]), ("Cached title", None))
        self.assertEqual(self.upstream.call_count, 2)

    def test_conflicting_english_titles_on_exact_matches_are_not_guessed(self):
        self.seed()
        self.upstream.return_value = provider_response(series_page(("Sword Art Online", "First"), ("SWORD ART ONLINE", "Second")))
        self.assertIsNone(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"])

    def test_recycled_slug_cannot_cache_another_series_title(self):
        self.seed()
        self.upstream.side_effect = [
            provider_response(series_page(("Sword Art Online", "Wrong franchise"), series_id=987)),
            provider_response(series_page(("Sword Art Online", "Correct franchise"))),
        ]
        self.assertIsNone(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"])
        self.assertEqual(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"], "Correct franchise")

    def test_existing_series_cache_flush_also_clears_a_confirmed_miss(self):
        self.seed()
        self.upstream.side_effect = [
            provider_response(series_page(("Sword Art Online", None))),
            provider_response(series_page(("Sword Art Online", "New title"))),
        ]
        self.assertIsNone(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"])
        api_cache.clear_cache("animethemes-series")
        self.assertEqual(self.post({"releaseGroupId": GROUP}).get_json()["series"][0]["englishName"], "New title")

    def test_optional_title_recovers_after_transient_or_incomplete_responses(self):
        self.seed()
        valid = series_page(("Sword Art Online", "English Series Title"))
        valid["anime"]["nodes"][0]["images"] = covers(("Large Cover", POSTER))
        self.upstream.side_effect = [
            requests.Timeout(), provider_response(valid, errors=[{"message": "partial result"}]),
            provider_response({"id": 123, "anime": {}}), provider_response(valid),
        ]
        with self.assertLogs("backend.services.anime_theme_links", level="WARNING"):
            for _ in range(3):
                response = self.post({"releaseGroupId": GROUP})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["series"][0], {
                    "animeThemesSeriesId": 123, "name": "Sword Art Online", "slug": "sword_art_online",
                    "matchedBy": "releaseGroup", "englishName": None, "posterUrl": None,
                })
                self.advance(61)
        row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertEqual((row["englishName"], row["posterUrl"]), ("English Series Title", POSTER))
        self.assertEqual(self.upstream.call_count, 4)

    def test_recording_only_match(self):
        self.seed(recording_ids=[RECORDING])
        response = self.post({"recordingIds": [RECORDING]})
        self.assertEqual(response.get_json()["series"][0]["matchedBy"], "recording")

    def test_release_group_takes_precedence_for_the_same_series(self):
        self.seed(recording_ids=[RECORDING])
        response = self.post(
            {
                "releaseGroupId": GROUP,
                "recordingIds": [RECORDING],
            }
        )
        self.assertEqual(len(response.get_json()["series"]), 1)
        self.assertEqual(response.get_json()["series"][0]["matchedBy"], "releaseGroup")

    def test_multiple_recordings_for_the_same_series_are_deduplicated(self):
        self.seed(recording_ids=[RECORDING, OTHER_RECORDING])
        response = self.post({"recordingIds": [RECORDING, OTHER_RECORDING, RECORDING]})
        self.assertEqual(len(response.get_json()["series"]), 1)

    def test_multiple_legitimate_series_are_returned(self):
        self.seed(recording_ids=[RECORDING])
        self.seed(
            source_anime=anime(
                "fate_zero",
                4321,
                [{"id": 456, "name": "Fate", "slug": "fate"}],
            ),
            source_theme=theme(11, 21),
            group_id=OTHER_GROUP,
            recording_ids=[OTHER_RECORDING],
        )
        response = self.post({"recordingIds": [RECORDING, OTHER_RECORDING]})
        self.assertEqual(
            {item["animeThemesSeriesId"] for item in response.get_json()["series"]},
            {123, 456},
        )

    def test_title_failure_on_one_franchise_does_not_hide_other_matches(self):
        self.seed(recording_ids=[RECORDING])
        self.seed(
            source_anime=anime("fate_zero", 4321, [{"id": 456, "name": "Fate", "slug": "fate"}]),
            source_theme=theme(11, 21), group_id=OTHER_GROUP, recording_ids=[OTHER_RECORDING],
        )

        def reply(url, *, json, **kwargs):
            if json["variables"]["slug"] == "fate":
                raise requests.Timeout()
            return provider_response(series_page(("Sword Art Online", "English Title")))

        self.upstream.side_effect = reply
        with self.assertLogs("backend.services.anime_theme_links", level="WARNING"):
            response = self.post({"releaseGroupId": GROUP, "recordingIds": [RECORDING, OTHER_RECORDING]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([
            (row["name"], row["englishName"], row["matchedBy"]) for row in response.get_json()["series"]
        ], [("Fate", None, "recording"), ("Sword Art Online", "English Title", "releaseGroup")])

    def test_unknown_ids_return_an_empty_list(self):
        response = self.post({"releaseGroupId": GROUP, "recordingIds": [RECORDING]})
        self.assertEqual(response.get_json(), {"series": []})

    def test_missing_and_malformed_ids_are_validation_errors(self):
        cases = (
            ({}, "Provide releaseGroupId, at least one recordingIds entry, or both."),
            ({"releaseGroupId": "not-an-mbid"}, "releaseGroupId must be a valid UUID."),
            ({"recordingIds": "not-a-list"}, "recordingIds must be a list of UUIDs."),
            ({"recordingIds": ["not-an-mbid"]}, "Each recording ID must be a valid UUID."),
        )
        for payload, message in cases:
            with self.subTest(payload=payload):
                response = self.post(payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json(), {"error": message})

    @patch("backend.routes.anime.anime_theme_links.resolve_series")
    def test_internal_resolver_error_is_not_reflected(self, resolve_series):
        resolve_series.side_effect = ValueError("sentinel-secret-provider-detail")

        with self.assertLogs(self.client.application.logger.name, level="WARNING") as logs:
            response = self.post({"releaseGroupId": GROUP})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.get_json(),
            {"error": "AnimeThemes could not resolve this music."},
        )
        self.assertNotIn("sentinel-secret-provider-detail", response.get_data(as_text=True))
        self.assertIn("AnimeThemes series resolution failed", logs.output[0])
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("sentinel-secret-provider-detail", logs.output[0])

    def test_endpoint_requires_authentication(self):
        self.clear_session()
        with patch("backend.security.current_user", return_value=None):
            response = self.post({"releaseGroupId": GROUP}, include_csrf=False)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.get_json(), {"error": "Sign in is required."})

    def test_valid_api_key_succeeds_without_session_or_csrf(self):
        self.seed()
        self.clear_session()
        with patch("backend.security.current_user", return_value=None):
            response = self.post(
                {"releaseGroupId": GROUP},
                headers={"X-Api-Key": API_KEY},
                include_csrf=False,
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["series"][0]["animeThemesSeriesId"], 123)

    def test_invalid_api_key_fails_without_session(self):
        self.clear_session()
        with patch("backend.security.current_user", return_value=None):
            response = self.post(
                {"releaseGroupId": GROUP},
                headers={"X-Api-Key": "invalid-key"},
                include_csrf=False,
            )
        self.assertEqual(response.status_code, 401)

    def test_browser_session_authentication_still_requires_and_accepts_csrf(self):
        self.seed()
        accepted = self.post({"releaseGroupId": GROUP})
        rejected = self.post({"releaseGroupId": GROUP}, include_csrf=False)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(rejected.status_code, 403)

    def test_ordinary_session_post_route_remains_csrf_protected(self):
        response = self.client.post("/api/anime/example/resolve", json={})
        self.assertEqual(response.status_code, 403)

    def test_anime_without_series_is_an_explicit_fallback(self):
        self.seed(source_anime=anime(series=[]))
        self.upstream.return_value = provider_response({
            "id": 1234, "title": {"romaji": "Not the snapshot name", "english": "The standalone English title"},
            "images": covers(("Large Cover", POSTER)),
        })
        result = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertEqual(result, {
            "animeThemesSeriesId": None, "animeThemesAnimeId": 1234, "name": "Sword Art Online Season 1",
            "englishName": "The standalone English title", "posterUrl": POSTER, "slug": "sword_art_online",
            "matchedBy": "releaseGroup", "fallback": "anime",
        })

    def test_fallback_does_not_invent_a_missing_english_title(self):
        self.seed(source_anime=anime(series=[]))
        self.upstream.return_value = provider_response({
            "id": 1234, "title": {"romaji": "An English-looking title", "english": None},
            "images": covers(("Large Cover", POSTER)),
        })
        row = self.post({"releaseGroupId": GROUP}).get_json()["series"][0]
        self.assertIsNone(row["englishName"])
        self.assertEqual(row["posterUrl"], POSTER)


if __name__ == "__main__":
    unittest.main()
