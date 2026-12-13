from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

from flask import Flask

from backend import api_cache, track_search_index
from backend.routes import discovery
from backend.search import planning, providers, ranking
from backend.services import musicbrainz
from tests.helpers import _release_group_fixture


class ReleaseGroupRankingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        api_cache.init_cache_db()
        track_search_index.initialize()

    @staticmethod
    def _recording(
        identifier,
        title,
        *,
        score=80,
        artist="Example Artist",
        disambiguation="",
        primary_type="Album",
        secondary_types=None,
    ):
        return {
            "id": f"recording-{identifier}",
            "title": title,
            "score": score,
            "disambiguation": disambiguation,
            "artist-credit": [{
                "name": artist,
                "artist": {"name": artist, "sort-name": artist},
            }],
            "releases": [{
                "id": f"release-{identifier}",
                "title": title,
                "status": "Official",
                "date": "2020-01-01",
                "release-group": {
                    "id": f"group-{identifier}",
                    "primary-type": primary_type,
                    "secondary-types": secondary_types or [],
                },
            }],
        }

    def test_album_ranking_prefers_exact_and_strong_title_matches(self):
        candidates = [
            _release_group_fixture(
                "substring",
                "Music From The Odyssey Sessions",
                score=100,
                date="2026-01-01",
            ),
            _release_group_fixture(
                "prefix-old",
                "The Odyssey: A Journey",
                score=80,
                date="2000-01-01",
            ),
            _release_group_fixture(
                "exact",
                "The Odyssey",
                score=60,
                date="1990-01-01",
            ),
            _release_group_fixture(
                "prefix-new",
                "The Odyssey: Original Motion Picture Soundtrack",
                score=80,
                date="2026-01-01",
            ),
        ]

        ranked = ranking.rank_release_groups(candidates, "The Odyssey")

        self.assertEqual(
            [group["id"] for group in ranked],
            ["exact", "prefix-new", "prefix-old", "substring"],
        )

    def test_album_ranking_keeps_relevance_ahead_of_recency(self):
        candidates = [
            _release_group_fixture(
                "newer",
                "The Odyssey: New Recording",
                score=70,
                date="2026-01-01",
            ),
            _release_group_fixture(
                "stronger",
                "The Odyssey: Definitive Recording",
                score=95,
                date="1980-01-01",
            ),
        ]

        ranked = ranking.rank_release_groups(candidates, "The Odyssey")

        self.assertEqual([group["id"] for group in ranked], ["stronger", "newer"])

    def test_album_ranking_diversifies_duplicate_titles_deterministically(self):
        candidates = [
            _release_group_fixture(f"exact-{index}", "The Odyssey", score=100 - index)
            for index in range(6)
        ]
        candidates.extend(
            _release_group_fixture(
                f"related-{index}",
                f"The Odyssey: Related Album {index}",
                score=80 - index,
            )
            for index in range(30)
        )

        first = ranking.rank_release_groups(candidates, "The Odyssey")
        second = ranking.rank_release_groups(candidates, "The Odyssey")

        self.assertEqual(
            sum(group["title"] == "The Odyssey" for group in first[:25]),
            2,
        )
        self.assertEqual(
            {group["id"] for group in first},
            {group["id"] for group in candidates},
        )
        self.assertEqual(
            [group["id"] for group in first],
            [group["id"] for group in second],
        )

    @patch("backend.services.musicbrainz.search")
    def test_artist_qualified_album_search_uses_one_fielded_request(self, search):
        search.return_value = {"release-groups": [
            _release_group_fixture(
                "qualified",
                "The Odyssey",
                score=75,
                artist="Ludwig Göransson",
            ),
            _release_group_fixture(
                "literal",
                "The Odyssey Ludwig Göransson",
                score=75,
                artist="Someone Else",
            ),
        ]}

        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=The%20Odyssey%20Ludwig%20G%C3%B6ransson&type=album"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["results"][0]["id"], "qualified")
        search.assert_called_once()
        search_query = search.call_args.args[0]
        self.assertIn('releasegroup:"The Odyssey"', search_query)
        self.assertIn('artist:"Ludwig Göransson"', search_query)
        self.assertFalse(search.call_args.kwargs["plain_search"])

    @patch("backend.services.musicbrainz.search")
    def test_album_search_supports_a_one_word_artist_suffix(self, search):
        search.return_value = {"release-groups": [
            _release_group_fixture(
                "drake-album",
                "Nothing Was the Same",
                score=90,
                artist="Drake",
            ),
            _release_group_fixture(
                "literal",
                "Nothing Was the Same Drake",
                score=95,
                artist="Someone Else",
            ),
        ]}

        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=Nothing%20Was%20the%20same%20Drake&type=album"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["results"][0]["id"], "drake-album")
        search.assert_called_once()
        search_query = search.call_args.args[0]
        self.assertIn('releasegroup:"Nothing Was the same"', search_query)
        self.assertIn('artist:"Drake"', search_query)
        self.assertFalse(search.call_args.kwargs["plain_search"])

    @patch("backend.services.musicbrainz.search")
    def test_album_search_adds_conservative_title_typo_tolerance(self, search):
        search.return_value = {"release-groups": [
            _release_group_fixture(
                "mamma-mia",
                "Mamma Mia! Here We Go Again",
                score=100,
                artist="Benny Andersson · Björn Ulvaeus",
                secondary_types=["Soundtrack"],
            ),
        ]}

        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=Mama%20Mia%20here%20we%20go%20again&type=album"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["results"][0]["id"], "mamma-mia")
        search.assert_called_once()
        search_query = search.call_args.args[0]
        self.assertIn("releasegroup:(mama~1", search_query)
        self.assertIn('AND "mia"', search_query)
        self.assertFalse(search.call_args.kwargs["plain_search"])

    def test_track_title_quality_precedes_musicbrainz_score(self):
        recordings = [
            self._recording(
                "all-terms",
                "Lights After Blinding",
                score=100,
            ),
            self._recording(
                "phrase",
                "The Blinding Lights Theme",
                score=95,
            ),
            self._recording(
                "prefix",
                "Blinding Lights Extended",
                score=90,
            ),
            self._recording("exact", "Blinding Lights", score=70),
        ]
        plan = planning.track_search_plan("Blinding Lights")

        first = providers.recording_release_group_candidates(
            {"recordings": recordings},
            plan,
        )
        second = providers.recording_release_group_candidates(
            {"recordings": recordings},
            plan,
        )

        expected = ["group-exact", "group-prefix", "group-phrase", "group-all-terms"]
        self.assertEqual([candidate["id"] for candidate in first], expected)
        self.assertEqual([candidate["id"] for candidate in second], expected)

    def test_explicit_track_artist_match_precedes_musicbrainz_score(self):
        plan = planning.track_search_plan("Blinding Lights - The Weeknd")
        recordings = [
            self._recording(
                "wrong-artist",
                "Blinding Lights",
                score=100,
                artist="Example Band",
            ),
            self._recording(
                "right-artist",
                "Blinding Lights",
                score=75,
                artist="The Weeknd",
            ),
        ]

        candidates = providers.recording_release_group_candidates(
            {"recordings": recordings},
            plan,
        )

        self.assertEqual(candidates[0]["id"], "group-right-artist")
        self.assertIn('recording:"Blinding Lights"', plan["query"])
        self.assertIn('artist:"The Weeknd"', plan["query"])
        self.assertFalse(plan["plainSearch"])

    def test_track_search_matches_a_transliterated_pseudo_release_title(self):
        plan = planning.track_search_plan("Kessen Spirit chico")
        target = self._recording(
            "kessen-spirit",
            "決戦スピリット (アニメsize)",
            score=68,
            artist="CHiCO with HoneyWorks",
            primary_type="Single",
        )
        target["releases"] = [{
            "id": "release-kessen-spirit",
            "title": "Kessen Spirit",
            "status": "Pseudo-Release",
            "date": "2020-02-26",
            "artist-credit": target["artist-credit"],
            "release-group": {
                "id": "4a81a32b-c395-4e01-90db-52e80a270491",
                "title": "決戦スピリット",
                "primary-type": "Single",
                "secondary-types": [],
                "artist-credit": target["artist-credit"],
            },
        }]
        unrelated = self._recording(
            "unrelated",
            "Kessen",
            score=100,
            artist="Someone Else",
        )

        candidates = providers.recording_release_group_candidates(
            {"recordings": [unrelated, target]},
            plan,
        )

        self.assertIn('release:"Kessen Spirit"', plan["query"])
        self.assertIn('artist:"chico"', plan["query"])
        self.assertEqual(
            candidates[0]["id"],
            "4a81a32b-c395-4e01-90db-52e80a270491",
        )

    def test_track_search_recovers_a_release_group_romanized_alias(self):
        plan = planning.track_search_plan(
            "Sekai wa Koi ni Ochiteiru chico"
        )
        artist_mbid = "11111111-1111-4111-8111-111111111111"
        interpretation = next(
            item
            for item in plan["interpretations"]
            if item["artist"].casefold() == "chico"
        )
        plan = planning.with_resolved_artist(
            plan,
            interpretation,
            artist_mbid,
        )
        target = _release_group_fixture(
            "bc465d63-9087-4707-ab43-c01bdad7dc0a",
            "世界は恋に落ちている",
            score=100,
            date="2014-08-06",
            artist="CHiCO with HoneyWorks",
            primary_type="Single",
        )
        target["artist-credit"][0]["artist"]["id"] = artist_mbid
        weak = _release_group_fixture(
            "weak-alias-result",
            "Unrelated",
            score=70,
            artist="CHiCO with HoneyWorks",
            primary_type="Single",
        )
        weak["artist-credit"][0]["artist"]["id"] = artist_mbid

        with patch.object(
            musicbrainz,
            "search",
            return_value={"release-groups": [weak, target]},
        ) as search:
            results = providers.track_release_group_alias_results(plan)

        search_query = search.call_args.args[0]
        self.assertIn('alias:"Sekai wa Koi ni Ochiteiru"', search_query)
        self.assertIn(f"arid:{artist_mbid}", search_query)
        self.assertIn("primarytype:single", search_query)
        self.assertEqual(search.call_args.kwargs["limit"], 100)
        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            "bc465d63-9087-4707-ab43-c01bdad7dc0a",
        )
        self.assertEqual(results[0]["matchedTrack"], "Sekai wa Koi ni Ochiteiru")
        self.assertEqual(
            results[0]["coverArt"],
            "/api/artwork/release-group/bc465d63-9087-4707-ab43-c01bdad7dc0a?size=thumb",
        )

    @patch(
        "backend.search.providers.recording_release_group_results",
        return_value=[],
    )
    @patch("backend.services.musicbrainz.search")
    def test_track_route_uses_alias_fallback_only_after_a_recording_miss(
        self,
        search,
        release_group_results,
    ):
        target = _release_group_fixture(
            "bc465d63-9087-4707-ab43-c01bdad7dc0a",
            "世界は恋に落ちている",
            score=100,
            date="2014-08-06",
            artist="CHiCO with HoneyWorks",
            primary_type="Single",
        )
        search.side_effect = [
            {"recordings": []},
            {"recordings": []},
            {"release-groups": [target]},
        ]
        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=Sekai%20wa%20Koi%20ni%20Ochiteiru%20chico&type=track"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["results"][0]["id"],
            "bc465d63-9087-4707-ab43-c01bdad7dc0a",
        )
        self.assertEqual(response.get_json()["source"], "musicbrainz")
        self.assertEqual(search.call_count, 3)
        self.assertEqual(search.call_args_list[0].args[1], "track")
        self.assertEqual(search.call_args_list[1].args[1], "track")
        self.assertEqual(search.call_args_list[2].args[1], "album")
        release_group_results.assert_not_called()

    def test_track_version_intent_beats_a_generic_higher_score(self):
        plan = planning.track_search_plan("Numb live")
        recordings = [
            self._recording("studio", "Numb", score=100),
            self._recording(
                "live",
                "Numb",
                score=70,
                disambiguation="live",
                secondary_types=["Live"],
            ),
        ]

        candidates = providers.recording_release_group_candidates(
            {"recordings": recordings},
            plan,
        )

        self.assertEqual(candidates[0]["id"], "group-live")

    def test_track_query_parsing_supports_space_suffixes_and_isrc(self):
        by_plan = planning.track_search_plan("Blinding Lights by The Weeknd")
        one_word_by_plan = planning.track_search_plan("yellow by coldplay")
        space_only = planning.track_search_plan("Blinding Lights The Weeknd")
        yellow = planning.track_search_plan("Yellow Coldplay")
        title_with_by = planning.track_search_plan("Stand By Me")
        isrc = planning.track_search_plan("US-RC1-76-07839")

        self.assertEqual(by_plan["title"], "Blinding Lights")
        self.assertEqual(by_plan["artist"], "The Weeknd")
        self.assertEqual(one_word_by_plan["title"], "yellow")
        self.assertEqual(one_word_by_plan["artist"], "coldplay")
        self.assertNotIn('recording:"yellow by coldplay"', one_word_by_plan["query"])
        self.assertIn('recording:"yellow"', one_word_by_plan["query"])
        self.assertIn('artist:"coldplay"', one_word_by_plan["query"])
        self.assertIn(
            {"title": "Blinding Lights", "artist": "The Weeknd", "source": "inferred"},
            space_only["interpretations"],
        )
        self.assertIn(
            {"title": "Yellow", "artist": "Coldplay", "source": "inferred"},
            yellow["interpretations"],
        )
        self.assertIn('artistname:"Coldplay"))^2', yellow["query"])
        self.assertFalse(space_only["plainSearch"])
        self.assertEqual(title_with_by["artist"], "")
        self.assertEqual(title_with_by["literalTitle"], "Stand By Me")
        self.assertIn(
            {"title": "Stand By Me", "artist": "", "source": "literal"},
            title_with_by["interpretations"],
        )
        self.assertEqual(isrc["query"], "isrc:USRC17607839")
        self.assertFalse(isrc["plainSearch"])

    def test_explicit_track_artist_handles_repetitive_separator_input(self):
        split = planning.explicit_track_artist
        self.assertEqual(split("Song - Artist"), ("Song", "Artist"))
        self.assertEqual(split("Song – Artist"), ("Song", "Artist"))
        self.assertEqual(split("Song — Artist"), ("Song", "Artist"))
        self.assertEqual(split("Song by Artist Name"), ("Song", "Artist Name"))
        self.assertEqual(split("Song by Artist - Remix"), ("Song by Artist", "Remix"))
        self.assertEqual(split("Stand By Me"), ("Stand By Me", ""))

        repeated = "a" * 6000 + " " * 6000
        self.assertEqual(split(repeated + "- Artist"), ("a" * 6000, "Artist"))
        self.assertEqual(
            split(repeated + "by Artist Name"),
            ("a" * 6000, "Artist Name"),
        )

    def test_space_only_track_search_uses_the_strongest_valid_split(self):
        plan = planning.track_search_plan("Blinding Lights The Weeknd")
        recordings = [
            self._recording(
                "generic",
                "Blinding Lights The",
                score=100,
                artist="Someone Else",
            ),
            self._recording(
                "qualified",
                "Blinding Lights",
                score=70,
                artist="The Weeknd",
            ),
        ]

        candidates = providers.recording_release_group_candidates(
            {"recordings": recordings},
            plan,
        )

        self.assertEqual(candidates[0]["id"], "group-qualified")

    def test_exact_literal_track_title_precedes_an_inferred_split(self):
        plan = planning.track_search_plan("Yellow Coldplay")
        recordings = [
            self._recording(
                "qualified",
                "Yellow",
                score=100,
                artist="Coldplay",
            ),
            self._recording(
                "literal",
                "Yellow Coldplay",
                score=60,
                artist="Someone Else",
            ),
        ]

        candidates = providers.recording_release_group_candidates(
            {"recordings": recordings},
            plan,
        )

        self.assertEqual(candidates[0]["id"], "group-literal")

    def test_parenthetical_cover_does_not_beat_matching_artist_album(self):
        plan = planning.track_search_plan("Yellow Coldplay")
        cover = self._recording(
            "cover",
            "Yellow (Coldplay)",
            score=100,
            artist="Cover Artist",
        )
        coldplay = self._recording(
            "parachutes",
            "Yellow",
            score=76,
            artist="Coldplay",
        )
        coldplay["releases"][0].update({
            "title": "Parachutes",
            "status": "",
            "date": "2000-07-10",
            "artist-credit": [{
                "name": "Coldplay",
                "artist": {"name": "Coldplay", "sort-name": "Coldplay"},
            }],
        })
        coldplay["releases"][0]["release-group"].update({
            "id": "1dc4c347-a1db-32aa-b14f-bc9cc507b843",
            "title": "Parachutes",
            "artist-credit": [{
                "name": "Coldplay",
                "artist": {"name": "Coldplay", "sort-name": "Coldplay"},
            }],
        })
        compilation = self._recording(
            "compilation",
            "Yellow",
            score=76,
            artist="Coldplay",
            secondary_types=["Compilation"],
        )
        compilation["releases"][0]["release-group"]["artist-credit"] = [{
            "name": "Various Artists",
            "artist": {
                "name": "Various Artists",
                "sort-name": "Various Artists",
            },
        }]

        candidates = providers.recording_release_group_candidates(
            {"recordings": [cover, compilation, coldplay]},
            plan,
        )

        self.assertEqual(
            candidates[0]["id"],
            "1dc4c347-a1db-32aa-b14f-bc9cc507b843",
        )
        self.assertEqual(candidates[0]["name"], "Parachutes")

    def test_exact_title_with_by_still_beats_artist_interpretation(self):
        plan = planning.track_search_plan("Stand By Me")
        recordings = [
            self._recording(
                "qualified",
                "Stand",
                score=100,
                artist="Me",
            ),
            self._recording(
                "literal",
                "Stand By Me",
                score=60,
                artist="Ben E. King",
            ),
        ]

        candidates = providers.recording_release_group_candidates(
            {"recordings": recordings},
            plan,
        )

        self.assertEqual(candidates[0]["id"], "group-literal")

    @patch(
        "backend.search.providers.recording_release_group_results",
        return_value=[],
    )
    @patch("backend.services.musicbrainz.search")
    def test_track_route_uses_the_structured_plan_without_parser_lookup(
        self,
        search,
        release_group_results,
    ):
        search.return_value = {"recordings": [self._recording(
            "weeknd",
            "Blinding Lights",
            artist="The Weeknd",
        )]}
        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=Blinding%20Lights%20-%20The%20Weeknd&type=track"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        search.assert_called_once()
        query, search_type = search.call_args.args
        self.assertEqual(search_type, "track")
        self.assertIn('recording:"Blinding Lights"', query)
        self.assertIn('artist:"The Weeknd"', query)
        self.assertEqual(
            search.call_args.kwargs,
            {"plain_search": False, "limit": 50},
        )
        plan = release_group_results.call_args.args[1]
        self.assertEqual(plan["title"], "Blinding Lights")
        self.assertEqual(plan["artist"], "The Weeknd")

    @patch(
        "backend.search.providers.recording_release_group_results",
        return_value=[],
    )
    @patch("backend.services.musicbrainz.search")
    def test_space_only_artist_aware_track_route_fetches_50_candidates(
        self,
        search,
        release_group_results,
    ):
        search.return_value = {"recordings": []}
        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=Yellow%20Coldplay&type=track"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(search.call_count, 3)
        self.assertEqual(
            search.call_args_list[0].kwargs,
            {"plain_search": False, "limit": 50},
        )
        self.assertEqual(search.call_args_list[1].args, ('recording:"Yellow Coldplay"', "track"))
        self.assertEqual(search.call_args_list[2].args[1], "album")
        self.assertEqual(
            search.call_args_list[2].kwargs,
            {"plain_search": False, "limit": 100},
        )
        plan = release_group_results.call_args.args[1]
        self.assertEqual(plan["artist"], "")
        self.assertIn(
            {"title": "Yellow", "artist": "Coldplay", "source": "inferred"},
            plan["interpretations"],
        )
