from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from backend.services import (
    plex,
)
from tests.helpers import DatabaseTestCase


class LibraryRouteTests(DatabaseTestCase):
    def sign_in_as_invited_user(self):
        """Register the owner, then join and sign in as a non-admin account."""
        csrf = self.register()
        invitation = self.client.post(
            "/api/account/invitations", headers={"X-CSRF-Token": csrf}
        )
        token = parse_qs(urlparse(invitation.get_json()["path"]).query)["invite"][0]
        self.client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
        response = self.client.post(
            "/api/auth/register",
            json={
                "username": "invited-user",
                "password": "another-secure-password",
                "invitationToken": token,
            },
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["role"], "user")

    @patch("backend.routes.library.plex.library_snapshot")
    @patch("backend.routes.library.plex.cached_library_snapshot")
    @patch("backend.routes.library.get_service")
    def test_invited_users_read_the_cached_library_without_a_scan(
        self, get_service_mock, cached_snapshot, live_snapshot
    ):
        get_service_mock.return_value = {"url": "http://plex:32400", "token": "token"}
        cached_snapshot.return_value = {
            "artists": [{
                "name": "alpha",
                "sortName": "The Alpha",
                "section": "Music",
                "musicbrainzId": "11111111-1111-1111-1111-111111111111",
                "artwork": "/api/artwork/plex-artist/1",
                "url": "https://app.plex.tv/",
                "thumb": "/library/metadata/1/thumb",
                "guids": ["plex://artist/1"],
                "plexGuid": "plex://artist/1",
                "key": "/library/metadata/1/children",
            }],
            "releaseGroups": [{"name": "An album"}],
            "scannedAt": 1234,
        }
        self.sign_in_as_invited_user()

        response = self.client.get("/api/library")

        self.assertEqual(response.status_code, 200)
        live_snapshot.assert_not_called()
        payload = response.get_json()
        self.assertEqual(payload["artistCount"], 1)
        self.assertEqual(payload["releaseGroupCount"], 1)
        # Plex GUIDs and internal keys stay on the server.
        self.assertEqual(
            set(payload["artists"][0]),
            {"name", "sortName", "section", "musicbrainzId", "artwork", "url"},
        )
        self.assertEqual(payload["artists"][0]["sortName"], "The Alpha")
        self.assertTrue(response.headers.get("ETag"))

    @patch("backend.routes.library.plex.library_snapshot")
    @patch("backend.routes.library.plex.cached_library_snapshot")
    @patch("backend.routes.library.get_service")
    def test_stale_cache_falls_back_to_a_current_snapshot(
        self, get_service_mock, cached_snapshot, live_snapshot
    ):
        get_service_mock.return_value = {"url": "http://plex:32400", "token": "token"}
        cached_snapshot.return_value = {
            "snapshotVersion": plex.SNAPSHOT_VERSION - 1,
            "artists": [{"name": "Album incorrectly cached as an artist"}],
            "releaseGroups": [{"name": "Album"}],
        }
        live_snapshot.return_value = {
            "snapshotVersion": plex.SNAPSHOT_VERSION,
            "artists": [{"name": "Correct Artist"}],
            "releaseGroups": [{"name": "Album"}],
        }
        self.register()

        response = self.client.get("/api/library")

        self.assertEqual(response.status_code, 200)
        live_snapshot.assert_called_once()
        self.assertEqual(
            [artist["name"] for artist in response.get_json()["artists"]],
            ["Correct Artist"],
        )

    @patch("backend.routes.library.plex.library_snapshot")
    @patch("backend.routes.library.plex.cached_library_snapshot")
    @patch("backend.routes.library.get_service")
    def test_empty_cache_falls_back_to_a_live_scan(
        self, get_service_mock, cached_snapshot, live_snapshot
    ):
        get_service_mock.return_value = {"url": "http://plex:32400", "token": "token"}
        cached_snapshot.return_value = {"artists": [], "releaseGroups": []}
        live_snapshot.return_value = {
            "artists": [{"name": "alpha"}],
            "releaseGroups": [],
        }
        self.register()

        response = self.client.get("/api/library")

        self.assertEqual(response.status_code, 200)
        live_snapshot.assert_called_once()
        self.assertEqual(response.get_json()["artistCount"], 1)


class LibraryIndexMemoizationTests(DatabaseTestCase):
    def test_snapshot_is_parsed_once_per_request(self):
        config = {"url": "http://plex:32400", "token": "token"}
        snapshot = {
            "artists": [{
                "name": "alpha",
                "musicbrainzId": "11111111-1111-1111-1111-111111111111",
                "ratingKey": "10",
            }],
            "releaseGroups": [{
                "name": "An album",
                "ratingKey": "20",
                "musicbrainzReleaseGroupId": "22222222-2222-2222-2222-222222222222",
            }],
        }
        with patch(
            "backend.services.plex.get_cache_document", return_value=snapshot
        ) as read:
            with self.app.test_request_context("/"):
                first = plex.cached_library_index(config)
                second = plex.cached_library_index(config)

        self.assertIs(first, second)
        read.assert_called_once()
        self.assertEqual(
            set(first["artistsByMbid"]), {"11111111-1111-1111-1111-111111111111"}
        )
        self.assertEqual(
            set(first["releaseGroupsByMbid"]),
            {"22222222-2222-2222-2222-222222222222"},
        )
        self.assertEqual(set(first["artistsByRatingKey"]), {"10"})
        self.assertEqual(set(first["releaseGroupsByRatingKey"]), {"20"})
