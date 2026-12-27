from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

import requests

from backend import api_cache
from backend.services import (
    musicbrainz,
)
from tests.helpers import Response


class MusicBrainzClientTests(unittest.TestCase):
    def setUp(self):
        self.original_next_request_at = musicbrainz._next_request_at
        self.original_critical_waiters = musicbrainz._critical_waiters
        self.original_interactive_waiters = musicbrainz._interactive_waiters
        self.original_prefetch_waiters = musicbrainz._prefetch_waiters
        self.original_critical_streak = musicbrainz._critical_streak
        self.original_critical_operations = musicbrainz._critical_operations
        self.original_critical_operation_deadlines = musicbrainz._critical_operation_deadlines
        self.original_background_failure_streak = (
            musicbrainz._background_failure_streak
        )
        self.original_background_resume_at = musicbrainz._background_resume_at
        self.original_background_failure_generation = (
            musicbrainz._background_failure_generation
        )
        musicbrainz._next_request_at = 0.0
        musicbrainz._critical_waiters = 0
        musicbrainz._interactive_waiters = 0
        musicbrainz._prefetch_waiters = 0
        musicbrainz._critical_streak = 0
        musicbrainz._critical_operations = 0
        musicbrainz._critical_operation_deadlines = {}
        musicbrainz._background_failure_streak = 0
        musicbrainz._background_resume_at = 0.0
        musicbrainz._background_failure_generation = 0
        if hasattr(musicbrainz._session_state, "session"):
            del musicbrainz._session_state.session

    def tearDown(self):
        musicbrainz._next_request_at = self.original_next_request_at
        musicbrainz._critical_waiters = self.original_critical_waiters
        musicbrainz._interactive_waiters = self.original_interactive_waiters
        musicbrainz._prefetch_waiters = self.original_prefetch_waiters
        musicbrainz._critical_streak = self.original_critical_streak
        musicbrainz._critical_operations = self.original_critical_operations
        musicbrainz._critical_operation_deadlines = self.original_critical_operation_deadlines
        musicbrainz._background_failure_streak = (
            self.original_background_failure_streak
        )
        musicbrainz._background_resume_at = self.original_background_resume_at
        musicbrainz._background_failure_generation = (
            self.original_background_failure_generation
        )
        if hasattr(musicbrainz._session_state, "session"):
            del musicbrainz._session_state.session

    @patch("backend.services.musicbrainz._wait_for_request_slot")
    @patch("backend.services.musicbrainz._http_get")
    @patch("backend.services.musicbrainz.configuration")
    def test_artist_count_probe_uses_one_paced_xml_lookup(
        self, configuration, http_get, wait_for_slot,
    ):
        mbid = "11111111-1111-4111-8111-111111111111"
        configuration.return_value = {
            "baseUrl": "https://musicbrainz.org/ws/2",
            "userAgent": "Melodarr Test/1.0",
            "requestIntervalMs": 1100,
        }
        http_get.return_value = Response(content=(
            f'<metadata xmlns="http://musicbrainz.org/ns/mmd-2.0#">'
            f'<artist id="{mbid}">'
            '<release-group-list count="57"/>'
            '<release-list count="181"/>'
            '<recording-list count="357"/>'
            '</artist></metadata>'
        ).encode())

        result = musicbrainz.artist_entity_counts(mbid)

        self.assertEqual(result, {
            "releaseGroupCount": 57,
            "releaseCount": 181,
            "recordingCount": 357,
        })
        wait_for_slot.assert_called_once_with("background", 1.1)
        http_get.assert_called_once()
        self.assertEqual(http_get.call_args.kwargs["params"]["fmt"], "xml")

    @patch("backend.services.musicbrainz.get_service")
    def test_configuration_normalizes_self_hosted_settings(self, get_service):
        get_service.return_value = {
            "baseUrl": "http://musicbrainz.local:5000/ws/2/",
            "userAgent": "  Melodarr Local/1.0  ",
            "requestIntervalMs": "0",
        }

        self.assertEqual(musicbrainz.configuration(), {
            "baseUrl": "http://musicbrainz.local:5000/ws/2",
            "userAgent": "Melodarr Local/1.0",
            "requestIntervalMs": 0,
        })

    @patch("backend.services.musicbrainz.cached_json_get")
    @patch("backend.services.musicbrainz.configuration")
    def test_metadata_uses_configured_endpoint_user_agent_and_interval(
        self, configuration, cached_get
    ):
        configuration.return_value = {
            "baseUrl": "http://musicbrainz.local:5000/ws/2",
            "userAgent": "Melodarr Local/1.0",
            "requestIntervalMs": 0,
        }
        cached_get.return_value = {"id": "artist-id"}

        result = musicbrainz.get("/artist/artist-id", "genres")

        self.assertEqual(result, {"id": "artist-id"})
        self.assertEqual(
            cached_get.call_args.args[0],
            "http://musicbrainz.local:5000/ws/2/artist/artist-id",
        )
        self.assertEqual(
            cached_get.call_args.kwargs["headers"],
            {"User-Agent": "Melodarr Local/1.0"},
        )
        with patch.object(musicbrainz, "_wait_for_request_slot") as wait_for_slot:
            cached_get.call_args.kwargs["before_request"]()
        wait_for_slot.assert_called_once_with("interactive", 0.0)

    @patch("backend.services.musicbrainz.time.sleep")
    @patch("backend.services.musicbrainz.time.monotonic")
    @patch("backend.services.musicbrainz._http_get")
    def test_connection_probe_resolves_a_known_ws2_recording(
        self, http_get, monotonic, sleep
    ):
        monotonic.side_effect = [10.0, 10.042]
        http_get.side_effect = [
            Response(200, {
                "id": musicbrainz.TEST_RECORDING_ID,
                "title": "Intro",
            }),
            Response(200, {
                "artists": [{"id": "artist-id", "name": "3 Doors Down"}],
            }),
        ]
        proposed = {
            "baseUrl": "http://musicbrainz.local:5000/ws/2/",
            "userAgent": "Melodarr Local/1.0",
            "requestIntervalMs": 1100,
        }

        result = musicbrainz.test_connection(proposed)

        self.assertEqual(result["latencyMs"], 42)
        self.assertEqual(result["recording"]["title"], "Intro")
        sleep.assert_called_once_with(1.1)
        self.assertEqual(http_get.call_count, 2)
        lookup_call, search_call = http_get.call_args_list
        self.assertEqual(
            lookup_call.args[0],
            f"http://musicbrainz.local:5000/ws/2/recording/"
            f"{musicbrainz.TEST_RECORDING_ID}",
        )
        self.assertEqual(lookup_call.kwargs, {
            "params": {"fmt": "json"},
            "headers": {
                "Accept": "application/json",
                "User-Agent": "Melodarr Local/1.0",
            },
            "timeout": 15,
            "allow_redirects": False,
        })
        self.assertEqual(
            search_call.args[0],
            "http://musicbrainz.local:5000/ws/2/artist/",
        )
        self.assertEqual(search_call.kwargs["params"], {
            "query": "3 Doors Down",
            "fmt": "json",
            "limit": 1,
            "dismax": "true",
        })

    @patch("backend.services.musicbrainz._http_get")
    def test_connection_rejects_a_server_with_broken_search(self, http_get):
        http_get.side_effect = [
            Response(200, {
                "id": musicbrainz.TEST_RECORDING_ID,
                "title": "Intro",
            }),
            Response(503, {
                "error": "Can't connect to search:8983 (No address associated)",
            }),
        ]

        with self.assertRaises(musicbrainz.SearchUnavailableError) as raised:
            musicbrainz.test_connection({
                "baseUrl": "http://musicbrainz.local:5000/ws/2",
                "userAgent": "Melodarr Local/1.0",
                "requestIntervalMs": 0,
            })

        self.assertIn("search/Solr service", str(raised.exception))

    @patch("backend.services.musicbrainz.requests.Session")
    def test_musicbrainz_reuses_a_thread_local_http_session(self, session_factory):
        session = session_factory.return_value

        musicbrainz._http_get("https://musicbrainz.test/one")
        musicbrainz._http_get("https://musicbrainz.test/two")

        session_factory.assert_called_once_with()
        self.assertEqual(session.get.call_count, 2)

    @patch("backend.services.musicbrainz.time.sleep")
    @patch("backend.services.musicbrainz.time.monotonic")
    def test_background_transport_failure_opens_bounded_circuit(
        self, monotonic, sleep
    ):
        monotonic.side_effect = [100.0, 100.0, 130.0]

        with self.assertLogs("backend.services.musicbrainz", level="WARNING"):
            musicbrainz._record_background_failure(
                requests.exceptions.SSLError("upstream TLS closed")
            )
        generation = musicbrainz._wait_for_request_slot("background", 0)

        sleep.assert_called_once_with(30.0)
        self.assertEqual(generation, 1)
        self.assertEqual(musicbrainz._background_failure_streak, 1)

    @patch("backend.services.musicbrainz.time.monotonic")
    def test_repeated_background_failures_cap_cooldown_at_sixty_seconds(
        self, monotonic
    ):
        monotonic.side_effect = [100.0, 101.0, 102.0]

        with self.assertLogs("backend.services.musicbrainz", level="WARNING"):
            musicbrainz._record_background_failure(
                requests.exceptions.SSLError("first")
            )
            musicbrainz._record_background_failure(
                requests.exceptions.SSLError("second")
            )
            musicbrainz._record_background_failure(
                requests.exceptions.SSLError("third")
            )

        self.assertEqual(musicbrainz._background_failure_streak, 3)
        self.assertEqual(musicbrainz._background_resume_at, 162.0)

    @patch("backend.services.musicbrainz._record_background_failure")
    @patch("backend.services.musicbrainz.cached_json_get")
    def test_only_background_failures_open_the_circuit(
        self, cached_get, record_failure
    ):
        error = requests.exceptions.SSLError("upstream TLS closed")
        cached_get.side_effect = error

        with self.assertRaises(requests.exceptions.SSLError):
            musicbrainz.get("/artist/artist-id", "", priority="interactive")
        record_failure.assert_not_called()

        with self.assertRaises(requests.exceptions.SSLError):
            musicbrainz.get("/artist/artist-id", "", priority="background")
        record_failure.assert_called_once_with(error)

    @patch("backend.services.musicbrainz.time.monotonic", return_value=100.0)
    @patch("backend.services.musicbrainz._http_get")
    def test_background_throttling_backs_off_until_a_request_succeeds(
        self, http_get, _monotonic
    ):
        http_get.side_effect = [Response(503), Response(429), Response(503)]

        resume_times = []
        with self.assertLogs("backend.services.musicbrainz", level="WARNING"):
            for _ in range(3):
                musicbrainz._background_http_get("https://musicbrainz.test")
                resume_times.append(musicbrainz._background_resume_at)

        self.assertEqual(resume_times, [105.0, 110.0, 120.0])

        musicbrainz._record_background_success(
            musicbrainz._background_failure_generation
        )
        self.assertEqual(musicbrainz._background_failure_streak, 0)
        self.assertEqual(musicbrainz._background_resume_at, 0.0)

    @patch("backend.services.musicbrainz._http_get")
    def test_other_background_responses_do_not_pause_requests(self, http_get):
        for status in (200, 404, 500):
            with self.subTest(status=status):
                http_get.return_value = Response(status)
                musicbrainz._background_http_get("https://musicbrainz.test")
                self.assertEqual(musicbrainz._background_failure_streak, 0)

    @patch("backend.services.musicbrainz.time.monotonic", return_value=100.0)
    @patch("backend.services.musicbrainz._http_get", return_value=Response(503))
    def test_sustained_throttling_saturates_without_losing_failure_generation(
        self, _http_get, _monotonic
    ):
        resume_times = []
        with self.assertLogs("backend.services.musicbrainz", level="WARNING"):
            for _ in range(2048):
                musicbrainz._background_http_get("https://musicbrainz.test")
                resume_times.append(musicbrainz._background_resume_at)

        self.assertEqual(resume_times[:6], [105, 110, 120, 140, 160, 160])
        self.assertTrue(all(t == 160 for t in resume_times[4:]))
        self.assertEqual(
            musicbrainz._background_failure_streak,
            musicbrainz._BACKGROUND_MAX_FAILURE_STREAK,
        )
        self.assertEqual(musicbrainz._background_failure_generation, 2048)

        # The capped streak is not the generation; a success admitted before
        # the most recent refusal must not close the circuit.
        musicbrainz._record_background_success(2047)
        self.assertEqual(musicbrainz._background_resume_at, 160)
        musicbrainz._record_background_success(2048)
        self.assertEqual(musicbrainz._background_resume_at, 0)
        self.assertEqual(musicbrainz._background_failure_streak, 0)

    @patch("backend.services.musicbrainz._http_get", return_value=Response(503))
    def test_queued_background_slot_rechecks_circuit_opened_while_waiting(
        self, _http_get
    ):
        now = [100.0]
        sleeps = []
        musicbrainz._next_request_at = 101.0

        def sleep(delay):
            sleeps.append(delay)
            if len(sleeps) == 1:
                # Another in-flight request gets throttled while this caller
                # is waiting for its normal request interval to elapse.
                musicbrainz._background_http_get("https://musicbrainz.test")
            now[0] += delay

        with (
            patch.object(musicbrainz.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(musicbrainz.time, "sleep", side_effect=sleep),
            self.assertLogs("backend.services.musicbrainz", level="WARNING"),
        ):
            generation = musicbrainz._wait_for_request_slot("background", 1)

        self.assertEqual(sleeps, [1.0, 4.0])
        self.assertEqual(now[0], 105.0)
        self.assertEqual(musicbrainz._next_request_at, 106.0)
        self.assertEqual(generation, 1)

    @patch("backend.services.musicbrainz._http_get", return_value=Response(503))
    @patch("backend.services.musicbrainz.cached_json_get")
    def test_success_from_older_background_request_preserves_newer_cooldown(
        self, cached_get, _http_get
    ):
        # Interleave independent cache owners at their actual admission and
        # response callbacks without relying on thread timing.
        now = [100.0]

        def callbacks(url):
            musicbrainz._cached_get(
                url, priority="background", request_interval_seconds=0
            )
            return cached_get.call_args.kwargs

        with (
            patch.object(musicbrainz.time, "monotonic", side_effect=lambda: now[0]),
            self.assertLogs("backend.services.musicbrainz", level="WARNING"),
        ):
            older, newer = callbacks("https://musicbrainz.test/a"), callbacks(
                "https://musicbrainz.test/b"
            )
            older["before_request"]()
            newer["before_request"]()
            newer["request_get"]("https://musicbrainz.test/b")
            older["after_response"](Response(200))
            self.assertEqual(musicbrainz._background_resume_at, 105.0)
            self.assertEqual(musicbrainz._background_failure_streak, 1)

            # The next admitted request can establish that recovery happened.
            now[0] = 105.0
            newer["before_request"]()
            newer["after_response"](Response(200))
            self.assertEqual(musicbrainz._background_resume_at, 0.0)
            self.assertEqual(musicbrainz._background_failure_streak, 0)

    @patch("backend.services.musicbrainz.configuration")
    @patch("backend.services.musicbrainz._http_get")
    def test_only_background_searches_pause_after_throttling(
        self, http_get, configuration
    ):
        api_cache.init_cache_db()
        configuration.return_value = {
            "baseUrl": "https://musicbrainz.test/ws/2",
            "userAgent": "Melodarr Test/1.0",
            "requestIntervalMs": 0,
        }
        for priority in ("interactive", "critical", "prefetch", "background"):
            with self.subTest(priority=priority):
                now = [100.0]
                send_times = []
                musicbrainz._next_request_at = 0.0
                responses = iter([Response(503), Response(200, {"artists": []})])

                def request(*args, **kwargs):
                    send_times.append(now[0])
                    return next(responses)

                def sleep(delay):
                    now[0] += delay

                http_get.side_effect = request
                with (
                    patch.object(musicbrainz.time, "monotonic", side_effect=lambda: now[0]),
                    patch.object(musicbrainz.time, "sleep", side_effect=sleep),
                    patch.object(
                        musicbrainz,
                        "_pause_background_requests",
                        wraps=musicbrainz._pause_background_requests,
                    ) as pause,
                ):
                    result = musicbrainz.search(
                        f"throttle {priority}", "artist", priority=priority
                    )

                self.assertEqual(result, {"artists": []})
                self.assertEqual(pause.call_count, int(priority == "background"))
                self.assertEqual(
                    send_times, [100.0, 105.0 if priority == "background" else 101.0]
                )
                self.assertEqual(musicbrainz._background_resume_at, 0.0)

    @patch("backend.services.musicbrainz.time.sleep")
    @patch("backend.services.musicbrainz.time.monotonic", return_value=100.0)
    def test_active_background_cooldown_leaves_higher_priorities_available(
        self, _monotonic, sleep
    ):
        with self.assertLogs("backend.services.musicbrainz", level="WARNING"):
            musicbrainz._pause_background_requests(5.0, "HTTP 429")
        for priority in ("critical", "interactive", "prefetch"):
            with self.subTest(priority=priority):
                self.assertIsNone(musicbrainz._wait_for_request_slot(priority, 0))
        sleep.assert_not_called()
        self.assertEqual(musicbrainz._background_failure_streak, 1)
        self.assertEqual(musicbrainz._background_resume_at, 105)

    @patch("backend.services.musicbrainz.configuration")
    @patch("backend.services.musicbrainz._http_get")
    def test_artist_counts_throttle_retries_wait_and_clear_on_recovery(
        self, http_get, configuration,
    ):
        mbid = "11111111-1111-4111-8111-111111111111"
        configuration.return_value = {
            "baseUrl": "https://musicbrainz.test/ws/2",
            "userAgent": "Melodarr Test/1.0",
            "requestIntervalMs": 0,
        }
        now = [100.0]
        send_times = []
        responses = iter([
            Response(429),
            Response(content=(
                f'<metadata xmlns="http://musicbrainz.org/ns/mmd-2.0#">'
                f'<artist id="{mbid}">'
                '<release-group-list count="57"/>'
                '<release-list count="181"/>'
                '<recording-list count="357"/>'
                '</artist></metadata>'
            ).encode()),
        ])

        def request(*args, **kwargs):
            send_times.append(now[0])
            return next(responses)

        def sleep(delay):
            now[0] += delay

        http_get.side_effect = request
        with (
            patch.object(musicbrainz.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(musicbrainz.time, "sleep", side_effect=sleep),
            self.assertLogs("backend.services.musicbrainz", level="WARNING"),
        ):
            result = musicbrainz.artist_entity_counts(mbid)

        self.assertEqual(result, {
            "releaseGroupCount": 57,
            "releaseCount": 181,
            "recordingCount": 357,
        })
        self.assertEqual(send_times, [100, 105])
        self.assertEqual(musicbrainz._background_resume_at, 0)
        self.assertEqual(musicbrainz._background_failure_streak, 0)

    @patch("backend.services.musicbrainz.time.monotonic", return_value=100.0)
    @patch("backend.services.musicbrainz.configuration")
    @patch("backend.services.musicbrainz._http_get")
    def test_artist_counts_older_success_preserves_newer_cooldown(
        self, http_get, configuration, _monotonic,
    ):
        mbid = "11111111-1111-4111-8111-111111111111"
        configuration.return_value = {
            "baseUrl": "https://musicbrainz.test/ws/2",
            "userAgent": "Melodarr Test/1.0",
            "requestIntervalMs": 0,
        }

        def request(*args, **kwargs):
            # A second background request completed with HTTP 503 while the
            # XML probe was in flight. Its cooldown must survive our success.
            musicbrainz._pause_background_requests(5.0, "HTTP 503")
            return Response(content=(
                f'<metadata xmlns="http://musicbrainz.org/ns/mmd-2.0#">'
                f'<artist id="{mbid}">'
                '<release-group-list count="57"/>'
                '<release-list count="181"/>'
                '<recording-list count="357"/>'
                '</artist></metadata>'
            ).encode())

        http_get.side_effect = request
        with self.assertLogs("backend.services.musicbrainz", level="WARNING"):
            result = musicbrainz.artist_entity_counts(mbid)

        self.assertEqual(result["releaseGroupCount"], 57)
        self.assertEqual(musicbrainz._background_resume_at, 105)
        self.assertEqual(musicbrainz._background_failure_streak, 1)

    @patch("backend.services.musicbrainz.time.sleep")
    @patch("backend.services.musicbrainz.time.monotonic")
    def test_live_request_slots_are_shared_and_spaced(self, monotonic, sleep):
        monotonic.side_effect = [10.0, 10.2, 11.1]
        musicbrainz._wait_for_request_slot(request_interval_seconds=1.1)
        musicbrainz._wait_for_request_slot(request_interval_seconds=1.1)
        sleep.assert_called_once_with(0.9000000000000004)
        self.assertAlmostEqual(musicbrainz._next_request_at, 12.2)

    @patch("backend.services.musicbrainz.time.sleep")
    @patch("backend.services.musicbrainz.time.monotonic", return_value=10.0)
    def test_zero_request_interval_does_not_sleep(self, _monotonic, sleep):
        musicbrainz._wait_for_request_slot(request_interval_seconds=0)

        sleep.assert_not_called()
        self.assertEqual(musicbrainz._next_request_at, 10.0)

    @patch("backend.services.musicbrainz._wait_for_request_slot")
    @patch("backend.services.musicbrainz.cached_json_get")
    def test_background_priority_is_applied_only_on_live_cache_miss(
        self, cached_get, wait_for_slot
    ):
        cached_get.return_value = {"id": "group"}
        musicbrainz.get("/release-group/group", "", priority="background")
        before_request = cached_get.call_args.kwargs["before_request"]

        wait_for_slot.assert_not_called()
        before_request()
        wait_for_slot.assert_called_once_with("background", 1.1)

        wait_for_slot.reset_mock()
        musicbrainz.get("/release-group/group", "", priority="prefetch")
        cached_get.call_args.kwargs["before_request"]()
        wait_for_slot.assert_called_once_with("prefetch", 1.1)

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_critical_discography_calls_get_extended_retries(self, cached_get):
        cached_get.return_value = {"release-groups": []}

        musicbrainz.get(
            "/release-group",
            "",
            artist="artist-id",
            limit=100,
            priority="critical",
        )

        kwargs = cached_get.call_args.kwargs
        self.assertEqual(kwargs["max_attempts"], 5)
        self.assertEqual(kwargs["request_timeout"], 20)
        self.assertIn(requests.Timeout, kwargs["retry_exceptions"])
        self.assertIs(kwargs["request_get"], musicbrainz._http_get)

    def test_discography_burst_yields_to_waiting_interactive_search(self):
        musicbrainz._critical_waiters = 1
        musicbrainz._interactive_waiters = 1
        musicbrainz._critical_streak = musicbrainz._CRITICAL_BURST_LIMIT

        self.assertTrue(musicbrainz._priority_is_blocked("critical"))
        self.assertFalse(musicbrainz._priority_is_blocked("interactive"))

        musicbrainz._critical_streak = 0
        self.assertFalse(musicbrainz._priority_is_blocked("critical"))
        self.assertTrue(musicbrainz._priority_is_blocked("interactive"))

    def test_discography_operation_only_blocks_speculative_priorities(self):
        with musicbrainz.critical_operation():
            self.assertFalse(musicbrainz._priority_is_blocked("interactive"))
            self.assertTrue(musicbrainz._priority_is_blocked("prefetch"))
            self.assertTrue(musicbrainz._priority_is_blocked("background"))

    @patch("backend.services.musicbrainz.time.monotonic", return_value=100.0)
    def test_large_discography_stops_pausing_workers_after_thirty_seconds(self, monotonic):
        with musicbrainz.critical_operation():
            self.assertTrue(musicbrainz._priority_is_blocked("background"))
            self.assertTrue(musicbrainz._priority_is_blocked("prefetch"))
            monotonic.return_value = 100.0 + musicbrainz._CRITICAL_OPERATION_PAUSE_SECONDS
            self.assertFalse(musicbrainz._priority_is_blocked("background"))
            self.assertFalse(musicbrainz._priority_is_blocked("prefetch"))
            self.assertEqual(musicbrainz._critical_operations, 1)
            self.assertFalse(musicbrainz._priority_is_blocked("critical"))
        self.assertEqual(musicbrainz._critical_operations, 0)
        self.assertEqual(musicbrainz._critical_operation_deadlines, {})

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_release_group_search_uses_search_cache(self, cached_get):
        cached_get.return_value = {"release-groups": []}
        result = musicbrainz.search("artist:Test", "release-group", True)
        self.assertEqual(result, {"release-groups": []})
        _, kwargs = cached_get.call_args
        self.assertTrue(cached_get.call_args.args[0].endswith("/release-group/"))
        self.assertEqual(kwargs["namespace"], "musicbrainz-search")
        self.assertTrue(kwargs["include_cache_status"])
        self.assertEqual(kwargs["params"]["limit"], 100)

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_chart_evidence_uses_batched_cached_urls_and_release_search(self, cached_get):
        cached_get.return_value = {"urls": []}
        resources = ["https://music.apple.com/us/album/123",
                     "https://music.apple.com/us/album/456"]
        musicbrainz.lookup_urls(resources, include_cache_status=True)
        self.assertTrue(cached_get.call_args.args[0].endswith("/url"))
        self.assertEqual(cached_get.call_args.kwargs["params"][:2],
                         [("resource", resource) for resource in resources])
        self.assertEqual(cached_get.call_args.kwargs["namespace"], "musicbrainz-url")
        self.assertTrue(cached_get.call_args.kwargs["include_cache_status"])
        musicbrainz.search("reid:release-id", "release", priority="background")
        self.assertTrue(cached_get.call_args.args[0].endswith("/release/"))
        with self.assertRaises(ValueError):
            musicbrainz.lookup_urls(resources * 21)

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_artist_search_keeps_the_default_candidate_limit(self, cached_get):
        cached_get.return_value = {"artists": []}

        musicbrainz.search("Test", "artist")

        self.assertEqual(cached_get.call_args.kwargs["params"]["limit"], 25)

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_track_search_uses_recording_resource(self, cached_get):
        cached_get.return_value = {"recordings": []}

        result = musicbrainz.search("Song title", "track", plain_search=True)

        self.assertEqual(result, {"recordings": []})
        self.assertTrue(cached_get.call_args.args[0].endswith("/recording/"))
        self.assertEqual(
            cached_get.call_args.kwargs["namespace"],
            "musicbrainz-search",
        )
        self.assertEqual(
            cached_get.call_args.kwargs["params"]["dismax"],
            "true",
        )
        self.assertEqual(cached_get.call_args.kwargs["params"]["limit"], 25)

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_metadata_lookup_forwards_includes_and_paging(self, cached_get):
        cached_get.return_value = {"release-groups": []}
        musicbrainz.get(
            "/release-group",
            "artist-credits",
            artist="artist-id",
            limit=100,
            offset=200,
        )
        _, kwargs = cached_get.call_args
        self.assertEqual(kwargs["namespace"], "musicbrainz-metadata")
        self.assertEqual(kwargs["params"], {
            "fmt": "json",
            "artist": "artist-id",
            "limit": 100,
            "offset": 200,
            "inc": "artist-credits",
        })

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_metadata_lookup_can_force_refresh(self, cached_get):
        cached_get.return_value = {"release-groups": []}
        musicbrainz.get("/artist/artist-id", "genres", force_refresh=True)
        self.assertTrue(cached_get.call_args.kwargs["force_refresh"])

    @patch("backend.services.musicbrainz.cached_json_get")
    def test_metadata_lookup_can_read_cache_without_live_request(self, cached_get):
        cached_get.return_value = None
        musicbrainz.get("/artist/artist-id", "genres", cache_only=True)
        self.assertTrue(cached_get.call_args.kwargs["cache_only"])

    def test_artist_name_prefers_primary_english_alias(self):
        artist = {
            "name": "ポルカドットスティングレイ",
            "sort-name": "POLKADOT STINGRAY",
            "aliases": [
                {"name": "Porukadotto Sutingurei", "locale": "ja-Latn"},
                {"name": "POLKADOT STINGRAY", "locale": "en", "primary": True},
            ],
        }

        self.assertEqual(
            musicbrainz.romanized_artist_name(artist), "POLKADOT STINGRAY"
        )

    def test_artist_name_falls_back_to_latin_sort_name(self):
        artist = {"name": "雫", "sort-name": "Shizuku", "aliases": []}

        self.assertEqual(musicbrainz.romanized_artist_name(artist), "Shizuku")

    def test_artist_name_omits_duplicate_for_latin_canonical_name(self):
        artist = {"name": "BAND-MAID", "sort-name": "BAND-MAID"}

        self.assertEqual(musicbrainz.romanized_artist_name(artist), "")

    def test_release_title_prefers_english_alias(self):
        group = {
            "title": "極彩",
            "aliases": [{"name": "In Full Color", "locale": "en"}],
        }

        self.assertEqual(
            musicbrainz.romanized_release_group_title(group), "In Full Color"
        )

    def test_release_title_romanizes_japanese_without_alias(self):
        group = {"title": "雫", "aliases": []}

        self.assertEqual(
            musicbrainz.romanized_release_group_title(group), "Shizuku"
        )

    def test_release_title_omits_duplicate_for_latin_title(self):
        self.assertEqual(
            musicbrainz.romanized_release_group_title({"title": "BLACKBOX"}),
            "",
        )

    def test_track_title_romanizes_locally_without_using_aliases(self):
        self.assertEqual(musicbrainz.romanized_track_title("じゃあな"), "Jaana")
        self.assertEqual(
            musicbrainz.romanized_track_title("more than words"), ""
        )
