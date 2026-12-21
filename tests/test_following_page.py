"""The Following page reads a personal, filtered view of shared snapshots."""

from unittest.mock import patch
from uuid import UUID

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend import artist_follows
from backend.routes import artist_follows as routes
from backend.storage import db
from backend.workers import followed_releases as worker
from tests.helpers import DatabaseTestCase
from tests.test_followed_releases import (
    ARTIST,
    NOW,
    ONE,
    OTHER_ARTIST,
    THREE,
    TWO,
    group,
    page,
)

RECENT = "/api/me/new-releases"
UPCOMING = "/api/me/upcoming-releases"
ARTISTS = "/api/me/followed-artists"


class FollowingPageTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.clock = self.enterContext(patch.object(worker.time, "time", return_value=NOW))
        self.register()
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Live HTTP")))
        with self.client.session_transaction() as session:
            self.user_id = session["user_id"]
        artist_follows.follow_artist(self.user_id, ARTIST, "Björk")

    def scan(self, *groups):
        with patch.object(worker.musicbrainz, "get", return_value=page(*groups)):
            self.assertTrue(worker.refresh_one())

    def test_dates_change_feeds_without_rescanning_or_assuming_partial_dates(self):
        year, unknown_month = str(UUID(int=24)), str(UUID(int=25))
        self.scan(
            group(ONE, "2026-12-11"), group(TWO, "2026-12-12"), group(THREE, "2027-02"),
            group(year, "2028"), group(unknown_month, "2026-12"),
        )
        with (
            patch.object(routes, "followed_release_availability", side_effect=AssertionError("Library lookup")),
            patch.object(worker.notifications, "queue_followed_releases") as notify,
        ):
            upcoming = self.client.get(UPCOMING)
            self.assertTrue(upcoming.cache_control.no_store)
            items = upcoming.get_json()["items"]
            self.assertEqual([row["id"] for row in items], [TWO, THREE, year])
            self.assertEqual([row["date"] for row in items], ["2026-12-12", "2027-02", "2028"])
            self.assertTrue(all(row["availability"] == "upcoming" for row in items))
            self.assertTrue(all(row["coverArt"] for row in items))
            notify.assert_not_called()
        self.assertEqual([row["id"] for row in self.client.get(RECENT).get_json()["items"]], [ONE])
        self.clock.return_value += 86400
        self.assertEqual([row["id"] for row in self.client.get(RECENT).get_json()["items"]], [TWO, ONE])
        self.assertEqual([row["id"] for row in self.client.get(UPCOMING).get_json()["items"]], [THREE, year])

    def test_type_and_artist_or_title_filter_before_pagination_and_deduplicate_collaborations(self):
        artist_follows.follow_artist(self.user_id, OTHER_ARTIST, "Second Artist")
        duet = group(ONE, "2026-12-13", "EP", "Duet")
        duet["artist-credit"] = [{"name": "Björk", "joinphrase": " & "}, {"name": "Second Artist"}]
        self.scan(duet, group(TWO, "2026-12-12", "Single"), group(THREE, "2027-01-01", "EP", "Nýtt"))
        self.scan(duet, group(str(UUID(int=31)), "2026-12-11", "EP", "New Music"))
        filters = {"type": "EP", "q": " bjork ", "limit": 1}
        first = self.client.get(UPCOMING, query_string=filters).get_json()
        self.assertEqual((first["total"], first["hasMore"], first["followedCount"]), (2, True, 2))
        self.assertEqual(first["items"][0]["artist"], "Björk & Second Artist")
        second = self.client.get(UPCOMING, query_string={**filters, "page": 2}).get_json()
        self.assertEqual((second["items"][0]["id"], second["hasMore"]), (THREE, False))
        self.assertEqual(self.client.get(UPCOMING + "?q=nytt").get_json()["total"], 1)
        self.assertEqual(self.client.get(UPCOMING + "?q=%25").get_json()["total"], 0)
        self.assertEqual(self.client.get(RECENT + "?q=new&type=EP").get_json()["total"], 1)
        self.assertEqual(self.client.get(RECENT + "?q=new&type=Album").get_json()["total"], 0)
        artists = self.client.get(ARTISTS + "?q=bjork").get_json()
        self.assertEqual(artists["total"], 1)
        self.assertEqual(artists["items"][0]["id"], ARTIST)

    def test_future_catalog_stays_private_and_disappears_on_unfollow(self):
        self.scan(group(ONE, "2026-12-12"))
        other = self.app.test_client()
        headers = {"X-Api-Key": self.app.config["AUTOMATION_API_KEY"]}
        self.assertEqual(other.get(UPCOMING, headers=headers).status_code, 401)
        with db() as connection:
            other_id = connection.execute(
                "INSERT INTO users(username,password_hash,role,created_at) VALUES('other','x','user',0)"
            ).lastrowid
        with other.session_transaction() as session:
            session.update(user_id=other_id, csrf_token="test")
        self.assertEqual(other.get(UPCOMING + "?q=bjork").get_json()["total"], 0)
        self.assertEqual(self.client.get(UPCOMING).get_json()["total"], 1)
        artist_follows.unfollow_artist(self.user_id, ARTIST)
        self.assertEqual(self.client.get(UPCOMING).get_json()["total"], 0)

    def test_invalid_filters_and_page_limits_are_rejected(self):
        for path in (RECENT, UPCOMING):
            self.assertEqual(self.client.get(path + "?type=Other").status_code, 400)
        for path in (RECENT, UPCOMING, ARTISTS):
            for query in ({"limit": 51}, {"page": 0}, {"q": "x" * 201}):
                self.assertEqual(self.client.get(path, query_string=query).status_code, 400)
