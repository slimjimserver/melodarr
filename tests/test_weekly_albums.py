"""Weekly selections use Deezer's website and keep all matched albums in editorial order."""

import json
import time
from unittest.mock import MagicMock, patch
from uuid import UUID

import requests

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend import health, storage
from backend.api_cache import set_cache_document
from backend.services import lidarr, musicbrainz, plex, weekly_albums
from backend.workers import charts as chart_worker
from tests.helpers import DatabaseTestCase

PATH = "/api/discover/albums-of-the-week"


def mbid(number):
    return str(UUID(int=number))


def card(number):
    return {
        "type": "album", "title": f"Record {number}", "id": str(number),
        "data": {"ALB_ID": str(number), "ART_NAME": "A band", "ORIGINAL_RELEASE_DATE": "2026-12-01",
                 "ALB_PICTURE": "a" * 32},
    }


def page(*items):
    state = {"title": "Albums of the week", "sections": [{"layout": "grid", "items": items}]}
    return "<script>window.__DZR_APP_STATE__ = " + json.dumps(state) + ";</script>"


def mb_group(number, title=None, artist="A band"):
    return {"id": mbid(number), "title": title or f"Record {number}", "primary-type": "Album",
            "artist-credit": [{"name": artist}]}


def entity(number, *targets, kind="release"):
    return {
        "resource": f"https://www.deezer.com/album/{number}",
        "relations": [{"target-type": kind, kind: {"id": mbid(n)}} for n in targets],
    }


class WeeklyAlbumTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = {"X-CSRF-Token": self.register()}
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")))

    def test_worker_resolves_full_website_grid_once_and_route_only_reads_cached_results(self):
        html = page(*(card(i) for i in range(1, 101))).encode()
        response = MagicMock(status_code=200)
        response.__enter__.return_value = response
        response.iter_content.return_value = [html[:50], html[50:]]
        batches = []

        def lookup(resources, **kwargs):
            self.assertEqual(kwargs["priority"], "background")
            batches.append(len(resources))
            ids = [int(resource.split("/")[-1]) for resource in resources]
            return {"urls": [entity(i, 1000 + i) for i in reversed(ids)]}

        def releases(query, resource, **kwargs):
            if resource == "album":
                self.assertTrue(query.startswith("rgid:("))
                return {"release-groups": [mb_group(i) for i in range(1, 101) if mbid(i) in query]}
            self.assertEqual(resource, "release")
            self.assertEqual(kwargs["priority"], "background")
            self.assertTrue(query.startswith("reid:(") and query.endswith(")"))
            return {"releases": [{"id": mbid(1000 + i), "release-group": {"id": mbid(i)}}
                                 for i in range(1, 101) if mbid(1000 + i) in query]}

        with (
            patch.object(requests, "get", return_value=response) as get,
            patch.object(musicbrainz, "lookup_urls", side_effect=lookup),
            patch.object(musicbrainz, "search", side_effect=releases) as search,
        ):
            weekly_albums.refresh()
            weekly_albums.refresh()
        get.assert_called_once()
        self.assertTrue(get.call_args.args[0].startswith("https://www.deezer.com/us/channels/module/"))
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(batches, [40, 40, 20])
        self.assertEqual(search.call_count, 6)
        self.assertEqual(self.app.test_client().get(PATH).status_code, 401)
        self.assertEqual(self.client.get("/discover/albums-of-the-week").status_code, 200)
        result = self.client.get(PATH)
        self.assertIn("no-store", result.headers["Cache-Control"])
        items = result.get_json()["items"]
        self.assertEqual([item["id"] for item in items], [mbid(i) for i in range(1, 101)])
        self.assertIn("cdn-images.dzcdn.net/images/cover/", items[0]["coverArt"])

    def test_direct_release_lookups_recover_missing_parents_without_guessing_by_title(self):
        albums = weekly_albums.parse_albums(page(card(1165943522), card(1169771452), card(3)))
        albums[0].update(name="the eternal sunshine tour live", artist="Ariana Grande")
        albums[1].update(name="lost demos", artist="Phoebe Bridgers")
        tour = "9f46c7e4-116a-40a4-b0be-1d4626ea2611"
        demos = "9c8c692c-4b9f-4b27-9715-fe81cfb40df7"
        parents = {
            tour: "d9e5c46b-8ab0-4d7b-8320-1441e70fa9bf",
            demos: "e7d8cb32-d846-400e-afd4-953696b3695f",
        }
        links = [entity(1165943522, 1), entity(1169771452, 2), entity(3, 3)]
        links[0]["relations"][0]["release"]["id"] = tour
        links[1]["relations"][0]["release"]["id"] = demos

        def direct(path, inc, *, priority, include_cache_status):
            self.assertEqual(inc, "release-groups+artist-credits")
            self.assertEqual(priority, "background")
            key = path.removeprefix("/release/")
            return {"id": key, "release-group": {"id": parents[key]}}

        with (
            patch.object(musicbrainz, "lookup_urls", return_value={"urls": links}),
            patch.object(musicbrainz, "search", side_effect=[
                {"releases": [{"id": demos}, {"id": mbid(3), "release-group": {"id": mbid(4)}}]},
                {"release-groups": [
                    {**mb_group(1, "The Eternal Sunshine Tour Live", "Ariana Grande"), "id": parents[tour]},
                    {**mb_group(2, "Lost Demos", "Phoebe Bridgers"), "id": parents[demos]},
                    mb_group(4, "Record 3"),
                ]},
            ]) as search,
            patch.object(musicbrainz, "get", side_effect=direct) as get,
        ):
            selected = weekly_albums.resolve_albums(albums)
        self.assertEqual([a["id"] for a in selected], [parents[tour], parents[demos], mbid(4)])
        self.assertEqual(get.call_count, 2)
        self.assertEqual(search.call_count, 2)

    def test_unresolved_and_conflicting_edition_links_remain_hidden(self):
        albums = weekly_albums.parse_albums(page(card(1), card(2), card(3), card(4)))
        links = {"urls": [entity(1, 10), entity(2, 11), entity(3, 12, 13), entity(4, 14)]}
        missing = requests.Response()
        missing.status_code = 404
        with (
            patch.object(musicbrainz, "lookup_urls", return_value=links),
            patch.object(musicbrainz, "search", return_value={"releases": [
                {"id": mbid(12), "release-group": {"id": mbid(3)}},
                {"id": mbid(14), "release-group": {"id": mbid(4)}},
            ], "release-groups": [mb_group(4)]}) as search,
            patch.object(musicbrainz, "get", side_effect=[
                requests.HTTPError(response=missing),
                {"id": mbid(999), "release-group": {"id": mbid(2)}},
                {"id": mbid(13), "release-group": {"id": mbid(5)}},
            ]),
        ):
            selected = weekly_albums.resolve_albums(albums)
        self.assertEqual([a["id"] for a in selected], [mbid(4)])
        self.assertEqual(search.call_count, 2)

    def test_refresh_is_daily_and_matching_retries_reuse_the_website_snapshot(self):
        start = time.time()
        albums = weekly_albums.parse_albums(page(card(1)))
        selection = [{**albums[0], "id": mbid(1)}]
        # A pre-upgrade selection should be repaired on startup even if it is recent.
        old = {"items": [{"name": "Old match", "id": mbid(2)}], "updated": start - 60}
        set_cache_document(weekly_albums.NAMESPACE, "latest", old, 86400)
        with (
            patch.object(weekly_albums, "_fetch", return_value=albums) as fetch,
            patch.object(weekly_albums, "resolve_albums", side_effect=[requests.Timeout, selection, selection]),
            patch.object(time, "time", return_value=start) as clock,
        ):
            with self.assertRaises(requests.Timeout):
                weekly_albums.refresh()
            self.assertEqual(weekly_albums.snapshot()["items"], old["items"])
            clock.return_value += 300
            self.assertTrue(weekly_albums.refresh())
            self.assertEqual(weekly_albums.snapshot()["items"], selection)
            clock.return_value += 24 * 3600 - 1
            self.assertFalse(weekly_albums.snapshot()["stale"])
            self.assertFalse(weekly_albums.refresh())
            fetch.assert_called_once()
            clock.return_value += 1
            self.assertTrue(weekly_albums.snapshot()["stale"])
            self.assertTrue(weekly_albums.refresh())
            self.assertEqual(fetch.call_count, 2)

    def test_only_unmatched_albums_are_removed_and_distinct_editions_stay(self):
        albums = weekly_albums.parse_albums(page(*(card(i) for i in range(1, 8))))

        links = {"urls": [entity(1, 1, kind="release-group"), entity(2, 10, 11), entity(4, 12, 13)]}
        releases = {"releases": [{"id": mbid(i), "release-group": {"id": mbid(g)}}
                                 for i, g in ((10, 2), (11, 3), (12, 1), (13, 1))]}
        releases["releases"][2].update({"title": "Record 4", "artist-credit": [{"name": "A band"}]})
        groups = {"release-groups": [mb_group(2), mb_group(3), mb_group(5, artist="Wrong artist"),
                                     mb_group(6), mb_group(7, "Record 6")]}
        with (
            patch.object(musicbrainz, "lookup_urls", return_value=links),
            patch.object(musicbrainz, "search", return_value={
                **releases, "release-groups": [mb_group(1), *groups["release-groups"]],
            }),
        ):
            selected = weekly_albums.resolve_albums(albums)
        self.assertEqual([(a["name"], a["id"]) for a in selected],
                         [("Record 1", mbid(1)), ("Record 3", mbid(3)), ("Record 4", mbid(1))])

    def test_a_truncated_search_does_not_hide_an_unrelated_match(self):
        albums = weekly_albums.parse_albums(page(card(1), card(2)))
        groups = [mb_group(i) for i in (1, 2)]
        with (
            patch.object(musicbrainz, "lookup_urls", return_value={"urls": []}),
            patch.object(musicbrainz, "search", side_effect=[
                {"count": 102, "release-groups": groups},
                {"count": 101, "release-groups": groups[:1]},
                {"count": 1, "release-groups": groups[1:]},
            ]),
        ):
            selected = weekly_albums.resolve_albums(albums)
        self.assertEqual([a["id"] for a in selected], [mbid(2)])

    def test_a_busy_compound_query_can_be_split_but_does_not_ignore_retry_after(self):
        albums = weekly_albums.parse_albums(page(*(card(n) for n in range(1, 7))))
        busy = requests.Response()
        busy.status_code = 503
        busy.headers["Retry-After"] = "1"
        groups = [mb_group(n) for n in range(1, 7)]
        with (
            patch.object(time, "sleep") as sleep,
            patch.object(musicbrainz, "lookup_urls", return_value={"urls": []}),
            patch.object(musicbrainz, "search", side_effect=[
                requests.HTTPError(response=busy),
                {"release-groups": groups[:3]}, {"release-groups": groups[3:]},
                requests.HTTPError(response=busy),
            ]) as search,
        ):
            self.assertEqual(len(weekly_albums.resolve_albums(albums)), 6)
            busy.headers["Retry-After"] = "60"
            with self.assertRaises(requests.HTTPError):
                weekly_albums.resolve_albums(albums)
            sleep.assert_called_once_with(1)
            self.assertEqual(search.call_count, 4)

    def test_followed_artist_catalog_can_fill_search_gaps_only_for_unique_exact_matches(self):
        albums = weekly_albums.parse_albums(page(*(card(i) for i in range(1, 6))))
        with storage.db() as conn:
            conn.execute("INSERT INTO followed_artists_catalog(mbid,name) VALUES (?,?)", (mbid(99), "A Band"))
            conn.execute("INSERT INTO artist_follows(user_id,artist_mbid,followed_at) SELECT id,?,1 FROM users",
                         (mbid(99),))
            for group, title, artist, day in [
                (1, "Record 1", "A Band", "2026-12-01"),
                (2, "Record 2", "Other", "2026-12-01"),
                (3, "Record 3", "A Band", "2026-12-02"),
                (4, "Record 4", "A Band", "2026-12-01"),
                (5, "Record 4", "A Band", "2026-12-01"),
                (6, "Record 5", "A Band", "2026-12-01"),
            ]:
                conn.execute("INSERT INTO followed_artist_releases VALUES (?,?,?,'Album',?,?,?,?)",
                             (mbid(99), mbid(group), title, day, day, day, artist))
        with (
            patch.object(musicbrainz, "lookup_urls", return_value={"urls": []}),
            patch.object(musicbrainz, "search", return_value={"release-groups": [
                mb_group(7, "Record 5", "A Band"),
            ]}),
        ):
            selected = weekly_albums.resolve_albums(albums)
        self.assertEqual([a["id"] for a in selected], [mbid(1)])

    def test_existing_plex_lidarr_requested_download_and_partial_albums_are_kept(self):
        items = [{**a, "id": mbid(i)} for i, a in enumerate(
            weekly_albums.parse_albums(page(*(card(i) for i in range(1, 7)))), 1)]
        set_cache_document(weekly_albums.NAMESPACE, "latest", {"items": items, "updated": 0}, 60)
        storage.save_service("plex", {"url": "http://plex", "machineIdentifier": "fixture"})
        with storage.db() as conn:
            conn.execute("INSERT INTO request_history(user_id,kind,mbid,name,created_at) "
                         "SELECT id,'release-group',?,'Record 3',1 FROM users", (mbid(3),))
            conn.execute("INSERT INTO request_history(user_id,kind,mbid,name,created_at) "
                         "SELECT id,'artist',?,'A Band',2 FROM users", (mbid(99),))
        with (
            patch.object(plex, "cached_library_index", return_value={
                "releaseGroupsByMbid": {mbid(1): [{"url": "https://app.plex.tv/album"}]},
            }),
            patch.object(lidarr, "cached_library_availability", return_value={
                mbid(2): {"fullyAvailable": True}, mbid(3): {"monitored": True},
                mbid(5): {"trackFileCount": 1, "monitored": True},
                # Requesting an artist may monitor every album in Lidarr.
                mbid(6): {"monitored": True, "trackFileCount": 0, "artistMbid": mbid(99)},
            }),
            patch.object(lidarr, "cached_download_availability", return_value={
                mbid(4): {"status": "downloading", "progress": 60},
            }),
        ):
            data = self.client.get(PATH).get_json()
        self.assertTrue(data["stale"])
        self.assertEqual([a["availability"] for a in data["items"]],
                         ["available", "available", "requested", "downloading", "partial", "missing"])
        self.assertEqual(data["items"][0]["plexUrl"], "https://app.plex.tv/album")
        self.assertTrue(data["items"][5]["availableInLidarr"])
        self.assertIsNone(data["items"][5]["requestStatus"])
        self.assertIsNone(data["items"][4]["requestStatus"])
        layout = self.client.get("/api/me/discover").get_json()["layout"]
        layout["hidden"].append("weekly")
        self.assertEqual(self.client.put("/api/me/discover/layout", json=layout, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/me/discover").get_json()["layout"], layout)

    def test_outage_keeps_last_selection_and_no_untrusted_provider_urls_are_used(self):
        self.assertTrue(self.client.get(PATH).get_json()["pending"])
        unsafe = card(1)
        unsafe["data"]["ALB_PICTURE"] = "https://example.com"
        self.assertFalse(weekly_albums.parse_albums(page(unsafe))[0]["coverArt"])
        for broken in ("<html>error</html>", page(), page(card(1)).replace("Albums of the week", "Other")):
            with self.assertRaises(ValueError):
                weekly_albums.parse_albums(broken)
        old = {"items": [{"name": "Saved", "id": mbid(1)}], "updated": 0}
        set_cache_document(weekly_albums.NAMESPACE, "latest", old, 60)
        with patch.object(requests, "get", side_effect=requests.Timeout), self.assertRaises(requests.Timeout):
            weekly_albums.refresh()
        self.assertEqual(weekly_albums.snapshot(), {**old, "stale": True})

    def test_worker_retries_a_failed_first_refresh_without_publishing_an_empty_list(self):
        attempts = []

        def wait(delay):
            self.assertEqual(delay, chart_worker.charts.RETRY_TTL)
            attempts.append(self.client.get(PATH).get_json())
            if len(attempts) == 2:
                raise StopIteration

        albums = weekly_albums.parse_albums(page(card(1)))
        with (
            patch.dict(health._jobs, clear=True),
            patch.object(chart_worker, "Event") as event,
            patch.object(weekly_albums, "_fetch", side_effect=[requests.Timeout, albums]),
            patch.object(musicbrainz, "lookup_urls", return_value=entity(1, 1, kind="release-group")),
            patch.object(musicbrainz, "search", return_value={"release-groups": [mb_group(1)]}),
            self.assertLogs(chart_worker.logger, level="WARNING"),
            self.assertRaises(StopIteration),
        ):
            event.return_value.wait.side_effect = wait
            chart_worker.run_weekly_albums()
        self.assertEqual(attempts[0], {"items": [], "pending": False})
        self.assertEqual(attempts[1]["items"][0]["id"], mbid(1))
