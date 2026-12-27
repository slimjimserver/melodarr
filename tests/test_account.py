from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import json
import time
from unittest.mock import patch

from werkzeug.security import check_password_hash, generate_password_hash

from backend.api_cache import (
    cache_db,
)
from backend.services import (
    anime_theme_links,
    musicbrainz,
)
from backend.storage import (
    db,
    save_service,
)
from tests.helpers import DatabaseTestCase, Response


class AccountSettingsAccessTests(DatabaseTestCase):
    def add_target_user(self):
        with db() as connection:
            cursor = connection.execute(
                "INSERT INTO users "
                "(username, password_hash, role, listenbrainz_username, "
                "lastfm_username, plex_id, plex_username, plex_email, "
                "plex_avatar, created_at) "
                "VALUES (?, ?, 'user', ?, ?, ?, ?, ?, ?, ?)",
                (
                    "target-user",
                    generate_password_hash("target-old-password"),
                    "old-listenbrainz",
                    "old-lastfm",
                    None,
                    "Plex Listener",
                    "listener@example.com",
                    "https://plex.example/listener.jpg",
                    100,
                ),
            )
        return cursor.lastrowid

    @patch("backend.routes.account.recommendation_worker.request_refresh")
    @patch("backend.routes.account.lastfm.get")
    @patch("backend.routes.account.listenbrainz.user_listen_count")
    def test_admin_settings_requests_read_and_update_the_target_account(
        self,
        listen_count,
        lastfm_get,
        request_refresh,
    ):
        csrf = self.register()
        target_id = self.add_target_user()
        save_service("lastfm", {"apiKey": "shared-lastfm-key"})
        listen_count.return_value = Response(200, {"payload": {"count": 10}})

        settings = self.client.get(
            "/api/account/settings?username=Plex%20Listener"
        )
        general = self.client.post(
            "/api/account/general?username=Plex%20Listener",
            json={
                "username": "renamed-target",
                "password": "target-new-password",
            },
            headers={"X-CSRF-Token": csrf},
        )
        listenbrainz = self.client.post(
            "/api/account/settings?username=renamed-target",
            json={"username": "new-listenbrainz"},
            headers={"X-CSRF-Token": csrf},
        )
        lastfm = self.client.post(
            "/api/account/lastfm?username=renamed-target",
            json={"username": "new-lastfm"},
            headers={"X-CSRF-Token": csrf},
        )

        self.assertEqual(settings.status_code, 200)
        self.assertEqual(settings.get_json()["username"], "target-user")
        self.assertEqual(
            settings.get_json()["listenbrainzUsername"],
            "old-listenbrainz",
        )
        self.assertEqual(settings.get_json()["lastfmUsername"], "old-lastfm")
        self.assertEqual(settings.get_json()["plexUsername"], "Plex Listener")
        self.assertNotIn("password_hash", settings.get_data(as_text=True))
        self.assertEqual(general.status_code, 200)
        self.assertEqual(general.get_json()["username"], "renamed-target")
        self.assertEqual(listenbrainz.status_code, 200)
        self.assertEqual(lastfm.status_code, 200)
        listen_count.assert_called_once_with("new-listenbrainz")
        lastfm_get.assert_called_once_with(
            "user.getinfo",
            "new-lastfm",
            "shared-lastfm-key",
        )
        self.assertEqual(request_refresh.call_count, 2)

        with db() as connection:
            admin = connection.execute(
                "SELECT username, listenbrainz_username, lastfm_username "
                "FROM users WHERE username = 'test-user'"
            ).fetchone()
            target = connection.execute(
                "SELECT username, password_hash, listenbrainz_username, "
                "lastfm_username FROM users WHERE id = ?",
                (target_id,),
            ).fetchone()
        self.assertEqual(admin["username"], "test-user")
        self.assertIsNone(admin["listenbrainz_username"])
        self.assertIsNone(admin["lastfm_username"])
        self.assertEqual(target["username"], "renamed-target")
        self.assertTrue(
            check_password_hash(
                target["password_hash"],
                "target-new-password",
            )
        )
        self.assertEqual(
            target["listenbrainz_username"],
            "new-listenbrainz",
        )
        self.assertEqual(target["lastfm_username"], "new-lastfm")

    def test_non_admin_cannot_read_or_update_another_users_settings(self):
        admin_csrf = self.register()
        target_id = self.add_target_user()
        with db() as connection:
            connection.execute(
                "INSERT INTO users "
                "(username, password_hash, role, created_at) "
                "VALUES (?, ?, 'user', ?)",
                (
                    "ordinary-user",
                    generate_password_hash("ordinary-password"),
                    200,
                ),
            )
        self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": admin_csrf},
        )
        login = self.client.post(
            "/api/auth/login",
            json={
                "username": "ordinary-user",
                "password": "ordinary-password",
            },
        )
        csrf = login.get_json()["csrfToken"]

        settings = self.client.get(
            "/api/account/settings?username=target-user"
        )
        general = self.client.post(
            "/api/account/general?username=target-user",
            json={"username": "stolen-name", "password": "", "plexAutoFollowDays": 10},
            headers={"X-CSRF-Token": csrf},
        )
        linked = self.client.post(
            "/api/account/settings?username=target-user",
            json={"username": ""},
            headers={"X-CSRF-Token": csrf},
        )

        self.assertEqual(settings.status_code, 403)
        self.assertEqual(general.status_code, 403)
        self.assertEqual(linked.status_code, 403)
        with db() as connection:
            target = connection.execute(
                "SELECT username, listenbrainz_username FROM users WHERE id = ?",
                (target_id,),
            ).fetchone()
        self.assertEqual(target["username"], "target-user")
        self.assertEqual(
            target["listenbrainz_username"],
            "old-listenbrainz",
        )

    @patch("backend.routes.auth.plex_auth.get_resources")
    @patch("backend.routes.auth.plex_auth.get_account")
    @patch("backend.routes.auth.plex_auth.poll_pin")
    @patch("backend.routes.auth.plex_auth.create_pin")
    def test_admin_can_link_plex_to_the_target_account(
        self,
        create_pin,
        poll_pin,
        get_account,
        get_resources,
    ):
        csrf = self.register()
        target_id = self.add_target_user()
        save_service("plex", {
            "url": "http://plex:32400",
            "token": "server-owner-token",
            "machineIdentifier": "server-1",
        })
        create_pin.return_value = {
            "id": 987,
            "authorizationUrl": "https://app.plex.tv/auth/#!?code=TARGET",
            "expiresAt": time.time() + 600,
        }
        poll_pin.return_value = "target-token"
        get_account.return_value = {
            "id": "target-plex-id",
            "username": "target-plex-user",
            "email": "target-plex@example.com",
            "thumb": "https://plex.example/target.jpg",
        }
        get_resources.return_value = [{
            "clientIdentifier": "server-1",
        }]

        started = self.client.post(
            "/api/auth/plex/start",
            json={"purpose": "link", "username": "target-user"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(started.status_code, 201)
        flow_token = started.get_json()["flowToken"]
        with db() as connection:
            flow = connection.execute(
                "SELECT user_id FROM plex_auth_flows"
            ).fetchone()
        self.assertEqual(flow["user_id"], target_id)

        linked = self.client.post(
            "/api/auth/plex/poll",
            json={"flowToken": flow_token},
            headers={"X-CSRF-Token": csrf},
        )

        self.assertEqual(linked.status_code, 200)
        self.assertEqual(
            linked.get_json()["plexUsername"],
            "target-plex-user",
        )
        with db() as connection:
            admin = connection.execute(
                "SELECT plex_id FROM users WHERE username = 'test-user'"
            ).fetchone()
            target = connection.execute(
                "SELECT plex_id, plex_username FROM users WHERE id = ?",
                (target_id,),
            ).fetchone()
        self.assertIsNone(admin["plex_id"])
        self.assertEqual(target["plex_id"], "target-plex-id")
        self.assertEqual(target["plex_username"], "target-plex-user")


class AccountProfileTests(DatabaseTestCase):
    release_group_mbid = "33333333-3333-3333-3333-333333333333"

    @patch("backend.routes.account.musicbrainz.get")
    @patch("backend.routes.account.plex.cached_library_index")
    @patch("backend.routes.account.get_service")
    def test_profile_returns_stored_release_metadata_and_plex_availability(
        self, get_service, cached_library_index, musicbrainz_get
    ):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
            connection.execute(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, artist_name, release_type, "
                "release_date, anime_slug, anime_name, theme_id, theme_label, "
                "song_id, song_title, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    "release-group",
                    self.release_group_mbid,
                    "SKZ2020",
                    "Stray Kids",
                    "Album",
                    "2020-03-18",
                    "naruto",
                    "Naruto",
                    1477,
                    "Opening 2",
                    1477,
                    "Haruka Kanata",
                    1000,
                ),
            )
        anime_theme_links.sync_anime_theme_mapping(
            {"slug": "other-anime", "name": "Other Anime"},
            {
                "id": 8,
                "label": "Ending 1",
                "type": "ED",
                "sequence": 1,
                "song": {"id": 9, "title": "Other Song"},
            },
            {
                "state": "resolved",
                "releaseGroups": [{"id": self.release_group_mbid}],
            },
        )
        get_service.return_value = {"url": "http://plex", "token": "token"}
        cached_library_index.return_value = {
            "artistsByMbid": {},
            "releaseGroupsByMbid": {
                self.release_group_mbid: [{
                    "url": "https://app.plex.tv/album",
                    "plexampUrl": "https://listen.plex.tv/album/example",
                }],
            },
        }

        response = self.client.get("/api/account/profile")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["user"], {
            "id": user_id,
            "username": "test-user",
            "localUsername": "test-user",
            "userType": "local",
            "role": "admin",
            "plexUsername": "",
            "plexEmail": "",
            "plexAvatar": "",
        })
        item = payload["requests"]["release-group"][0]
        self.assertEqual(item["artist_name"], "Stray Kids")
        self.assertEqual(item["release_type"], "Album")
        self.assertEqual(item["release_date"], "2020-03-18")
        self.assertEqual(item["anime_slug"], "naruto")
        self.assertEqual(item["anime_name"], "Naruto")
        self.assertEqual(item["theme_id"], 1477)
        self.assertEqual(item["theme_label"], "Opening 2")
        self.assertEqual(item["song_id"], 1477)
        self.assertEqual(item["song_title"], "Haruka Kanata")
        self.assertEqual(item["animePath"], "/anime/naruto#theme-1477")
        self.assertEqual(
            [link["animeSlug"] for link in item["animeThemes"]],
            ["naruto"],
        )
        self.assertTrue(item["availableInPlex"])
        self.assertEqual(item["plexUrl"], "https://app.plex.tv/album")
        self.assertEqual(
            item["plexampUrl"],
            "https://listen.plex.tv/album/example",
        )
        musicbrainz_get.assert_not_called()

    def test_profile_release_history_includes_private_safe_download_lifecycle(self):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
            connection.execute(
                "INSERT INTO request_history (user_id, kind, mbid, name, created_at) "
                "VALUES (?, 'release-group', 'profile-group', 'Profile Album', 100)",
                (user_id,),
            )
        with (
            patch("backend.routes.account.get_service", return_value=None),
            patch("backend.services.lidarr.cached_library_availability", return_value={}),
            patch("backend.services.lidarr.cached_download_availability", return_value={
                "profile-group": {"progress": 20,
                                  "status": {"title": "private nested status"},
                                  "trackedDownloadStatus": {"id": "private nested tracked status"},
                                  "trackedDownloadState": ["private nested state"],
                                  "timeLeft": ("private nested time",),
                                  "estimatedCompletionTime": {"path": "private nested eta"},
                                  "downloadId": 4, "title": "private", "path": "private"},
            }),
            patch("backend.request_progress._pending_jobs", return_value={
                "profile-group": {"searching": True, "retrying": False},
            }),
        ):
            response = self.client.get("/api/account/profile")

        self.assertEqual(response.status_code, 200)
        item = response.get_json()["requests"]["release-group"][0]
        self.assertEqual(item["requestStatus"], "downloading")
        self.assertEqual(item["downloadStatus"], {"progress": 20})
        serialized = response.get_data(as_text=True)
        for forbidden in ("downloadId", "private", "path", "nested"):
            self.assertNotIn(forbidden, serialized)

    @patch("backend.routes.account.musicbrainz.get")
    @patch("backend.routes.account.get_service", return_value=None)
    def test_profile_backfills_legacy_rows_from_cached_musicbrainz_only(
        self, get_service, musicbrainz_get
    ):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
            connection.execute(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    user_id,
                    "release-group",
                    self.release_group_mbid,
                    "Legacy Album",
                    1000,
                ),
            )
        anime_theme_links.sync_anime_theme_mapping(
            {"slug": "legacy-anime", "name": "Legacy Anime"},
            {
                "id": 10,
                "label": "Opening 1",
                "type": "OP",
                "sequence": 1,
                "song": {"id": 11, "title": "Legacy Song"},
            },
            {
                "state": "resolved",
                "releaseGroups": [{"id": self.release_group_mbid}],
            },
        )
        cached_metadata = {
            "artist-credit": [{"name": "Legacy Artist"}],
            "primary-type": "EP",
            "first-release-date": "2019-04-05",
        }
        with cache_db() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO api_cache VALUES (?, ?, ?)",
                (
                    musicbrainz.metadata_cache_key(
                        f"/release-group/{self.release_group_mbid}",
                        "aliases+artist-credits+url-rels",
                    ),
                    json.dumps(cached_metadata),
                    time.time() + 60,
                ),
            )
        musicbrainz_get.side_effect = AssertionError("Profile enrichment must read local cache directly")

        response = self.client.get("/api/account/profile")

        self.assertEqual(response.status_code, 200)
        item = response.get_json()["requests"]["release-group"][0]
        self.assertEqual(item["artist_name"], "Legacy Artist")
        self.assertEqual(item["release_type"], "EP")
        self.assertEqual(item["release_date"], "2019-04-05")
        self.assertEqual(item["animePath"], "/anime/legacy-anime#theme-10")
        self.assertEqual(item["animeThemes"][0]["songTitle"], "Legacy Song")
        self.assertFalse(item["availableInPlex"])
        musicbrainz_get.assert_not_called()

    @patch("backend.routes.account.get_service", return_value=None)
    def test_profile_request_history_paginates_at_100_items(
        self, get_service
    ):
        self.register()
        with db() as connection:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
            connection.executemany(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        user_id,
                        "artist" if index % 2 else "release-group",
                        f"request-{index}",
                        f"Request {index}",
                        index,
                    )
                    for index in range(205)
                ],
            )

        first = self.client.get("/api/account/profile").get_json()
        second = self.client.get("/api/account/profile?page=2").get_json()
        third = self.client.get("/api/account/profile?page=3").get_json()

        self.assertEqual(
            sum(len(items) for items in first["requests"].values()),
            100,
        )
        self.assertEqual(
            sum(len(items) for items in second["requests"].values()),
            100,
        )
        self.assertEqual(
            sum(len(items) for items in third["requests"].values()),
            5,
        )
        self.assertEqual(first["pagination"], {
            "page": 1,
            "pageSize": 100,
            "total": 205,
            "totalPages": 3,
        })
        self.assertEqual(second["pagination"]["page"], 2)
        self.assertEqual(third["pagination"]["page"], 3)
        first_names = {
            item["name"]
            for items in first["requests"].values()
            for item in items
        }
        third_names = {
            item["name"]
            for items in third["requests"].values()
            for item in items
        }
        self.assertIn("Request 204", first_names)
        self.assertNotIn("Request 104", first_names)
        self.assertEqual(
            third_names,
            {f"Request {index}" for index in range(5)},
        )

    def test_profile_request_history_rejects_invalid_pages(self):
        self.register()

        for page in ("", "0", "-1", "nope", "1.5", "+1", "01", "1_0", " 1 ", "1\n", "1.0", "1e2", "١", "１", str(2 ** 100)):
            with self.subTest(page=page):
                response = self.client.get(
                    "/api/account/profile", query_string={"page": page},
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("positive integer", response.get_json()["error"])

    def test_profile_request_history_accepts_canonical_pages_with_bounded_offsets(self):
        self.register()
        largest_page = ((2 ** 63 - 1) // 100) + 1
        for page in (1, 2, 10, 999, largest_page):
            response = self.client.get("/api/account/profile", query_string={"page": str(page)})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["pagination"]["page"], page)
        for page in (str(largest_page + 1), "9" * 5000):
            response = self.client.get("/api/account/profile", query_string={"page": page})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.get_json(), {"error": "Page must be a positive integer."})

    @patch("backend.routes.account.get_service", return_value=None)
    def test_admin_can_view_another_profile_by_local_or_plex_username(
        self, get_service
    ):
        self.register()
        with db() as connection:
            cursor = connection.execute(
                "INSERT INTO users "
                "(username, password_hash, role, plex_id, plex_username, "
                "plex_email, plex_avatar, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "generated-plex-name",
                    generate_password_hash("listener-password"),
                    "user",
                    "private-plex-id",
                    "Plex Listener",
                    "plex@example.com",
                    "https://plex.example/avatar.jpg",
                    100,
                ),
            )
            user_id = cursor.lastrowid
            connection.execute(
                "INSERT INTO request_history "
                "(user_id, kind, mbid, name, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, "artist", "artist-1", "Requested Artist", 200),
            )

        by_local = self.client.get(
            "/api/account/profile?username=GENERATED-PLEX-NAME"
        )
        by_plex = self.client.get(
            "/api/account/profile?username=Plex%20Listener"
        )

        self.assertEqual(by_local.status_code, 200)
        self.assertEqual(by_plex.status_code, 200)
        payload = by_plex.get_json()
        self.assertEqual(payload["username"], "generated-plex-name")
        self.assertEqual(payload["user"], {
            "id": user_id,
            "username": "Plex Listener",
            "localUsername": "generated-plex-name",
            "userType": "plex",
            "role": "user",
            "plexUsername": "Plex Listener",
            "plexEmail": "plex@example.com",
            "plexAvatar": "https://plex.example/avatar.jpg",
        })
        self.assertEqual(
            payload["requests"]["artist"][0]["name"],
            "Requested Artist",
        )
        self.assertEqual(by_local.get_json()["user"], payload["user"])
        serialized = by_plex.get_data(as_text=True)
        self.assertNotIn("private-plex-id", serialized)
        self.assertNotIn("password_hash", serialized)

    def test_non_admin_cannot_view_another_users_profile(self):
        admin_csrf = self.register()
        with db() as connection:
            connection.executemany(
                "INSERT INTO users "
                "(username, password_hash, role, created_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    (
                        "ordinary-user",
                        generate_password_hash("listener-password"),
                        "user",
                        100,
                    ),
                    (
                        "another-user",
                        generate_password_hash("listener-password"),
                        "user",
                        200,
                    ),
                ],
            )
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

        own_profile = self.client.get(
            "/api/account/profile?username=ORDINARY-USER"
        )
        other_profile = self.client.get(
            "/api/account/profile?username=another-user"
        )
        missing_profile = self.client.get(
            "/api/account/profile?username=missing-user"
        )

        self.assertEqual(own_profile.status_code, 200)
        self.assertEqual(
            own_profile.get_json()["user"]["localUsername"],
            "ordinary-user",
        )
        self.assertEqual(other_profile.status_code, 403)
        self.assertEqual(missing_profile.status_code, 403)

    def test_admin_profile_lookup_returns_not_found(self):
        self.register()

        response = self.client.get(
            "/api/account/profile?username=missing-user"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"], "User not found.")
