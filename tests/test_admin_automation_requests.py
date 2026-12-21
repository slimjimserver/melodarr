"""Admin history includes machine-origin audits without inventing an account."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch

from backend import storage
from tests.helpers import DatabaseTestCase


class AdminAutomationRequestTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.csrf = self.register()
        with storage.db() as connection:
            self.user_id = connection.execute("SELECT id FROM users").fetchone()[0]
        self.plex = self.enterContext(patch(
            "backend.routes.admin._profile_plex_index",
            return_value={"artistsByMbid": {}, "releaseGroupsByMbid": {}},
        ))
        self.enterContext(patch("backend.routes.account._profile_plex_index", return_value={}))
        self.enterContext(patch("backend.routes.account._cached_release_group_metadata", return_value={}))
        self.library = self.enterContext(patch(
            "backend.services.lidarr.cached_library_availability", return_value={},
        ))
        self.downloads = self.enterContext(patch(
            "backend.services.lidarr.cached_download_availability", return_value={},
        ))
        self.enterContext(patch(
            "requests.sessions.Session.request", side_effect=AssertionError("Live provider call"),
        ))

    def automation_history(self, mbid="automation-group", *, created_at=300):
        storage.record_request(
            None, "release-group", mbid, "Automation Album",
            artist_name="Machine Artist", release_type="Album", release_date="2026-10-02",
        )
        with storage.db() as connection:
            connection.execute(
                "UPDATE automation_request_history SET created_at = ? WHERE mbid = ?",
                (created_at, mbid),
            )
            return connection.execute(
                "SELECT id FROM automation_request_history WHERE mbid = ?", (mbid,),
            ).fetchone()[0]

    def user_history(self, mbid="user-group", *, created_at=100):
        with storage.db() as connection:
            cursor = connection.execute(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, artist_name, release_type, release_date, created_at) "
                "VALUES (?, 'release-group', ?, 'User Album', 'User Artist', 'Album', '2026', ?)",
                (self.user_id, mbid, created_at),
            )
            return cursor.lastrowid

    def test_existing_automation_audit_is_visible_without_user_or_new_writes(self):
        audit_id = self.automation_history()
        with storage.db() as connection:
            before = dict(connection.execute("SELECT * FROM automation_request_history").fetchone())

        response = self.client.get("/api/admin/requests")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["pagination"]["total"], 1)
        item = payload["requests"][0]
        self.assertEqual(item["id"], f"automation:{audit_id}")
        self.assertEqual(item["source"], "automation")
        self.assertEqual(item["requester"], {
            "id": None, "username": "Automation API", "userType": "automation",
        })
        self.assertEqual(item["artist_name"], "Machine Artist")
        self.assertEqual(item["release_type"], "Album")
        self.assertEqual(item["created_at"], 300)
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM request_history").fetchone()[0], 0)
            self.assertEqual(dict(connection.execute("SELECT * FROM automation_request_history").fetchone()), before)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM recording_acquisitions").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM pending_lidarr_searches").fetchone()[0], 0)

    def test_mixed_origins_keep_unique_ids_and_stable_ties(self):
        with storage.db() as connection:
            connection.execute(
                "INSERT INTO request_history (id, user_id, kind, mbid, name, created_at) "
                "VALUES (10000, ?, 'artist', 'same-artist', 'Same Artist', 100)",
                (self.user_id,),
            )
            connection.execute(
                "INSERT INTO automation_request_history "
                "(id, source, kind, mbid, name, created_at) "
                "VALUES (10000, 'automation', 'artist', 'same-artist', 'Same Artist', 100)",
            )
        first = self.client.get("/api/admin/requests").get_json()
        second = self.client.get("/api/admin/requests").get_json()
        self.assertEqual(first, second)
        self.assertEqual(first["pagination"]["total"], 2)
        self.assertEqual([item["id"] for item in first["requests"]], [10000, "automation:10000"])
        self.assertEqual([item["source"] for item in first["requests"]], ["user", "automation"])
        self.assertEqual(first["requests"][0]["requester"]["id"], self.user_id)
        self.assertIsNone(first["requests"][1]["requester"]["id"])

    def test_combined_pagination_orders_both_sources_before_slicing(self):
        with storage.db() as connection:
            connection.executemany(
                "INSERT INTO request_history (user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'artist', ?, ?, ?)",
                [(self.user_id, f"user-{i}", f"User {i}", i * 2) for i in range(100)],
            )
            connection.executemany(
                "INSERT INTO automation_request_history (source, kind, mbid, name, created_at) "
                "VALUES ('automation', 'artist', ?, ?, ?)",
                [(f"automation-{i}", f"Automation {i}", i * 2 + 1) for i in range(101)],
            )
        pages = [self.client.get(f"/api/admin/requests?page={page}").get_json() for page in (1, 2, 3)]
        self.assertEqual([len(page["requests"]) for page in pages], [100, 100, 1])
        self.assertTrue(all(page["pagination"]["total"] == 201 for page in pages))
        self.assertTrue(all(page["pagination"]["totalPages"] == 3 for page in pages))
        rows = [item for page in pages for item in page["requests"]]
        self.assertEqual([item["created_at"] for item in rows], sorted([i * 2 for i in range(100)] + [i * 2 + 1 for i in range(101)], reverse=True))
        self.assertEqual(len({item["id"] for item in rows}), 201)
        self.assertEqual(sum(item["source"] == "automation" for item in rows), 101)
        self.assertEqual(self.client.get("/api/admin/requests?page=4").get_json()["requests"], [])

    def test_global_search_and_type_filter_paginate_matches_from_both_sources(self):
        self.automation_history(created_at=0)
        self.user_history(created_at=1)
        with storage.db() as connection:
            connection.executemany(
                "INSERT INTO request_history (user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'artist', ?, ?, ?)",
                [
                    (self.user_id, f"artist-{i}", "Album Artist" if i < 99 else "Other", i + 2)
                    for i in range(505)
                ],
            )

        def history(**args):
            response = self.client.get("/api/admin/requests", query_string=args)
            self.assertEqual(response.status_code, 200)
            return response.get_json()

        first = history(q="  ALBUM  ")
        self.assertEqual(first["pagination"], {
            "page": 1, "pageSize": 100, "total": 101, "totalPages": 2,
        })
        self.assertEqual(len(first["requests"]), 100)
        self.assertEqual(first["requests"][-1]["mbid"], "user-group")
        second = history(q="album", kind="all", page=2)
        self.assertEqual(second["pagination"]["total"], 101)
        self.assertEqual([row["mbid"] for row in second["requests"]], ["automation-group"])
        beyond = history(q="album", page=3)
        self.assertEqual(beyond["pagination"]["total"], 101)
        self.assertEqual(beyond["requests"], [])
        releases = history(q="album", kind="release-group")
        self.assertEqual(releases["pagination"]["total"], 2)
        self.assertEqual([row["source"] for row in releases["requests"]], ["user", "automation"])
        self.assertEqual(history(q="album", kind="artist")["pagination"]["total"], 99)
        self.assertEqual(history(kind="artist", page=6)["pagination"]["total"], 505)
        self.assertEqual(history(q="   ", kind="release-group"), releases)
        automation = history(q="automation api")
        self.assertEqual([row["mbid"] for row in automation["requests"]], ["automation-group"])
        empty = history(q="automation api", kind="artist")
        self.assertEqual(empty["requests"], [])
        self.assertEqual(empty["pagination"]["total"], 0)
        self.assertEqual(empty["pagination"]["totalPages"], 0)

    def test_search_uses_displayed_metadata_and_requester_with_literal_punctuation(self):
        self.automation_history()
        self.user_history()
        with storage.db() as connection:
            connection.execute(
                "UPDATE users SET plex_id='hidden-id', plex_username='Léa', "
                "plex_email='lea@example.test', plex_avatar='hidden-avatar' WHERE id=?",
                (self.user_id,),
            )
            connection.execute("UPDATE request_history SET name='Café 100%_Live'")
        for query in ("lea", "test-user", "LEA@EXAMPLE.TEST", "cafe", "%_", "user artist album 2026"):
            with self.subTest(query=query):
                data = self.client.get("/api/admin/requests", query_string={"q": query}).get_json()
                self.assertEqual([row["mbid"] for row in data["requests"]], ["user-group"])
        for query in ("hidden-id", "hidden-avatar", "100__Live", "100% Live"):
            with self.subTest(query=query):
                data = self.client.get("/api/admin/requests", query_string={"q": query}).get_json()
                self.assertEqual(data["requests"], [])
        data = self.client.get("/api/admin/requests", query_string={"q": "2026-10"}).get_json()
        self.assertEqual([row["mbid"] for row in data["requests"]], ["automation-group"])

    def test_legacy_search_batches_local_metadata_and_enriches_only_matching_page(self):
        with storage.db() as connection:
            connection.executemany(
                "INSERT INTO request_history (user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'release-group', ?, 'Legacy', ?)",
                [(self.user_id, f"group-{i}", i) for i in range(110)],
            )
        self.plex.return_value = {"releaseGroupsByMbid": {
            "group-2": [{"artistName": "Plex Artist", "releaseType": "EP", "year": 2019}],
        }}
        with (
            patch("backend.routes.account.local_release_group_metadata_batch", return_value={
                "group-1": {"artist_name": "Cached Artist", "release_type": "EP", "release_date": "2023"},
            }) as metadata,
            patch("backend.routes.account.anime_theme_links.links_for_release_groups", return_value={}) as links,
            patch("backend.request_progress._pending_jobs", return_value={}) as pending,
        ):
            payload = self.client.get("/api/admin/requests", query_string={"q": "artist ep"}).get_json()
        self.assertEqual([row["artist_name"] for row in payload["requests"]], ["Plex Artist", "Cached Artist"])
        self.assertEqual(payload["pagination"]["total"], 2)
        metadata.assert_called_once_with({f"group-{i}" for i in range(110)}, allow_expired=False)
        links.assert_called_once_with({"group-2", "group-1"})
        pending.assert_called_once_with(["group-2", "group-1"])

    def test_status_precedes_pagination_and_combines_with_kind_and_search_for_both_sources(self):
        self.automation_history(created_at=0)
        self.user_history(created_at=1)
        with storage.db() as connection:
            connection.executemany(
                "INSERT INTO request_history (user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'artist', ?, 'Artist', ?)",
                [(self.user_id, f"artist-{i}", i + 2) for i in range(201)],
            )
        self.plex.return_value = {
            "configured": True,
            "artistsByMbid": {f"artist-{i}": {"url": "artist"} for i in range(100)},
            "releaseGroupsByMbid": {"automation-group": [{"url": "https://app.plex.tv/album"}]},
        }
        self.library.return_value = {"user-group": {"fullyAvailable": True}}

        def history(**params):
            response = self.client.get("/api/admin/requests", query_string=params)
            self.assertEqual(response.status_code, 200)
            result = response.get_json()
            for row in result["requests"]:
                self.assertEqual(row["progress"]["stage"] == "available", params["status"] == "available")
            return result

        first = history(status="available")
        self.assertEqual(first["pagination"], {"page": 1, "pageSize": 100, "total": 101, "totalPages": 2})
        self.assertEqual(len(first["requests"]), 100)
        second = history(status="available", page=2)
        self.assertEqual([row["source"] for row in second["requests"]], ["automation"])
        self.assertEqual(history(status="requested")["pagination"]["total"], 102)
        pending = history(status="requested", kind="release-group", q="album")
        self.assertEqual([row["progress"]["stage"] for row in pending["requests"]], ["plex"])
        ready = history(status="available", kind="release-group", q="automation api")
        self.assertEqual(ready["requests"], second["requests"])
        self.assertEqual(history(status="requested", kind="artist", q="automation api")["requests"], [])

    def test_status_uses_one_local_lidarr_snapshot_without_plex(self):
        self.user_history()
        self.automation_history()
        self.library.return_value = {
            "user-group": {"fullyAvailable": True},
            "automation-group": {"fullyAvailable": False, "trackFileCount": 1},
        }
        result = self.client.get("/api/admin/requests?status=available").get_json()
        self.assertEqual([row["mbid"] for row in result["requests"]], ["user-group"])
        self.assertEqual(result["requests"][0]["progress"]["stage"], "available")
        self.library.assert_called_once()
        self.downloads.assert_called_once()

    def test_invalid_global_filters_are_rejected_before_loading_the_library(self):
        for params in ({"q": "x" * 501}, {"kind": "album"}, {"kind": ""}, {"status": "queued"}, {"status": ""}):
            with self.subTest(params=params):
                response = self.client.get("/api/admin/requests", query_string=params)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())
        self.plex.assert_not_called()

    def test_automation_uses_shared_safe_lifecycle_and_plex_badges(self):
        self.automation_history()
        self.downloads.return_value = {
            "automation-group": {
                "progress": 70, "status": "downloading", "downloadClient": "private-client",
            },
        }
        item = self.client.get("/api/admin/requests").get_json()["requests"][0]
        self.assertEqual(item["requestStatus"], "downloading")
        self.assertEqual(item["downloadStatus"], {"progress": 70, "status": "downloading"})
        self.assertNotIn("private-client", str(item))
        self.downloads.return_value = {}
        self.library.return_value = {"automation-group": {"fullyAvailable": True}}
        self.plex.return_value = {"releaseGroupsByMbid": {
            "automation-group": [{"url": "https://app.plex.tv/album", "plexampUrl": "https://listen.plex.tv/album"}],
        }}
        item = self.client.get("/api/admin/requests").get_json()["requests"][0]
        self.assertEqual(item["requestStatus"], "available")
        self.assertTrue(item["availableInPlex"])
        self.assertEqual(item["plexUrl"], "https://app.plex.tv/album")
        self.assertEqual(item["plexampUrl"], "https://listen.plex.tv/album")

    def test_automation_stays_out_of_personal_history_and_user_counts(self):
        self.user_history()
        self.automation_history()
        profile = self.client.get("/api/account/profile").get_json()
        self.assertEqual([item["mbid"] for item in profile["requests"]["release-group"]], ["user-group"])
        users = self.client.get("/api/admin/users").get_json()["users"]
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["requestCount"], 1)
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM request_history").fetchone()[0], 1)

    def test_automation_audit_remains_admin_only(self):
        self.automation_history()
        self.app.config["AUTOMATION_API_KEY"] = "isolated-admin-access-test-key"
        machine = self.app.test_client()
        self.assertEqual(machine.get("/api/admin/requests").status_code, 401)
        self.assertEqual(machine.get("/api/admin/requests", headers={
            "X-Api-Key": "isolated-admin-access-test-key",
        }).status_code, 401)
        with storage.db() as connection:
            connection.execute("UPDATE users SET role = 'user' WHERE id = ?", (self.user_id,))
        self.assertEqual(self.client.get("/api/admin/requests").status_code, 403)
