"""GraphQL wire-format, caching, pagination, and normalization regressions."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import copy
import json
import unittest
from unittest.mock import Mock, patch

import requests
from flask import Flask

from backend import provider_limits
from backend.api_cache import cache_db, cache_key, init_cache_db
from backend.routes.discovery import blueprint
from backend.services import _animethemes_graphql as graphql
from backend.services import _animethemes_legacy_cache as legacy
from backend.services import animethemes


def connection(nodes, cursor=None):
    return {"nodes": nodes, "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}}


ANIME = {
    "id": 2028, "slug": "naruto", "title": {"romaji": "Naruto", "english": "Naruto EN", "native": "ナルト"},
    "year": 2002, "season": "Fall", "media_format": "TV", "synopsis": "A ninja story.",
    "images": connection([
        {"facet": "Small Cover", "link": "https://img/small.avif"},
        {"facet": "Large Cover", "link": "https://img/large.jpg"},
    ]),
}
THEME = {
    "id": 1477, "type": "OP", "sequence": 2, "slug": "OP2",
    "song": {
        "id": 1477, "title": {"romaji": "Haruka Kanata", "native": "遥か彼方"},
        "performances": [{"role": "Performance", "as": "AKFG", "alias": "Ajikan", "artist": {
            "id": 26, "slug": "akfg", "name": {"main": "Asian Kung-Fu Generation", "native": "アジカン"},
        }}],
    },
    "animethemeentries": [{"id": 1, "episodes": "26-53", "notes": "Version one"}],
}
DETAIL = {
    **ANIME,
    "resources": connection([{"id": 495, "site": "MyAnimeList", "link": "https://myanimelist.net/anime/20", "external_id": 20}]),
    "series": connection([{"id": 118, "title": {"romaji": "Naruto"}, "slug": "naruto"}]),
    "animethemes": [THEME],
}


class AnimeThemesGraphQLTests(unittest.TestCase):
    def setUp(self):
        # Each case owns the fixture clock and provider state, not a real wait.
        self.now = 1000.0
        self.enterContext(patch.object(provider_limits, "time", side_effect=lambda: self.now))
        self.enterContext(patch.object(provider_limits, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(provider_limits, "sleep", side_effect=self.advance))
        init_cache_db()
        with cache_db() as connection:
            connection.execute(provider_limits.SCHEMA)
            connection.execute("DELETE FROM provider_budgets WHERE provider='AnimeThemes'")
            connection.execute("DELETE FROM api_cache WHERE cache_key LIKE 'animethemes-%'")
        self.post = self.enterContext(patch.object(graphql.requests, "post"))
        self.enterContext(patch.object(graphql.requests, "get", side_effect=AssertionError("Unexpected REST request")))

    def advance(self, seconds):
        self.now += seconds

    def response(self, data=None, *, errors=None):
        payload = {"data": data}
        if errors:
            payload["errors"] = errors
        response = Mock(status_code=200)
        response.json.return_value = payload
        return response

    def test_search_uses_post_variables_and_caches_by_query_and_limit(self):
        self.post.return_value = self.response({"search": {"anime": {"data": [ANIME]}}})
        query = 'Naruto "quoted" \\ 日本語'
        results = animethemes.search(query, limit=3)
        self.assertEqual(results[0]["name"], "Naruto")
        self.assertEqual(results[0]["coverArt"], "https://img/large.jpg")
        self.assertEqual(results[0]["format"], "TV")
        self.assertEqual(results[0]["season"], "Fall")
        self.assertEqual(animethemes.search(query, limit=3), results)
        self.post.assert_called_once()
        args, kwargs = self.post.call_args
        self.assertEqual(args, (graphql.URL,))
        self.assertEqual(kwargs["json"]["variables"], {"query": query, "limit": 3})
        self.assertNotIn(query, kwargs["json"]["query"])
        self.assertEqual(kwargs["headers"]["User-Agent"], graphql.USER_AGENT)
        self.assertEqual(kwargs["timeout"], 15)
        animethemes.search(query, limit=4)
        animethemes.search("Bleach", limit=3)
        self.assertEqual(self.post.call_count, 3)

    def test_detail_preserves_ids_credits_external_links_and_history_aliases(self):
        self.post.return_value = self.response({"entity": DETAIL})
        with patch("backend.request_history_search.remember_anime_names") as remember:
            result = animethemes.detail("naruto")
        self.assertEqual((result["id"], result["themes"][0]["id"], result["themes"][0]["song"]["id"]), (2028, 1477, 1477))
        song = result["themes"][0]["song"]
        self.assertEqual((song["title"], song["nativeTitle"]), ("Haruka Kanata", "遥か彼方"))
        self.assertEqual(song["artists"][0]["as"], "AKFG")
        self.assertEqual(song["artists"][0]["alias"], "Ajikan")
        self.assertEqual(song["artists"][0]["nativeName"], "アジカン")
        self.assertIn("name { main native }", self.post.call_args.kwargs["json"]["query"])
        self.assertEqual(result["themes"][0]["episodes"], ["26-53"])
        self.assertEqual(result["resources"][0]["site"], "MyAnimeList")
        self.assertEqual(result["resources"][0]["externalId"], 20)
        self.assertEqual(result["series"], [{"id": 118, "name": "Naruto", "slug": "naruto"}])
        self.assertIn("Naruto EN", remember.call_args.args[0]["synonyms"])
        with cache_db() as connection:
            cached = connection.execute("SELECT value FROM api_cache WHERE cache_key = ?", (graphql.anime_cache_key("naruto"),)).fetchone()
        self.assertEqual(graphql.cached_anime(json.loads(cached[0]))["name"], "Naruto")

    def test_graphql_errors_with_partial_data_are_not_cached(self):
        self.post.side_effect = [
            self.response({"search": {"anime": {"data": [ANIME]}}}, errors=[{"message": "Upstream failure"}]),
            self.response({"search": {"anime": {"data": [ANIME]}}}),
        ]
        with self.assertRaises(requests.RequestException):
            animethemes.search("Naruto")
        with self.assertRaises(provider_limits.ProviderDeferred):
            animethemes.search("A different anime")
        self.post.assert_called_once()
        self.advance(16)
        self.assertEqual(animethemes.search("Naruto")[0]["id"], 2028)
        self.assertEqual(self.post.call_count, 2)

    def test_search_route_returns_results_and_handles_graphql_failure(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY="test-secret")
        app.register_blueprint(blueprint)
        self.post.side_effect = [
            self.response({"search": {"anime": {"data": [ANIME]}}}),
            self.response(None, errors=[{"message": "Internal server error"}]),
        ]
        with patch("backend.security.current_user", return_value={"id": 1}), app.test_client() as client:
            result = client.get("/api/search?type=anime&q=Naruto")
            failure = client.get("/api/search?type=anime&q=Bleach")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()["results"][0]["name"], "Naruto")
        self.assertEqual(failure.status_code, 502)
        self.assertEqual(failure.get_json(), {"error": "AnimeThemes could not be reached. Try again shortly."})

    def test_invalid_json_missing_data_and_http_errors_propagate(self):
        invalid_json = self.response()
        invalid_json.json.side_effect = ValueError("Invalid JSON")
        http_error = self.response()
        http_error.raise_for_status.side_effect = requests.HTTPError("503")
        for response in (invalid_json, self.response(None), self.response([], errors=None), http_error):
            self.post.return_value = response
            self.advance(1801)  # Each invalid response is a new admitted wire attempt.
            with self.subTest(response=response), self.assertRaises(requests.RequestException):
                animethemes.search("Naruto")
        self.assertEqual(self.post.call_count, 4)

    def test_empty_search_and_missing_entities_are_valid(self):
        self.post.side_effect = [
            self.response({"search": {"anime": {"data": []}}}),
            self.response({"entity": None}), self.response({"entity": None}), self.response({"entity": None}),
        ]
        self.assertEqual(animethemes.search("Missing"), [])
        self.assertIsNone(animethemes.detail("missing"))
        self.assertIsNone(animethemes.series_detail("missing"))
        self.assertIsNone(animethemes.artist_detail("missing"))

    def seed(self, namespace, query, variables, data):
        key = cache_key(namespace, graphql.URL, legacy._params(query, variables))
        with cache_db() as db:
            db.execute("INSERT OR REPLACE INTO api_cache (cache_key,value,expires_at) VALUES (?,?,?)",
                       (key, json.dumps({"data": data}), 9999999999))
        return key

    def test_series_reads_all_members_keeps_title_and_chronology(self):
        later = {**ANIME, "id": 2, "slug": "later", "year": 2007, "animethemes": [{"id": 2}]}
        earlier = {**ANIME, "animethemes": [{"id": 1}]}
        self.post.return_value = self.response({"entity": {"id": 118, "title": {"romaji": "Naruto"},
                                               "slug": "naruto", "anime": connection([later, earlier])}})
        result = animethemes.series_detail("naruto")
        self.assertEqual(result["name"], "Naruto")
        self.assertEqual([item["slug"] for item in result["anime"]], ["naruto", "later"])
        self.assertEqual([item["themeCount"] for item in result["anime"]], [1, 1])
        self.post.assert_called_once()

    def test_complete_detail_keeps_101_themes_entries_performer_feature_and_member(self):
        detail = copy.deepcopy(DETAIL)
        detail["animethemes"] = [{**copy.deepcopy(THEME), "id": i} for i in range(101)]
        first = detail["animethemes"][0]
        first["animethemeentries"] = [{"id": i, "episodes": str(i), "notes": None} for i in range(101)]
        original = first["song"]["performances"][0]
        person = lambda i: {"id": i, "slug": f"artist_{i}", "name": {"main": str(i), "native": None}}
        first["song"]["performances"] = [original, {"role": "Composition", "artist": person(200)},
                                         {"role": "Arrangement", "artist": person(201)},
                                         {"role": "Featured Performance", "artist": person(202), "member": person(203),
                                          "memberAs": "Character", "memberAlias": "Other name"},
                                         *[{"role": "Performance", "artist": person(i)} for i in range(300, 401)]]
        self.post.return_value = self.response({"entity": detail})
        result = animethemes.detail("naruto")
        self.assertEqual(len(result["themes"]), 101)
        first = next(x for x in result["themes"] if x["id"] == 0)
        artists = first["song"]["artists"]
        self.assertEqual({p["id"] for p in artists}, {26, 202, 203, *range(300, 401)})
        self.assertEqual(next(p["as"] for p in artists if p["id"] == 203), "Character")
        self.assertIn("100", first["episodes"])
        self.post.assert_called_once()

    def test_artist_filters_roles_and_deduplicates_across_member_and_direct_staff(self):
        appearance = {"id": 1477, "type": "OP", "sequence": 2, "anime": ANIME}
        song = {"id": 1477, "title": {"romaji": "Song 1", "native": None}, "animethemes": [appearance]}
        guest = {**song, "id": 9, "title": {"romaji": "Song 2", "native": None},
                 "animethemes": [{**appearance, "id": 9}]}
        artist = {"id": 26, "slug": "akfg", "name": {"main": "Asian Kung-Fu Generation"},
                  "performances": [{"role": "Performance", "song": song}, {"role": "Lyrics", "song": guest}],
                  "memberPerformances": [{"role": "Performance", "song": song}, {"role": "Feat.", "song": guest}]}
        self.post.side_effect = [self.response({"entity": artist}), self.response({"entity": {
            **artist, "performances": [], "memberPerformances": [{"role": "Composer", "song": song}]}})]
        result = animethemes.artist_detail("akfg")
        self.assertEqual(len(result["anime"][0]["performances"]), 2)
        self.assertEqual(animethemes.artist_detail("akfg"), result)
        self.assertEqual(animethemes.artist_detail("akfg", force_refresh=True)["anime"], [])
        self.assertEqual(self.post.call_count, 2)

    def test_unexpected_partial_connection_is_not_cached_or_followed_on_live_schema(self):
        series = {"id": 118, "title": {"romaji": "Naruto"}, "slug": "naruto", "anime": connection([], "stuck")}
        self.post.return_value = self.response({"entity": series})
        with self.assertRaises(requests.RequestException):
            animethemes.series_detail("naruto")
        self.post.assert_called_once()
        with cache_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM api_cache WHERE cache_key LIKE 'animethemes-series:%'").fetchone()[0], 0)

    def test_legacy_search_detail_and_artist_still_resolve_without_wire(self):
        self.seed("animethemes-search", legacy._SEARCH_QUERY, {"query": "Naruto", "limit": 3},
                  {"search": {"anime": [ANIME]}})
        row = copy.deepcopy(DETAIL)
        row["series"]["nodes"][0] = {"id": 118, "name": "Naruto", "slug": "naruto"}
        for credit in row["animethemes"][0]["song"]["performances"]:
            credit.pop("role")  # The old relationship contained performers only.
        key = self.seed("animethemes-detail", legacy._entity_query("anime", legacy._DETAIL_FIELDS),
                        {"slug": "naruto"}, {"entity": row})
        self.assertIn(key, graphql.anime_cache_keys("naruto"))
        song = {"id": 2, "title": {"romaji": "Original"}, "animethemes": []}
        self.seed("animethemes-artist", legacy._entity_query("artist", legacy._ARTIST_FIELDS), {"slug": "akfg"},
                  {"entity": {"id": 26, "name": {"main": "AKFG"}, "performances": [{"song": song}]}})
        self.assertEqual(graphql.search("Naruto", 3, ttl=10)["search"]["anime"][0]["name"], "Naruto")
        anime = graphql.detail("naruto", ttl=10)["anime"]
        self.assertEqual(anime["series"][0]["name"], "Naruto")
        self.assertEqual(anime["animethemes"][0]["song"]["artists"][0]["name"], "Asian Kung-Fu Generation")
        self.assertEqual(graphql.artist_detail("akfg", ttl=10)["artist"]["songs"][0]["title"], "Original")
        self.post.assert_not_called()

    def test_legacy_complete_cursor_and_missing_continuation_only_use_new_live_query(self):
        ns, variables = "animethemes-series", {"slug": "naruto"}
        a = {**ANIME, "animethemes": []}
        first = {"id": 118, "name": "Naruto", "slug": "naruto", "anime": connection([a], "next")}
        self.seed(ns, legacy._entity_query("series", legacy._SERIES_DETAIL_FIELDS), variables, {"entity": first})
        fields = f"anime(first: 100, after: $after) {{ nodes {{ {legacy._SERIES_ANIME_FIELDS} }} {legacy._PAGE_INFO} }}"
        key = self.seed(ns, legacy._entity_query("series", fields, ("$after: String!",)), {**variables, "after": "next"},
                        {"entity": {"anime": connection([{**a, "id": 9, "slug": "sequel"}])}})
        self.assertEqual(len(graphql.series_detail("naruto", ttl=60)["series"]["anime"]), 2)
        self.post.assert_not_called()
        with cache_db() as db:
            db.execute("DELETE FROM api_cache WHERE cache_key=?", (key,))
        self.post.return_value = self.response({"entity": {"id": 118, "title": {"romaji": "Naruto"},
                                                "slug": "naruto", "anime": connection([a])}})
        self.assertEqual(len(graphql.series_detail("naruto", ttl=60)["series"]["anime"]), 1)
        self.post.assert_called_once()
        self.assertNotIn("first:", self.post.call_args.kwargs["json"]["query"])
        self.assertEqual(self.post.call_args.kwargs["json"]["variables"], variables)

    def test_expired_legacy_artist_is_ignored_and_fresh_current_takes_precedence(self):
        ns, variables = "animethemes-artist", {"slug": "akfg"}
        old = {"id": 26, "name": {"main": "Old"}, "performances": []}
        new = {**old, "name": {"main": "New"}, "memberPerformances": []}
        key = self.seed(ns, legacy._entity_query("artist", legacy._ARTIST_FIELDS), variables, {"entity": old})
        with cache_db() as db:
            db.execute("UPDATE api_cache SET expires_at=0 WHERE cache_key=?", (key,))
        self.post.return_value = self.response({"entity": new})
        self.assertEqual(graphql.artist_detail("akfg", ttl=60)["artist"]["name"], "New")
        self.seed(ns, legacy._entity_query("artist", legacy._ARTIST_FIELDS), variables, {"entity": old})
        self.assertEqual(graphql.artist_detail("akfg", ttl=60)["artist"]["name"], "New")
        self.post.assert_called_once()
        self.assertIn("memberSongStaff", self.post.call_args.kwargs["json"]["query"])

    def test_malformed_current_staff_is_not_cached_as_no_performance(self):
        bad = copy.deepcopy(DETAIL)
        del bad["animethemes"][0]["song"]["performances"][0]["role"]
        self.post.side_effect = [self.response({"entity": bad}), self.response({"entity": DETAIL})]
        with self.assertRaises(requests.RequestException):
            graphql.detail("naruto", ttl=60)
        self.assertTrue(graphql.detail("naruto", ttl=60)["anime"]["animethemes"])
        self.assertEqual(self.post.call_count, 2)

    def test_operations_match_pinned_rust_schema_relationship_contracts(self):
        search, detail, artist, series = (graphql._SEARCH_QUERY, graphql._DETAIL_FIELDS,
                                          graphql._ARTIST_FIELDS, graphql._SERIES_DETAIL_FIELDS)
        for operation in (detail, artist, series):
            self.assertNotRegex(operation, r"(?:first|page|sort|after):")
        self.assertIn("anime { data {", search)
        self.assertIn("search(search: $query, first: $limit)", search)
        for token in ("performances: staff", "role", "animethemes: themes", "animethemeentries: entries",
                      "memberAs", "title { romaji }"):
            self.assertIn(token, detail)
        self.assertIn("performances: songStaff", artist)
        self.assertIn("memberPerformances: memberSongStaff", artist)
        self.assertNotIn("name", series)


if __name__ == "__main__":
    unittest.main()
