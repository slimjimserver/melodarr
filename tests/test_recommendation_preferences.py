"""Retired preference controls and independent chart refresh regressions."""
from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch

from backend import artist_follows
from backend import recommendation_feed as feed
from backend import recommendations as engine
from backend.api_cache import set_cache_document
from backend.services import charts
from backend.storage import (
    db,
    record_request,
    save_recommendation_cache,
)
from backend.workers import charts as chart_worker
from tests.helpers import DatabaseTestCase


class DiscoverTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.csrf = self.register()
        with self.client.session_transaction() as session:
            self.user_id = session["user_id"]
        self.headers = {"X-CSRF-Token": self.csrf}
        network = patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected live network"))
        network.start()
        self.addCleanup(network.stop)

    def test_retired_endpoints_are_gone(self):
        for method, path in [
            ("GET", "preferences"), ("POST", "preferences"), ("POST", "request-influence"),
            ("POST", "refresh"), ("POST", "activity"), ("GET", "metrics"),
        ]:
            with self.subTest(path=path, method=method):
                response = self.client.open(f"/api/discover/{path}", method=method, headers=self.headers, json={})
                self.assertEqual(response.status_code, 404)
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.client.get("/api/discover/charts").status_code, 401)

    @patch("backend.recommendation_feed._similar_picks")
    @patch("backend.recommendation_feed._artist_albums")
    def test_saved_taste_data_cannot_change_follows_ranking_or_charts(self, lookup, similar):
        def catalog(mbid, name, today):
            return [{"kind": "release-group", "id": mbid, "name": name, "artistId": mbid,
                     "artist": name, "date": "2020", "fans": 12}], False

        lookup.side_effect = catalog
        artist_follows.follow_artist(self.user_id, "seed", "Followed artist")
        similar.return_value = ([{"id": key, "name": key} for key in ("artist-a", "artist-b", "artist-c")], [])
        chart = {"kind": "release-group", "id": "chart", "name": "Chart", "lane": "popular"}
        set_cache_document(charts.CACHE_NAMESPACE, "current", {"items": [chart], "status": "ok"}, 100)

        def refresh():
            self.assertFalse(engine.refresh_recommendation_cache())
            result = self.client.get("/api/discover").get_json()
            self.assertNotIn("tastePreferences", result)
            return result["sections"], result["popularAlbums"]

        before = refresh()
        self.assertEqual(len(before[0][0]["items"]), 3)
        self.assertEqual(before[1][0]["id"], "chart")
        # Simulate an upgraded installation, including a request for the last tied artist.
        last = before[0][0]["items"][-1]
        record_request(self.user_id, "artist", last["id"], last["name"])
        with db() as connection:
            connection.execute(
                """INSERT INTO recommendation_preferences VALUES (?, 'discovery', '[{"id":"old","name":"Old"}]', 3)""",
                (self.user_id,),
            )
            connection.executemany(
                "INSERT INTO recommendation_feedback VALUES (?, 'release-group', ?, ?, '{}', 0)",
                [(self.user_id, "artist-a", "more"), (self.user_id, "artist-b", "dismiss"),
                 (self.user_id, "chart", "dismiss")],
            )
            connection.execute(
                "INSERT INTO recommendation_exposures VALUES (?, 'release-group', 'artist-c', 0, '{}', 0, 1, 1)",
                (self.user_id,),
            )
        self.assertEqual(refresh(), before)
        self.assertTrue(all("feedback" not in item for item in [*before[0][0]["items"], *before[1]]))
        self.assertEqual(self.client.get("/api/discover/charts").get_json()["popularAlbums"], before[1])
        with db() as connection:
            connection.execute("UPDATE request_history SET use_for_recommendations=0 WHERE user_id=?", (self.user_id,))
        self.assertEqual(refresh(), before)
        self.assertEqual({call.args[0] for call in lookup.call_args_list}, {"artist-a", "artist-b", "artist-c"})

    @patch("backend.services.charts.popular_albums", side_effect=AssertionError("Chart refresh must be independent"))
    def test_personal_build_and_discover_do_not_fetch_charts(self, popular):
        payload = feed.build_personal_feed({"id": self.user_id}, shared_exclusions=engine._empty_exclusions())
        self.assertNotIn("popularCandidates", payload)
        save_recommendation_cache(self.user_id, payload)
        result = self.client.get("/api/discover").get_json()
        self.assertFalse(result["pending"])
        self.assertTrue(result["popularCharts"]["jp"]["pending"])
        self.assertEqual(self.client.get("/api/discover/charts").status_code, 200)
        popular.assert_not_called()

    def test_charts_arrive_without_rebuilding_personal_feed(self):
        payload = {"feedVersion": feed.FEED_VERSION, "followedIds": [], "candidates": [{"id": "personal", "name": "Personal", "artist": "Artist", "kind": "release-group", "lane": "requests"}]}
        save_recommendation_cache(self.user_id, payload)
        before = self.client.get("/api/discover").get_json()
        item = {"id": "jp", "name": "Japan Album", "kind": "release-group", "lane": "popular"}
        set_cache_document(charts.CACHE_NAMESPACE + ":jp", "current", {"items": [item], "status": "ok"}, 100)
        after = self.client.get("/api/discover").get_json()
        self.assertEqual(before["sections"], after["sections"])
        self.assertEqual(before["refreshedAt"], after["refreshedAt"])
        self.assertEqual(after["popularAlbumsByCountry"]["jp"][0]["id"], "jp")
        self.assertTrue(after["popularCharts"]["us"]["pending"])

    def test_charts_are_available_before_first_personal_build(self):
        item = {"id": "chart", "name": "Chart", "kind": "release-group", "lane": "popular"}
        set_cache_document(charts.CACHE_NAMESPACE, "current", {"items": [item], "status": "ok"}, 100)
        result = self.client.get("/api/discover").get_json()
        self.assertTrue(result["pending"])
        self.assertEqual(result["popularAlbums"][0]["id"], "chart")

    @patch("backend.workers.charts.Event")
    @patch("backend.workers.charts.charts.popular_albums", side_effect=[RuntimeError("outage"), {"items": []}])
    def test_chart_loop_survives_failure_and_retries_same_country(self, popular, event):
        event.return_value.wait.side_effect = [None, None, KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt), self.assertLogs("backend.workers.charts", level="ERROR"):
            chart_worker.run("jp")
        self.assertEqual([call.args for call in popular.call_args_list], [("jp",), ("jp",)])

    def test_legacy_personal_cache_does_not_filter_shared_charts(self):
        save_recommendation_cache(self.user_id, {"artists": [], "albums": []})
        item = {"id": "requested", "kind": "release-group", "name": "Requested", "lane": "popular"}
        record_request(self.user_id, "release-group", "requested", "Requested")
        set_cache_document(charts.CACHE_NAMESPACE, "current", {"items": [item], "status": "ok"}, 100)
        result = self.client.get("/api/discover").get_json()
        self.assertNotIn("popularCandidates", result)
        self.assertEqual([(item["id"], item["availability"]) for item in result["popularAlbums"]],
                         [("requested", "requested")])
