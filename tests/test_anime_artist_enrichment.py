"""Durable artist enrichment, incremental discovery, and review precedence."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import time
import unittest
from unittest.mock import patch

from flask import Flask

from backend import storage
from backend.routes import anime, music
from backend.services import anime_mapping_registry as registry
from backend.services import anime_musicbrainz as resolver
from backend.services import anime_theme_links
from backend.workers import anime_artist_enrichment as worker

from . import test_anime_artist_links as fixtures
from .test_anime_artist_links import ALI, ANIME, mapping, theme
from .test_anime_resolver import recording, release, release_group


class EnrichmentTests(unittest.TestCase):
    setUp = fixtures.ArtistLinksTests.setUp

    def test_manual_match_enriches_unopened_anime_ahead_of_routine_work(self):
        artist = {"id": 77, "slug": "aina_the_end", "name": "AiNA THE END"}
        mbid = "19827018-8590-4ff1-9ab1-d12296e75a63"
        songs = [
            ("kusuriya_no_hitorigoto", 12598, "Aikotoba", "e66ed876-e0fc-430a-bff0-1b3502261999"),
            ("dandadan_2nd_season", 13738, "Kakumei Douchuu", "66cbdf62-e98a-4783-a7a9-14bf04812430"),
            ("moonrise", 13708, "Daijoubu", "69be9d23-613e-4f55-81ec-f4b8c905ee72"),
            ("one_piece_heroines", 14526, "Blue Shining Star", "43261bbd-da82-4cbb-a8be-b3b160379c15"),
        ]
        details = {}
        appearances = []
        recordings = []
        for index, (slug, theme_id, title, group) in enumerate(songs):
            song = {"id": 8000 + index, "title": title, "artists": [artist]}
            details[slug] = {"slug": slug, "name": slug, "themes": [{"id": theme_id, "song": song}]}
            appearances.append({"slug": slug, "name": slug, "performances": [{
                "animeSlug": slug, "themeId": theme_id, "songId": song["id"], "songTitle": title,
            }]})
            recordings.append(recording(
                recording_id=f"aaaaaaaa-bbbb-cccc-dddd-{index:012d}", title=title,
                artist_id=mbid, artist_name="アイナ・ジ・エンド", releases=[release(group, title)],
            ))

        app = Flask(__name__)
        app.register_blueprint(anime.blueprint)
        app.register_blueprint(music.blueprint)
        client = app.test_client()
        self.enterContext(patch("backend.security.current_user", return_value={"id": 1, "role": "admin"}))
        self.enterContext(patch.object(music.lidarr, "cached_library_availability", return_value={}))
        self.enterContext(patch.object(music, "_download_snapshot", return_value={}))
        self.enterContext(patch.object(worker.animethemes, "detail", side_effect=details.__getitem__))
        provider = self.enterContext(patch.object(worker.animethemes, "artist_detail",
                                                 return_value={**artist, "anime": appearances}))
        self.enterContext(patch.object(resolver, "cached_mapping", return_value=None))
        self.enterContext(patch.object(resolver, "set_cache_document"))
        self.enterContext(patch.object(resolver.musicbrainz, "get", side_effect=[
            release_group(songs[0][3], "アイコトバ", artist_id=mbid),
            *[{"releases": []} for _ in songs[1:]],
        ]))
        search = self.enterContext(patch.object(resolver.musicbrainz, "search",
                                               return_value={"recordings": recordings}))
        previous_miss = details["moonrise"]["themes"][0]
        resolver.cache_mapping(previous_miss, resolver._result(previous_miss, "unmatched", "artist-not-found"))
        with storage.db() as connection:
            connection.execute("INSERT INTO anime_performance_jobs (anime_slug, theme_id, song_id, due_at) "
                               "VALUES ('older', 1, 1, 1)")

        wake = worker.anime_artist_links.enrichment_requested
        wake.clear()
        self.addCleanup(wake.clear)
        response = client.put("/api/anime/kusuriya_no_hitorigoto/themes/12598/mapping",
                              json={"releaseGroup": songs[0][3]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["mapping"]["artistLinks"], {"77": mbid})
        # The manual link alone must start discovery, even before an artist page visit.
        self.assertTrue(wake.is_set())
        wake.clear()
        self.assertTrue(worker.tick())
        provider.assert_called_once_with("aina_the_end", force_refresh=True)
        url = f"/api/music/artist/{mbid}/anime"
        self.assertTrue(client.get(url).get_json()["matching"])
        for _ in songs:
            self.assertTrue(worker.tick())
        payload = client.get(url).get_json()
        self.assertFalse(payload.get("matching"))
        self.assertEqual({item["slug"]: item["performances"][0]["releaseGroups"][0]["id"]
                          for item in payload["anime"]}, {slug: group for slug, _, _, group in songs})
        self.assertEqual(search.call_count, len(songs) - 1)
        for call in search.call_args_list:
            self.assertEqual(call.args[1], "recording")
            self.assertIn(f"arid:{mbid}", call.args[0])
        self.assertEqual(registry.get_mapping(8000)["provenance"], "manual")
        self.assertEqual(resolver.saved_automatic_mapping(previous_miss)["state"], "resolved")
        self.assertFalse(wake.is_set())
        provider.assert_called_once()

    def test_new_artist_evidence_retries_a_previous_miss_only_once(self):
        source = theme()
        job = {"anime_slug": ANIME["slug"], "theme_id": 12830, "song_id": 12787}
        self.enterContext(patch.object(resolver, "cached_mapping", return_value=None))
        self.enterContext(patch.object(resolver, "set_cache_document"))
        self.enterContext(patch.object(worker.animethemes, "detail", return_value={**ANIME, "themes": [source]}))
        resolver.cache_mapping(source, resolver._result(source, "unmatched", "artist-not-found"))
        # A different anime establishes the verified artist while the first miss is still fresh.
        anime_theme_links.sync_anime_theme_mapping(
            {"slug": "other"}, {**theme(), "id": 42, "song": {**theme()["song"], "id": 43}}, mapping(),
        )
        with patch.object(resolver, "_resolve_theme_live",
                          return_value=resolver._result(source, "unmatched", "no-exact-recording")) as live:
            worker.match_performance(job)
            worker.match_performance(job)
            live.assert_called_once_with(source, verified_artists={"ALI": ALI})

    def test_reviewed_song_does_not_requeue_every_minute_after_old_miss(self):
        self.seed()
        source = theme()
        with patch.object(resolver, "set_cache_document"):
            resolver.cache_mapping(source, mapping(state="unmatched"))
        registry.reject_mapping(source["song"]["id"], title="Professionalism", artists=["ALI"])
        with storage.db() as connection:
            connection.execute("UPDATE anime_automatic_matches SET retry_at=1")
            connection.execute("INSERT INTO anime_performance_jobs (anime_slug, theme_id, song_id) "
                               "VALUES ('the_fable', 12830, 12787)")
        with patch.object(worker.animethemes, "detail", return_value={**ANIME, "themes": [source]}):
            worker.match_performance(worker._claim("anime_performance_jobs"))
        with storage.db() as connection:
            due = connection.execute("SELECT due_at FROM anime_performance_jobs").fetchone()[0]
        self.assertAlmostEqual(due - time.time(), worker.REFRESH_INTERVAL, delta=5)

    def seed(self):
        anime_theme_links.sync_anime_theme_mapping(ANIME, theme(), mapping())
        worker.discover()

    def snapshot(self, extra=False):
        performances = [{"animeSlug": ANIME["slug"], "themeId": 12830, "songId": 12787}]
        if extra:
            performances.append({"animeSlug": ANIME["slug"], "themeId": 12831, "songId": 12788})
        return {"id": 916, "slug": "ali", "name": "ALI", "anime": [
            {**ANIME, "performances": performances}]}

    def test_discovery_restart_and_lease(self):
        self.seed()
        job = worker._claim("anime_artist_refresh_jobs")
        self.assertEqual(job["artist_mbid"], ALI)
        storage.init_db()
        worker.discover()
        self.assertIsNone(worker._claim("anime_artist_refresh_jobs"))
        with storage.db() as connection:
            connection.execute("UPDATE anime_artist_refresh_jobs SET lease_until=0")
        self.assertIsNotNone(worker._claim("anime_artist_refresh_jobs"))

    def test_existing_link_is_backfilled_and_repeated_matches_leave_active_job_alone(self):
        self.seed()
        with storage.db() as connection:
            connection.execute("DELETE FROM anime_artist_refresh_jobs")
        storage.init_db()
        worker.discover()
        first = worker._claim("anime_artist_refresh_jobs")
        self.assertEqual(first["artist_mbid"], ALI)
        wake = worker.anime_artist_links.enrichment_requested
        wake.clear()
        self.addCleanup(wake.clear)
        anime_theme_links.sync_anime_theme_mapping(ANIME, theme(), mapping())
        self.assertFalse(wake.is_set())
        self.assertIsNone(worker._claim("anime_artist_refresh_jobs"))

    def test_refresh_discovers_new_performances_without_duplicates(self):
        self.seed()
        job = worker._claim("anime_artist_refresh_jobs")
        with patch.object(worker.animethemes, "artist_detail", return_value=self.snapshot()):
            worker.refresh_artist(job)
        with patch.object(worker.animethemes, "artist_detail", return_value=self.snapshot(True)):
            worker.refresh_artist(job)
            worker.refresh_artist(job)
        with storage.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM anime_performance_jobs").fetchone()[0], 2)
            self.assertIn('12831', connection.execute("SELECT snapshot FROM anime_artist_refresh_jobs").fetchone()[0])

    def test_open_anime_section_moves_due_themes_ahead_of_backlog_until_closed(self):
        self.enterContext(patch.dict(worker.anime_artist_queue._watching, {}, clear=True))
        self.seed()
        with storage.db() as connection:
            connection.execute("INSERT INTO anime_performance_jobs (anime_slug, theme_id, song_id) "
                               "VALUES ('older', 1, 1)")
        with patch.object(worker.animethemes, "artist_detail", return_value=self.snapshot(True)):
            worker.tick()
        app = Flask(__name__)
        app.register_blueprint(music.blueprint)
        client = app.test_client()
        self.enterContext(patch("backend.security.current_user", return_value={"id": 1, "role": "user"}))
        self.enterContext(patch.object(music.lidarr, "cached_library_availability", return_value={}))
        self.enterContext(patch.object(music, "_download_snapshot", return_value={}))
        url = f"/api/music/artist/{ALI}/anime"
        self.assertEqual(client.get(url).get_json()["progress"], {"state": "queued", "pendingThemes": 2})
        with patch.object(worker, "match_performance") as match:
            worker.tick()
            self.assertEqual(match.call_args.args[0]["anime_slug"], "older")
            with storage.db() as connection:
                connection.execute("UPDATE anime_performance_jobs SET lease_until=0 WHERE theme_id=1")
            wake = worker.anime_artist_links.enrichment_requested
            wake.clear()
            self.addCleanup(wake.clear)
            client.get(url + "?watch=1")
            self.assertTrue(wake.is_set())
            wake.clear()
            client.get(url + "?watch=1")
            self.assertFalse(wake.is_set())
            worker.tick()
            self.assertEqual(match.call_args.args[0]["theme_id"], 12830)
            self.assertEqual(client.get(url).get_json()["progress"], {"state": "matching", "pendingThemes": 2})
            with patch.object(time, "monotonic", return_value=time.monotonic() + 60):
                worker.tick()
                self.assertEqual(match.call_args.args[0]["anime_slug"], "older")

    def test_success_survives_cache_loss_and_is_not_rematched(self):
        self.seed()
        source = theme()
        job = {"anime_slug": ANIME["slug"], "theme_id": source["id"], "song_id": source["song"]["id"]}
        with patch.object(resolver, "registered_mapping", return_value=None), patch.object(resolver, "cached_mapping", return_value=None), patch.object(resolver, "set_cache_document"), patch.object(worker.animethemes, "detail", return_value={**ANIME, "themes": [source]}), patch.object(resolver, "_resolve_theme_live", return_value=mapping()) as match:
            worker.match_performance(job)
            storage.init_db()
            worker.match_performance(job)
            self.assertEqual(match.call_count, 1)
            self.assertEqual(match.call_args.kwargs["verified_artists"], {"ALI": ALI})
            with patch.object(resolver.time, "time", return_value=time.time() + 100000000):
                self.assertEqual(resolver.stored_mapping(source)["state"], "resolved")
        self.assertTrue(anime_theme_links.links_for_release_group("test-group"))

    def test_negative_results_have_retry_cooldown(self):
        with patch.object(resolver, "set_cache_document"), patch.object(resolver, "registered_mapping", return_value=None), patch.object(resolver, "cached_mapping", return_value=None):
            resolver.cache_mapping(theme(), mapping(state="unmatched"))
            self.assertEqual(resolver.stored_mapping(theme())["state"], "unmatched")
            with patch.object(resolver.time, "time", return_value=time.time() + 90000):
                self.assertIsNone(resolver.stored_mapping(theme()))

    def test_manual_decisions_override_durable_automatic_match(self):
        with patch.object(resolver, "set_cache_document"):
            resolver.cache_mapping(theme(), mapping())
        with patch.object(resolver, "registered_mapping", return_value={"state": "rejected"}):
            self.assertEqual(resolver.stored_mapping(theme()), {"state": "rejected"})

    def test_shared_song_cannot_be_claimed_concurrently(self):
        with storage.db() as connection:
            connection.executemany(
                "INSERT INTO anime_performance_jobs (anime_slug, theme_id, song_id) VALUES (?, ?, ?)",
                [("a", 1, 10), ("b", 2, 10), ("c", 3, 11)])
        first = worker._claim("anime_performance_jobs")
        second = worker._claim("anime_performance_jobs")
        self.assertEqual((first["song_id"], second["song_id"]), (10, 11))
        self.assertIsNone(worker._claim("anime_performance_jobs"))

    def test_artist_page_uses_saved_snapshot_without_provider_request(self):
        self.seed()
        job = worker._claim("anime_artist_refresh_jobs")
        with patch.object(worker.animethemes, "artist_detail", return_value=self.snapshot()):
            worker.refresh_artist(job)
        with patch.object(worker.animethemes, "artist_detail", side_effect=AssertionError("unexpected network")):
            result = worker.anime_artist_links.appearances(ALI)
        self.assertEqual(result["anime"][0]["performances"][0]["songId"], 12787)

    def test_preferred_single_is_saved_for_artist_cards(self):
        anime_theme_links.sync_anime_theme_mapping(
            ANIME, theme(), mapping(releaseGroups=[{"id": "single", "title": "Single"},
                                                  {"id": "album", "title": "Album"}],
                                   preferredReleaseGroupId="single"))
        targets = anime_theme_links.release_groups_for_performances([
            {"animeSlug": ANIME["slug"], "themeId": theme()["id"], "songId": theme()["song"]["id"]}])
        self.assertEqual([group["id"] for group in next(iter(targets.values())) if group["preferred"]], ["single"])

    def test_shared_cooldown_releases_lease_without_counting_job_as_failed(self):
        self.seed()
        with patch.object(worker, "cooldown", return_value=0), patch.object(
                worker.animethemes, "artist_detail", side_effect=worker.ProviderDeferred("AnimeThemes", 497)):
            self.assertTrue(worker.tick())
        with storage.db() as connection:
            row = connection.execute("SELECT * FROM anime_artist_refresh_jobs").fetchone()
            self.assertEqual((row["lease_until"], row["failures"]), (0, 0))
            self.assertGreater(row["due_at"], time.time() + 490)

    def test_provider_failure_backoff_keeps_job(self):
        self.seed()
        with patch.object(worker.animethemes, "artist_detail", side_effect=ValueError("offline")), patch.object(worker.logger, "exception"):
            self.assertTrue(worker.tick())
        with storage.db() as connection:
            row = connection.execute("SELECT * FROM anime_artist_refresh_jobs").fetchone()
            self.assertEqual(row["failures"], 1)
            self.assertEqual(row["lease_until"], 0)
            self.assertGreater(row["due_at"], time.time())
