from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import time
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from backend.storage import (
    db,
    enqueue_lidarr_search,
)
from tests.helpers import DatabaseTestCase, Response


class LidarrRequestTests(DatabaseTestCase):
    artist_mbid = "11111111-1111-1111-1111-111111111111"
    album_mbid = "22222222-2222-2222-2222-222222222222"
    defaults = {
        "rootFolderPath": "/music",
        "qualityProfileId": 1,
        "metadataProfileId": 2,
        "monitor": "all",
        "monitorNewItems": "all",
        "tags": [3],
        "searchForMissingAlbums": True,
    }

    def lidarr_config(self):
        return {"defaults": self.defaults}

    @patch("backend.routes.settings.lidarr.options", return_value={"tags": []})
    def test_artist_preview_only_includes_monitor_and_search_defaults(self, options):
        self.register()
        for overrides, expected in (
            ({}, {"monitor": "all", "searchForMissingAlbums": True}),
            ({"monitor": "missing", "searchForMissingAlbums": False},
             {"monitor": "missing", "searchForMissingAlbums": False}),
        ):
            config = {"apiKey": "secret", "defaults": {"tags": [3], **overrides}}
            with patch("backend.routes.settings.get_service", return_value=config):
                response = self.client.get("/api/lidarr/options")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"tags": [], "artistDefaults": expected})
            options.assert_called_with(config)

    def request_history(self):
        with db() as connection:
            return connection.execute(
                "SELECT kind, mbid, name FROM request_history ORDER BY id"
            ).fetchall()

    @patch("backend.routes.requests._anime_request_context")
    def test_anime_context_does_not_reflect_unexpected_exception(self, context):
        context.side_effect = ValueError("sentinel-secret-provider-detail")
        response = self.client.post(
            "/api/request/release-group",
            json={"mbid": self.album_mbid, "animeSlug": "anime"},
            headers={"X-CSRF-Token": self.register()},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json(), {"error": "Invalid anime request context."})

    def test_already_queued_release_group_is_recorded_for_the_current_user(self):
        admin_csrf = self.register()
        with db() as connection:
            admin_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
            listener_id = connection.execute(
                "INSERT INTO users (username, password_hash, role, created_at) "
                "VALUES (?, ?, 'user', ?)",
                (
                    "queue-listener",
                    generate_password_hash("listener-password"),
                    time.time(),
                ),
            ).lastrowid
        enqueue_lidarr_search(
            admin_id,
            self.album_mbid,
            33,
            44,
            "Already Queued Album",
        )
        self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": admin_csrf},
        )
        login = self.client.post(
            "/api/auth/login",
            json={
                "username": "queue-listener",
                "password": "listener-password",
            },
        )

        response = self.client.post(
            "/api/request/release-group",
            json={
                "mbid": self.album_mbid,
                "animeSlug": "naruto",
                "animeName": "Naruto",
                "themeId": 1477,
                "themeLabel": "Opening 2",
                "songId": 1477,
                "songTitle": "Haruka Kanata",
            },
            headers={"X-CSRF-Token": login.get_json()["csrfToken"]},
        )

        self.assertEqual(response.status_code, 202)
        with db() as connection:
            listener_history = connection.execute(
                "SELECT name, anime_slug, anime_name, theme_id, theme_label, "
                "song_id, song_title FROM request_history "
                "WHERE user_id = ? AND mbid = ?",
                (listener_id, self.album_mbid),
            ).fetchall()
        self.assertEqual(
            [row["name"] for row in listener_history],
            ["Already Queued Album"],
        )
        self.assertEqual(listener_history[0]["anime_slug"], "naruto")
        self.assertEqual(listener_history[0]["theme_id"], 1477)
        self.assertEqual(listener_history[0]["song_title"], "Haruka Kanata")

    @patch("backend.services.release_requests.lidarr.lookup_album")
    @patch("backend.services.release_requests.get_service", return_value=None)
    def test_release_group_request_reports_unconfigured_lidarr_as_json(
        self, get_service, lookup_album
    ):
        response = self.client.post(
            "/api/request/release-group",
            json={"mbid": self.album_mbid},
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json(), {"error": "Lidarr is not configured."})
        get_service.assert_called_once_with("lidarr")
        lookup_album.assert_not_called()

    @patch("backend.routes.requests.lidarr.update_artists")
    @patch("backend.routes.requests.lidarr.add_artist")
    @patch("backend.routes.requests.lidarr.lookup_artist")
    @patch("backend.routes.requests.get_service")
    def test_artist_request_applies_defaults_and_records_history(
        self, get_service, lookup_artist, add_artist, update_artists
    ):
        get_service.return_value = self.lidarr_config()
        lookup_artist.return_value = Response(payload=[{
            "artistName": "Test Artist",
            "foreignArtistId": self.artist_mbid,
        }])
        add_artist.return_value = Response(201, {"id": 42, "artistName": "Test Artist"})
        update_artists.return_value = Response(202)

        response = self.client.post(
            "/api/request",
            json={"mbid": self.artist_mbid},
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 201)
        submitted = add_artist.call_args.args[0]
        self.assertEqual(submitted["rootFolderPath"], "/music")
        self.assertEqual(submitted["qualityProfileId"], 1)
        self.assertEqual(submitted["metadataProfileId"], 2)
        self.assertEqual(submitted["tags"], [3])
        update_artists.assert_called_once_with({
            "artistIds": [42],
            "monitorNewItems": "all",
        })
        history = self.request_history()
        self.assertEqual((history[0]["kind"], history[0]["mbid"]), ("artist", self.artist_mbid))

    @patch("backend.services.release_requests.notifications.queue_admin_request")
    @patch("backend.services.release_requests.lidarr_search_worker.request_work")
    @patch("backend.services.release_requests.enqueue_lidarr_search")
    @patch("backend.services.release_requests.lidarr.start_command")
    @patch("backend.services.release_requests.lidarr.add_album")
    @patch("backend.services.release_requests.lidarr.lookup_album")
    @patch("backend.services.release_requests.get_service")
    def test_new_album_persists_refresh_then_search_job(
        self, get_service, lookup_album, add_album, start_command,
        enqueue_search, request_work, queue_admin_request
    ):
        get_service.return_value = self.lidarr_config()
        lookup_album.return_value = Response(payload=[{
            "title": "Test Album",
            "foreignAlbumId": self.album_mbid,
            "artist": {"artistName": "Test Artist"},
            "albumType": "Album",
            "releaseDate": "2020-03-18T00:00:00Z",
        }])
        add_album.return_value = Response(201, {
            "id": 33,
            "artistId": 44,
            "title": "Test Album",
        })
        enqueue_search.return_value = True

        response = self.client.post(
            "/api/request/release-group",
            json={
                "mbid": self.album_mbid,
                "animeSlug": "naruto",
                "animeName": "Naruto",
                "themeId": 1477,
                "themeLabel": "Opening 2",
                "songId": 1477,
                "songTitle": "Haruka Kanata",
            },
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.get_json()["pending"])
        self.assertFalse(add_album.call_args.args[0]["addOptions"]["searchForNewAlbum"])
        user_id, mbid, album_id, artist_id, title = enqueue_search.call_args.args
        self.assertIsInstance(user_id, int)
        self.assertEqual((mbid, album_id, artist_id, title), (
            self.album_mbid, 33, 44, "Test Album",
        ))
        search_metadata = enqueue_search.call_args.kwargs["search_metadata"]
        self.assertTrue(any(item.get("title") == "Test Album" for item in search_metadata))
        self.assertEqual({key: value for key, value in enqueue_search.call_args.kwargs.items() if key != "search_metadata"}, {
            "artist_name": "Test Artist",
            "release_type": "Album",
            "release_date": "2020-03-18",
            "anime_slug": "naruto",
            "anime_name": "Naruto",
            "theme_id": 1477,
            "theme_label": "Opening 2",
            "song_id": 1477,
            "song_title": "Haruka Kanata",
        })
        queue_admin_request.assert_called_once_with(
            user_id,
            "test-user",
            self.album_mbid,
            "Test Album",
            "Test Artist",
        )
        self.assertEqual(response.get_json()["refreshType"], "album")
        request_work.assert_called_once_with()
        start_command.assert_not_called()

    @patch("backend.services.release_requests.lidarr_search_worker.request_work")
    @patch("backend.services.release_requests.enqueue_lidarr_search")
    @patch("backend.services.release_requests.lidarr.albums_by_release_group")
    @patch("backend.services.release_requests.lidarr.add_album")
    @patch("backend.services.release_requests.lidarr.lookup_album")
    @patch("backend.services.release_requests.get_service")
    def test_existing_incomplete_album_refreshes_before_search(
        self, get_service, lookup_album, add_album, albums_by_release_group,
        enqueue_search, request_work
    ):
        get_service.return_value = self.lidarr_config()
        lookup_album.return_value = Response(payload=[{
            "title": "Existing Album",
            "foreignAlbumId": self.album_mbid,
            "artist": {},
        }])
        add_album.return_value = Response(400, text="Album already exists")
        albums_by_release_group.return_value = Response(payload=[{
            "id": 77,
            "artistId": 44,
            "foreignAlbumId": self.album_mbid,
            "title": "Existing Album",
            "statistics": {"totalTrackCount": 10, "trackFileCount": 2},
        }])
        enqueue_search.return_value = True

        response = self.client.post(
            "/api/request/release-group",
            json={"mbid": self.album_mbid},
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.get_json()["pending"])
        enqueue_search.assert_called_once()
        self.assertEqual(
            enqueue_search.call_args.args[1:],
            (self.album_mbid, 77, 44, "Existing Album"),
        )
        request_work.assert_called_once_with()

    @patch("backend.services.release_requests.record_request")
    @patch("backend.services.release_requests.lidarr.albums_by_release_group")
    @patch("backend.services.release_requests.lidarr.add_album")
    @patch("backend.services.release_requests.lidarr.lookup_album")
    @patch("backend.services.release_requests.get_service")
    def test_fully_available_album_history_preserves_anime_context(
        self, get_service, lookup_album, add_album, albums_by_release_group,
        record_history
    ):
        get_service.return_value = self.lidarr_config()
        lookup_album.return_value = Response(payload=[{
            "title": "Theme Single",
            "foreignAlbumId": self.album_mbid,
            "artist": {"artistName": "Theme Artist"},
            "albumType": "Single",
            "releaseDate": "2026-01-02T00:00:00Z",
        }])
        add_album.return_value = Response(400, text="Album already exists")
        albums_by_release_group.return_value = Response(payload=[{
            "id": 77,
            "artistId": 44,
            "foreignAlbumId": self.album_mbid,
            "title": "Theme Single",
            "artist": {"artistName": "Theme Artist"},
            "statistics": {"totalTrackCount": 3, "trackFileCount": 3},
        }])

        response = self.client.post(
            "/api/request/release-group",
            json={
                "mbid": self.album_mbid,
                "animeSlug": "naruto",
                "animeName": "Naruto",
                "themeId": 1477,
                "themeLabel": "Opening 2",
                "songId": 1477,
                "songTitle": "Haruka Kanata",
            },
            headers={"X-CSRF-Token": self.register()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["alreadyExists"])
        self.assertEqual(record_history.call_args.args[1:4], (
            "release-group", self.album_mbid, "Theme Single"
        ))
        search_metadata = record_history.call_args.kwargs["search_metadata"]
        self.assertTrue(any(item.get("title") == "Theme Single" for item in search_metadata))
        self.assertEqual({key: value for key, value in record_history.call_args.kwargs.items() if key != "search_metadata"}, {
            "artist_name": "Theme Artist",
            "release_type": "Single",
            "release_date": "2026-01-02",
            "anime_slug": "naruto",
            "anime_name": "Naruto",
            "theme_id": 1477,
            "theme_label": "Opening 2",
            "song_id": 1477,
            "song_title": "Haruka Kanata",
        })

    @patch("backend.services.release_requests.lidarr_search_worker.request_work")
    @patch("backend.services.release_requests.enqueue_lidarr_search")
    @patch("backend.services.release_requests.lidarr.add_album")
    @patch("backend.services.release_requests.lidarr.lookup_album")
    @patch("backend.services.release_requests.get_service")
    def test_new_album_uses_album_refresh_regardless_of_artist_state(
        self, get_service, lookup_album, add_album, enqueue_search, request_work
    ):
        get_service.return_value = self.lidarr_config()
        lookup_album.return_value = Response(payload=[{
            "title": "New Album",
            "foreignAlbumId": self.album_mbid,
            "artist": {
                "id": 44,
                "artistName": "Existing Artist",
            },
        }])
        add_album.return_value = Response(201, {
            "id": 33,
            "artistId": 44,
            "title": "New Album",
        })
        enqueue_search.return_value = True

        response = self.client.post(
            "/api/request/release-group",
            json={
                "mbid": self.album_mbid,
                "artistMbid": self.artist_mbid,
                "artistInLidarr": False,
            },
            headers={
                "X-CSRF-Token": self.register(),
                "Referer": f"http://melodarr.test/artists/{self.artist_mbid}",
            },
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["refreshType"], "album")
        self.assertEqual(
            enqueue_search.call_args.args[1:],
            (self.album_mbid, 33, 44, "New Album"),
        )
        request_work.assert_called_once_with()
