"""Deletion affects selected Melodarr history events only."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch

from backend import discover_home, storage
from tests.helpers import DatabaseTestCase


class DeleteRequestTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.admin_headers = {"X-CSRF-Token": self.register()}
        with storage.db() as connection:
            self.admin = connection.execute("SELECT id FROM users").fetchone()[0]
            self.listener = connection.execute(
                "INSERT INTO users (username, password_hash, role, created_at) "
                "VALUES ('listener', 'unused', 'user', 0)"
            ).lastrowid
        self.user = self.app.test_client()
        with self.user.session_transaction() as session:
            session.update(user_id=self.listener, csrf_token="listener-csrf")
        self.headers = {"X-CSRF-Token": "listener-csrf"}
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Live request")))
        self.enterContext(patch("backend.services.lidarr.cached_library_availability", return_value={}))
        self.enterContext(patch("backend.services.lidarr.cached_download_availability", return_value={}))
        self.wake = self.enterContext(patch("backend.storage._wake_recommendations"))
        storage.enqueue_lidarr_search(self.listener, "single", 1, 2, "Slow Burn", release_type="Single")
        storage.enqueue_lidarr_search(self.admin, "single", 1, 2, "Slow Burn", release_type="Single")
        storage.record_request(None, "release-group", "single", "Slow Burn")
        self.own = storage.get_request_history(self.listener)[0]["id"]
        self.other = storage.get_request_history(self.admin)[0]["id"]
        with storage.db() as connection:
            # User and automation IDs occupy distinct namespaces.
            connection.execute("UPDATE automation_request_history SET id=?", (self.own,))
        self.machine = f"automation:{self.own}"
        self.wake.reset_mock()

    def bulk(self, ids):
        return self.client.post("/api/admin/requests/delete", json={"ids": ids}, headers=self.admin_headers)

    def test_owner_clears_pending_search_and_cached_picks_without_touching_shared_work(self):
        for user in (self.listener, self.admin):
            storage.save_recommendation_cache(user, {"saved": True})
        self.assertEqual(len(discover_home.home(self.listener)["pending"]), 1)
        before = storage.pending_lidarr_search("single")
        response = self.user.delete(f"/api/requests/{self.own}", headers=self.headers)
        self.assertEqual(response.get_json(), {"deleted": 1})
        self.assertEqual(discover_home.home(self.listener)["pending"], [])
        self.assertEqual(storage.count_request_history(self.listener, query="Slow Burn"), 0)
        self.assertEqual(len(discover_home.home(self.admin)["pending"]), 1)
        self.assertEqual(storage.pending_lidarr_search("single"), before)
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM automation_request_history").fetchone()[0], 1)
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM request_history_search_entities WHERE request_id=?", (self.own,),
            ).fetchone()[0], 0)
        self.assertIsNone(storage.get_recommendation_cache(self.listener))
        self.assertIsNotNone(storage.get_recommendation_cache(self.admin))
        with storage.db() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM recommendation_preferences").fetchone())
        self.assertEqual(self.user.delete(f"/api/requests/{self.own}", headers=self.headers).status_code, 404)
        self.wake.assert_called_once()

    def test_album_availability_returns_only_the_viewers_latest_request_id(self):
        url = "/api/music/release-group/single/availability"
        self.assertEqual(self.app.test_client().get(url).status_code, 401)
        storage.record_request(self.listener, "artist", "single", "Not an album")
        storage.record_request(self.listener, "release-group", "different", "Another album")
        initial = self.user.get(url)
        self.assertEqual(initial.headers["Cache-Control"], "no-store")
        self.assertEqual(initial.get_json()["ownRequestId"], self.own)
        self.assertEqual(self.client.get(url).get_json()["ownRequestId"], self.other)
        storage.record_request(self.listener, "release-group", "SINGLE", "Slow Burn")
        latest = storage.get_request_history(self.listener)[0]["id"]
        self.assertEqual(self.user.get(url).get_json()["ownRequestId"], latest)
        self.user.delete(f"/api/requests/{latest}", headers=self.headers)
        self.assertEqual(self.user.get(url).get_json()["ownRequestId"], self.own)
        self.user.delete(f"/api/requests/{self.own}", headers=self.headers)
        self.assertIsNone(self.user.get(url).get_json()["ownRequestId"])
        self.assertEqual(self.client.get(url).get_json()["ownRequestId"], self.other)
        self.assertEqual(storage.count_request_history(self.listener), 2)
        self.assertIsNotNone(storage.pending_lidarr_search("single"))

    def test_regular_user_cannot_target_another_account_or_use_admin_batch(self):
        path = f"/api/requests/{self.other}?username=test-user"
        self.assertEqual(self.user.delete(path, headers=self.headers, json={"role": "admin"}).status_code, 404)
        response = self.user.post("/api/admin/requests/delete", json={"ids": [self.own]}, headers=self.headers)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(storage.count_request_history(self.admin), 1)
        self.assertEqual(storage.count_request_history(self.listener), 1)
        self.wake.assert_not_called()

    def test_session_and_csrf_required(self):
        path = f"/api/requests/{self.own}"
        self.assertEqual(self.app.test_client().delete(path).status_code, 401)
        self.assertEqual(self.user.delete(path).status_code, 403)
        self.assertEqual(self.client.post("/api/admin/requests/delete", json={"ids": [self.own]}).status_code, 403)
        self.assertEqual(storage.count_request_history(self.listener), 1)

    def test_admin_single_deletes_one_event_even_when_the_title_was_requested_twice(self):
        storage.record_request(self.listener, "release-group", "single", "Slow Burn")
        response = self.client.delete(f"/api/requests/{self.own}", headers=self.admin_headers)
        self.assertEqual(response.status_code, 200)
        remaining = storage.get_request_history(self.listener)
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(remaining[0]["id"], self.own)

    def test_admin_mixed_selection_deletes_only_selected_ids(self):
        storage.record_request(self.listener, "artist", "artist", "Artist")
        artist = storage.get_request_history(self.listener)[0]["id"]
        self.wake.reset_mock()
        response = self.bulk([self.machine, self.other, artist])
        self.assertEqual(response.get_json(), {"deleted": 3})
        self.assertEqual(storage.count_request_history(self.admin), 0)
        self.assertEqual([row["id"] for row in storage.get_request_history(self.listener)], [self.own])
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM automation_request_history").fetchone()[0], 0)
        self.wake.assert_called_once()

    def test_stale_or_malformed_batches_delete_nothing(self):
        for ids in ([], None, True, [1.1], [True], ["1"], [0], [2**63], [{}], [self.own] * 2,
                    ["automation:0"], ["automation:01"], ["automation:9999999999999999999"], list(range(1, 102))):
            with self.subTest(ids=ids):
                self.assertEqual(self.bulk(ids).status_code, 400)
        self.assertEqual(self.bulk([self.own, "automation:999999999"]).status_code, 409)
        self.assertEqual(self.bulk([self.machine, 999999999]).status_code, 409)
        self.assertEqual(storage.count_request_history(self.listener), 1)
        self.assertEqual(self.bulk([self.machine]).get_json(), {"deleted": 1})
        self.wake.assert_not_called()
