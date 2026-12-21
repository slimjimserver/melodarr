from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import time
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from backend import storage as storage_module
from backend.services import (
    anime_theme_links,
)
from backend.storage import (
    db,
    enqueue_lidarr_search,
    save_service,
)
from tests.helpers import DatabaseTestCase


class AdminUsersTests(DatabaseTestCase):
    def add_user(
        self,
        username,
        *,
        role="user",
        created_at=1_700_000_000,
        plex_id=None,
        plex_username=None,
        plex_email=None,
        plex_avatar=None,
        listenbrainz_username=None,
        lastfm_username=None,
        lastfm_api_key=None,
        password="listener-password",
    ):
        with db() as connection:
            cursor = connection.execute(
                "INSERT INTO users "
                "(username, password_hash, role, plex_id, plex_username, "
                "plex_email, plex_avatar, listenbrainz_username, "
                "lastfm_username, lastfm_api_key, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    username,
                    generate_password_hash(password),
                    role,
                    plex_id,
                    plex_username,
                    plex_email,
                    plex_avatar,
                    listenbrainz_username,
                    lastfm_username,
                    lastfm_api_key,
                    created_at,
                ),
            )
            return cursor.lastrowid

    def test_admin_list_uses_plex_display_name_and_counts_requests(self):
        self.register()
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        user_id = self.add_user(
            "generated-plex-name",
            plex_id="plex-42",
            plex_username="Plex Listener",
            plex_email="plex@example.com",
            plex_avatar="https://plex.example/avatar.jpg",
            listenbrainz_username="listener",
            lastfm_username="last-listener",
            lastfm_api_key="never-return-this",
        )
        with db() as connection:
            connection.executemany(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (user_id, "artist", "artist-1", "Artist One", 10),
                    (
                        user_id,
                        "release-group",
                        "release-1",
                        "Album One",
                        20,
                    ),
                ],
            )

        response = self.client.get("/api/admin/users")

        self.assertEqual(response.status_code, 200)
        users = response.get_json()["users"]
        plex_user = next(user for user in users if user["id"] == user_id)
        self.assertEqual(plex_user["username"], "Plex Listener")
        self.assertEqual(plex_user["localUsername"], "generated-plex-name")
        self.assertEqual(plex_user["requestCount"], 2)
        self.assertEqual(plex_user["userType"], "plex")
        self.assertEqual(plex_user["role"], "user")
        self.assertEqual(plex_user["joinedAt"], 1_700_000_000)
        self.assertEqual(plex_user["plexEmail"], "plex@example.com")
        self.assertTrue(plex_user["lastfmConfigured"])
        self.assertNotIn("lastfmApiKey", plex_user)
        self.assertNotIn("passwordHash", plex_user)
        self.assertNotIn("plexId", plex_user)

    def test_canonical_username_disambiguates_a_plex_display_name_collision(self):
        self.register()
        local_user_id = self.add_user("SharedName")
        plex_user_id = self.add_user(
            "shared-name-2",
            plex_id="plex-shared-name",
            plex_username="SharedName",
        )

        users = self.client.get("/api/admin/users").get_json()["users"]
        plex_user = next(user for user in users if user["id"] == plex_user_id)
        self.assertEqual(plex_user["username"], "SharedName")
        self.assertEqual(plex_user["localUsername"], "shared-name-2")

        canonical = self.client.get(
            "/api/account/profile?username=shared-name-2"
        )
        ambiguous_display_name = self.client.get(
            "/api/account/profile?username=SharedName"
        )

        self.assertEqual(canonical.status_code, 200)
        self.assertEqual(canonical.get_json()["user"]["id"], plex_user_id)
        self.assertEqual(ambiguous_display_name.status_code, 200)
        self.assertEqual(
            ambiguous_display_name.get_json()["user"]["id"],
            local_user_id,
        )

    def test_admin_reads_canonical_target_despite_own_plex_name_collision(self):
        self.register()
        target_id = self.add_user("target-user")
        with db() as connection:
            connection.execute(
                "UPDATE users SET plex_username = ? WHERE username = ?",
                ("target-user", "test-user"),
            )

        response = self.client.get("/api/account/profile?username=target-user")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["user"]["id"], target_id)

    def test_admin_updates_canonical_target_despite_own_plex_name_collision(self):
        csrf_token = self.register()
        target_id = self.add_user("target-user")
        with db() as connection:
            connection.execute(
                "UPDATE users SET plex_username = ? WHERE username = ?",
                ("target-user", "test-user"),
            )

        response = self.client.post(
            "/api/account/general?username=target-user",
            json={"username": "renamed-target", "password": ""},
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["username"], "renamed-target")
        with db() as connection:
            admin = connection.execute(
                "SELECT username FROM users WHERE username = 'test-user'"
            ).fetchone()
            target = connection.execute(
                "SELECT username FROM users WHERE id = ?",
                (target_id,),
            ).fetchone()
        self.assertIsNotNone(admin)
        self.assertEqual(admin["username"], "test-user")
        self.assertEqual(target["username"], "renamed-target")

    @patch("backend.routes.admin._profile_plex_index")
    def test_admin_request_list_includes_metadata_availability_and_requesters(
        self, profile_plex_index
    ):
        self.register()
        local_user_id = self.add_user(
            "local-listener",
            lastfm_api_key="never-return-this-local-key",
        )
        plex_user_id = self.add_user(
            "generated-plex-name",
            plex_id="never-return-this-plex-id",
            plex_username="Plex Listener",
            plex_email="plex@example.com",
            plex_avatar="https://plex.example/avatar.jpg",
            lastfm_api_key="never-return-this-plex-key",
        )
        with db() as connection:
            connection.executemany(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, artist_name, release_type, "
                "release_date, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        local_user_id,
                        "artist",
                        "artist-1",
                        "Artist One",
                        None,
                        None,
                        None,
                        100,
                    ),
                    (
                        plex_user_id,
                        "release-group",
                        "release-1",
                        "Album One",
                        "Artist Two",
                        "Album",
                        "2024-02-03",
                        300,
                    ),
                    (
                        local_user_id,
                        "release-group",
                        "release-2",
                        "Newest at Same Time",
                        "Artist Three",
                        "EP",
                        "2025",
                        300,
                    ),
                ],
            )
        anime_theme_links.sync_anime_theme_mapping(
            {"slug": "anime", "name": "Admin Anime"},
            {
                "id": 5,
                "label": "Ending 1",
                "type": "ED",
                "sequence": 1,
                "song": {"id": 6, "title": "Ending Song"},
            },
            {"state": "resolved", "releaseGroups": [{"id": "release-1"}]},
        )
        profile_plex_index.return_value = {
            "artistsByMbid": {
                "artist-1": {
                    "url": "https://app.plex.tv/artist",
                    "plexampUrl": "https://listen.plex.tv/artist/example",
                },
            },
            "releaseGroupsByMbid": {
                "release-1": [{
                    "artistName": "Artist Two",
                    "releaseType": "Album",
                    "year": 2024,
                    "url": "https://app.plex.tv/album",
                    "plexampUrl": "https://listen.plex.tv/album/example",
                }],
            },
        }

        response = self.client.get("/api/admin/requests")

        self.assertEqual(response.status_code, 200)
        requests_payload = response.get_json()["requests"]
        self.assertEqual(response.get_json()["pagination"], {
            "page": 1,
            "pageSize": 100,
            "total": 3,
            "totalPages": 1,
        })
        self.assertEqual(
            [item["name"] for item in requests_payload],
            ["Newest at Same Time", "Album One", "Artist One"],
        )
        self.assertTrue(all(isinstance(item["id"], int) for item in requests_payload))
        self.assertGreater(requests_payload[0]["id"], requests_payload[1]["id"])

        release = requests_payload[1]
        self.assertEqual(release["kind"], "release-group")
        self.assertEqual(release["mbid"], "release-1")
        self.assertEqual(release["artist_name"], "Artist Two")
        self.assertEqual(release["release_type"], "Album")
        self.assertEqual(release["release_date"], "2024-02-03")
        self.assertEqual(release["created_at"], 300)
        self.assertEqual(release["animeThemes"][0]["animePath"], "/anime/anime#theme-5")
        self.assertTrue(release["availableInPlex"])
        self.assertEqual(release["plexUrl"], "https://app.plex.tv/album")
        self.assertEqual(
            release["plexampUrl"],
            "https://listen.plex.tv/album/example",
        )
        self.assertEqual(release["requester"], {
            "id": plex_user_id,
            "username": "Plex Listener",
            "localUsername": "generated-plex-name",
            "userType": "plex",
            "role": "user",
            "plexUsername": "Plex Listener",
            "plexEmail": "plex@example.com",
            "plexAvatar": "https://plex.example/avatar.jpg",
        })

        artist = requests_payload[2]
        self.assertTrue(artist["availableInPlex"])
        self.assertEqual(artist["plexUrl"], "https://app.plex.tv/artist")
        self.assertEqual(
            artist["plexampUrl"],
            "https://listen.plex.tv/artist/example",
        )
        self.assertEqual(artist["requester"], {
            "id": local_user_id,
            "username": "local-listener",
            "localUsername": "local-listener",
            "userType": "local",
            "role": "user",
            "plexUsername": "",
            "plexEmail": "",
            "plexAvatar": "",
        })

        serialized = response.get_data(as_text=True)
        self.assertNotIn("never-return-this-local-key", serialized)
        self.assertNotIn("never-return-this-plex-key", serialized)
        self.assertNotIn("never-return-this-plex-id", serialized)
        self.assertNotIn("password_hash", serialized)

    def test_admin_requests_include_safe_download_lifecycle_and_requester(self):
        self.register()
        requester_id = self.add_user(
            "download-requester", plex_id="plex-private", plex_username="Plex Requester"
        )
        with db() as connection:
            connection.execute(
                "INSERT INTO request_history (user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'release-group', 'admin-group', 'Admin Album', 100)",
                (requester_id,),
            )
        with (
            patch("backend.routes.admin._profile_plex_index", return_value={
                "artistsByMbid": {}, "releaseGroupsByMbid": {},
            }),
            patch("backend.services.lidarr.cached_library_availability", return_value={}),
            patch("backend.services.lidarr.cached_download_availability", return_value={
                "admin-group": {"progress": 70, "status": "downloading",
                                "indexer": "private", "downloadClient": "private"},
            }),
            patch("backend.request_progress._pending_jobs", return_value={
                "admin-group": {"searching": True, "retrying": False},
            }),
        ):
            response = self.client.get("/api/admin/requests")

        self.assertEqual(response.status_code, 200)
        item = next(value for value in response.get_json()["requests"] if value["mbid"] == "admin-group")
        self.assertEqual(item["requestStatus"], "downloading")
        self.assertEqual(item["downloadStatus"], {"progress": 70, "status": "downloading"})
        self.assertEqual(item["requester"]["id"], requester_id)
        self.assertEqual(item["requester"]["username"], "Plex Requester")
        serialized = response.get_data(as_text=True)
        self.assertNotIn("private", serialized)
        self.assertNotIn("plex-private", serialized)

    @patch(
        "backend.routes.admin._profile_plex_index",
        return_value={"artistsByMbid": {}, "releaseGroupsByMbid": {}},
    )
    def test_admin_request_list_paginates_at_100_items(
        self, profile_plex_index
    ):
        self.register()
        user_id = self.add_user("prolific-listener")
        with db() as connection:
            connection.executemany(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        user_id,
                        "artist",
                        f"artist-{index}",
                        f"Request {index}",
                        index,
                    )
                    for index in range(205)
                ],
            )

        first = self.client.get("/api/admin/requests").get_json()
        second = self.client.get("/api/admin/requests?page=2").get_json()
        third = self.client.get("/api/admin/requests?page=3").get_json()

        self.assertEqual(len(first["requests"]), 100)
        self.assertEqual(first["requests"][0]["name"], "Request 204")
        self.assertEqual(first["requests"][-1]["name"], "Request 105")
        self.assertEqual(len(second["requests"]), 100)
        self.assertEqual(second["requests"][0]["name"], "Request 104")
        self.assertEqual(second["requests"][-1]["name"], "Request 5")
        self.assertEqual(
            [item["name"] for item in third["requests"]],
            [
                "Request 4",
                "Request 3",
                "Request 2",
                "Request 1",
                "Request 0",
            ],
        )
        self.assertEqual(first["pagination"], {
            "page": 1,
            "pageSize": 100,
            "total": 205,
            "totalPages": 3,
        })
        self.assertEqual(second["pagination"]["page"], 2)
        self.assertEqual(third["pagination"]["page"], 3)
        profile_plex_index.assert_called()

    def test_admin_request_list_rejects_invalid_pages(self):
        self.register()

        for page in ("0", "-1", "nope", "1.5", str(2 ** 100)):
            with self.subTest(page=page):
                response = self.client.get(
                    f"/api/admin/requests?page={page}"
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("positive integer", response.get_json()["error"])

    def test_admin_request_list_requires_an_administrator(self):
        self.assertEqual(
            self.client.get("/api/admin/requests").status_code,
            401,
        )
        admin_csrf = self.register()
        self.add_user("ordinary-user")
        self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": admin_csrf},
        )
        login = self.client.post(
            "/api/auth/login",
            json={
                "username": "ordinary-user",
                "password": "listener-password",
            },
        )
        self.assertEqual(login.status_code, 200)

        response = self.client.get("/api/admin/requests")

        self.assertEqual(response.status_code, 403)
        self.assertIn("Administrator", response.get_json()["error"])

    def test_user_list_edits_and_deletion_require_an_admin(self):
        self.assertEqual(self.client.get("/api/admin/users").status_code, 401)
        admin_csrf = self.register()
        user_id = self.add_user("ordinary-user")
        self.assertEqual(
            self.client.delete(f"/api/admin/users/{user_id}").status_code,
            403,
        )
        self.client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": admin_csrf}
        )
        login = self.client.post(
            "/api/auth/login",
            json={
                "username": "ordinary-user",
                "password": "listener-password",
            },
        )
        csrf_token = login.get_json()["csrfToken"]

        self.assertEqual(self.client.get("/api/admin/users").status_code, 403)
        self.assertEqual(
            self.client.patch(
                f"/api/admin/users/{user_id}",
                json={"role": "admin"},
                headers={"X-CSRF-Token": csrf_token},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.delete(
                f"/api/admin/users/{user_id}",
                headers={"X-CSRF-Token": csrf_token},
            ).status_code,
            403,
        )

    @patch("backend.routes.admin.recommendation_worker.request_refresh")
    def test_admin_can_edit_account_and_recommendation_settings(
        self, request_refresh
    ):
        csrf_token = self.register()
        save_service("lastfm", {"apiKey": "admin-shared-key"})
        original_hash = generate_password_hash("original-password")
        user_id = self.add_user(
            "old-name",
            lastfm_username="old-lastfm",
        )
        with db() as connection:
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (original_hash, user_id),
            )
            connection.execute(
                "INSERT INTO recommendation_cache "
                "(user_id, value, refreshed_at) VALUES (?, '{}', ?)",
                (user_id, time.time()),
            )

        response = self.client.patch(
            f"/api/admin/users/{user_id}",
            json={
                "role": "admin",
                "localUsername": "new-name",
                "password": "",
                "listenbrainzUsername": "new-listens",
                "lastfmUsername": "new-lastfm",
            },
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 200)
        user = response.get_json()["user"]
        self.assertEqual(user["localUsername"], "new-name")
        self.assertEqual(user["role"], "admin")
        self.assertEqual(user["listenbrainzUsername"], "new-listens")
        self.assertEqual(user["lastfmUsername"], "new-lastfm")
        self.assertTrue(user["lastfmConfigured"])
        self.assertNotIn("lastfmApiKey", user)
        with db() as connection:
            saved = connection.execute(
                "SELECT password_hash, lastfm_username FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            cached = connection.execute(
                "SELECT 1 FROM recommendation_cache WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        self.assertEqual(saved["password_hash"], original_hash)
        self.assertEqual(saved["lastfm_username"], "new-lastfm")
        self.assertIsNone(cached)
        request_refresh.assert_called_once_with()

    def test_admin_edit_validation_protects_roles_and_plex_identity(self):
        csrf_token = self.register()
        with db() as connection:
            admin_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
        self.assertEqual(
            self.client.patch(
                f"/api/admin/users/{admin_id}",
                json={"role": "user"},
                headers={"X-CSRF-Token": csrf_token},
            ).status_code,
            409,
        )

        second_admin_id = self.add_user("second-admin", role="admin")
        self.assertEqual(
            self.client.patch(
                f"/api/admin/users/{admin_id}",
                json={"role": "user"},
                headers={"X-CSRF-Token": csrf_token},
            ).status_code,
            409,
        )
        readonly = self.client.patch(
            f"/api/admin/users/{second_admin_id}",
            json={"plexUsername": "impersonated"},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(readonly.status_code, 400)
        self.assertIn("managed by Plex", readonly.get_json()["error"])

    def test_admin_edit_validates_local_credentials_and_duplicates(self):
        csrf_token = self.register()
        user_id = self.add_user("ordinary-user")
        duplicate = self.client.patch(
            f"/api/admin/users/{user_id}",
            json={"localUsername": "test-user"},
            headers={"X-CSRF-Token": csrf_token},
        )
        short_password = self.client.patch(
            f"/api/admin/users/{user_id}",
            json={"password": "too-short"},
            headers={"X-CSRF-Token": csrf_token},
        )
        missing = self.client.patch(
            "/api/admin/users/999999",
            json={"role": "user"},
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(short_password.status_code, 400)
        self.assertEqual(missing.status_code, 404)

    def test_admin_can_delete_a_user_and_all_owned_data(self):
        csrf_token = self.register()
        user_id = self.add_user(
            "departing-user",
            plex_id="deleted-plex-id",
            plex_username="Departing Plex User",
        )
        now = time.time()
        with db() as connection:
            connection.execute(
                "INSERT INTO plex_auth_flows "
                "(flow_hash, pin_id, client_identifier, purpose, user_id, "
                "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "departing-flow",
                    123,
                    "client-id",
                    "link",
                    user_id,
                    now,
                    now + 600,
                ),
            )
            connection.execute(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'artist', ?, ?, ?)",
                (user_id, "departing-artist", "Departing Artist", now),
            )
            connection.execute(
                "INSERT INTO recommendation_cache "
                "(user_id, value, refreshed_at) VALUES (?, '{}', ?)",
                (user_id, now),
            )
            connection.execute(
                "INSERT INTO plex_listens "
                "(server_id, history_key, user_id, artist_rating_key, played_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("server-1", "departing-history", user_id, "artist-1", now),
            )
            connection.execute(
                "INSERT INTO account_invitations "
                "(token_hash, created_by, created_at, expires_at) "
                "VALUES (?, ?, ?, ?)",
                ("departing-invite", user_id, now, now + 600),
            )
            job_id = connection.execute(
                "INSERT INTO pending_lidarr_searches "
                "(mbid, album_id, artist_id, name, next_attempt_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "departing-release",
                    41,
                    42,
                    "Departing Album",
                    now,
                    now,
                ),
            ).lastrowid
            connection.execute(
                "INSERT INTO pending_lidarr_search_requesters "
                "(job_id, user_id) VALUES (?, ?)",
                (job_id, user_id),
            )

        response = self.client.delete(
            f"/api/admin/users/{user_id}",
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["message"], "User deleted.")
        with db() as connection:
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM users WHERE id = ?", (user_id,)
                ).fetchone()
            )
            for table, column in (
                ("plex_auth_flows", "user_id"),
                ("pending_lidarr_search_requesters", "user_id"),
                ("recommendation_cache", "user_id"),
                ("plex_listens", "user_id"),
                ("request_history", "user_id"),
                ("account_invitations", "created_by"),
            ):
                self.assertIsNone(
                    connection.execute(
                        f"SELECT 1 FROM {table} WHERE {column} = ?",
                        (user_id,),
                    ).fetchone()
                )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM pending_lidarr_searches WHERE id = ?",
                    (job_id,),
                ).fetchone()
            )

    def test_deleting_one_requester_preserves_shared_lidarr_work(self):
        csrf_token = self.register()
        first_user_id = self.add_user("first-requester")
        second_user_id = self.add_user("second-requester")
        mbid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        enqueue_lidarr_search(
            first_user_id,
            mbid,
            41,
            42,
            "Shared Album",
        )
        storage_module.record_request(
            second_user_id,
            "release-group",
            mbid,
            "Shared Album",
        )

        first_delete = self.client.delete(
            f"/api/admin/users/{first_user_id}",
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(first_delete.status_code, 200)
        with db() as connection:
            job = connection.execute(
                "SELECT id FROM pending_lidarr_searches WHERE mbid = ?",
                (mbid,),
            ).fetchone()
            requester_ids = [
                row["user_id"]
                for row in connection.execute(
                    "SELECT user_id FROM pending_lidarr_search_requesters "
                    "WHERE job_id = ? ORDER BY user_id",
                    (job["id"],),
                )
            ]
        self.assertIsNotNone(job)
        self.assertEqual(requester_ids, [second_user_id])

        second_delete = self.client.delete(
            f"/api/admin/users/{second_user_id}",
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(second_delete.status_code, 200)
        with db() as connection:
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM pending_lidarr_searches WHERE mbid = ?",
                    (mbid,),
                ).fetchone()
            )

    def test_admin_cannot_delete_self_and_missing_user_returns_not_found(self):
        csrf_token = self.register()
        with db() as connection:
            admin_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]

        self_delete = self.client.delete(
            f"/api/admin/users/{admin_id}",
            headers={"X-CSRF-Token": csrf_token},
        )
        missing = self.client.delete(
            "/api/admin/users/999999",
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(self_delete.status_code, 409)
        self.assertIn("own account", self_delete.get_json()["error"])
        self.assertEqual(missing.status_code, 404)
