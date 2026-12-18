"""Exercise automatic Plex follows through history sync and the Follow API."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import UUID

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend import artist_follows, plex_auto_follow
from backend.services.musicbrainz import VARIOUS_ARTISTS_ID
from backend.storage import db, init_db, insert_plex_listens
from backend.workers import followed_releases, plex_history
from tests.helpers import DatabaseTestCase
from tests.test_followed_releases import NOW, ONE, TWO, group, page

DAY = plex_auto_follow.DAY
CONFIG = {"machineIdentifier": "plex-main"}
FOLLOWS = "/api/me/followed-artists"


def artist_id(number):
    return str(UUID(int=number))


class PlexAutoFollowTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(followed_releases.time, "time", return_value=NOW))
        self.register()
        with self.client.session_transaction() as session:
            self.user_id = session["user_id"]
            self.csrf = session["csrf_token"]
        with db() as connection:
            connection.execute("UPDATE users SET plex_id = '7' WHERE id = ?", (self.user_id,))
            self.other_id = connection.execute(
                "INSERT INTO users(username,password_hash,role,created_at,plex_id) "
                "VALUES('other','x','user',0,'8')"
            ).lastrowid
        self.artists = {}
        self.events = []
        self.enterContext(patch.object(
            plex_auto_follow.plex, "cached_library_index", return_value={"artistsByRatingKey": self.artists},
        ))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Live HTTP")))

    def plays(self, number, times, *, key=None, user_id=None, server="plex-main", mbid=None):
        key = key or str(number)
        self.artists[key] = {"musicbrainzId": mbid or artist_id(number), "name": f"Artist {number}"}
        for played_at in times:
            self.events.append({
                "server_id": server, "history_key": f"event-{len(self.events)}",
                "user_id": user_id if user_id is not None else self.user_id,
                "artist_rating_key": key, "played_at": played_at,
            })

    def sync(self, now=NOW):
        insert_plex_listens(self.events)
        return plex_auto_follow.sync_auto_follows(CONFIG, "plex-main", [self.user_id, self.other_id], now)

    def followed(self, user_id=None):
        return {row["id"] for row in artist_follows.list_followed_artists(
            user_id if user_id is not None else self.user_id,
        )["items"]}

    def test_rolling_days_deduplicate_keys_and_ignore_wrong_server_future_and_invalid_identity(self):
        self.plays(1, [NOW - 30 * DAY, NOW - 4 * DAY, NOW - 3 * DAY, NOW - 2 * DAY, NOW - DAY])
        self.plays(2, [NOW - 30 * DAY - 1, NOW - 3 * DAY, NOW - 2 * DAY, NOW - DAY, NOW, NOW + DAY])
        self.plays(3, [NOW - i * DAY for i in range(4)] + [NOW] * 20)
        self.plays(3, [NOW - i * DAY for i in range(4)], key="same-artist")
        self.plays(3, [NOW - 5 * DAY], key="different-server", server="old-server")
        self.plays(4, [NOW - i * DAY for i in range(5)], mbid="unresolved")
        self.plays(5, [NOW - i * DAY for i in range(5)], mbid=VARIOUS_ARTISTS_ID)
        self.plays(6, [NOW - i * DAY for i in range(5)], user_id=self.other_id)
        self.assertEqual(self.sync(), 2)
        self.assertEqual(self.sync(), 0)
        self.assertEqual(self.followed(), {artist_id(1)})
        self.assertEqual(self.followed(self.other_id), {artist_id(6)})
        self.assertEqual(self.sync(now=NOW + 60 * DAY), 0)
        self.assertEqual(self.followed(), {artist_id(1)})

    def test_rank_top_ten_before_skipping_manual_follows_and_exclusions(self):
        for number in range(1, 13):
            self.plays(number, [NOW - i * DAY for i in range(5)])
        self.plays(12, [NOW - 6 * DAY])
        self.plays(11, [NOW] * 3)
        artist_follows.follow_artist(self.user_id, artist_id(1), "Manual artist")
        artist_follows.unfollow_artist(self.user_id, artist_id(2))
        self.assertEqual(self.sync(), 8)
        self.assertEqual(self.sync(), 0)
        self.assertEqual(self.followed(), {artist_id(i) for i in (1, 3, 4, 5, 6, 7, 8, 11, 12)})

    def test_successful_history_sync_populates_both_feeds_and_unfollow_blocks_refollow(self):
        self.plays(1, [NOW - i * DAY for i in range(5)])
        # Previously imported events must work on upgrading, even if this sync
        # finds no additional plays.
        insert_plex_listens(self.events)
        with (
            patch.object(plex_history.plex_history, "accounts", return_value=[{"account_id": "7", "aliases": []}]),
            patch.object(plex_history.plex_history, "iter_history", return_value=iter([])),
        ):
            self.assertEqual(plex_history.synchronize(CONFIG, now=NOW)["autoFollowed"], 1)
        with patch.object(followed_releases.musicbrainz, "get", return_value=page(
            group(ONE, "2026-12-10"), group(TWO, "2026-12-12"),
        )):
            self.assertTrue(followed_releases.refresh_one())
            recent = self.client.get("/api/me/new-releases").get_json()
            upcoming = self.client.get("/api/me/upcoming-releases").get_json()
            self.assertEqual([item["id"] for item in recent["items"]], [ONE])
            self.assertEqual([item["id"] for item in upcoming["items"]], [TWO])

        mbid = artist_id(1)
        url = f"{FOLLOWS}/{mbid}"
        headers = {"X-CSRF-Token": self.csrf}
        self.assertEqual(self.client.delete(url, headers=headers).get_json(), {"following": False})
        init_db()
        self.assertEqual(self.sync(), 0)
        self.assertFalse(artist_follows.is_following(self.user_id, mbid))
        with patch.object(followed_releases.musicbrainz, "cached_artist_metadata",
                          return_value={"id": mbid, "name": "Artist 1"}):
            self.assertEqual(self.client.put(url, json={}, headers=headers).get_json(), {"following": True})
        self.assertEqual(self.client.delete(url, headers=headers).get_json(), {"following": False})
        self.assertEqual(self.sync(), 0)
        self.assertFalse(artist_follows.is_following(self.user_id, mbid))

    def test_concurrent_unfollow_wins_and_does_not_block_another_user(self):
        mbid = artist_id(1)
        for user_id in (self.user_id, self.other_id):
            self.plays(1, [NOW - i * DAY for i in range(5)], user_id=user_id)
        insert_plex_listens(self.events)
        with ThreadPoolExecutor(max_workers=2) as pool:
            follow = pool.submit(self.sync)
            unfollow = pool.submit(artist_follows.unfollow_artist, self.user_id, mbid)
            follow.result()
            unfollow.result()
        self.assertEqual(self.sync(), 0)
        self.assertEqual(self.followed(), set())
        self.assertEqual(self.followed(self.other_id), {mbid})
