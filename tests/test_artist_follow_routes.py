"""Browser API coverage for personal follows and household library actions."""

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import UUID

import requests

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend.routes import artist_follows as routes
from backend.services import musicbrainz
from backend.storage import db
from tests.helpers import DatabaseTestCase

ARTIST = "ddc4bf83-cb61-4b4a-8c2e-6b4064815d97"
FOLLOWING = "/api/me/followed-artists"
FOLLOW = f"{FOLLOWING}/{ARTIST}"
FEED = "/api/me/new-releases"
AVAILABILITY = "/api/music/release-groups/availability"


class ArtistFollowRouteTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = {"X-CSRF-Token": self.register()}
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP call")))
        self.artist = self.enterContext(patch.object(musicbrainz, "cached_artist_metadata",
                                                     return_value={"id": ARTIST, "name": "Catalog Artist"}))

    def follow(self):
        response = self.client.put(FOLLOW, headers=self.headers, json={"name": "Client-provided name"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"following": True})

    def test_browser_session_and_csrf_are_required(self):
        anonymous = self.app.test_client()
        api_key = {"X-Api-Key": self.app.config["AUTOMATION_API_KEY"]}
        for path in (FOLLOWING, FOLLOW, FEED):
            self.assertEqual(anonymous.get(path, headers=api_key).status_code, 401)
        for method in ("PUT", "DELETE"):
            self.assertEqual(anonymous.open(FOLLOW, method=method, json={}, headers=api_key).status_code, 401)
            self.assertEqual(self.client.open(FOLLOW, method=method, json={}).status_code, 403)
        self.artist.assert_not_called()

    def test_validation_and_provider_outages_do_not_create_follows(self):
        for path, body in ((f"{FOLLOWING}/invalid", {}), (FOLLOW, []),
                           (f"{FOLLOWING}/{musicbrainz.VARIOUS_ARTISTS_ID}", {})):
            self.assertEqual(self.client.put(path, json=body, headers=self.headers).status_code, 400)
        self.artist.return_value = None
        with patch.object(musicbrainz, "get", side_effect=requests.Timeout):
            self.assertEqual(self.client.put(FOLLOW, headers=self.headers, json={}).status_code, 502)
        with patch.object(musicbrainz, "get", return_value={"id": str(UUID(int=1)), "name": "Other"}):
            self.assertEqual(self.client.put(FOLLOW, headers=self.headers, json={}).status_code, 404)
        self.assertEqual(self.client.get(FOLLOWING).get_json()["total"], 0)

    def test_repeated_writes_use_session_identity_and_verified_artist_name(self):
        self.follow()
        self.follow()
        self.artist.assert_called_once_with(ARTIST)
        response = self.client.get(FOLLOWING)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual([(r["name"], r["status"]) for r in response.get_json()["items"]],
                         [("Catalog Artist", "pending")])
        with db() as connection:
            other_id = connection.execute(
                "INSERT INTO users(username, password_hash, role, created_at) VALUES('listener','x','user',0)"
            ).lastrowid
        other = self.app.test_client()
        with other.session_transaction() as session:
            session.update(user_id=other_id, csrf_token="listener-token")
        self.assertEqual(other.get(FEED).get_json()["followedCount"], 0)
        self.assertEqual(other.get(FOLLOWING).get_json()["items"], [])
        self.assertFalse(other.get(FOLLOW).get_json()["following"])
        self.assertFalse(other.delete(FOLLOW, headers={"X-CSRF-Token": "listener-token"}).get_json()["following"])
        self.assertTrue(self.client.get(FOLLOW).get_json()["following"])
        self.artist.side_effect = AssertionError("A second follow should reuse the verified catalog")
        self.assertTrue(other.put(FOLLOW, headers={"X-CSRF-Token": "listener-token"}, json={}).get_json()["following"])
        for _ in range(2):
            self.assertFalse(self.client.delete(FOLLOW, headers=self.headers).get_json()["following"])
        self.assertTrue(other.get(FOLLOW).get_json()["following"])

    def test_feed_joins_live_states_and_sanitized_actions_on_each_page(self):
        self.follow()
        ids = [str(UUID(int=i + 10)) for i in range(7)]
        plex_id, downloaded, queued, partial, pending, requested, missing = ids
        day = datetime.now(timezone.utc).date().isoformat()
        with db() as connection:
            connection.execute("UPDATE followed_artists_catalog SET last_checked_at=1,failures=1 WHERE mbid=?", (ARTIST,))
            connection.executemany("""
                INSERT INTO followed_artist_releases
                    (artist_mbid,release_mbid,title,release_type,release_date,earliest_date,available_date,artist_credit)
                VALUES (?, ?, 'Test EP', 'EP', ?, ?, ?, 'Catalog Artist')
            """, [(ARTIST, mbid, day, day, day) for mbid in ids])
            connection.execute("""
                INSERT INTO pending_lidarr_searches(mbid,album_id,artist_id,name,next_attempt_at,created_at)
                VALUES (?,1,1,'Queued',0,0)
            """, (pending,))
            connection.execute("""
                INSERT INTO automation_request_history(source,kind,mbid,name,created_at)
                VALUES ('automation','release-group',?,'Previously requested',0)
            """, (requested.upper(),))
            connection.execute("""
                INSERT INTO request_history(user_id,kind,mbid,name,created_at)
                SELECT id,'artist',?,'Catalog Artist',0 FROM users
            """, (ARTIST,))
        url = "https://app.plex.tv/desktop/#!/server/server/details?key=%2Flibrary%2Fmetadata%2F123"
        mobile = "https://listen.plex.tv/album/album-id?source=server&key=%2Flibrary%2Fmetadata%2F123"
        self.enterContext(patch("backend.routes.music._plex_release_group_inventory", return_value={
            plex_id: [{"name": "Digital", "url": url, "plexampUrl": mobile, "accessToken": "fixture-secret"}],
        }))
        self.enterContext(patch.object(routes.lidarr, "cached_library_availability", return_value={
            downloaded: {"fullyAvailable": True},
            partial: {"trackFileCount": 1, "monitored": True},
            missing: {"monitored": True, "trackFileCount": 0, "artistMbid": ARTIST},
        }))
        self.enterContext(patch.object(routes.lidarr, "cached_download_availability", return_value={
            queued: {"progress": 42, "status": "downloading", "downloadClientId": "fixture-secret"},
        }))
        feed = self.client.get(FEED)
        self.assertTrue(feed.cache_control.no_store)
        data = feed.get_json()
        self.assertEqual((data["followedCount"], data["pendingCount"], data["retryingCount"]), (1, 0, 1))
        rows = {item["id"]: item for item in data["items"]}
        self.assertEqual([rows[k]["availability"] for k in ids],
                         ["available", "available", "downloading", "partial", "queued", "requested", "missing"])
        self.assertEqual((rows[plex_id]["plexUrl"], rows[plex_id]["plexampUrl"]), (url, mobile))
        self.assertEqual(rows[queued]["downloadStatus"]["progress"], 42)
        self.assertIsNone(rows[missing]["requestStatus"])
        self.assertNotIn("fixture-secret", feed.get_data(as_text=True))
        with patch.object(routes.artist_follows, "list_new_releases", side_effect=AssertionError("Reloaded the feed")):
            batch = self.client.get(AVAILABILITY, query_string={"followed": "1", "releaseGroup": ids})
        self.assertTrue(batch.cache_control.no_store)
        self.assertNotIn("fixture-secret", batch.get_data(as_text=True))
        updates = batch.get_json()["releaseGroups"]
        self.assertEqual(set(updates), set(ids))
        self.assertTrue(updates[missing]["availableInLidarr"])
        self.assertIsNone(updates[missing]["requestStatus"])
        ordinary = self.client.get(AVAILABILITY, query_string={"releaseGroup": ids}).get_json()["releaseGroups"]
        self.assertIsNone(ordinary[missing]["requestStatus"])
        self.assertEqual(ordinary[requested]["requestStatus"], "requested")
        for mbid, status in updates.items():
            self.assertNotIn("coverArt", status)
            self.assertNotIn("artist", status)
            for field in ("availability", "requestStatus", "downloadStatus", "plexUrl", "plexampUrl"):
                self.assertEqual(status[field], rows[mbid][field])
        paged = self.client.get(f"{FEED}?page=2&limit=4").get_json()
        self.assertEqual([r["id"] for r in paged["items"]], ids[4:])
        self.assertEqual((paged["total"], paged["page"], paged["limit"], paged["hasMore"]), (7, 2, 4, False))
        self.assertTrue(self.client.get(f"{FEED}?limit=4").get_json()["hasMore"])

    def test_followed_status_poll_is_bounded_and_excludes_other_listeners_and_stale_releases(self):
        self.follow()
        ids = [str(UUID(int=i + 100)) for i in range(51)]
        day = datetime.now(timezone.utc).date().isoformat()
        expired = str(UUID(int=200))
        upcoming = str(UUID(int=201))
        dated_releases = [(mbid, day) for mbid in ids]
        dated_releases.extend([(expired, "2000-01-01"), (upcoming, "2999-01-01")])
        with db() as connection:
            connection.executemany("""
                INSERT INTO followed_artist_releases
                    (artist_mbid,release_mbid,title,release_type,release_date,earliest_date,available_date,artist_credit)
                VALUES (?, ?, 'Single', 'Single', ?, ?, ?, 'Artist')
            """, [(ARTIST, mbid, date, date, date) for mbid, date in dated_releases])
            other_id = connection.execute(
                "INSERT INTO users(username, password_hash, role, created_at) VALUES('other','x','user',0)"
            ).lastrowid
        other = self.app.test_client()
        query = {"followed": "1", "releaseGroup": [ids[0], expired, upcoming, ids[0]]}
        self.assertEqual(other.get(AVAILABILITY, query_string=query).status_code, 401)
        with other.session_transaction() as session:
            session.update(user_id=other_id, csrf_token="other")
        with patch.object(routes.lidarr, "cached_library_availability", side_effect=AssertionError("Unscoped read")):
            self.assertEqual(other.get(AVAILABILITY, query_string=query).get_json(), {"releaseGroups": {}})
        with patch.object(routes.lidarr, "cached_download_availability", return_value={
            ids[0]: {"progress": 75, "status": "downloading"},
        }):
            poll = self.client.get(AVAILABILITY, query_string=query).get_json()["releaseGroups"]
            self.assertEqual(list(poll), [ids[0]])
            self.assertEqual(poll[ids[0]]["availability"], "downloading")
        limited = self.client.get(AVAILABILITY, query_string={"followed": "1", "releaseGroup": ids})
        self.assertEqual(set(limited.get_json()["releaseGroups"]), set(ids[:50]))
        self.client.delete(FOLLOW, headers=self.headers)
        self.assertEqual(self.client.get(AVAILABILITY, query_string=query).get_json(), {"releaseGroups": {}})
        ordinary = self.client.get(AVAILABILITY, query_string={"releaseGroup": ids[0]})
        self.assertNotIn("availability", ordinary.get_json()["releaseGroups"][ids[0]])

    def test_list_routes_reject_invalid_pagination(self):
        for path in (FOLLOWING, FEED):
            for query in ("limit=-1", "limit=51", "page=no", "page=0", "page=10000000000000000000"):
                with self.subTest(path=path, query=query):
                    self.assertEqual(self.client.get(f"{path}?{query}").status_code, 400)
