"""Follow persistence and complete, shared new-release snapshot refreshes."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import UUID

import requests

from backend import artist_follows as follows
from backend.storage import db, init_db
from backend.workers import followed_releases as worker
from tests.helpers import DatabaseTestCase

ARTIST = str(UUID(int=1))
OTHER_ARTIST = str(UUID(int=2))
ONE = str(UUID(int=10))
TWO = str(UUID(int=11))
THREE = str(UUID(int=12))
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc).timestamp()


def group(mbid=ONE, original="2026-12-09", kind="Album", title="Winter Songs"):
    return {"id": mbid, "title": title, "first-release-date": original, "primary-type": kind}


def page(*groups, count=None, offset=0):
    return {"release-group-count": len(groups) if count is None else count,
            "release-groups": list(groups), "release-group-offset": offset}


class FollowedReleasesTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        clock = patch("backend.workers.followed_releases.time.time", return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        with db() as connection:
            self.users = [
                connection.execute(
                    "INSERT INTO users(username,password_hash,role,created_at) VALUES(?, 'test', 'user', ?)",
                    (name, NOW),
                ).lastrowid for name in ("one", "two")
            ]

    def follow(self, artist=ARTIST, user=None, name="Artist"):
        return follows.follow_artist(self.users[0] if user is None else user, artist, name)

    def feed(self, user=None, **page_options):
        return follows.list_new_releases(self.users[0] if user is None else user, **page_options)

    def test_exact_release_history_lookup_supports_large_catalogs(self):
        ids = [str(UUID(int=i)) for i in range(1000, 1801)]
        with db() as connection:
            connection.execute("INSERT INTO request_history(user_id,kind,mbid,name,created_at) "
                               "VALUES (?,'artist',?,'Artist',0)", (self.users[0], ids[0]))
            connection.execute("INSERT INTO request_history(user_id,kind,mbid,name,created_at) "
                               "VALUES (?,'release-group',?,'Album',0)", (self.users[0], ids[400].upper()))
            connection.execute("INSERT INTO automation_request_history(source,kind,mbid,name,created_at) "
                               "VALUES ('automation','release-group',?,'Automation album',0)", (ids[-1],))
        self.assertEqual(follows.requested_release_ids([*ids, ids[400].upper()]), {ids[400], ids[-1]})

    def test_idempotence_isolation_shared_scan_and_cascade_cleanup(self):
        self.assertTrue(self.follow())
        self.assertFalse(self.follow())
        self.assertTrue(self.follow(user=self.users[1]))
        self.assertEqual(self.feed()["pendingArtists"], 1)
        with patch.object(worker.musicbrainz, "get", return_value=page(group())) as provider:
            self.assertTrue(worker.refresh_one())
            self.assertFalse(worker.refresh_one())
        provider.assert_called_once()
        self.assertEqual(self.feed(self.users[1])["items"][0]["id"], ONE)
        self.assertTrue(follows.unfollow_artist(self.users[0], ARTIST))
        self.assertFalse(follows.unfollow_artist(self.users[0], ARTIST))
        self.assertEqual(self.feed()["total"], 0)
        init_db()
        self.assertEqual(self.feed(self.users[1])["total"], 1)
        with db() as connection:
            connection.execute("DELETE FROM users WHERE id=?", (self.users[1],))
            for table in ("artist_follows", "followed_artists_catalog", "followed_artist_releases"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_parallel_mutations_observe_cap_and_existing_follows_are_idempotent(self):
        def attempt(mbid):
            try:
                return self.follow(mbid)
            except ValueError:
                return "full"

        with patch.object(follows, "MAX_FOLLOWS", 1), ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(attempt, (ARTIST, OTHER_ARTIST)), (True, "full"))
            stored = follows.list_followed_artists(self.users[0])["items"]
            self.assertFalse(self.follow(stored[0]["id"]))

    def test_window_includes_albums_eps_and_singles_and_conservatively_dates_months(self):
        self.follow()
        single = str(UUID(int=16))
        groups = [
            group(), group(TWO, "2026-11", "EP"), group(THREE, "2026-12-12"),
            group(str(UUID(int=13)), "2026-12"), group(str(UUID(int=14)), "2026-02-29"),
            group(str(UUID(int=15)), "2020-01-15", "Single"), group(single, "2026-12-10", "Single"),
            group(str(UUID(int=17)), "2026"), group(str(UUID(int=18)), "2026-09-13"),
            group(str(UUID(int=19)), "2026-09-12"), group(str(UUID(int=20)), kind="Other"),
        ]
        with patch.object(worker.musicbrainz, "get", return_value=page(*groups)) as provider:
            worker.refresh_one()
        self.assertEqual(provider.call_args.kwargs["type"], "album|ep|single")
        self.assertEqual([row["id"] for row in self.feed()["items"]], [single, ONE, TWO, str(UUID(int=18))])
        self.assertEqual(self.feed()["items"][0]["type"], "Single")
        self.assertEqual(self.feed(limit=1, offset=2)["items"][0]["date"], "2026-11")
        self.clock.return_value += 86400
        self.assertEqual(self.feed()["items"][0]["id"], THREE)
        self.assertEqual(self.feed()["total"], 4)

    def test_upgrade_backfills_singles_once_and_only_alerts_for_new_releases(self):
        self.follow()
        with patch.object(worker.musicbrainz, "get", return_value=page(group())):
            worker.refresh_one()
        with db() as connection:
            connection.execute("PRAGMA user_version = 0")
            connection.execute("ALTER TABLE followed_artists_catalog DROP COLUMN scanned_types")
        init_db()
        self.assertEqual(self.feed()["pendingArtists"], 1)
        self.assertEqual(self.feed()["items"][0]["id"], ONE)
        old_single = group(TWO, "2026-12-10", "Single")
        with patch.object(worker.notifications, "queue_followed_releases") as notify:
            with patch.object(worker.musicbrainz, "get", return_value=page(group(), old_single)):
                self.assertTrue(worker.refresh_one())
            self.assertEqual(self.feed()["pendingArtists"], 0)
            self.assertEqual(self.feed()["items"][0]["id"], TWO)
            notify.assert_not_called()
            init_db()
            self.assertFalse(worker.refresh_one())
            self.clock.return_value += 86400
            new_single = group(THREE, "2026-12-12", "Single")
            with patch.object(worker.musicbrainz, "get", return_value=page(group(), old_single, new_single)):
                self.assertTrue(worker.refresh_one())
            notify.assert_called_once()
            self.assertEqual([item["id"] for item in notify.call_args.args[3]], [THREE])

    def test_failed_or_changing_pagination_keeps_last_success_then_recovers(self):
        self.follow()
        with patch.object(worker.musicbrainz, "get", return_value=page(group())):
            worker.refresh_one()
        self.clock.return_value += worker.CHECK_INTERVAL
        with patch.object(worker.musicbrainz, "get", side_effect=[
            page(group(TWO), count=2), page(group(THREE), count=3, offset=1),
        ]):
            worker.refresh_one()
            self.assertFalse(worker.refresh_one())
        self.assertEqual(self.feed()["retryingArtists"], 1)
        self.assertEqual([item["id"] for item in self.feed()["items"]], [ONE])
        self.clock.return_value += worker.RETRY_INTERVAL
        with patch.object(worker.musicbrainz, "get", side_effect=requests.Timeout()):
            worker.refresh_one()
        self.clock.return_value += worker.RETRY_INTERVAL
        self.assertFalse(worker.refresh_one())
        self.clock.return_value += worker.RETRY_INTERVAL
        with patch.object(worker.musicbrainz, "get", return_value=page(group(TWO))):
            worker.refresh_one()
        self.assertEqual(self.feed()["retryingArtists"], 0)
        self.assertEqual([item["id"] for item in self.feed()["items"]], [TWO])

    def test_expired_and_orphaned_workers_cannot_replace_a_new_lease(self):
        self.follow()
        _, token = worker._claim(NOW)
        self.assertIsNone(worker._claim(NOW))
        _, successor = worker._claim(NOW + worker.LEASE_SECONDS)
        worker._commit_snapshot(ARTIST, token, [], NOW)
        self.assertEqual(self.feed()["pendingArtists"], 1)
        follows.unfollow_artist(self.users[0], ARTIST)
        self.follow()
        worker._commit_snapshot(ARTIST, successor, [], NOW)
        self.assertEqual(self.feed()["pendingArtists"], 1)
        self.assertIsNotNone(worker._claim(NOW))

    def test_full_scan_collaboration_dedup_and_pagination(self):
        self.follow()
        self.follow(OTHER_ARTIST, name="Partner")
        collaboration = {**group(), "artist-credit": [
            {"name": "Artist", "joinphrase": " & "}, {"name": "Partner"},
        ]}
        with patch.object(worker.musicbrainz, "get", side_effect=[
            page(collaboration, count=2), page(group(TWO), count=2, offset=1), page(collaboration),
        ]) as provider:
            worker.refresh_one()
            worker.refresh_one()
        self.assertEqual(provider.call_args_list[1].kwargs["offset"], 1)
        self.assertTrue(all(call.kwargs["priority"] == "background" for call in provider.call_args_list))
        self.assertEqual(self.feed(limit=1)["total"], 2)
        self.assertEqual(self.feed(limit=1)["items"][0]["artist"], "Artist & Partner")
        self.assertEqual(self.feed(limit=1, offset=1)["items"][0]["id"], TWO)
        self.assertEqual(self.feed(limit=1, offset=2)["items"], [])

    def test_alerts_skip_initial_snapshot_back_catalog_and_previously_available_rows(self):
        self.follow()
        day = "2026-12-12"
        upcoming = group(THREE, day)
        recent = group(TWO, "2026-12-10", kind="EP")
        late_old = group(str(UUID(int=31)), "2026-10-20")
        with patch.object(worker.notifications, "queue_followed_releases") as notify:
            with patch.object(worker.musicbrainz, "get", return_value=page(group(), upcoming)):
                worker.refresh_one()
            notify.assert_not_called()
            self.clock.return_value += 86400
            with patch.object(worker.musicbrainz, "get", return_value=page(group(), upcoming, recent, late_old)):
                worker.refresh_one()
                self.assertEqual({row["id"] for row in notify.call_args.args[3]}, {THREE, TWO})
                self.clock.return_value += worker.CHECK_INTERVAL
                worker.refresh_one()
            notify.assert_called_once()

    def test_returning_after_an_outage_does_not_alert_on_weeks_old_planned_release(self):
        self.follow()
        with patch.object(worker.notifications, "queue_followed_releases") as notify, patch.object(
            worker.musicbrainz, "get", return_value=page(group(THREE, "2026-12-12")),
        ):
            worker.refresh_one()
            self.clock.return_value += 16 * 86400
            worker.refresh_one()
            self.assertEqual(self.feed()["total"], 1)
            notify.assert_not_called()
