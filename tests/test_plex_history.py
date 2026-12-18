from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

import requests

from backend.http_security import RedirectRejected
from backend.services import (
    plex_history,
)
from backend.storage import (
    db,
    get_plex_listens,
    plex_listen_stats,
)
from backend.workers import plex_history as plex_history_worker
from tests.helpers import DatabaseTestCase, Response


class PlexHistoryClientTests(unittest.TestCase):
    @patch("backend.services.plex_history.plex.cached_library_index", return_value={})
    @patch("backend.services.plex_history.requests.get")
    def test_error_responses_are_not_successful_empty_backfills(self, get, index):
        config = {"url": "http://plex", "token": "token"}

        def history():
            return list(plex_history.iter_history(config, since=0, until=1000, section_ids=["music"]))

        for data in ({"error": "unavailable"}, {"MediaContainer": {"error": "unavailable"}}):
            get.return_value = Response(payload=data)
            with self.subTest(data=data, endpoint="accounts"), self.assertRaises(ValueError):
                plex_history.accounts(config)
            with self.subTest(data=data, endpoint="history"), self.assertRaises(ValueError):
                history()

        get.return_value = Response(payload={"Account": {"id": 7, "name": "Listener"}})
        self.assertEqual(plex_history.accounts(config), [{"account_id": "7", "aliases": ("Listener",)}])
        get.return_value = Response(payload={"size": "0"})
        self.assertEqual(plex_history.accounts(config), [])
        self.assertEqual(history(), [])

    @patch("backend.services.plex_history.requests.get")
    def test_accounts_normalize_server_local_ids_and_aliases(self, get):
        get.return_value = Response(payload={"MediaContainer": {
            "Account": [
                {"id": 1, "name": "JRamperSaud123", "title": "Jeremy"},
                {"id": 2, "name": "Managed Listener"},
            ],
        }})

        result = plex_history.accounts({
            "url": "http://plex:32400",
            "token": "server-token",
        })

        self.assertEqual(result, [
            {
                "account_id": "1",
                "aliases": ("JRamperSaud123", "Jeremy"),
            },
            {
                "account_id": "2",
                "aliases": ("Managed Listener",),
            },
        ])
        self.assertEqual(
            get.call_args.kwargs["headers"]["X-Plex-Token"],
            "server-token",
        )

    @patch("backend.services.plex_history.requests.get")
    def test_accounts_reject_cross_origin_redirect(self, get):
        get.return_value = Response(
            302,
            headers={"Location": "https://other.test/accounts"},
        )

        with self.assertRaises(RedirectRejected):
            plex_history.accounts({
                "url": "http://plex:32400",
                "token": "server-token",
            })

        get.assert_called_once()
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(
            get.call_args.kwargs["headers"]["X-Plex-Token"],
            "server-token",
        )

    @patch(
        "backend.services.plex_history.plex.cached_library_index",
        return_value={},
    )
    @patch("backend.services.plex_history.requests.get")
    def test_history_is_paginated_and_normalized_without_track_metadata(
        self, get, _cached_library_index
    ):
        get.side_effect = [
            Response(payload={"MediaContainer": {
                "totalSize": 2,
                "offset": 0,
                "size": 1,
                "Metadata": [{
                    "type": "track",
                    "historyKey": "/status/sessions/history/100",
                    "grandparentRatingKey": "artist-10",
                    "parentRatingKey": "album-20",
                    "librarySectionID": "music",
                    "viewedAt": 1_000,
                    "User": {"id": 1, "title": "Listener"},
                    "title": "Intentionally not persisted",
                }],
            }}),
            Response(payload={"MediaContainer": {
                "totalSize": 2,
                "offset": 1,
                "size": 1,
                "Metadata": [{
                    "type": "track",
                    "historyKey": "/status/sessions/history/101",
                    "grandparentRatingKey": "artist-11",
                    "librarySectionID": "music",
                    "viewedAt": 2_000,
                    "accountID": 2,
                }],
            }}),
        ]

        events = list(plex_history.iter_history(
            {"url": "http://plex:32400", "token": "token"},
            since=500,
            until=2_500,
            section_ids=["music"],
            page_size=1,
        ))

        self.assertEqual(events, [
            {
                "history_key": "/status/sessions/history/100",
                "account_id": "1",
                "artist_rating_key": "artist-10",
                "album_rating_key": "album-20",
                "played_at": 1_000.0,
            },
            {
                "history_key": "/status/sessions/history/101",
                "account_id": "2",
                "artist_rating_key": "artist-11",
                "album_rating_key": None,
                "played_at": 2_000.0,
            },
        ])
        self.assertEqual(
            get.call_args_list[1].kwargs["params"]["X-Plex-Container-Start"],
            1,
        )
        history_params = get.call_args_list[0].kwargs["params"]
        self.assertEqual(history_params["sort"], "viewedAt:desc")
        self.assertNotIn("librarySectionID", history_params)
        self.assertNotIn("viewedAt>", history_params)
        self.assertNotIn("type", history_params)
        self.assertNotIn("viewedAt>=", history_params)
        self.assertNotIn("viewedAt<=", history_params)

    @patch(
        "backend.services.plex_history.plex.cached_library_index",
        return_value={},
    )
    @patch("backend.services.plex_history.requests.get")
    def test_history_enforces_exact_window_and_track_type_client_side(
        self, get, _cached_library_index
    ):
        get.return_value = Response(payload={"MediaContainer": {
            "totalSize": 4,
            "offset": 0,
            "size": 4,
            "Metadata": [
                {
                    "type": "track",
                    "historyKey": "too-old",
                    "grandparentRatingKey": "artist-1",
                    "librarySectionID": "music",
                    "viewedAt": 499,
                    "accountID": 1,
                },
                {
                    "type": "movie",
                    "historyKey": "movie",
                    "grandparentRatingKey": "artist-1",
                    "librarySectionID": "music",
                    "viewedAt": 1_000,
                    "accountID": 1,
                },
                {
                    "type": "track",
                    "historyKey": "in-window",
                    "grandparentRatingKey": "artist-1",
                    "librarySectionID": "music",
                    "viewedAt": 1_500,
                    "accountID": 1,
                },
                {
                    "type": "track",
                    "historyKey": "other-section",
                    "grandparentRatingKey": "artist-1",
                    "librarySectionID": "other-music",
                    "viewedAt": 1_600,
                    "accountID": 1,
                },
            ],
        }})

        events = list(plex_history.iter_history(
            {"url": "http://plex:32400", "token": "token"},
            since=500,
            until=2_000,
            section_ids=["music"],
        ))

        self.assertEqual([event["history_key"] for event in events], [
            "in-window",
        ])

    @patch(
        "backend.services.plex_history.plex.cached_library_index",
        return_value={},
    )
    @patch("backend.services.plex_history.requests.get")
    def test_mixed_age_page_does_not_end_global_pagination_early(
        self, get, _cached_library_index
    ):
        get.side_effect = [
            Response(payload={"MediaContainer": {
                "totalSize": 3,
                "offset": 0,
                "size": 2,
                "Metadata": [
                    {
                        "type": "track",
                        "historyKey": "current-1",
                        "grandparentRatingKey": "artist-1",
                        "librarySectionID": "music",
                        "viewedAt": 1_500,
                        "accountID": 1,
                    },
                    {
                        "type": "track",
                        "historyKey": "old-outlier",
                        "grandparentRatingKey": "artist-1",
                        "librarySectionID": "music",
                        "viewedAt": 400,
                        "accountID": 1,
                    },
                ],
            }}),
            Response(payload={"MediaContainer": {
                "totalSize": 3,
                "offset": 2,
                "size": 1,
                "Metadata": [{
                    "type": "track",
                    "historyKey": "current-2",
                    "grandparentRatingKey": "artist-1",
                    "librarySectionID": "music",
                    "viewedAt": 1_000,
                    "accountID": 1,
                }],
            }}),
        ]

        events = list(plex_history.iter_history(
            {"url": "http://plex:32400", "token": "token"},
            since=500,
            until=2_000,
            section_ids=["music"],
            page_size=2,
        ))

        self.assertEqual(
            [event["history_key"] for event in events],
            ["current-1", "current-2"],
        )
        self.assertEqual(get.call_count, 2)

    def test_history_event_ignores_untyped_generic_children_as_accounts(self):
        event = plex_history._history_event({
            "type": "track",
            "historyKey": "history-1",
            "grandparentRatingKey": "artist-1",
            "viewedAt": 1_000,
            "_children": [{"id": 99, "title": "A media child"}],
        })

        self.assertIsNone(event)

    @patch("backend.services.plex_history.plex.cached_library_index")
    @patch("backend.services.plex_history.requests.get")
    def test_history_accepts_key_paths_legacy_children_and_missing_section(
        self, get, cached_library_index
    ):
        cached_library_index.return_value = {
            "artistsByRatingKey": {"artist-42": {"ratingKey": "artist-42"}},
            "releaseGroupsByRatingKey": {
                "album-84": {"ratingKey": "album-84"},
            },
        }
        get.return_value = Response(payload={
            "size": 1,
            "_children": [{
                "type": "track",
                "historyKey": "/status/sessions/history/200",
                "grandparentKey": "/library/metadata/artist-42",
                "parentKey": "/library/metadata/album-84",
                "viewedAt": 1_500,
                "_children": [{
                    "_elementType": "User",
                    "id": 7,
                    "title": "Listener",
                }],
            }],
        })
        diagnostics = {}

        events = list(plex_history.iter_history(
            {"url": "http://plex:32400", "token": "token"},
            since=500,
            until=2_000,
            section_ids=["music"],
            diagnostics=diagnostics,
        ))

        self.assertEqual(events, [{
            "history_key": "/status/sessions/history/200",
            "account_id": "7",
            "artist_rating_key": "artist-42",
            "album_rating_key": "album-84",
            "played_at": 1_500.0,
        }])
        self.assertEqual(diagnostics, {
            "pages": 1,
            "scanned": 1,
            "tracks": 1,
            "normalized": 1,
            "selected": 1,
            "sections": 1,
            "cachedArtists": 1,
            "cachedAlbums": 1,
        })


class PlexHistoryWorkerTests(DatabaseTestCase):
    @patch("backend.services.plex_history.selected_music_section_ids", return_value=["music"])
    @patch("backend.services.plex_history.plex.cached_library_index", return_value={})
    @patch("backend.services.plex_history.requests.get")
    def test_premature_empty_page_does_not_commit_a_partial_backfill(self, get, index, sections):
        self.register()
        with db() as connection:
            connection.execute("UPDATE users SET plex_id='7' WHERE username='test-user'")
        config = {"url": "http://plex", "token": "token", "machineIdentifier": "test-server"}
        account = Response(payload={"MediaContainer": {"Account": [{"id": 7}]}})

        def page(offset, played_at):
            return Response(payload={"MediaContainer": {
                "offset": offset, "totalSize": 2, "Metadata": [{
                    "type": "track", "historyKey": str(offset), "grandparentRatingKey": "artist",
                    "viewedAt": played_at, "librarySectionID": "music", "accountID": 7,
                }],
            }})

        get.side_effect = [
            account, page(0, 10_000), Response(payload={"MediaContainer": {"size": 0}}),
            account, page(0, 10_000), page(1, 1_000),
        ]
        with self.assertRaises(ValueError):
            plex_history_worker.synchronize(config, full=True, now=12_000)
        self.assertEqual(plex_listen_stats(server_id="test-server")["count"], 0)
        result = plex_history_worker.synchronize(config, now=12_000)
        self.assertEqual(result["inserted"], 2)
        self.assertEqual(result["oldestPlayedAt"], 1_000)

    @patch("backend.workers.plex_history.plex_history.iter_history")
    @patch("backend.workers.plex_history.plex_history.accounts")
    def test_sync_maps_exact_plex_id_when_server_alias_differs(
        self, accounts, iter_history
    ):
        self.register()
        with db() as connection:
            connection.execute(
                "UPDATE users SET plex_username = ?, plex_id = ? "
                "WHERE username = 'test-user'",
                ("bitemyear", "50651486"),
            )
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
        accounts.return_value = [{
            "account_id": "50651486",
            "aliases": ("Family Account",),
        }]
        iter_history.return_value = iter([{
            "history_key": "family-history-1",
            "account_id": "50651486",
            "artist_rating_key": "artist-1",
            "album_rating_key": "album-1",
            "played_at": 2_000.0,
        }])

        result = plex_history_worker.synchronize(
            {
                "url": "http://plex:32400",
                "token": "token",
                "machineIdentifier": "server-1",
                "librarySectionIds": ["music"],
            },
            full=True,
            now=3_000.0,
        )

        self.assertEqual(result["fetched"], 1)
        self.assertEqual(result["mapped"], 1)
        self.assertEqual(result["inserted"], 1)
        rows = get_plex_listens(user_id, 0, server_id="server-1")
        self.assertEqual(
            [row["history_key"] for row in rows],
            ["family-history-1"],
        )

    @patch("backend.workers.plex_history.plex_history.iter_history")
    @patch("backend.workers.plex_history.plex_history.accounts")
    def test_sync_maps_accounts_case_insensitively_and_stores_only_play_keys(
        self, accounts, iter_history
    ):
        self.register()
        with db() as connection:
            connection.execute(
                "UPDATE users SET plex_username = ?, plex_id = ? "
                "WHERE username = 'test-user'",
                ("JRamperSaud123", "global-plex-id"),
            )
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = 'test-user'"
            ).fetchone()["id"]
        accounts.return_value = [{
            "account_id": "7",
            "aliases": ("jrampersaud123",),
        }]
        iter_history.return_value = iter([
            {
                "history_key": "history-1",
                "account_id": "7",
                "artist_rating_key": "artist-1",
                "album_rating_key": "album-1",
                "played_at": 2_000.0,
            },
            {
                "history_key": "history-unmapped",
                "account_id": "8",
                "artist_rating_key": "artist-2",
                "album_rating_key": "album-2",
                "played_at": 2_100.0,
            },
        ])

        result = plex_history_worker.synchronize(
            {
                "url": "http://plex:32400",
                "token": "token",
                "machineIdentifier": "server-1",
                "librarySectionIds": ["music"],
            },
            full=True,
            now=3_000.0,
        )

        self.assertEqual(result["fetched"], 2)
        self.assertEqual(result["mapped"], 1)
        self.assertEqual(result["inserted"], 1)
        rows = get_plex_listens(user_id, 0, server_id="server-1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0].keys()), {
            "server_id",
            "history_key",
            "user_id",
            "artist_rating_key",
            "album_rating_key",
            "played_at",
        })

    @patch("backend.workers.plex_history.plex_history.iter_history")
    @patch("backend.workers.plex_history.plex_history.accounts")
    def test_failed_pagination_does_not_advance_durable_history_cursor(
        self, accounts, iter_history
    ):
        self.register()
        with db() as connection:
            connection.execute(
                "UPDATE users SET plex_username = ?, plex_id = ? "
                "WHERE username = 'test-user'",
                ("listener", "7"),
            )
        accounts.return_value = [{
            "account_id": "7",
            "aliases": ("listener",),
        }]

        def failing_history():
            for history_id in range(500):
                yield {
                    "history_key": f"history-{history_id}",
                    "account_id": "7",
                    "artist_rating_key": "artist-1",
                    "album_rating_key": "album-1",
                    "played_at": 2_000.0 + history_id,
                }
            raise requests.ConnectionError("later page failed")

        iter_history.return_value = failing_history()

        with self.assertRaises(requests.ConnectionError):
            plex_history_worker.synchronize(
                {
                    "url": "http://plex:32400",
                    "token": "token",
                    "machineIdentifier": "server-1",
                    "librarySectionIds": ["music"],
                },
                full=True,
                now=3_000.0,
            )

        self.assertEqual(
            plex_listen_stats(server_id="server-1")["count"],
            0,
        )

    @patch("backend.workers.plex_history._linked_user_indexes")
    @patch("backend.workers.plex_history.plex_history.accounts")
    def test_account_map_rejects_conflicting_id_and_alias_matches(
        self, accounts, linked_user_indexes
    ):
        accounts.return_value = [{
            "account_id": "50651486",
            "aliases": ("Family Account",),
        }]
        linked_user_indexes.return_value = (
            {"50651486": {8}},
            {"family account": {9}},
        )

        with self.assertLogs(
            "backend.workers.plex_history", level="WARNING"
        ) as logs:
            result = plex_history_worker._account_user_map({
                "url": "http://plex:32400",
                "token": "token",
            })

        self.assertEqual(result, {})
        self.assertIn(
            "account ID and aliases match different linked users",
            "\n".join(logs.output),
        )
