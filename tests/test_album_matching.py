"""The same MusicBrainz evidence should resolve the same album across providers."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch
from uuid import UUID

from backend import recommendations, track_search_index
from backend.services import charts, musicbrainz, weekly_albums
from backend.services.album_matching import Album, match_albums
from tests.helpers import DatabaseTestCase


def key(n):
    return str(UUID(int=n))


def group(n, title="Record", artist="Artist"):
    return {"id": key(n), "title": title, "primary-type": "Album", "score": 100,
            "artist-credit": [{"name": artist, "artist": {"name": artist, "id": key(99)}}]}


class SharedAlbumTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")))
        self.lookup = self.enterContext(patch.object(musicbrainz, "lookup_urls", return_value={"urls": []}))
        self.search = self.enterContext(patch.object(musicbrainz, "search"))
        self.detail = self.enterContext(patch.object(musicbrainz, "get", side_effect=AssertionError("Unexpected ID")))
        self.feed = self.enterContext(patch.object(charts, "cached_json_get"))

    def providers(self, title="Record", artist="Artist"):
        self.feed.return_value = {"feed": {"results": [{
            "name": title, "artistName": artist, "releaseDate": "2026-01-02",
            "url": "https://music.apple.com/us/album/record/123", "id": "123",
        }]}}
        apple = charts.popular_albums(force_refresh=True)["items"]
        deezer = weekly_albums.resolve_albums([{
            "sourceId": "456", "name": title, "artist": artist, "date": "2026-01-02", "coverArt": "",
        }])
        return [[item["id"] for item in items] for items in (apple, deezer)]

    def links(self, *targets):
        self.lookup.side_effect = lambda resources, **kw: {"urls": [
            {"resource": url, "relations": [{"target-type": kind, kind: {"id": key(n)}} for kind, n in targets]}
            for url in resources
        ]}

    def test_direct_link_beats_same_name_search_hit(self):
        self.links(("release-group", 1))
        self.search.side_effect = lambda q, *a, **kw: {"release-groups": [
            group(1 if q.startswith("rgid:") else 2)]}
        self.assertEqual(self.providers(), [[key(1)], [key(1)]])

    def test_recognized_edition_matches_for_both_sources(self):
        self.search.side_effect = lambda q, *a, **kw: {"release-groups": [group(1)] if '"Record"' in q else []}
        self.assertEqual(self.providers("Record (The Til Dawn Edition)"), [[key(1)], [key(1)]])

    def test_lastfm_high_relevance_alone_cannot_override_a_wrong_artist(self):
        self.search.return_value = {"release-groups": [group(1, artist="Other")]}
        self.assertEqual(recommendations.resolve_lastfm_album_mbid("", "Record", "Artist"), "")

    def test_both_providers_recover_unindexed_editions_and_groups_by_id(self):
        self.links(("release", 2), ("release-group", 1))
        self.search.return_value = {}
        self.detail.side_effect = lambda path, *args, **kwargs: {
            f"/release/{key(2)}": {"id": key(2), "release-group": {"id": key(1)}},
            f"/release-group/{key(1)}": group(1),
        }[path]
        self.assertEqual(self.providers(), [[key(1)], [key(1)]])
        self.assertEqual(self.detail.call_count, 4)
        report = charts.cached_chart_diagnostics("us")
        self.assertEqual(report["requestCounts"]["releaseLookup"]["logical"], 1)
        self.assertEqual(report["requestCounts"]["groupLookup"]["logical"], 1)

    def test_mixed_conflicting_links_cannot_be_overridden_by_an_exact_title(self):
        self.links(("release", 2), ("release-group", 3))
        self.search.return_value = {
            "releases": [{"id": key(2), "release-group": {"id": key(1)}}],
            "release-groups": [group(1)],
        }
        self.assertEqual(self.providers(), [[], []])
        self.assertTrue(all(call.args[0].startswith("reid:") for call in self.search.call_args_list))

    def test_catalog_agrees_on_full_credit_and_day_and_cannot_break_a_tie(self):
        records = [
            {**group(1), "first-release-date": "2026-01-02"},
            {**group(2), "first-release-date": "2026-01-03"},
            {**group(3, artist="Other"), "first-release-date": "2026-01-02"},
            {**group(4), "primary-type": "Single", "first-release-date": "2026-01-02"},
        ]
        track_search_index.replace_musicbrainz_artist_discography(
            key(99), [({"release-groups": records}, "")])
        self.addCleanup(track_search_index.replace_musicbrainz_artist_discography, key(99), [])
        self.search.return_value = {}
        self.assertEqual(self.providers(), [[key(1)], [key(1)]])
        self.assertEqual(charts.cached_chart_diagnostics("us")["rows"][0]["evidenceStage"], "catalog")
        self.search.return_value = {"release-groups": [group(5)]}
        self.assertEqual(self.providers(), [[], []])

    def test_exact_edition_title_can_match_a_differently_named_parent_for_all_providers(self):
        def search(query, resource, **kwargs):
            if resource == "release":
                return {"releases": [{**group(2, "Record (Forever)"), "release-group": {"id": key(1)}}]}
            if query.startswith("rgid:"):
                return {"release-groups": [group(1)]}
            return {}
        self.search.side_effect = search
        self.assertEqual(self.providers("Record (Forever)"), [[key(1)], [key(1)]])
        self.assertEqual(recommendations.resolve_lastfm_album_mbid("", "Record (Forever)", "Artist"), key(1))

    def test_scoring_rejects_near_ties_unknown_versions_and_partial_credits(self):
        candidates = [group(1), group(2)]
        for title, artist, results in [
            ("Record (Deluxe)", "Artist", candidates),
            ("Record (Live)", "Artist", candidates[:1]),
            ("Record", "Artist, Second & Third", candidates[:1]),
            ("Record", "Artist", [{**group(1), "score": 79}]),
            ("+", "Artist", [group(1, "=")]),
        ]:
            with self.subTest(title=title, artist=artist):
                self.search.side_effect = [{}, {}, {"release-groups": results}]
                match = match_albums([Album(title, artist)])[0]
                self.assertIsNone(match.group)
                if len(results) == 2:
                    self.assertEqual(match.trace["fallback"]["decision"], "ambiguous")

    def test_full_artist_alias_matches_but_collaboration_does_not(self):
        candidate = group(1, artist="Other")
        candidate["artist-credit"][0]["artist"]["aliases"] = [{"type": "Artist name", "name": "Artist"}]
        self.search.return_value = {"release-groups": [candidate]}
        self.assertEqual(self.providers(), [[key(1)], [key(1)]])
        candidate["artist-credit"].append({"name": "Guest"})
        self.assertEqual(self.providers(), [[], []])

    def test_localized_title_must_be_preferred_and_unambiguous(self):
        alias = {"name": "Record", "locale": "en", "primary": True}
        translated = {**group(1, title="レコード"), "aliases": [alias]}
        self.search.return_value = {"release-groups": [translated]}
        self.assertEqual(self.providers(), [[key(1)], [key(1)]])
        self.search.return_value["release-groups"].append(group(2))
        self.assertEqual(self.providers(), [[], []])
        alias["type"] = "Search hint"
        self.assertEqual(self.providers(), [[key(2)], [key(2)]])

    def test_unresolvable_direct_id_cannot_fall_back_to_text(self):
        self.links(("release-group", 3))
        self.search.return_value = {"release-groups": [group(1)]}
        self.detail.side_effect = None
        self.detail.return_value = group(1)
        self.assertEqual(self.providers(), [[], []])
        self.assertTrue(all(call.args[0].startswith("rgid:") for call in self.search.call_args_list))
