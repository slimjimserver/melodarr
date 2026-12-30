"""Follow ranking, privacy and availability regressions."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

import requests

from backend import artist_follows
from backend import recommendation_feed as feed
from backend import recommendations as engine
from backend.storage import (
    db,
    enqueue_lidarr_search,
    record_request,
    save_recommendation_cache,
    save_service,
)
from backend.workers import recommendations as worker
from tests.helpers import DatabaseTestCase


def album(mbid="new-album", artist="New Artist", **extra):
    return {"id": mbid, "name": "An Album", "artist": artist, "kind": "release-group",
            "type": "Album", "lane": "requests", **extra}


class RankingTests(unittest.TestCase):
    def test_rows_alternate_shared_albums_without_exhausting_discovery(self):
        items = [album(f"{artist}-{fans}", artist=artist, artistId=artist, lane=lane, fans=fans)
                 for lane in ("requests", "discovery")
                 for artist in ("A", "B", "C") for fans in range(5)]
        related, discovery = feed.select_sections(items, user_id=1, day=10, size=6)
        for row in (related, discovery):
            self.assertEqual(len(row["items"]), 6)
            self.assertEqual({i["artistId"] for i in row["items"][:3]}, {"A", "B", "C"})
        self.assertEqual(len({item["id"] for row in (related, discovery) for item in row["items"]}), 12)

    def test_popularity_then_newest_with_stable_ties(self):
        items = [album("second", artist="B", fans=2, date="2020"), album("first", artist="A", fans=3),
                 album("third", artist="C", fans=2, date="2020"), album("fourth", artist="D", fans=2, date="2010")]
        row = feed.select_sections(items, user_id=1, day=10)[0]
        self.assertEqual(row, feed.select_sections(reversed(items), user_id=1, day=10)[0])
        self.assertEqual([item["id"] for item in row["items"]], ["first", "third", "second", "fourth"])

    def test_small_shared_catalog_does_not_starve_second_row_or_create_duplicates(self):
        items = [album(str(i), artist=str(i), lane=lane) for lane in feed.ROWS for i in range(3)]
        today = feed.select_sections(items, user_id=1, day=10)
        self.assertEqual(today, feed.select_sections(reversed(items), user_id=1, day=11))
        self.assertEqual([len(row["items"]) for row in today], [2, 1])
        self.assertEqual({i["id"] for row in today for i in row["items"]}, {"0", "1", "2"})

    def test_short_lane_keeps_its_only_eligible_album(self):
        items = [album("shared", fans=100, lane=lane) for lane in feed.ROWS]
        items.extend(album(str(i), fans=i) for i in range(20))
        related, discovery = feed.select_sections(items, user_id=1, day=10)
        self.assertEqual([item["id"] for item in discovery["items"]], ["shared"])
        self.assertEqual(len(related["items"]), feed.ROW_SIZE)
        self.assertNotIn("shared", [item["id"] for item in related["items"]])

    def test_worker_keeps_recent_underheard_hits_and_rotating_alternates_in_bounded_pool(self):
        catalogs = {f"a{n}": [album(f"{n}-{j}", artistId=f"a{n}", artist=f"A{n}", fans=100-j,
                                     date=f"{2000+j}-01-01") for j in range(28)] for n in range(9)}
        closest = {artist: (0, "follow") for artist in catalogs}

        def ids(day):
            pool = feed._candidate_pool(catalogs, closest, set(catalogs), {"follow": "Follow"},
                                        user_id=7, day=day)
            return {lane: {i["id"] for i in pool if i["lane"] == lane} for lane in feed.ROWS}

        current, tomorrow = ids(23), ids(24)
        self.assertEqual(current, ids(23))
        for lane, selected in current.items():
            self.assertEqual(len(selected), feed.POOL_SIZE)
            self.assertTrue(all(f"{n}-27" in selected and f"{n}-0" in selected for n in range(9)))
            self.assertGreater(len(tomorrow[lane] - selected), 4)


class PersonalFeedTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.register()
        with self.client.session_transaction() as session:
            self.user_id = session["user_id"]
        self.user = {"id": self.user_id, "listenbrainz_username": None, "lastfm_username": None, "plex_id": None}
        network = patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected live network"))
        network.start()
        self.addCleanup(network.stop)
        worker.refresh_requested.clear()

    def cache(self, *items):
        payload = {"feedVersion": feed.FEED_VERSION, "candidates": list(items),
                   "followedIds": list(artist_follows.recommendation_artists(self.user_id))}
        save_recommendation_cache(self.user_id, payload)
        return payload

    def test_daily_endpoint_rotates_existing_cache_after_exclusions_without_fetching(self):
        # This is the v8 payload format already persisted before daily rotation.
        items = [album(f"{lane}-{n}", artistId=f"{lane}-{n}", artist=f"{lane}-{n}", lane=lane,
                       fans=100-n, date="2026-12-01" if n == 35 else "2020-01-01")
                 for lane in feed.ROWS for n in range(36)]
        self.cache(*items)
        record_request(self.user_id, "release-group", "requests-33", "Requested")
        enqueue_lidarr_search(self.user_id, "requests-34", 1, 1, "Pending")

        def read(day):
            with (patch.object(feed, "_rotation_day", return_value=day),
                  patch.object(feed.lidarr, "cached_artist_availability", return_value={"discovery-34": {}})):
                response = self.client.get("/api/discover")
            self.assertEqual(response.status_code, 200)
            return {row["id"]: [i["id"] for i in row["items"]] for row in response.get_json()["sections"]}

        first = read(741000)
        self.assertEqual(first, read(741000))
        self.assertEqual(set(first), set(feed.ROWS))
        next_week = [read(741000+day) for day in range(1, 8)]
        tomorrow = next_week[0]
        for lane, ids in first.items():
            self.assertEqual(len(set(ids)), feed.ROW_SIZE)
            self.assertIn(f"{lane}-35", ids)
            self.assertGreaterEqual(len(set(tomorrow[lane]) - set(ids)), 4)
            for daily in [first, *next_week]:
                self.assertTrue({"requests-33", "requests-34", "discovery-34"}.isdisjoint(daily[lane]))

    def test_daily_personal_order_is_independent_of_input_order_and_varies_by_listener(self):
        items = [album(str(i), artist=str(i), fans=i) for i in range(48)]

        def selection(items, who):
            return [i["id"] for i in feed.select_sections(items, user_id=who, day=101)[0]["items"]]

        self.assertEqual(selection(items, 1), selection(reversed(items), 1))
        self.assertNotEqual(set(selection(items, 1)), set(selection(items, 2)))

    def test_no_follows_no_personal_picks_despite_requests_and_linked_accounts(self):
        record_request(self.user_id, "artist", "request", "Requested Artist")
        with db() as connection:
            connection.execute("UPDATE users SET listenbrainz_username='listener', lastfm_username='user' WHERE id=?",
                               (self.user_id,))
        save_service("lastfm", {"apiKey": "unused"})
        self.assertFalse(engine.refresh_recommendation_cache())
        data = self.client.get("/api/discover").get_json()
        self.assertFalse(data["pending"])
        self.assertEqual(data["sections"], [])
        self.assertIn("popularCharts", data)
        self.assertNotIn("tastePreferences", data)

    @patch("backend.recommendation_feed._similar_picks", return_value=([], []))
    @patch("backend.recommendation_feed._artist_albums")
    def test_no_similar_matches_never_falls_back_to_the_followed_catalog(self, lookup, similar):
        artist_follows.follow_artist(self.user_id, "artist", "Artist")
        self.assertFalse(engine.refresh_recommendation_cache())
        similar.assert_called_once()
        lookup.assert_not_called()
        data = self.client.get("/api/discover").get_json()
        self.assertEqual(data["sections"], [])
        self.assertFalse(data["pending"])

    @patch("backend.services.deezer.artist_album_fans")
    @patch("backend.services.deezer_artist.select")
    @patch("backend.services.musicbrainz.get")
    @patch("backend.services.listenbrainz.similar_artists")
    @patch("backend.services.lidarr.cached_artist_availability")
    def test_follow_to_popular_missing_albums_and_independent_similar_rows(
        self, tracked, similar, get, select, fans
    ):
        ids = [f"11111111-1111-4111-8111-{index:012d}" for index in range(8)]
        a, _, first, _, third, fourth, _, _ = ids
        names = ["Alpha", "Beta", "First", "Second", "Third", "Fourth", "Fifth", "Sixth"]
        for mbid, name in zip(ids[:2], names):
            artist_follows.follow_artist(self.user_id, mbid, name)
        # First and third are tracked. The discovery row needs to scan to
        # fifth, and a shared match must not trigger a second album lookup.
        tracked.return_value = {first.upper(): {}, third: {}}
        similar.side_effect = lambda artist: [
            {"artist_mbid": ids[i], "name": names[i]} for i in
            ([0, 2, 2, 3, 4, 5, 6, 7] if artist == a else [2, 4, 3])
        ]
        ranks = [[100], [40], [60, 500, 75], [70, 15], [80], [50], [20], [5000]]

        def discography(path, inc, *, artist, offset, **params):
            self.assertEqual((path, params["type"], params["priority"]), ("/release-group", "album", "background"))
            i = ids.index(artist)
            groups = [{"id": f"{i}-{j}", "title": f"Title {i}-{j}", "primary-type": "Album",
                       "first-release-date": f"200{j}-01-01"} for j in range(len(ranks[i]))]
            groups += [
                {"id": f"{i}-future", "title": "Future", "primary-type": "Album", "first-release-date": "2999"},
                {"id": f"{i}-ep", "title": "EP", "primary-type": "EP", "first-release-date": "2020"},
                {"id": f"{i}-live", "title": "Live", "primary-type": "Album", "secondary-types": ["Live"],
                 "first-release-date": "2020"},
            ]
            return {"release-groups": groups[offset:offset+4], "release-group-count": len(groups)}

        get.side_effect = discography
        select.side_effect = lambda artist: {"deezer_artist_id": ids.index(artist) + 1}
        fans.side_effect = lambda i: [{"title": f"Title {i-1}—{j}", "date": "", "fans": count}
                                     for j, count in enumerate(ranks[i-1])]
        record_request(self.user_id, "release-group", "2-2", "Requested")
        self.assertFalse(engine.refresh_recommendation_cache())
        self.assertEqual(similar.call_count, 2)
        self.assertEqual(fans.call_count, 5)
        self.assertEqual({call.kwargs["artist"] for call in get.call_args_list}, set(ids[2:7]))
        self.assertIn(4, {call.kwargs["offset"] for call in get.call_args_list})

        with patch.object(feed.lidarr, "cached_library_availability", return_value={
            "2-1": {"fullyAvailable": True}, "2-0": {"fullyAvailable": False, "trackFileCount": 3}
        }):
            data = self.client.get("/api/discover").get_json()
        self.assertFalse(data["pending"])
        self.assertNotIn("followedIds", data)
        self.assertEqual([row["title"] for row in data["sections"]],
                         ["Similar to artists you follow", "Try something new"])
        related, discovery = [row["items"] for row in data["sections"]]
        self.assertEqual([item["id"] for item in related], ["4-0", "2-0", "3-1"])
        self.assertEqual(related[1]["availability"], "partial")
        self.assertEqual([item["id"] for item in discovery], ["3-0", "5-0", "6-0"])
        self.assertEqual([item["similarTo"] for item in related], ["Beta", "Alpha", "Alpha"])
        self.assertTrue(all("similarTo" not in item for item in discovery))
        self.assertTrue(all("reason" not in item for item in related + discovery))
        self.assertEqual(related[0]["availability"], "missing")
        self.assertEqual(fans.call_count, 5)  # Reads are local, including a later Lidarr change.
        tracked.return_value[fourth] = {}
        updated = self.client.get("/api/discover").get_json()
        self.assertNotIn(fourth, [item["artistId"] for item in updated["sections"][1]["items"]])

    @patch("backend.recommendation_feed._similar_picks")
    @patch("backend.recommendation_feed._artist_albums")
    def test_slow_cold_refresh_publishes_a_preview_and_visits_every_follow(self, lookup, similar):
        for index in range(26):
            artist_follows.follow_artist(self.user_id, f"artist-{index:02}", f"Artist {index}")
        with db() as connection:
            other = connection.execute(
                "INSERT INTO users(username,password_hash,role,created_at) VALUES ('other','x','user',0)"
            ).lastrowid
        artist_follows.follow_artist(other, "private", "Private")
        similar.side_effect = lambda mbid, tracked: ([{"id": "match-" + mbid, "name": "Match"}], [])
        previews = []

        def catalog(mbid, name, today):
            if mbid == "match-artist-01":
                previews.append(self.client.get("/api/discover").get_json())
            return [album(mbid, artist=name, artistId=mbid, fans=int(mbid[-2:]))], False

        lookup.side_effect = catalog
        for _ in range(2):
            with patch.object(feed, "time") as clock:
                clock.monotonic.side_effect = [0, 16]
                payload = feed.build_personal_feed(self.user, shared_exclusions=engine._empty_exclusions())
            save_recommendation_cache(self.user_id, payload)
        self.assertTrue(previews[0]["pending"])
        self.assertEqual(previews[0]["sections"][0]["items"][0]["id"], "match-artist-00")
        self.assertFalse(previews[1]["pending"])
        self.assertEqual(previews[1]["sections"][0]["items"][0]["id"], "match-artist-25")
        self.assertEqual(len(payload["followedIds"]), 26)
        self.assertNotIn("private", payload["followedIds"])
        self.assertEqual(similar.call_count, 52)

    def test_stale_cache_cannot_restore_removed_follows_or_request_based_picks(self):
        save_recommendation_cache(self.user_id, {"feedVersion": 6, "candidates": [album()]})
        self.assertTrue(self.client.get("/api/discover").get_json()["pending"])
        worker.refresh_requested.clear()
        artist_follows.follow_artist(self.user_id, "artist", "Artist")
        self.assertTrue(worker.refresh_requested.is_set())
        old = self.cache(album())
        worker.refresh_requested.clear()
        artist_follows.unfollow_artist(self.user_id, "artist")
        self.assertTrue(worker.refresh_requested.is_set())
        save_recommendation_cache(self.user_id, old)
        data = self.client.get("/api/discover").get_json()
        self.assertTrue(data["pending"])
        self.assertEqual(data["sections"], [])

    @patch("backend.recommendation_feed._similar_picks", return_value=([{"id": "match", "name": "Match"}], []))
    @patch("backend.services.artist_discovery.album_fan_counts", side_effect=requests.Timeout())
    @patch("backend.services.musicbrainz.get")
    def test_deezer_outage_uses_newest_albums_and_schedules_retry(self, get, counts, similar):
        artist_follows.follow_artist(self.user_id, "artist", "Artist")
        get.return_value = {"release-groups": [
            {"id": date, "title": date, "primary-type": "Album", "first-release-date": date}
            for date in ("1990", "2020")
        ]}
        self.assertTrue(engine.refresh_recommendation_cache())
        data = self.client.get("/api/discover").get_json()
        self.assertEqual(data["catalogStatus"], "partial")
        self.assertEqual([item["id"] for item in data["sections"][0]["items"]], ["2020", "1990"])

    @patch("backend.recommendation_feed.lidarr.cached_library_availability")
    def test_catalog_presence_is_requestable_but_downloaded_pending_and_requested_are_filtered(self, availability):
        availability.return_value = {
            "catalog": {"fullyAvailable": False, "monitored": True, "artistMbid": "requested-artist"},
            "owned": {"fullyAvailable": True},
        }
        self.cache(*(album(mbid, artist=mbid, artistId="requested-artist") for mbid in ["catalog", "owned", "pending", "requested"]))
        record_request(self.user_id, "artist", "requested-artist", "Requested Artist")
        enqueue_lidarr_search(self.user_id, "pending", 1, 1, "Pending")
        record_request(self.user_id, "release-group", "requested", "Requested")
        data = self.client.get("/api/discover").get_json()
        self.assertEqual([item["id"] for row in data["sections"] for item in row["items"]], ["catalog"])
        self.assertEqual(data["sections"][0]["items"][0]["availability"], "missing")
        self.assertNotIn("candidates", data)

    def test_related_discovery_and_popular_rows_do_not_infer_album_requests(self):
        record_request(self.user_id, "artist", "tracked-artist", "Artist")
        record_request(self.user_id, "release-group", "actual-request", "Actual request")
        payload = {
            "candidates": [
                album("related", artist="Artist", artistId="tracked-artist"),
                album("discovery", artist="Similar artist", artistId="different-artist", lane="discovery"),
                album("actual-request", artist="Artist", artistId="tracked-artist"),
            ],
            "popularCandidates": [
                album("popular", artist="Artist", artistId="tracked-artist", lane="popular", chartCountry="us"),
                album("actual-request", artist="Artist", artistId="tracked-artist", lane="popular", chartCountry="jp"),
            ],
        }
        with (
            patch.object(feed.lidarr, "cached_library_availability", return_value={
                mbid: {"monitored": True, "trackFileCount": 0} for mbid in ("related", "popular")
            }),
            patch.object(feed.lidarr, "cached_artist_availability", return_value={"tracked-artist": {"monitored": True}}),
        ):
            data = feed.current_feed(self.user_id, payload)
        rows = {item["id"]: item["availability"] for section in data["sections"] for item in section["items"]}
        self.assertEqual(rows, {"related": "missing", "discovery": "missing"})
        self.assertEqual([(item["id"], item["availability"]) for item in data["popularAlbums"]], [("popular", "missing")])
        self.assertEqual([(item["id"], item["availability"]) for item in data["popularAlbumsByCountry"]["jp"]],
                         [("actual-request", "requested")])

    def test_artist_requests_do_not_displace_old_album_exclusions(self):
        self.cache(album("old"), album("other"))
        record_request(self.user_id, "release-group", "old", "Old album")
        with db() as connection:
            connection.executemany(
                "INSERT INTO request_history(user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'artist', ?, 'New Artist', 4000000000)",
                [(self.user_id, str(idx)) for idx in range(501)],
            )
            other = connection.execute(
                "INSERT INTO users(username,password_hash,role,created_at) VALUES ('other','x','user',0)"
            ).lastrowid
        record_request(other, "release-group", "other", "Someone else's album")
        data = self.client.get("/api/discover").get_json()
        self.assertEqual([item["id"] for item in data["sections"][0]["items"]], ["other"])

    @patch("backend.recommendation_feed.plex.cached_library_index")
    def test_newly_available_plex_album_is_removed_using_cached_snapshot(self, index):
        save_service("plex", {"machineIdentifier": "server-1"})
        index.return_value = {"releaseGroupsByMbid": {"new-album": [{}]}}
        self.cache(album())
        self.assertEqual(self.client.get("/api/discover").get_json()["sections"], [])

    @patch("backend.recommendation_feed.lidarr.cached_download_availability")
    def test_another_users_active_download_is_not_recommended(self, downloads):
        downloads.return_value = {"new-album": {"progress": 25}}
        self.cache(album())
        self.assertEqual(self.client.get("/api/discover").get_json()["sections"], [])

    @patch("backend.recommendation_feed._similar_picks", return_value=([{"id": "match", "name": "Match"}], []))
    @patch("backend.services.musicbrainz.get", side_effect=requests.Timeout())
    def test_catalog_outage_is_scheduled_for_retry(self, get, similar):
        artist_follows.follow_artist(self.user_id, "artist", "Artist")
        self.assertTrue(engine.refresh_recommendation_cache())
        self.assertEqual(self.client.get("/api/discover").get_json()["catalogStatus"], "unavailable")


if __name__ == "__main__":
    unittest.main()
