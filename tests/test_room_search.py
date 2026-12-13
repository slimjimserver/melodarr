"""Progressive Room search using the real Plex index and opaque queue choices."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch
from uuid import UUID

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend import cache_memo, storage, track_search_index
from backend.search import service
from backend.services import plex, room_artwork, rooms
from tests.test_rooms import CONFIG, OTHER, RECORDING, RELEASE, RoomTestCase

STREAM = "application/x-ndjson"


def plex_track(key, title="Room song", recording=RECORDING, **fields):
    return {
        "ratingKey": str(key), "key": f"/library/metadata/{key}", "librarySectionId": "1",
        "title": title, "trackArtist": "Room artist", "albumTitle": "Room album",
        "musicbrainzRecordingId": recording, "musicbrainzReleaseGroupId": RELEASE,
        **fields,
    }


def catalog_track(recording=OTHER, title="Catalog song", status="downloading"):
    return {
        "id": RELEASE, "recordingMbid": recording, "name": "Room album",
        "matchedTrack": title, "matchedTrackArtist": "Room artist",
        "recordingState": {"status": status, "tracks": [{"path": "/private/music"}]},
        "plex": {"token": "do-not-expose"},
    }


class RoomSearchTests(RoomTestCase):
    def setUp(self):
        super().setUp()
        storage.save_service("plex", {**CONFIG, "librarySectionIds": ["1"]})
        self.room = self.start()
        self.path = f"/api/rooms/{self.room['code']}"
        self.room_id = rooms.room_by_code(self.room["code"])["id"]

    def index(self, *tracks):
        track_search_index.index_plex_library({"serverId": "server", "tracks": list(tracks)})

    def search(self, query="Room song", *, client=None, **params):
        response = (client or self.client).get(
            self.path + "/search", query_string={"q": query, **params},
            headers={"Accept": STREAM, "Accept-Encoding": "gzip"}, buffered=False,
        )
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, STREAM)
        self.assertIn("Accept", response.vary)
        self.assertEqual(response.headers["X-Accel-Buffering"], "no")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Content-Encoding", response.headers)
        return iter(response.response)

    def choice_count(self):
        with storage.db() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM room_choices WHERE room_id=?", (self.room_id,)
            ).fetchone()[0]

    def test_guest_can_queue_first_frame_while_catalog_is_blocked(self):
        self.index(
            plex_track(501), plex_track(502),
            plex_track(503, recording=OTHER, librarySectionId="2"),
        )
        guest, _, headers = self.guest(self.room)
        entered, release = Event(), Event()

        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("Guest could not add until catalog finished")
            return {"results": [catalog_track(RECORDING, "Room song", "ready"), catalog_track()]}

        with (
            patch.object(service, "search_room_tracks", side_effect=delayed) as catalog,
            patch.object(track_search_index, "plex_tracks_by_title", wraps=track_search_index.plex_tracks_by_title) as title,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            frames = self.search(client=guest, musicbrainz="1")
            initial = json.loads(next(frames))
            catalog.assert_not_called()
            self.assertEqual(initial["phase"], "plex")
            choice, = initial["results"]
            self.assertEqual((choice["title"], choice["state"]), ("Room song", "ready"))
            self.assertEqual(self.choice_count(), 1)
            pending = pool.submit(next, frames)
            try:
                self.assertTrue(entered.wait(5))
                response = self.post(self.path + "/entries", {"choiceId": choice["id"]}, guest, headers)
                self.assertEqual(response.status_code, 201, response.get_json())
                self.assertEqual(self.pms.items[-1]["ratingKey"], "501")
                self.acquire.assert_not_called()
                self.assertFalse(pending.done())
            finally:
                release.set()
            final = json.loads(pending.result(timeout=5))
            catalog.assert_called_once()
            self.assertTrue(catalog.call_args.kwargs["force_musicbrainz"])
            title.assert_called_once()
        self.assertEqual(final["phase"], "catalog")
        extra, = final["results"]
        self.assertEqual((extra["title"], extra["state"]), ("Catalog song", "requested"))
        self.assertEqual(list(frames), [])
        self.assertEqual(self.choice_count(), 2)
        for text in ("ratingKey", "do-not-expose", "/private/music", RECORDING, OTHER):
            self.assertNotIn(text, json.dumps([initial, final]))
        with storage.db() as connection:
            counts = connection.execute(
                "SELECT action, SUM(count) FROM room_rate_limits WHERE action LIKE 'search-%' GROUP BY action"
            )
            self.assertEqual(dict(counts), {"search-person": 1, "search-ip": 1})

    def test_artist_and_isrc_results_are_available_before_provider_work(self):
        self.index(
            plex_track(501, isrcs=["USUM71800139"]),
            plex_track(502, "Wrong library", OTHER, librarySectionId="2"),
        )
        for query in ("room artist", "USUM71800139", "Room song - Room artist"):
            with self.subTest(query=query), patch.object(
                service, "search_room_tracks", side_effect=service.SearchUnavailable("private details"),
            ) as catalog:
                frames = self.search(query)
                first = json.loads(next(frames))
                catalog.assert_not_called()
                self.assertEqual([row["title"] for row in first["results"]], ["Room song"])
                final = json.loads(next(frames))
                self.assertEqual(final["results"], [])
                self.assertIn("error", final)
                self.assertNotIn("private details", final["error"])

    def test_artist_catalog_supplements_playable_choices_without_reissuing_ids(self):
        self.index(plex_track(501, recording=""))
        with patch.object(service, "search_room_tracks", return_value={
            "source": "artist_tracks", "results": [catalog_track(RECORDING, "Room song"), catalog_track()],
        }):
            first, final = map(json.loads, self.search("Room artist"))
        self.assertEqual([row["title"] for row in first["results"]], ["Room song"])
        self.assertEqual([row["title"] for row in final["results"]], ["Catalog song"])
        self.assertEqual(final["results"][0]["state"], "downloading")
        self.assertEqual(self.choice_count(), 2)

    def test_playable_search_uses_warm_artwork_without_loading_the_plex_snapshot(self):
        self.index(plex_track(501, albumRatingKey="12"))
        key = "plex-library-index:server"
        cache_memo.invalidate_document(key)
        self.addCleanup(cache_memo.invalidate_document, key)
        album = {"ratingKey": "12", "thumb": "/library/metadata/12/thumb/1"}
        fallback = f"{self.path}/artwork/{RELEASE}"
        with (
            patch.object(plex, "cached_library_snapshot", return_value={"releaseGroups": [album]}) as snapshot,
            patch.object(room_artwork, "artwork_cache_file", return_value=True),
            patch.object(service, "search_room_tracks", return_value={"results": []}),
        ):
            cold, _ = map(json.loads, self.search())
            snapshot.assert_not_called()
            self.assertEqual(cold["results"][0]["artwork"], fallback)
            plex.cached_library_index(CONFIG)
            warm, _ = map(json.loads, self.search())
            snapshot.assert_called_once()
            choice, = warm["results"]
            album_key = room_artwork.album_cache_key("server", album)
            self.assertEqual(choice["artwork"], f"{self.path}/plex-artwork/{album_key}?choice={choice['id']}")
            self.assertEqual(choice["artworkFallback"], fallback)

    def test_guest_can_load_only_the_cached_album_of_a_current_search_choice(self):
        self.index(plex_track(501, albumRatingKey="12"))
        guest, _, _ = self.guest(self.room)
        album = {"ratingKey": "12", "thumb": "/library/metadata/12/thumb/1"}
        album_key = room_artwork.album_cache_key("server", album)
        unrelated = "plex-album-" + "0" * 64
        with (
            patch.object(plex, "warm_library_index", return_value={"releaseGroupsByRatingKey": {"12": album}}),
            patch.object(room_artwork, "artwork_cache_file", return_value=True),
            patch.object(service, "search_room_tracks", return_value={"results": []}),
            patch("backend.routes.rooms.serve_cached_artwork", return_value=b"album") as serve,
            patch.object(rooms, "snapshot", side_effect=AssertionError("Should not rebuild the queue")),
        ):
            first, _ = map(json.loads, self.search(client=guest))
            choice, = first["results"]
            url = choice["artwork"]
            self.assertEqual(self.app.test_client().get(url).status_code, 403)
            self.assertEqual(guest.get(url).data, b"album")
            self.assertEqual(guest.get(url.replace(album_key, unrelated)).status_code, 404)
            self.assertEqual(guest.get(url.replace(choice["id"], "unknown")).status_code, 404)
            with storage.db() as connection:
                connection.execute("UPDATE room_choices SET expires_at=0 WHERE id=?", (choice["id"],))
            self.assertEqual(guest.get(url).status_code, 404)
            serve.assert_called_once_with(album_key, size="thumb")

    def test_mapped_copies_win_over_unmapped_in_either_order_without_merging_distinct_recordings(self):
        for mapped, unmapped in ((501, 502), (502, 501)):
            with self.subTest(mapped=mapped), patch.object(service, "search_room_tracks", return_value={
                "results": [catalog_track(RECORDING, "Room song"), catalog_track(OTHER, "Room song")],
            }):
                self.index(plex_track(mapped), plex_track(unmapped, recording=""), plex_track(503, recording=OTHER))
                first, final = map(json.loads, self.search())
                self.assertEqual(len(first["results"]), 2)
                self.assertEqual(final["results"], [])
                with storage.db() as connection:
                    copies = connection.execute(
                        "SELECT recording_mbid,plex_choice_rating_key FROM room_choices WHERE id IN (?,?)",
                        [row["id"] for row in first["results"]],
                    )
                    self.assertEqual(dict(copies), {RECORDING: str(mapped), OTHER: "503"})

    def test_unmapped_copy_after_artist_sample_does_not_duplicate_a_known_recording(self):
        self.index(*(plex_track(i) for i in range(501, 509)), plex_track(509, recording=""))
        with patch.object(service, "search_room_tracks", return_value={
            "source": "artist_tracks", "results": [catalog_track(RECORDING, "Room song")],
        }):
            first, final = map(json.loads, self.search("Room artist"))
        self.assertEqual(len(first["results"]), 1)
        self.assertEqual(final["results"], [])
        self.assertEqual(self.choice_count(), 1)

    def test_catalog_ready_recording_finds_plex_copy_when_title_differs(self):
        self.index(plex_track(501, "Alternate title"))
        with (
            patch.object(service, "search_room_tracks", return_value={
                "results": [catalog_track(RECORDING, "Room song", "ready")],
            }),
            patch.object(rooms, "_cleanup_choices", wraps=rooms._cleanup_choices) as prune,
        ):
            first, final = map(json.loads, self.search())
        prune.assert_called_once()
        self.assertEqual(first, {"phase": "plex", "results": []})
        choice, = final["results"]
        self.assertEqual((choice["title"], choice["state"]), ("Alternate title", "ready"))
        self.assertEqual(self.choice_count(), 1)

    def test_combined_result_limit_and_full_local_page_avoid_wasted_work(self):
        self.index(*(plex_track(i, recording=str(UUID(int=i))) for i in range(1, 25)))
        with patch.object(service, "search_room_tracks", return_value={
            "results": [catalog_track(), catalog_track(RECORDING, "Another title")],
        }) as catalog:
            first, final = map(json.loads, self.search())
            self.assertEqual((len(first["results"]), len(final["results"])), (24, 1))
            self.assertEqual(self.choice_count(), 25)
            self.index(*(plex_track(i, recording=str(UUID(int=i))) for i in range(1, 30)))
            first, final = map(json.loads, self.search())
            self.assertEqual((len(first["results"]), len(final["results"])), (25, 0))
            self.assertEqual(self.choice_count(), 50)
            catalog.assert_called_once()

    def test_stream_opt_in_cannot_bypass_participant_or_query_validation(self):
        path = self.path + "/search?q=song"
        with patch.object(service, "search_room_tracks") as catalog:
            stranger = self.app.test_client().get(path, headers={"Accept": STREAM})
            self.assertEqual(stranger.status_code, 403)
            invalid = self.client.get(self.path + "/search?q=x", headers={"Accept": STREAM})
            self.assertEqual(invalid.status_code, 400)
            catalog.assert_not_called()
        with patch.object(service, "search_room_tracks", side_effect=service.SearchUnavailable):
            for accept in ("*/*", "application/json", "application/x-ndjson;q=0, application/json"):
                response = self.client.get(path, headers={"Accept": accept})
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.mimetype, "application/json")
                self.assertIn("Accept", response.vary)

    def test_ended_room_does_not_persist_late_catalog_choices(self):
        with patch.object(service, "search_room_tracks", return_value={"results": [catalog_track()]}):
            frames = self.search()
            self.assertEqual(json.loads(next(frames))["phase"], "plex")
            self.assertEqual(self.post(self.path + "/end").status_code, 200)
            final = json.loads(next(frames))
        self.assertIn("error", final)
        self.assertEqual(final["results"], [])
        self.assertEqual(self.choice_count(), 0)

    def end_during_lookup(self, *args, **kwargs):
        rooms.end(self.room["code"], self.user["id"])
        return [plex_track(501)]

    def test_room_ending_during_initial_lookup_returns_http_error_before_headers(self):
        with (
            patch.object(rooms, "search_plex_tracks", side_effect=self.end_during_lookup),
            patch.object(service, "search_room_tracks") as catalog,
        ):
            response = self.client.get(self.path + "/search?q=song", headers={"Accept": STREAM})
            catalog.assert_not_called()
        self.assertEqual(response.status_code, 410)
        self.assertEqual(response.mimetype, "application/json")
        self.assertEqual(self.choice_count(), 0)

    def test_room_ending_during_last_plex_lookup_prevents_catalog_insert(self):
        with (
            patch.object(service, "search_room_tracks", return_value={"results": [catalog_track()]}),
            patch.object(rooms, "catalog_plex_tracks", side_effect=self.end_during_lookup),
        ):
            first, final = map(json.loads, self.search())
        self.assertEqual(first["results"], [])
        self.assertIn("error", final)
        self.assertEqual(final["results"], [])
        self.assertEqual(self.choice_count(), 0)

    def test_json_search_also_rechecks_room_after_last_lookup(self):
        with (
            patch.object(service, "search_room_tracks", return_value={"results": [catalog_track()]}),
            patch.object(rooms, "catalog_plex_tracks", side_effect=self.end_during_lookup),
        ):
            response = self.client.get(self.path + "/search?q=song")
        self.assertEqual(response.status_code, 410)
        self.assertEqual(self.choice_count(), 0)
