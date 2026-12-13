from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import json
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch

import requests

from backend import track_search_index
from backend.api_cache import (
    cache_db,
    commit_json_responses,
    get_cache_document,
)
from backend.services import (
    musicbrainz,
)
from backend.workers import artist_metadata as artist_metadata_worker
from backend.workers import plex_metadata as plex_metadata_worker
from tests.helpers import DatabaseTestCase


class PlexMetadataWorkerTests(unittest.TestCase):
    def setUp(self):
        with plex_metadata_worker.queue_lock:
            plex_metadata_worker.queued_artist_ids.clear()
            plex_metadata_worker.queued_release_ids.clear()
            plex_metadata_worker.queued_track_ids.clear()
            plex_metadata_worker.full_enrichment_requested = False
            plex_metadata_worker.job_state.update(
                running=False, queued=0, completed=0, total=0, phase="idle",
            )
        plex_metadata_worker.wake_requested.clear()

    @patch("backend.workers.plex_metadata.plex.apply_release_group_mappings")
    @patch("backend.workers.plex_metadata.plex.unresolved_musicbrainz_releases")
    @patch("backend.workers.plex_metadata.musicbrainz.release_track_metadata")
    def test_release_ids_are_resolved_to_release_groups_in_background(
        self, musicbrainz_get, unresolved, apply_mappings
    ):
        unresolved.return_value = [{"musicbrainzReleaseId": "release-1"}]
        musicbrainz_get.return_value = {
            "release-group": {"id": "release-group-1"},
            "artist-credit": [{"artist": {"id": "artist-1"}}],
        }

        plex_metadata_worker._resolve_release_groups({"url": "http://plex"})

        musicbrainz_get.assert_called_once_with(
            "release-1",
            priority="background",
        )
        apply_mappings.assert_called_once_with(
            {"url": "http://plex"},
            {"release-1": "release-group-1"},
            artist_mappings={"release-1": "artist-1"},
            release_metadata={"release-1": musicbrainz_get.return_value},
        )

    @patch("backend.workers.plex_metadata.plex.music_library")
    @patch("backend.workers.plex_metadata.musicbrainz.get")
    def test_plex_artist_discography_uses_the_normal_metadata_cache(
        self, musicbrainz_get, music_library
    ):
        music_library.return_value = [{"musicbrainzId": "artist-1"}]
        musicbrainz_get.side_effect = [
            {"id": "artist-1"},
            {"release-groups": [], "release-group-count": 0},
        ]

        plex_metadata_worker._warm_artist_discographies({"url": "http://plex"})

        self.assertEqual(musicbrainz_get.call_count, 2)
        musicbrainz_get.assert_any_call(
            "/artist/artist-1", "url-rels+genres", priority="background"
        )
        musicbrainz_get.assert_any_call(
            "/release-group",
            "",
            priority="background",
            artist="artist-1",
            limit=100,
            offset=0,
        )

    @patch("backend.workers.plex_metadata.plex.music_library")
    @patch("backend.workers.plex_metadata.musicbrainz.get")
    def test_targeted_artist_enrichment_does_not_walk_the_plex_library(
        self, musicbrainz_get, music_library
    ):
        musicbrainz_get.side_effect = [
            {"id": "artist-2"},
            {"release-groups": [], "release-group-count": 0},
        ]

        plex_metadata_worker._warm_artist_discographies(
            {"url": "http://plex"}, {"artist-2"}
        )

        music_library.assert_not_called()
        musicbrainz_get.assert_any_call(
            "/artist/artist-2", "url-rels+genres", priority="background"
        )

    @patch("backend.workers.plex_metadata.musicbrainz.get")
    def test_various_artists_does_not_warm_the_global_compilation_catalogue(self, get):
        get.return_value = {"name": "Various Artists"}
        plex_metadata_worker._warm_artist_discographies(
            {"url": "http://plex"}, {plex_metadata_worker.VARIOUS_ARTISTS_ID}
        )
        get.assert_called_once_with(
            f"/artist/{plex_metadata_worker.VARIOUS_ARTISTS_ID}",
            "url-rels+genres", priority="background",
        )
        self.assertEqual(plex_metadata_worker.status()["completed"], 1)

    @patch("backend.workers.plex_metadata.MAX_DISCOGRAPHY_PAGES_PER_ARTIST", 2)
    def test_large_warmup_is_bounded_and_continues_to_the_next_artist(self):
        observed_phases = []

        def get(path, _inc, **kwargs):
            if path.startswith("/artist/"):
                return {"name": path.rsplit("/", 1)[-1]}
            observed_phases.append(plex_metadata_worker.status()["phase"])
            if kwargs["artist"] == "large":
                return {
                    "release-groups": [{"id": f"group-{kwargs['offset']}"}],
                    "release-group-count": 100000,
                    "release-group-offset": kwargs["offset"],
                }
            return {"release-groups": [], "release-group-count": 0}

        with (
            patch.object(plex_metadata_worker.musicbrainz, "get", side_effect=get) as fetch,
            self.assertLogs("backend.workers.plex_metadata", level="WARNING"),
        ):
            plex_metadata_worker._warm_artist_discographies({}, {"large", "small"})
        self.assertEqual(fetch.call_count, 5)
        self.assertEqual(observed_phases, [
            "artist discographies · large · page 1",
            "artist discographies · large · page 2",
            "artist discographies · small · page 1",
        ])
        self.assertEqual(plex_metadata_worker.status()["completed"], 2)

    def test_invalid_discography_pagination_does_not_loop(self):
        for second_page in (
            {"release-groups": [{"id": "same"}], "release-group-count": 100000},
            {"release-groups": [{"id": "other"}], "release-group-count": 100000,
             "release-group-offset": 0},
        ):
            with (
                self.subTest(page=second_page),
                patch.object(plex_metadata_worker.musicbrainz, "get", side_effect=[
                    {"name": "artist"},
                    {"release-groups": [{"id": "same"}], "release-group-count": 100000},
                    second_page,
                ]) as get,
                self.assertLogs("backend.workers.plex_metadata", level="WARNING"),
            ):
                plex_metadata_worker._warm_artist_discographies({}, {"artist"})
            self.assertEqual(get.call_count, 3)
            self.assertEqual(plex_metadata_worker.status()["completed"], 1)

    def test_owned_tracks_are_enriched_before_optional_discographies(self):
        calls = Mock()
        config = {"url": "http://plex"}
        with (
            patch.object(plex_metadata_worker, "get_service", return_value=config),
            patch.object(plex_metadata_worker, "_resolve_release_groups", return_value={"inferred"}) as releases,
            patch.object(plex_metadata_worker, "_resolve_tracks") as tracks,
            patch.object(plex_metadata_worker, "_warm_artist_discographies") as artists,
        ):
            calls.attach_mock(releases, "releases")
            calls.attach_mock(tracks, "tracks")
            calls.attach_mock(artists, "artists")
            plex_metadata_worker._run_enrichment({"existing"}, {"release"}, {"track"})
        self.assertEqual([call[0] for call in calls.mock_calls], ["releases", "tracks", "artists"])
        artists.assert_called_once_with(config, {"existing", "inferred"})
        self.assertFalse(plex_metadata_worker.status()["running"])
        self.assertEqual(plex_metadata_worker.status()["phase"], "idle")

    @patch("backend.workers.plex_metadata.plex.unresolved_musicbrainz_releases")
    @patch("backend.workers.plex_metadata.plex.apply_release_group_mappings")
    @patch("backend.workers.plex_metadata.musicbrainz.release_track_metadata")
    def test_targeted_release_enrichment_does_not_walk_unresolved_inventory(
        self, musicbrainz_get, apply_mappings, unresolved
    ):
        musicbrainz_get.return_value = {
            "release-group": {"id": "release-group-2"},
            "artist-credit": [{"artist": {"id": "artist-2"}}],
        }

        plex_metadata_worker._resolve_release_groups(
            {"url": "http://plex"}, {"release-2"}
        )

        unresolved.assert_not_called()
        apply_mappings.assert_called_once_with(
            {"url": "http://plex"},
            {"release-2": "release-group-2"},
            artist_mappings={"release-2": "artist-2"},
            release_metadata={"release-2": musicbrainz_get.return_value},
        )

    @patch("backend.workers.plex_metadata.wake_requested.set")
    def test_enrichment_queue_deduplicates_targets_and_keeps_manual_full_pass(
        self, wake
    ):
        plex_metadata_worker.request_enrichment(
            artist_ids=["artist-1", "artist-1"],
            release_ids=["release-1"],
        )
        plex_metadata_worker.request_enrichment(
            artist_ids=["artist-1"],
            release_ids=["release-1"],
        )

        self.assertEqual(plex_metadata_worker.queued_artist_ids, {"artist-1"})
        self.assertEqual(plex_metadata_worker.queued_release_ids, {"release-1"})
        self.assertEqual(plex_metadata_worker.job_state["queued"], 2)

        plex_metadata_worker.request_enrichment()

        self.assertTrue(plex_metadata_worker.full_enrichment_requested)
        self.assertEqual(plex_metadata_worker.job_state["queued"], 1)
        self.assertEqual(wake.call_count, 3)


class ArtistMetadataWorkerTests(DatabaseTestCase):
    artist_id = "11111111-1111-1111-1111-111111111111"

    def _cache_value(self, key):
        with cache_db() as connection:
            row = connection.execute(
                "SELECT value FROM api_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        return json.loads(row["value"]) if row else None

    @patch("backend.workers.artist_metadata._cached_discography_page")
    def test_click_queue_deduplicates_artist_and_requires_cached_discography(
        self, cached_page
    ):
        cached_page.return_value = {
            "release-groups": [],
            "release-group-count": 0,
        }

        first = artist_metadata_worker.request_revalidation(self.artist_id)
        second = artist_metadata_worker.request_revalidation(self.artist_id)

        self.assertTrue(first["polling"])
        self.assertEqual(first["status"], "queued")
        self.assertTrue(second["polling"])
        self.assertEqual(
            artist_metadata_worker.queued_artist_ids,
            {self.artist_id},
        )
        cached_page.assert_called_once_with(self.artist_id)

    @patch("backend.workers.artist_metadata.track_search_index.artist_track_snapshot_info")
    @patch("backend.workers.artist_metadata.musicbrainz.artist_entity_counts")
    @patch("backend.workers.artist_metadata.musicbrainz.get")
    def test_equal_count_records_check_without_full_refresh(
        self, get, counts, snapshot,
    ):
        get.return_value = {
            "release-groups": [{"id": "cached"}], "release-group-count": 1,
        }
        counts.return_value = {
            "releaseGroupCount": 1, "releaseCount": 2, "recordingCount": 3,
        }
        snapshot.return_value = {
            "release_count": 2, "recording_count": 3,
            "indexed_at": time.time(),
        }

        artist_metadata_worker._process_artist(self.artist_id)

        get.assert_called_once()
        counts.assert_called_once_with(self.artist_id, priority="background")
        state = get_cache_document(
            artist_metadata_worker.STATE_NAMESPACE,
            self.artist_id,
        )
        self.assertEqual(state["outcome"], "unchanged")
        self.assertEqual(state["cachedCount"], 1)
        self.assertEqual(state["observedCount"], 1)
        self.assertGreater(state["nextCheckAt"], state["lastCheckedAt"])

        get.reset_mock()
        result = artist_metadata_worker.request_revalidation(self.artist_id)
        self.assertFalse(result["polling"])
        self.assertEqual(result["status"], "unchanged")
        get.assert_not_called()

    @patch("backend.workers.artist_metadata._refresh_artist_tracks")
    @patch("backend.workers.artist_metadata.track_search_index.artist_track_snapshot_info")
    @patch("backend.workers.artist_metadata.musicbrainz.artist_entity_counts")
    @patch("backend.workers.artist_metadata.musicbrainz.get")
    def test_recording_count_change_rebuilds_tracks_without_album_refresh(
        self, get, counts, snapshot, refresh_tracks,
    ):
        get.return_value = {"release-groups": [], "release-group-count": 0}
        counts.return_value = {
            "releaseGroupCount": 0, "releaseCount": 1, "recordingCount": 2,
        }
        snapshot.return_value = {
            "release_count": 1, "recording_count": 1,
            "indexed_at": time.time(),
        }

        artist_metadata_worker._process_artist(self.artist_id)

        refresh_tracks.assert_called_once_with(self.artist_id, counts.return_value)
        get.assert_called_once()
        self.assertEqual(
            get_cache_document(
                artist_metadata_worker.STATE_NAMESPACE, self.artist_id,
            )["outcome"], "unchanged",
        )

    def test_newly_cached_discography_does_not_trigger_redundant_probe(self):
        page = {"release-groups": [], "release-group-count": 0}
        commit_json_responses([musicbrainz.metadata_cache_record(
            "/release-group",
            "aliases",
            page,
            artist=self.artist_id,
            limit=100,
            offset=0,
        )])

        result = artist_metadata_worker.request_revalidation(self.artist_id)

        self.assertTrue(result["polling"])
        self.assertEqual(result["status"], "queued")
        self.assertEqual(
            artist_metadata_worker.forced_track_artist_ids, {self.artist_id},
        )

    @patch("backend.workers.artist_metadata._cached_discography_page")
    def test_failed_initial_track_build_honors_retry_cooldown(self, cached_page):
        cached_page.return_value = {
            "release-groups": [], "release-group-count": 0,
        }
        artist_metadata_worker._record_failure(self.artist_id)

        result = artist_metadata_worker.request_revalidation(self.artist_id)

        self.assertFalse(result["polling"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(artist_metadata_worker.queued_artist_ids, set())

    @patch(
        "backend.workers.artist_metadata.track_search_index."
        "replace_musicbrainz_artist_discography"
    )
    @patch("backend.workers.artist_metadata._refresh_artist_tracks")
    @patch("backend.workers.artist_metadata.musicbrainz.artist_entity_counts")
    @patch("backend.workers.artist_metadata.musicbrainz.get")
    def test_changed_count_refreshes_pages_then_artist_and_removes_old_pages(
        self, get, counts, refresh_tracks, replace_discography
    ):
        counts.return_value = {
            "releaseGroupCount": 102, "releaseCount": 120,
            "recordingCount": 130,
        }
        old_offset = 200
        old_key = musicbrainz.metadata_cache_key(
            "/release-group",
            "aliases",
            artist=self.artist_id,
            limit=100,
            offset=old_offset,
        )
        commit_json_responses([musicbrainz.metadata_cache_record(
            "/release-group",
            "aliases",
            {"release-groups": [{"id": "obsolete"}], "release-group-count": 201},
            artist=self.artist_id,
            limit=100,
            offset=old_offset,
        )])
        first_page_groups = [
            {"id": f"group-{index}", "title": f"Group {index}"}
            for index in range(100)
        ]
        second_page_groups = [
            {"id": "group-100", "title": "Group 100"},
            {"id": "group-101", "title": "Group 101"},
        ]
        get.side_effect = [
            {"release-groups": [], "release-group-count": 201},
            {
                "release-groups": first_page_groups,
                "release-group-count": 102,
            },
            {
                "release-groups": second_page_groups,
                "release-group-count": 102,
            },
            {
                "id": self.artist_id,
                "name": "Fresh Artist",
                "relations": [],
                "genres": [],
            },
        ]

        artist_metadata_worker._process_artist(self.artist_id)

        paths = [call.args[0] for call in get.call_args_list]
        self.assertEqual(paths, [
            "/release-group",
            "/release-group",
            "/release-group",
            f"/artist/{self.artist_id}",
        ])
        staged_calls = get.call_args_list[1:]
        self.assertTrue(all(
            call.kwargs["priority"] == "background"
            and call.kwargs["force_refresh"]
            and not call.kwargs["cache_response"]
            for call in staged_calls
        ))
        self.assertEqual(get.call_args_list[1].kwargs["offset"], 0)
        self.assertEqual(get.call_args_list[2].kwargs["offset"], 100)
        refresh_tracks.assert_called_once_with(self.artist_id, counts.return_value)
        self.assertIsNone(self._cache_value(old_key))

        artist_key = musicbrainz.metadata_cache_key(
            f"/artist/{self.artist_id}",
            "aliases+url-rels+genres",
        )
        self.assertEqual(
            self._cache_value(artist_key)["name"],
            "Fresh Artist",
        )
        state = get_cache_document(
            artist_metadata_worker.STATE_NAMESPACE,
            self.artist_id,
        )
        self.assertEqual(state["outcome"], "refreshed")
        self.assertEqual(state["cachedCount"], 102)
        self.assertEqual(state["observedCount"], 102)
        replace_discography.assert_called_once()
        self.assertEqual(replace_discography.call_args.args[0], self.artist_id)
        self.assertEqual(len(replace_discography.call_args.args[1]), 2)
        self.assertIn(
            old_key,
            replace_discography.call_args.kwargs["obsolete_cache_keys"],
        )

    @patch(
        "backend.workers.artist_metadata.track_search_index."
        "replace_musicbrainz_artist_discography",
        side_effect=sqlite3.OperationalError("index is busy"),
    )
    @patch("backend.workers.artist_metadata.commit_json_responses")
    @patch(
        "backend.workers.artist_metadata._stage_artist_refresh",
        return_value=([], set(), 2, []),
    )
    def test_index_reconciliation_failure_does_not_discard_completed_refresh(
        self, stage_refresh, commit_responses, replace_discography
    ):
        result = artist_metadata_worker.refresh_artist_metadata(
            self.artist_id,
            "background",
            cached_count=1,
        )

        self.assertEqual(result["count"], 2)
        commit_responses.assert_called_once_with([], delete_keys=set())
        replace_discography.assert_called_once()
        state = get_cache_document(
            artist_metadata_worker.STATE_NAMESPACE,
            self.artist_id,
        )
        self.assertEqual(state["outcome"], "refreshed")
        self.assertEqual(state["cachedCount"], 2)

    @patch("backend.workers.artist_metadata.musicbrainz.get")
    def test_failed_staged_refresh_preserves_previous_cache(self, get):
        old_page = {
            "release-groups": [{"id": "old-group"}],
            "release-group-count": 1,
        }
        old_artist = {
            "id": self.artist_id,
            "name": "Old Artist",
        }
        page_key = musicbrainz.metadata_cache_key(
            "/release-group",
            "aliases",
            artist=self.artist_id,
            limit=100,
            offset=0,
        )
        artist_key = musicbrainz.metadata_cache_key(
            f"/artist/{self.artist_id}",
            "aliases+url-rels+genres",
        )
        commit_json_responses([
            musicbrainz.metadata_cache_record(
                "/release-group",
                "aliases",
                old_page,
                artist=self.artist_id,
                limit=100,
                offset=0,
            ),
            musicbrainz.metadata_cache_record(
                f"/artist/{self.artist_id}",
                "aliases+url-rels+genres",
                old_artist,
            ),
        ])
        get.side_effect = [
            old_page,
            {
                "release-groups": [
                    {"id": "new-one"},
                    {"id": "new-two"},
                ],
                "release-group-count": 2,
            },
            requests.Timeout("artist lookup timed out"),
        ]

        with self.assertRaises(requests.Timeout):
            artist_metadata_worker.refresh_artist_metadata(
                self.artist_id,
                "background",
            )

        self.assertEqual(self._cache_value(page_key), old_page)
        self.assertEqual(self._cache_value(artist_key), old_artist)

    @patch("backend.workers.artist_metadata.time.time", return_value=1_000)
    def test_failure_uses_retry_cooldown(self, now):
        artist_metadata_worker._record_failure(self.artist_id)

        state = get_cache_document(
            artist_metadata_worker.STATE_NAMESPACE,
            self.artist_id,
        )
        self.assertEqual(state["outcome"], "failed")
        self.assertEqual(
            state["nextCheckAt"],
            1_000
            + artist_metadata_worker.MUSICBRAINZ_ARTIST_REVALIDATION_RETRY_INTERVAL,
        )

    @patch("backend.workers.artist_metadata.musicbrainz.get")
    def test_track_refresh_advances_by_actual_release_page_size(self, get):
        group_id = "22222222-2222-4222-8222-222222222222"
        releases = [
            {
                "id": f"44444444-4444-4444-8444-{number:012d}",
                "release-group": {"id": group_id},
                "media": [{"tracks": [{
                    "title": "じゃあな",
                    "recording": {
                        "id": "33333333-3333-4333-8333-333333333333",
                        "title": "じゃあな",
                    },
                }]}],
            }
            for number in range(2)
        ]
        get.side_effect = [
            {"release-count": 2, "releases": releases[:1]},
            {"release-count": 2, "releases": releases[1:]},
        ]

        artist_metadata_worker._refresh_artist_tracks(
            self.artist_id, {"recordingCount": 1},
        )

        self.assertEqual(
            [call.kwargs["offset"] for call in get.call_args_list], [0, 1],
        )
        self.assertEqual(
            track_search_index.artist_track_snapshot_info(self.artist_id)[
                "release_count"
            ], 2,
        )
        self.assertEqual(
            track_search_index.search_artist_tracks(self.artist_id, "jaana"),
            [{
                "normalized_title": track_search_index.normalize_text("じゃあな"),
                "release_group_mbid": group_id,
            }],
        )

    @patch("backend.workers.artist_metadata.musicbrainz.get")
    def test_incomplete_track_refresh_keeps_previous_snapshot(self, get):
        group_id = "22222222-2222-4222-8222-222222222222"
        old_release = {
            "id": "44444444-4444-4444-8444-444444444444",
            "release-group": {"id": group_id},
            "media": [{"tracks": [{"title": "Old song"}]}],
        }
        track_search_index.replace_artist_track_snapshot(
            self.artist_id, [old_release],
            release_count=1, recording_count=1,
        )
        get.side_effect = [
            {"release-count": 2, "releases": [old_release]},
            requests.Timeout("second page timed out"),
        ]

        with self.assertRaises(requests.Timeout):
            artist_metadata_worker._refresh_artist_tracks(
                self.artist_id, {"recordingCount": 2},
            )

        self.assertEqual(
            track_search_index.search_artist_tracks(self.artist_id, "Old song"),
            [{"normalized_title": "old song", "release_group_mbid": group_id}],
        )
        self.assertEqual(
            track_search_index.artist_track_snapshot_info(self.artist_id)[
                "recording_count"
            ], 1,
        )
