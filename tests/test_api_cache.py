from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import json
import sqlite3
import time
from threading import Barrier, Event, Thread
from unittest.mock import Mock, patch
from urllib.parse import urlparse

import requests

from backend import api_cache, cache_memo
from backend.api_cache import (
    cache_db,
    cache_key,
    cached_json_get,
    get_cache_document,
    migrate_legacy_cache,
    upsert_cache_documents,
)
from backend.http_security import RedirectRejected
from backend.services import (
    musicbrainz,
)
from backend.storage import (
    db,
)
from tests.helpers import DatabaseTestCase, Response


class ApiCacheTests(DatabaseTestCase):
    @patch("backend.api_cache.requests.get")
    def test_redirects_never_forward_custom_credentials(self, get):
        origin = "https://source.test/data"
        secret = "sentinel-api-key"
        destinations = {
            "same-origin": "https://source.test/redirected",
            "cross-origin": "https://other.test/credential-target",
        }

        for status_code in (301, 302, 307):
            for destination_kind, destination in destinations.items():
                with self.subTest(
                    status_code=status_code,
                    destination_kind=destination_kind,
                ):
                    get.reset_mock()
                    get.return_value = Response(
                        status_code,
                        headers={"Location": destination},
                    )

                    with self.assertRaises(RedirectRejected):
                        cached_json_get(
                            origin,
                            headers={"X-Api-Key": secret},
                            namespace=(
                                f"redirect-{status_code}-{destination_kind}"
                            ),
                            reject_redirects=True,
                            ttl=60,
                        )

                    get.assert_called_once()
                    self.assertEqual(get.call_args.args[0], origin)
                    self.assertEqual(
                        get.call_args.kwargs["headers"],
                        {"X-Api-Key": secret},
                    )
                    self.assertFalse(get.call_args.kwargs["allow_redirects"])
                    self.assertNotEqual(
                        urlparse(get.call_args.args[0]).netloc,
                        "other.test",
                    )

    def test_expiry_cleanup_has_an_index(self):
        with cache_db() as connection:
            indexes = {
                row["name"] for row in connection.execute("PRAGMA index_list(api_cache)")
            }

        self.assertIn("idx_api_cache_expires_at", indexes)

    @patch("backend.api_cache.time.monotonic", return_value=100.0)
    def test_expired_rows_are_cleaned_at_most_once_per_interval(self, monotonic):
        original_last_cleanup = api_cache._last_cleanup_at
        api_cache._last_cleanup_at = None
        try:
            with cache_db() as connection:
                connection.execute(
                    "INSERT INTO api_cache (cache_key, value, expires_at) VALUES (?, ?, ?)",
                    ("expired:first", "{}", time.time() - 1),
                )
            self.assertEqual(api_cache.cleanup_expired_cache(), 1)

            with cache_db() as connection:
                connection.execute(
                    "INSERT INTO api_cache (cache_key, value, expires_at) VALUES (?, ?, ?)",
                    ("expired:second", "{}", time.time() - 1),
                )
            self.assertEqual(api_cache.cleanup_expired_cache(), 0)
            with cache_db() as connection:
                remaining = connection.execute(
                    "SELECT COUNT(*) FROM api_cache WHERE cache_key = 'expired:second'"
                ).fetchone()[0]
            self.assertEqual(remaining, 1)

            monotonic.return_value += api_cache.API_CACHE_CLEANUP_INTERVAL + 1
            self.assertEqual(api_cache.cleanup_expired_cache(), 1)
        finally:
            api_cache._last_cleanup_at = original_last_cleanup

    def test_cache_database_is_configured_for_concurrent_access(self):
        with cache_db() as connection:
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
            busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]

        self.assertEqual(journal_mode.casefold(), "wal")
        self.assertGreaterEqual(busy_timeout, 5000)

    @patch("backend.api_cache.time.sleep")
    def test_transient_database_lock_is_retried(self, sleep):
        attempts = 0

        def operation(connection):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise sqlite3.OperationalError("database is locked")
            return "recovered"

        result = api_cache._cache_operation(operation)

        self.assertEqual(result, "recovered")
        self.assertEqual(attempts, 3)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list],
            list(api_cache.CACHE_LOCK_RETRY_DELAYS),
        )

    def test_cache_documents_are_upserted_in_one_batch(self):
        upsert_cache_documents(
            "batch-test",
            {
                "first": {"value": 1},
                "second": {"value": 2},
            },
            60,
        )

        self.assertEqual(
            get_cache_document("batch-test", "first"), {"value": 1}
        )
        self.assertEqual(
            get_cache_document("batch-test", "second"), {"value": 2}
        )

    def test_invalid_cache_document_is_discarded(self):
        key = api_cache.document_cache_key("corrupt-test", "document")
        with cache_db() as connection:
            connection.execute(
                "INSERT INTO api_cache (cache_key, value, expires_at) "
                "VALUES (?, ?, ?)",
                (key, "{invalid", time.time() + 60),
            )

        with self.assertLogs("backend.api_cache", level="WARNING"):
            value = get_cache_document("corrupt-test", "document")

        self.assertIsNone(value)
        with cache_db() as connection:
            row = connection.execute(
                "SELECT 1 FROM api_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        self.assertIsNone(row)

    def test_legacy_cache_is_moved_out_of_the_application_database(self):
        with db() as connection:
            connection.execute("""
                CREATE TABLE api_cache (
                    cache_key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
            """)
            connection.execute(
                "INSERT INTO api_cache (cache_key, value, expires_at) VALUES (?, ?, ?)",
                ("legacy:key", json.dumps({"result": "preserved"}), time.time() + 60),
            )

        migrate_legacy_cache()

        with db() as connection:
            legacy_table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'api_cache'"
            ).fetchone()
        with cache_db() as connection:
            migrated = connection.execute(
                "SELECT value FROM api_cache WHERE cache_key = 'legacy:key'"
            ).fetchone()
        self.assertIsNone(legacy_table)
        self.assertEqual(json.loads(migrated["value"]), {"result": "preserved"})

    @patch("backend.api_cache.requests.get")
    def test_fresh_external_response_is_reused(self, get):
        get.return_value = Response(200, {"result": "cached"})
        first = cached_json_get(
            "https://example.test/data",
            namespace="test",
            ttl=60,
            include_cache_status=True,
        )
        second = cached_json_get(
            "https://example.test/data",
            namespace="test",
            ttl=60,
            include_cache_status=True,
        )
        self.assertEqual(first, ({"result": "cached"}, False))
        self.assertEqual(second, ({"result": "cached"}, True))
        get.assert_called_once()

    def test_simultaneous_cache_misses_share_one_external_request(self):
        callers_ready = Barrier(3)
        request_started = Event()
        release_request = Event()
        results = []
        failures = []
        calls = 0

        def request_get(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            request_started.set()
            release_request.wait(2)
            return Response(200, {"result": "shared"})

        def load():
            try:
                callers_ready.wait()
                results.append(cached_json_get(
                    "https://example.test/simultaneous",
                    namespace="simultaneous-test",
                    ttl=60,
                    include_cache_status=True,
                    request_get=request_get,
                ))
            except (
                RuntimeError,
                ValueError,
                requests.RequestException,
                sqlite3.Error,
            ) as exc:  # pragma: no cover - asserted below
                failures.append(exc)

        threads = [Thread(target=load), Thread(target=load)]
        for thread in threads:
            thread.start()
        callers_ready.wait()
        self.assertTrue(request_started.wait(1))
        time.sleep(0.05)
        release_request.set()
        for thread in threads:
            thread.join(2)

        self.assertFalse(failures)
        self.assertEqual(calls, 1)
        self.assertCountEqual(
            results,
            [({"result": "shared"}, False), ({"result": "shared"}, True)],
        )
        self.assertEqual(api_cache._request_locks, {})

    def test_critical_musicbrainz_request_can_fill_a_key_held_by_paused_background_work(self):
        background_waiting = Event()
        results = []
        failures = []
        original_wait = musicbrainz._wait_for_request_slot

        def wait_for_slot(priority, interval):
            if priority == "background":
                background_waiting.set()
            original_wait(priority, interval)

        def load(priority):
            try:
                results.append(musicbrainz._cached_get(
                    "https://musicbrainz.test/priority-inversion",
                    priority=priority,
                    request_interval_seconds=0,
                    namespace="priority-inversion-test",
                    ttl=60,
                    include_cache_status=True,
                ))
            except Exception as exc:  # pragma: no cover - asserted below
                failures.append(exc)

        background = Thread(target=load, args=("background",), daemon=True)
        critical = Thread(target=load, args=("critical",), daemon=True)
        with (
            patch.object(musicbrainz, "_critical_operations", 0),
            patch.object(musicbrainz, "_next_request_at", 0.0),
            patch.object(musicbrainz, "_wait_for_request_slot", side_effect=wait_for_slot),
            patch.object(musicbrainz, "_http_get", return_value=Response(200, {"id": "shared"})) as get,
        ):
            with musicbrainz.critical_operation():
                background.start()
                paused = background_waiting.wait(1)
                critical.start()
                critical.join(1)
                finished_before_background_resumed = not critical.is_alive()
            # Always release the critical operation before assertions, so the
            # original deadlock can also be tested without leaving stuck threads.
            background.join(2)
            critical.join(2)
        self.assertTrue(paused)
        self.assertTrue(finished_before_background_resumed)
        self.assertFalse(background.is_alive())
        self.assertFalse(critical.is_alive())
        self.assertFalse(failures)
        self.assertCountEqual(results, [({"id": "shared"}, False), ({"id": "shared"}, True)])
        get.assert_called_once()
        self.assertEqual(api_cache._request_locks, {})

    def test_failed_coalesced_cache_misses_clean_up_and_allow_a_later_request(self):
        url = "https://example.test/coalesced-failure"
        namespace = "coalesced-failure-test"
        key = cache_key(namespace, url)
        callers_ready = Barrier(3)
        request_started = Event()
        release_request = Event()
        results = []
        failures = []
        calls = 0

        def failing_request(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            request_started.set()
            release_request.wait(2)
            raise requests.ConnectionError("coalesced upstream failure")

        def load():
            try:
                callers_ready.wait()
                results.append(cached_json_get(
                    url,
                    namespace=namespace,
                    ttl=60,
                    request_get=failing_request,
                ))
            except requests.ConnectionError as exc:
                failures.append(exc)

        threads = [Thread(target=load), Thread(target=load)]
        for thread in threads:
            thread.start()
        callers_ready.wait()
        self.assertTrue(request_started.wait(1))

        try:
            deadline = time.monotonic() + 1
            waiting_users = 0
            while time.monotonic() < deadline:
                with api_cache._request_locks_lock:
                    entry = api_cache._request_locks.get(key)
                    waiting_users = entry["users"] if entry else 0
                if waiting_users == 2:
                    break
                time.sleep(0.01)
            self.assertEqual(waiting_users, 2)
        finally:
            release_request.set()

        for thread in threads:
            thread.join(2)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(results, [])
        self.assertEqual(calls, 2)
        self.assertEqual(len(failures), 2)
        self.assertTrue(all(
            str(failure) == "coalesced upstream failure" for failure in failures
        ))
        self.assertEqual(api_cache._request_locks, {})

        recovered = cached_json_get(
            url,
            namespace=namespace,
            ttl=60,
            request_get=lambda *_args, **_kwargs: Response(
                200, {"result": "recovered"}
            ),
        )

        self.assertEqual(recovered, {"result": "recovered"})
        self.assertEqual(api_cache._request_locks, {})

    @patch("backend.api_cache.requests.get")
    def test_cache_only_miss_does_not_call_external_service(self, get):
        result = cached_json_get(
            "https://example.test/not-cached",
            namespace="cache-only-test",
            ttl=60,
            cache_only=True,
        )

        self.assertIsNone(result)
        get.assert_not_called()

    @patch("backend.api_cache.requests.get")
    def test_live_response_can_be_staged_without_changing_cache(self, get):
        url = "https://example.test/staged"
        key = cache_key("staged-test", url)
        get.return_value = Response(200, {"result": "staged"})

        result = cached_json_get(
            url,
            namespace="staged-test",
            ttl=60,
            force_refresh=True,
            cache_response=False,
        )

        self.assertEqual(result, {"result": "staged"})
        with cache_db() as connection:
            cached = connection.execute(
                "SELECT 1 FROM api_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        self.assertIsNone(cached)

    @patch("backend.api_cache.requests.get")
    def test_cache_is_rechecked_after_waiting_for_request_slot(self, get):
        url = "https://example.test/coalesced"
        key = cache_key("coalesced-test", url)

        def populate_cache():
            with cache_db() as connection:
                connection.execute(
                    "INSERT INTO api_cache (cache_key, value, expires_at) VALUES (?, ?, ?)",
                    (key, json.dumps({"result": "from-click"}), time.time() + 60),
                )

        result = cached_json_get(
            url,
            namespace="coalesced-test",
            ttl=60,
            before_request=populate_cache,
        )

        self.assertEqual(result, {"result": "from-click"})
        get.assert_not_called()

    @patch("backend.api_cache.time.sleep")
    @patch("backend.api_cache.requests.get")
    def test_transient_statuses_retry_with_exponential_backoff(self, get, sleep):
        get.side_effect = [
            Response(503),
            Response(429),
            Response(200, {"result": "recovered"}),
        ]
        before_request = Mock()
        with self.assertLogs("backend.api_cache", level="WARNING"):
            result = cached_json_get(
                "https://example.test/transient",
                namespace="retry-test",
                ttl=60,
                before_request=before_request,
                retry_statuses={429, 503},
                max_attempts=3,
                retry_backoff=1.0,
            )
        self.assertEqual(result, {"result": "recovered"})
        self.assertEqual(get.call_count, 3)
        self.assertEqual(before_request.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1.0, 2.0])

    @patch("backend.api_cache.time.sleep")
    @patch("backend.api_cache.requests.get")
    def test_transient_connection_errors_retry_without_user_action(self, get, sleep):
        get.side_effect = [
            requests.Timeout("slow upstream"),
            Response(200, {"result": "recovered"}),
        ]
        with self.assertLogs("backend.api_cache", level="WARNING"):
            result = cached_json_get(
                "https://example.test/timeout",
                namespace="timeout-retry-test",
                ttl=60,
                retry_exceptions=(requests.Timeout, requests.ConnectionError),
                max_attempts=3,
            )
        self.assertEqual(result, {"result": "recovered"})
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(1.0)

    @patch("backend.api_cache.time.sleep")
    @patch("backend.api_cache.requests.get")
    def test_retry_logs_never_include_prepared_urls_or_exception_text(
        self, get, sleep
    ):
        api_key = "sentinel-lastfm-api-key"
        username = "sentinel-linked-username"
        private_scope = "fixture:user:sentinel-pseudonymous-handle-hash"  # Exercise generic retry, not a guarded service.
        cache_url = "https://example.test/private"
        secret_url = (
            f"{cache_url}?api_key={api_key}&user={username}"
        )
        request_error = requests.ConnectionError(f"failed request for {secret_url}")
        request_error.request = requests.Request("GET", secret_url).prepare()
        get.side_effect = [
            request_error,
            Response(503),
            Response(200, {"result": "recovered"}),
        ]

        with self.assertLogs("backend.api_cache", level="WARNING") as logs:
            result = cached_json_get(
                cache_url,
                namespace=private_scope,
                ttl=60,
                retry_statuses={503},
                retry_exceptions=(requests.ConnectionError,),
                max_attempts=3,
            )

        rendered = "\n".join(logs.output)
        self.assertEqual(result, {"result": "recovered"})
        self.assertIn("ConnectionError", rendered)
        self.assertIn("HTTP 503", rendered)
        for private_value in (
            api_key,
            username,
            private_scope,
            "sentinel-pseudonymous-handle-hash",
            secret_url,
            "failed request",
        ):
            self.assertNotIn(private_value, rendered)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch("backend.api_cache.requests.get")
    def test_force_refresh_replaces_a_fresh_cached_response(self, get):
        get.side_effect = [
            Response(200, {"result": "original"}),
            Response(200, {"result": "refreshed"}),
        ]
        url = "https://example.test/refresh"
        original = cached_json_get(url, namespace="refresh-test", ttl=60)
        refreshed = cached_json_get(
            url, namespace="refresh-test", ttl=60, force_refresh=True
        )
        cached = cached_json_get(url, namespace="refresh-test", ttl=60)

        self.assertEqual(original, {"result": "original"})
        self.assertEqual(refreshed, {"result": "refreshed"})
        self.assertEqual(cached, {"result": "refreshed"})
        self.assertEqual(get.call_count, 2)


class CacheMemoTests(DatabaseTestCase):
    @patch("backend.cache_memo.time.monotonic", return_value=100.0)
    def test_parsed_document_is_shared_across_requests(self, monotonic):
        build = Mock(return_value={"artists": [1, 2, 3]})

        with self.app.test_request_context():
            first = cache_memo.memoized_document("library", build)
            self.assertIs(first, cache_memo.memoized_document("library", build))
        with self.app.test_request_context():
            second = cache_memo.memoized_document("library", build)

        self.assertIs(first, second)
        build.assert_called_once_with()

    @patch("backend.cache_memo.time.monotonic", return_value=100.0)
    def test_expired_shared_document_is_rebuilt(self, monotonic):
        build = Mock(side_effect=[{"version": 1}, {"version": 2}])

        with self.app.test_request_context():
            first = cache_memo.memoized_document("library", build)
        monotonic.return_value = 131.0
        with self.app.test_request_context():
            second = cache_memo.memoized_document("library", build)

        self.assertEqual(first["version"], 1)
        self.assertEqual(second["version"], 2)
        self.assertEqual(build.call_count, 2)

    @patch("backend.cache_memo.time.monotonic", return_value=100.0)
    def test_invalidation_rebuilds_the_next_request(self, monotonic):
        build = Mock(side_effect=[{"version": 1}, {"version": 2}])

        with self.app.test_request_context():
            cache_memo.memoized_document("library", build)
        cache_memo.invalidate_document("library")
        with self.app.test_request_context():
            refreshed = cache_memo.memoized_document("library", build)

        self.assertEqual(refreshed["version"], 2)
        self.assertEqual(build.call_count, 2)

    @patch("backend.cache_memo.time.monotonic", return_value=100.0)
    def test_invalidation_during_build_does_not_republish_stale_value(self, monotonic):
        calls = 0

        def build():
            nonlocal calls
            calls += 1
            if calls == 1:
                cache_memo.invalidate_document("library")
            return {"version": calls}

        with self.app.test_request_context():
            first = cache_memo.memoized_document("library", build)
        with self.app.test_request_context():
            second = cache_memo.memoized_document("library", build)

        self.assertEqual(first["version"], 1)
        self.assertEqual(second["version"], 2)
        self.assertEqual(calls, 2)
