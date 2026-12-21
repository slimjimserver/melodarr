from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from werkzeug.security import generate_password_hash

from backend import security
from backend.storage import (
    db,
    get_service,
    save_service,
)
from tests.helpers import DatabaseTestCase, Response


class AuthenticationTests(DatabaseTestCase):
    def login_non_admin(self, username="local-listener"):
        admin_csrf = self.register()
        with db() as connection:
            connection.execute(
                "INSERT INTO users (username, password_hash, role, created_at) "
                "VALUES (?, ?, 'user', ?)",
                (
                    username,
                    generate_password_hash("listener-password"),
                    time.time(),
                ),
            )
        self.client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": admin_csrf}
        )
        response = self.client.post(
            "/api/auth/login",
            json={"username": username, "password": "listener-password"},
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()["csrfToken"]

    def test_empty_install_redirects_to_owner_setup(self):
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/setup")
        status = self.client.get("/api/auth/status").get_json()
        self.assertTrue(status["firstAccount"])

    def test_first_registration_creates_admin_session(self):
        response = self.client.post(
            "/api/auth/register",
            json={"username": "test-user", "password": "a-secure-password"},
        )
        payload = response.get_json()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(payload["role"], "admin")
        self.assertTrue(payload["csrfToken"])

    def test_private_responses_are_not_stored_after_logout(self):
        csrf = self.register()
        for path in ("/api/auth/me", "/api/settings", "/api/account/notifications"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.cache_control.no_store)

        self.client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
        response = self.client.get("/api/auth/me")
        self.assertEqual(response.status_code, 401)
        self.assertTrue(response.cache_control.no_store)

    def test_invalid_token_text_does_not_interrupt_the_session(self):
        csrf = self.register()
        for path in ("/api/auth/logout", "/api/auth/plex/start"):
            with self.subTest(path=path):
                response = self.client.post(
                    path, json={"purpose": "link"}, headers={"X-CSRF-Token": "invalid-\xe9"}
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.get_json(), {"error": "Invalid or missing CSRF token."})
        self.assertEqual(self.client.get("/api/auth/me").get_json()["csrfToken"], csrf)

    def test_json_endpoints_reject_non_object_bodies(self):
        invalid_body = ["not", "a", "JSON object"]
        for path in ("/api/auth/register", "/api/auth/login"):
            with self.subTest(path=path):
                response = self.client.post(path, json=invalid_body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.get_json(),
                    {"error": "Request body must be a JSON object."},
                )

        csrf = self.register()
        paths = (
            "/api/account/general",
            "/api/account/settings",
            "/api/account/lastfm",
            "/api/request",
            "/api/request/release-group",
            "/api/settings/lidarr",
            "/api/settings/lidarr/test",
            "/api/settings/musicbrainz",
            "/api/settings/musicbrainz/test",
            "/api/auth/plex/start",
            "/api/auth/plex/poll",
            "/api/auth/plex/inspect",
            "/api/auth/plex/complete",
        )
        for path in paths:
            with self.subTest(path=path):
                response = self.client.post(
                    path,
                    json=invalid_body,
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.get_json(),
                    {"error": "Request body must be a JSON object."},
                )

    @patch("backend.routes.settings.lidarr.system_status")
    def test_lidarr_settings_reject_embedded_url_credentials(self, system_status):
        csrf = self.register()
        for path in ("/api/settings/lidarr", "/api/settings/lidarr/test"):
            with self.subTest(path=path):
                response = self.client.post(
                    path,
                    json={"hostname": "http://user:password@lidarr:8686", "apiKey": "key"},
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json(), {
                    "error": "Lidarr URL must not contain a username or password.",
                })
        system_status.assert_not_called()

    @patch("backend.routes.settings.lidarr.options", return_value={
        "rootFolders": [], "qualityProfiles": [], "metadataProfiles": [], "tags": [],
    })
    @patch("backend.routes.settings.lidarr.system_status")
    def test_lidarr_settings_accept_normal_url(self, system_status, options):
        csrf = self.register()
        system_status.return_value = Response(payload={"version": "1.0"})
        response = self.client.post(
            "/api/settings/lidarr",
            json={"hostname": "http://lidarr:8686", "apiKey": "key"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(get_service("lidarr")["url"], "http://lidarr:8686")

    def test_plex_poll_stays_pending_until_the_pin_is_authorized(self):
        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch("backend.routes.auth.plex_auth.poll_pin", return_value=""),
        ):
            create_pin.return_value = {
                "id": 42,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=ABCD",
                "expiresAt": time.time() + 600,
            }
            flow_token = self.client.post(
                "/api/auth/plex/start", json={"purpose": "server"}
            ).get_json()["flowToken"]

            response = self.client.post(
                "/api/auth/plex/poll", json={"flowToken": flow_token}
            )

        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.get_json()["pending"])

    def test_non_admin_can_link_plex_and_use_both_login_methods(self):
        csrf_token = self.login_non_admin()
        original_settings = {
            "url": "http://plex:32400",
            "token": "server-owner-token",
            "machineIdentifier": "server-1",
            "libraries": [{"id": "1", "title": "Music"}],
            "librarySectionIds": ["1"],
        }
        save_service("plex", original_settings)
        account = {
            "id": "linked-101",
            "username": "plex-listener",
            "title": "Plex Listener",
            "email": "listener@example.com",
            "thumb": "https://plex.tv/listener.png",
        }
        resources = [{"clientIdentifier": "server-1", "owned": False}]
        with db() as connection:
            before = connection.execute(
                "SELECT id, password_hash FROM users WHERE username = 'local-listener'"
            ).fetchone()

        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch(
                "backend.routes.auth.plex_auth.poll_pin",
                return_value="listener-token",
            ),
            patch(
                "backend.routes.auth.plex_auth.get_account", return_value=account
            ),
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=resources,
            ),
        ):
            create_pin.return_value = {
                "id": 501,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=LINK",
                "expiresAt": time.time() + 600,
            }
            started = self.client.post(
                "/api/auth/plex/start",
                json={"purpose": "link"},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(started.status_code, 201)
            linked = self.client.post(
                "/api/auth/plex/poll",
                json={"flowToken": started.get_json()["flowToken"]},
                headers={"X-CSRF-Token": csrf_token},
            )

        self.assertEqual(linked.status_code, 200)
        self.assertTrue(linked.get_json()["plexLinked"])
        self.assertEqual(linked.get_json()["plexUsername"], "plex-listener")
        with db() as connection:
            after = connection.execute(
                "SELECT id, username, password_hash, plex_id FROM users "
                "WHERE username = 'local-listener'"
            ).fetchone()
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["password_hash"], before["password_hash"])
        self.assertEqual(after["plex_id"], "linked-101")
        self.assertEqual(get_service("plex"), original_settings)

        self.client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": csrf_token}
        )
        local_login = self.client.post(
            "/api/auth/login",
            json={
                "username": "local-listener",
                "password": "listener-password",
            },
        )
        self.assertEqual(local_login.status_code, 200)
        self.assertEqual(local_login.get_json()["username"], "local-listener")
        self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": local_login.get_json()["csrfToken"]},
        )

        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch(
                "backend.routes.auth.plex_auth.poll_pin",
                return_value="listener-token",
            ),
            patch(
                "backend.routes.auth.plex_auth.get_account", return_value=account
            ),
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=resources,
            ),
        ):
            create_pin.return_value = {
                "id": 502,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=LOGIN",
                "expiresAt": time.time() + 600,
            }
            login_flow = self.client.post(
                "/api/auth/plex/start", json={"purpose": "login"}
            ).get_json()["flowToken"]
            plex_login = self.client.post(
                "/api/auth/plex/poll", json={"flowToken": login_flow}
            )

        self.assertEqual(plex_login.status_code, 200)
        self.assertEqual(plex_login.get_json()["username"], "local-listener")

    def test_linking_plex_requires_access_to_the_configured_server(self):
        csrf_token = self.login_non_admin()
        original_settings = {
            "url": "http://plex:32400",
            "token": "server-owner-token",
            "machineIdentifier": "server-1",
            "libraries": [{"id": "1", "title": "Music"}],
            "librarySectionIds": ["1"],
        }
        save_service("plex", original_settings)
        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch(
                "backend.routes.auth.plex_auth.poll_pin",
                return_value="other-token",
            ),
            patch(
                "backend.routes.auth.plex_auth.get_account",
                return_value={
                    "id": "no-access",
                    "username": "outside-user",
                    "email": "",
                    "thumb": "",
                },
            ),
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=[{"clientIdentifier": "another-server"}],
            ),
        ):
            create_pin.return_value = {
                "id": 503,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=DENY",
                "expiresAt": time.time() + 600,
            }
            started = self.client.post(
                "/api/auth/plex/start",
                json={"purpose": "link"},
                headers={"X-CSRF-Token": csrf_token},
            )
            response = self.client.post(
                "/api/auth/plex/poll",
                json={"flowToken": started.get_json()["flowToken"]},
                headers={"X-CSRF-Token": csrf_token},
            )

        self.assertEqual(response.status_code, 403)
        self.assertIn("does not have access", response.get_json()["error"])
        with db() as connection:
            saved = connection.execute(
                "SELECT plex_id FROM users WHERE username = 'local-listener'"
            ).fetchone()
        self.assertIsNone(saved["plex_id"])
        self.assertEqual(get_service("plex"), original_settings)

    def test_linking_rejects_a_plex_identity_owned_by_another_user(self):
        csrf_token = self.login_non_admin()
        save_service("plex", {
            "url": "http://plex:32400",
            "token": "server-owner-token",
            "machineIdentifier": "server-1",
        })
        with db() as connection:
            connection.execute(
                "INSERT INTO users "
                "(username, password_hash, role, plex_id, created_at) "
                "VALUES (?, ?, 'user', ?, ?)",
                (
                    "already-linked",
                    generate_password_hash("another-password"),
                    "duplicate-plex-id",
                    time.time(),
                ),
            )
        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch(
                "backend.routes.auth.plex_auth.poll_pin",
                return_value="duplicate-token",
            ),
            patch(
                "backend.routes.auth.plex_auth.get_account",
                return_value={
                    "id": "duplicate-plex-id",
                    "username": "duplicate-plex",
                    "email": "",
                    "thumb": "",
                },
            ),
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=[{"clientIdentifier": "server-1"}],
            ),
        ):
            create_pin.return_value = {
                "id": 504,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=DUPL",
                "expiresAt": time.time() + 600,
            }
            started = self.client.post(
                "/api/auth/plex/start",
                json={"purpose": "link"},
                headers={"X-CSRF-Token": csrf_token},
            )
            response = self.client.post(
                "/api/auth/plex/poll",
                json={"flowToken": started.get_json()["flowToken"]},
                headers={"X-CSRF-Token": csrf_token},
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("another Melodarr user", response.get_json()["error"])
        with db() as connection:
            saved = connection.execute(
                "SELECT plex_id FROM users WHERE username = 'local-listener'"
            ).fetchone()
        self.assertIsNone(saved["plex_id"])

    def test_plex_link_flow_requires_csrf_and_stays_bound_to_its_user(self):
        self.assertEqual(
            self.client.post(
                "/api/auth/plex/start", json={"purpose": "link"}
            ).status_code,
            401,
        )
        owner_csrf = self.register()
        save_service("plex", {
            "url": "http://plex:32400",
            "token": "server-owner-token",
            "machineIdentifier": "server-1",
        })
        self.assertEqual(
            self.client.post(
                "/api/auth/plex/start", json={"purpose": "link"}
            ).status_code,
            403,
        )
        with patch("backend.routes.auth.plex_auth.create_pin") as create_pin:
            create_pin.return_value = {
                "id": 505,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=BOUND",
                "expiresAt": time.time() + 600,
            }
            started = self.client.post(
                "/api/auth/plex/start",
                json={"purpose": "link"},
                headers={"X-CSRF-Token": owner_csrf},
            )
        flow_token = started.get_json()["flowToken"]

        with db() as connection:
            connection.execute(
                "INSERT INTO users (username, password_hash, role, created_at) "
                "VALUES (?, ?, 'user', ?)",
                (
                    "other-local-user",
                    generate_password_hash("other-local-password"),
                    time.time(),
                ),
            )
        other_client = self.app.test_client()
        other_login = other_client.post(
            "/api/auth/login",
            json={
                "username": "other-local-user",
                "password": "other-local-password",
            },
        )
        other_csrf = other_login.get_json()["csrfToken"]
        wrong_user = other_client.post(
            "/api/auth/plex/poll",
            json={"flowToken": flow_token},
            headers={"X-CSRF-Token": other_csrf},
        )
        self.assertEqual(wrong_user.status_code, 403)
        self.assertIn("another Melodarr user", wrong_user.get_json()["error"])

        with patch("backend.routes.auth.plex_auth.poll_pin", return_value=""):
            owner_poll = self.client.post(
                "/api/auth/plex/poll",
                json={"flowToken": flow_token},
                headers={"X-CSRF-Token": owner_csrf},
            )
        self.assertEqual(owner_poll.status_code, 202)

    def test_plex_link_flow_cannot_change_server_configuration(self):
        csrf_token = self.login_non_admin()
        settings = {
            "url": "http://plex:32400",
            "token": "server-owner-token",
            "machineIdentifier": "server-1",
            "libraries": [{"id": "1", "title": "Music"}],
            "librarySectionIds": ["1"],
        }
        save_service("plex", settings)
        with patch("backend.routes.auth.plex_auth.create_pin") as create_pin:
            create_pin.return_value = {
                "id": 506,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=LIMIT",
                "expiresAt": time.time() + 600,
            }
            started = self.client.post(
                "/api/auth/plex/start",
                json={"purpose": "link"},
                headers={"X-CSRF-Token": csrf_token},
            )
        flow_token = started.get_json()["flowToken"]

        inspected = self.client.post(
            "/api/auth/plex/inspect",
            json={
                "flowToken": flow_token,
                "serverId": "other",
                "connectionUri": "http://other:32400",
            },
            headers={"X-CSRF-Token": csrf_token},
        )
        completed = self.client.post(
            "/api/auth/plex/complete",
            json={"flowToken": flow_token, "librarySectionIds": ["999"]},
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(inspected.status_code, 400)
        self.assertEqual(completed.status_code, 400)
        self.assertEqual(get_service("plex"), settings)

    def test_starting_plex_auth_purges_expired_flows(self):
        with db() as connection:
            connection.execute(
                "INSERT INTO plex_auth_flows "
                "(flow_hash, pin_id, client_identifier, purpose, created_at, "
                "expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("expired-flow", 1, "old-client", "server", time.time() - 60, time.time() - 1),
            )

        with patch("backend.routes.auth.plex_auth.create_pin") as create_pin:
            create_pin.return_value = {
                "id": 42,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=ABCD",
                "expiresAt": time.time() + 600,
            }
            response = self.client.post(
                "/api/auth/plex/start", json={"purpose": "server"}
            )

        self.assertEqual(response.status_code, 201)
        with db() as connection:
            rows = connection.execute(
                "SELECT flow_hash FROM plex_auth_flows"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0]["flow_hash"], "expired-flow")

    def test_plex_owner_setup_discovers_server_and_creates_admin(self):
        owned_server = {
            "name": "Music Plex",
            "product": "Plex Media Server",
            "clientIdentifier": "server-1",
            "provides": ["server"],
            "owned": True,
            "accessToken": "server-token",
            "connections": [{
                "uri": "https://server-1.plex.direct:32400",
                "protocol": "https",
                "address": "server-1.plex.direct",
                "port": 32400,
                "local": True,
                "secure": True,
            }],
        }
        libraries = [
            {"id": "1", "title": "Main Music"},
            {"id": "2", "title": "Concerts"},
        ]
        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch("backend.routes.auth.plex_auth.poll_pin", return_value="account-token"),
            patch("backend.routes.auth.plex_auth.get_account") as get_account,
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=[owned_server],
            ),
            patch(
                "backend.routes.auth.plex.machine_identifier",
                return_value="server-1",
            ),
            patch("backend.routes.auth.plex.music_sections", return_value=libraries),
            patch("backend.routes.auth.plex_worker.request_full_scan") as request_scan,
        ):
            create_pin.return_value = {
                "id": 42,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=ABCD",
                "expiresAt": time.time() + 600,
            }
            get_account.return_value = {
                "id": "99",
                "username": "plex-owner",
                "title": "Plex Owner",
                "email": "owner@example.com",
                "thumb": "https://plex.tv/avatar.png",
            }

            started = self.client.post(
                "/api/auth/plex/start", json={"purpose": "server"}
            )
            self.assertEqual(started.status_code, 201)
            flow_token = started.get_json()["flowToken"]

            signed_in = self.client.post(
                "/api/auth/plex/poll", json={"flowToken": flow_token}
            )
            self.assertEqual(signed_in.status_code, 200)
            self.assertEqual(signed_in.get_json()["servers"][0]["id"], "server-1")
            self.assertNotIn("accessToken", signed_in.get_json()["servers"][0])

            inspected = self.client.post(
                "/api/auth/plex/inspect",
                json={
                    "flowToken": flow_token,
                    "serverId": "server-1",
                    "connectionUri": "https://server-1.plex.direct:32400",
                },
            )
            self.assertEqual(inspected.status_code, 200)
            self.assertEqual(inspected.get_json()["libraries"], libraries)

            completed = self.client.post(
                "/api/auth/plex/complete",
                json={"flowToken": flow_token, "librarySectionIds": ["1"]},
            )

        self.assertEqual(completed.status_code, 200)
        self.assertEqual(completed.get_json()["role"], "admin")
        self.assertEqual(completed.get_json()["authProvider"], "plex")
        plex_settings = get_service("plex")
        self.assertEqual(plex_settings["token"], "server-token")
        self.assertEqual(plex_settings["machineIdentifier"], "server-1")
        self.assertEqual(plex_settings["librarySectionIds"], ["1"])
        request_scan.assert_called_once_with()

    def test_server_setup_requires_an_owned_plex_server(self):
        shared_server = {
            "name": "Shared Plex",
            "product": "Plex Media Server",
            "clientIdentifier": "shared-1",
            "provides": ["server"],
            "owned": False,
            "accessToken": "shared-token",
            "connections": [{
                "uri": "https://shared.plex.direct:32400",
                "protocol": "https",
                "address": "shared.plex.direct",
                "port": 32400,
                "local": False,
                "secure": True,
            }],
        }
        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch("backend.routes.auth.plex_auth.poll_pin", return_value="account-token"),
            patch("backend.routes.auth.plex_auth.get_account") as get_account,
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=[shared_server],
            ),
        ):
            create_pin.return_value = {
                "id": 43,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=EFGH",
                "expiresAt": time.time() + 600,
            }
            get_account.return_value = {
                "id": "100",
                "username": "shared-user",
                "title": "Shared User",
                "email": "shared@example.com",
                "thumb": "",
            }
            flow_token = self.client.post(
                "/api/auth/plex/start", json={"purpose": "server"}
            ).get_json()["flowToken"]
            response = self.client.post(
                "/api/auth/plex/poll", json={"flowToken": flow_token}
            )

        self.assertEqual(response.status_code, 403)
        self.assertIn("owns the server", response.get_json()["error"])

    def test_plex_sso_creates_a_user_with_access_to_the_configured_server(self):
        csrf_token = self.register()
        save_service("plex", {
            "url": "http://plex:32400",
            "token": "owner-token",
            "machineIdentifier": "server-1",
            "libraries": [{"id": "1", "title": "Music"}],
            "librarySectionIds": ["1"],
        })
        self.client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": csrf_token}
        )
        shared_server = {
            "name": "Music Plex",
            "product": "Plex Media Server",
            "clientIdentifier": "server-1",
            "provides": ["server"],
            "owned": False,
            "accessToken": "user-token",
            "connections": [{
                "uri": "https://server-1.plex.direct:32400",
                "protocol": "https",
                "address": "server-1.plex.direct",
                "port": 32400,
                "local": False,
                "secure": True,
            }],
        }
        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch("backend.routes.auth.plex_auth.poll_pin", return_value="user-token"),
            patch("backend.routes.auth.plex_auth.get_account") as get_account,
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=[shared_server],
            ),
        ):
            create_pin.return_value = {
                "id": 44,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=IJKL",
                "expiresAt": time.time() + 600,
            }
            get_account.return_value = {
                "id": "101",
                "username": "plex-friend",
                "title": "Plex Friend",
                "email": "friend@example.com",
                "thumb": "",
            }
            flow_token = self.client.post(
                "/api/auth/plex/start", json={"purpose": "login"}
            ).get_json()["flowToken"]
            response = self.client.post(
                "/api/auth/plex/poll", json={"flowToken": flow_token}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["role"], "user")
        self.assertEqual(response.get_json()["authProvider"], "plex")
        with db() as connection:
            saved = connection.execute(
                "SELECT plex_id FROM users WHERE username = 'plex-friend'"
            ).fetchone()
        self.assertEqual(saved["plex_id"], "101")

    def test_legacy_plex_owner_must_link_the_local_admin_before_sso(self):
        csrf_token = self.register()
        save_service("plex", {
            "url": "http://plex:32400",
            "token": "owner-token",
            "machineIdentifier": "server-1",
            "libraries": [{"id": "1", "title": "Music"}],
            "librarySectionIds": ["1"],
        })
        self.client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": csrf_token}
        )
        owned_server = {
            "name": "Music Plex",
            "product": "Plex Media Server",
            "clientIdentifier": "server-1",
            "provides": ["server"],
            "owned": True,
            "accessToken": "owner-token",
            "connections": [{
                "uri": "http://plex:32400",
                "protocol": "http",
                "address": "plex",
                "port": 32400,
                "local": True,
                "secure": False,
            }],
        }
        with (
            patch("backend.routes.auth.plex_auth.create_pin") as create_pin,
            patch("backend.routes.auth.plex_auth.poll_pin", return_value="owner-token"),
            patch("backend.routes.auth.plex_auth.get_account") as get_account,
            patch(
                "backend.routes.auth.plex_auth.get_resources",
                return_value=[owned_server],
            ),
        ):
            create_pin.return_value = {
                "id": 45,
                "authorizationUrl": "https://app.plex.tv/auth/#!?code=MNOP",
                "expiresAt": time.time() + 600,
            }
            get_account.return_value = {
                "id": "102",
                "username": "plex-owner",
                "title": "Plex Owner",
                "email": "owner@example.com",
                "thumb": "",
            }
            flow_token = self.client.post(
                "/api/auth/plex/start", json={"purpose": "login"}
            ).get_json()["flowToken"]
            response = self.client.post(
                "/api/auth/plex/poll", json={"flowToken": flow_token}
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("local administrator", response.get_json()["error"])
        with db() as connection:
            users = connection.execute(
                "SELECT username, plex_id FROM users"
            ).fetchall()
            remaining_flows = connection.execute(
                "SELECT COUNT(*) FROM plex_auth_flows"
            ).fetchone()[0]
        self.assertEqual([(row["username"], row["plex_id"]) for row in users], [
            ("test-user", None),
        ])
        self.assertEqual(remaining_flows, 0)

    def test_registration_requires_one_time_admin_invitation_after_setup(self):
        csrf_token = self.register()
        invitation_response = self.client.post(
            "/api/account/invitations",
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(invitation_response.status_code, 201)
        invitation_path = invitation_response.get_json()["path"]
        invitation_token = parse_qs(urlparse(invitation_path).query)["invite"][0]

        with db() as connection:
            stored = connection.execute(
                "SELECT token_hash FROM account_invitations"
            ).fetchone()["token_hash"]
        self.assertNotEqual(stored, invitation_token)

        invited_client = self.app.test_client()
        invited = invited_client.post(
            "/api/auth/register",
            json={
                "username": "invited-user",
                "password": "another-secure-password",
                "invitationToken": invitation_token,
            },
        )
        self.assertEqual(invited.status_code, 201)
        self.assertEqual(invited.get_json()["role"], "user")

        reused = self.app.test_client().post(
            "/api/auth/register",
            json={
                "username": "uninvited-user",
                "password": "another-secure-password",
                "invitationToken": invitation_token,
            },
        )
        self.assertEqual(reused.status_code, 403)

    def test_open_registration_is_rejected_after_owner_exists(self):
        self.register()
        response = self.app.test_client().post(
            "/api/auth/register",
            json={
                "username": "uninvited-user",
                "password": "another-secure-password",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_remember_me_creates_a_permanent_session(self):
        csrf_token = self.register()
        self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf_token},
        )
        response = self.client.post(
            "/api/auth/login",
            json={
                "username": "test-user",
                "password": "a-secure-password",
                "remember": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as saved_session:
            self.assertTrue(saved_session.permanent)

    def test_blank_general_password_preserves_the_existing_password(self):
        csrf_token = self.register()
        saved = self.client.post(
            "/api/account/general",
            json={"username": "test-user", "password": ""},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(saved.status_code, 200)

        signed_out = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(signed_out.status_code, 200)

        signed_in = self.client.post(
            "/api/auth/login",
            json={"username": "test-user", "password": "a-secure-password"},
        )
        self.assertEqual(signed_in.status_code, 200)

    def test_csrf_protects_authenticated_writes(self):
        token = self.register()
        rejected = self.client.post("/api/auth/logout")
        self.assertEqual(rejected.status_code, 403)
        accepted = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(accepted.status_code, 200)
        expired = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.get_json()["error"], "Sign in is required.")

    def test_authenticated_route_loads_the_user_once(self):
        self.register()
        original_get_user = security.get_user
        with patch("backend.security.get_user", wraps=original_get_user) as get_user:
            response = self.client.get("/api/account/settings")

        self.assertEqual(response.status_code, 200)
        get_user.assert_called_once()
