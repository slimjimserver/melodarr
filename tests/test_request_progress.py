"""Request stages must reflect local evidence and respect account boundaries."""

from unittest.mock import patch

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend import request_progress, storage
from backend.services import lidarr
from tests.helpers import DatabaseTestCase


def album(mbid="group"):
    return {"kind": "release-group", "mbid": mbid}


class RequestProgressTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.register()
        with storage.db() as connection:
            self.listener = connection.execute(
                "INSERT INTO users (username, password_hash, role, created_at) VALUES ('listener','secret','user',0)"
            ).lastrowid
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Live API call")))
        self.albums = self.enterContext(patch.object(lidarr, "cached_library_availability", return_value={}))
        self.downloads = self.enterContext(patch.object(lidarr, "cached_download_availability", return_value={}))
        self.artists = self.enterContext(patch.object(lidarr, "cached_artist_availability", return_value={}))

    def test_page_reads_one_batch_and_skips_unproven_past_stages(self):
        rows = [album("release-" + str(i)) for i in range(100)]
        self.albums.return_value = {"release-1": {"fullyAvailable": True}, "release-2": {"trackFileCount": 1}}
        self.downloads.return_value = {"release-3": {"progress": 62, "path": "/hidden"}}
        with patch.object(request_progress, "db", wraps=storage.db) as db:
            request_progress.apply_request_progress(rows, {
                "configured": True, "releaseGroupsByMbid": {"release-0": [{"url": "/"}]},
            })
        db.assert_called_once()
        self.albums.assert_called_once()
        self.downloads.assert_called_once()
        self.artists.assert_not_called()
        self.assertEqual(rows[0]["progress"]["steps"], ["requested", "available"])
        self.assertEqual(rows[1]["progress"]["stage"], "plex")
        self.assertEqual(rows[1]["requestStatus"], "available")
        self.assertEqual(rows[1]["progress"]["steps"], ["requested", "lidarr", "plex", "available"])
        self.assertIn("some tracks", rows[2]["progress"]["detail"])
        self.assertEqual(rows[3]["progress"]["stage"], "downloading")
        self.assertEqual(rows[3]["downloadStatus"], {"progress": 62})
        self.assertNotIn("searching", rows[3]["progress"]["steps"])
        self.assertEqual(rows[4]["progress"]["steps"], [
            "requested", "lidarr", "searching", "downloading", "plex", "available",
        ])
        self.assertTrue(all("diagnostics" not in item["progress"] for item in rows))

    def test_album_jobs_distinguish_search_and_retry_without_exposing_provider_details(self):
        storage.enqueue_lidarr_search(self.listener, "group", 1, 2, "Waiting album")
        with storage.db() as connection:
            connection.execute("UPDATE pending_lidarr_searches SET search_command_id=543210")
        item = album("GROUP")
        request_progress.apply_request_progress([item], {})
        self.assertEqual(item["requestStatus"], "queued")
        self.assertEqual(item["progress"]["stage"], "searching")
        with storage.db() as connection:
            connection.execute("""
                UPDATE pending_lidarr_searches SET search_command_id=NULL, refresh_command_id=123456,
                attempts=3, last_error='https://private.example/api?key=secret', next_attempt_at=1900000000
            """)
        listener = self.app.test_client()
        with listener.session_transaction() as session:
            session.update(user_id=self.listener, csrf_token="token")
        response = listener.get("/api/account/profile?status=all")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        public = response.get_json()["requests"]["release-group"][0]["progress"]
        self.assertEqual(public["stage"], "lidarr")
        self.assertIn("retry automatically", public["detail"])
        self.assertNotIn("diagnostics", public)
        self.assertEqual(listener.get("/api/admin/requests").status_code, 403)

        admin_response = self.client.get("/api/admin/requests")
        self.assertTrue(admin_response.cache_control.no_store)
        admin = admin_response.get_json()["requests"][0]["progress"]
        profile = self.client.get("/api/account/profile?username=listener&status=all").get_json()
        self.assertEqual(profile["requests"]["release-group"][0]["progress"], admin)
        info = admin["diagnostics"]
        self.assertEqual((info["command"], info["attempts"], info["retryAt"]), ("Album refresh", 3, 1900000000))
        for secret in ("private.example", "secret", "123456", "543210"):
            self.assertNotIn(secret, str(admin))
            self.assertNotIn(secret, str(public))

    def test_artist_history_does_not_claim_an_album_download(self):
        self.artists.return_value = {"tracked": {"monitored": True}, "paused": {"monitored": False}}
        rows = [{"kind": "artist", "mbid": identifier} for identifier in ("tracked", "paused", "ready", "unknown")]
        request_progress.apply_request_progress(rows, {"configured": True, "artistsByMbid": {"ready": {"url": "/"}}})
        self.assertEqual([item["progress"]["stage"] for item in rows], ["lidarr", "lidarr", "available", "requested"])
        self.assertEqual(rows[0]["progress"]["steps"], ["requested", "lidarr", "available"])
        self.assertIn("not monitoring", rows[1]["progress"]["detail"])
        self.artists.assert_called_once()
        self.albums.assert_not_called()
        self.downloads.assert_not_called()

    def test_complete_import_without_plex_is_available_and_queue_problems_have_explanations(self):
        self.albums.return_value = {"done": {"fullyAvailable": True, "trackFileCount": 10, "totalTrackCount": 10}}
        self.downloads.return_value = {
            "done": {"progress": 3}, "paused": {"status": "paused"},
            "warning": {"trackedDownloadStatus": "Warning"}, "importing": {"progress": 100},
        }
        rows = [album(key) for key in ("done", "paused", "warning", "importing")]
        request_progress.apply_request_progress(rows, {}, admin=True)
        self.assertEqual(rows[0]["progress"]["stage"], "available")
        self.assertEqual(rows[0]["progress"]["diagnostics"]["tracks"], "10 of 10 imported")
        self.assertTrue(all("plex" not in row["progress"]["steps"] for row in rows))
        for row, reason in zip(rows[1:], ("paused", "problem", "confirm the import")):
            self.assertIn(reason, row["progress"]["detail"])
