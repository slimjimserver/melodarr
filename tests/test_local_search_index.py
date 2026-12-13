from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch

from flask import Flask

from backend import api_cache, storage, track_search_index
from backend.api_cache import commit_json_responses
from backend.routes import discovery
from backend.services import musicbrainz


class LocalTrackSearchIndexTests(unittest.TestCase):
    artist_mbid = "11111111-1111-4111-8111-111111111111"
    second_artist_mbid = "11111111-1111-4111-8111-222222222222"
    release_group_mbid = "22222222-2222-4222-8222-222222222222"
    recording_mbid = "33333333-3333-4333-8333-333333333333"
    release_mbid = "44444444-4444-4444-8444-444444444444"

    @classmethod
    def setUpClass(cls):
        # Track results include acquisition state from the durable database.
        storage.init_db()

    def setUp(self):
        api_cache.init_cache_db()
        track_search_index.initialize()
        with api_cache.cache_db() as connection:
            connection.execute("DELETE FROM track_search_artist_snapshot_tracks")
            connection.execute("DELETE FROM track_search_artist_snapshot_meta")
            connection.execute("DELETE FROM track_search_artist_names")
            connection.execute("DELETE FROM track_search_relations")
            connection.execute("DELETE FROM track_search_title_keys")
            connection.execute("DELETE FROM track_search_release_group_refs")
            connection.execute(
                "DELETE FROM api_cache WHERE cache_key LIKE 'track-search-test:%'"
            )
            connection.executemany(
                "DELETE FROM api_cache WHERE cache_key = ?",
                ((key,) for key in self._metadata_keys()),
            )

    def tearDown(self):
        with api_cache.cache_db() as connection:
            connection.execute("DELETE FROM track_search_artist_snapshot_tracks")
            connection.execute("DELETE FROM track_search_artist_snapshot_meta")
            connection.execute("DELETE FROM track_search_artist_names")
            connection.execute("DELETE FROM track_search_relations")
            connection.execute("DELETE FROM track_search_title_keys")
            connection.execute("DELETE FROM track_search_release_group_refs")
            connection.execute(
                "DELETE FROM api_cache WHERE cache_key LIKE 'track-search-test:%'"
            )
            connection.executemany(
                "DELETE FROM api_cache WHERE cache_key = ?",
                ((key,) for key in self._metadata_keys()),
            )

    def _metadata_keys(self):
        return (
            musicbrainz.metadata_cache_key(
                f"/artist/{self.artist_mbid}",
                "aliases+url-rels+genres",
            ),
            musicbrainz.metadata_cache_key(
                "/release-group",
                "aliases",
                artist=self.artist_mbid,
                limit=100,
                offset=0,
            ),
            musicbrainz.metadata_cache_key(
                f"/release/{self.release_mbid}",
                "recordings+artist-credits",
            ),
        )

    def _artist(self, mbid=None, name="羊文学", aliases=None):
        return {
            "id": mbid or self.artist_mbid,
            "name": name,
            "sort-name": name,
            "aliases": aliases or [{"name": "Hitsuji Bungaku"}],
        }

    def _group(self):
        artist = self._artist()
        return {
            "id": self.release_group_mbid,
            "title": "12 hugs (like butterflies)",
            "first-release-date": "2023-12-06",
            "primary-type": "Album",
            "secondary-types": [],
            "artist-credit": [{"name": "羊文学", "artist": artist}],
        }

    def _release(self):
        group = self._group()
        return {
            "id": self.release_mbid,
            "title": "12 hugs (like butterflies)",
            "release-group": group,
            "artist-credit": group["artist-credit"],
            "media": [{"tracks": [{
                "title": "more than words",
                "artist-credit": group["artist-credit"],
                "recording": {
                    "id": self.recording_mbid,
                    "title": "more than words",
                    "artist-credit": group["artist-credit"],
                },
            }]}],
        }

    def _seed_complete_index(self):
        artist = self._artist()
        group = self._group()
        page = {"release-groups": [group], "release-group-count": 1}
        api_cache.set_cache_document(
            "track-search-test",
            "groups",
            page,
            3600,
        )
        cache_key = api_cache.document_cache_key(
            "track-search-test",
            "groups",
        )
        track_search_index.index_artist(artist)
        track_search_index.index_release_group_page(page, cache_key)
        release = self._release()
        track_search_index.index_release(release, cache_key)
        track_search_index.index_release(release, cache_key)

    def test_rebuild_imports_only_compact_identity_and_pointer_rows(self):
        artist = self._artist()
        page = {
            "release-groups": [self._group()],
            "release-group-count": 1,
        }
        commit_json_responses([
            musicbrainz.metadata_cache_record(
                f"/artist/{self.artist_mbid}",
                "aliases+url-rels+genres",
                artist,
            ),
            musicbrainz.metadata_cache_record(
                "/release-group",
                "aliases",
                page,
                artist=self.artist_mbid,
                limit=100,
                offset=0,
            ),
            musicbrainz.metadata_cache_record(
                f"/release/{self.release_mbid}",
                "recordings+artist-credits",
                self._release(),
            ),
        ])

        stats = track_search_index.rebuild_from_cache()

        self.assertEqual(stats["trackRelationRows"], 1)
        self.assertGreaterEqual(stats["artistNameRows"], 3)
        self.assertGreaterEqual(stats["releaseGroupRefRows"], 1)
        with api_cache.cache_db() as connection:
            relation_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(track_search_relations)"
                )
            }
        self.assertEqual(relation_columns, {
            "normalized_title",
            "artist_mbid",
            "recording_mbid",
            "release_group_mbid",
            "source_mask",
        })

    def test_schema_upgrade_backfills_tracks_from_cached_releases(self):
        legacy_release = self._release()
        legacy_release.pop("release-group")
        commit_json_responses([
            musicbrainz.metadata_cache_record(
                "/release-group",
                "aliases",
                {"release-groups": [self._group()]},
                artist=self.artist_mbid,
                limit=100,
                offset=0,
            ),
            musicbrainz.metadata_cache_record(
                f"/release/{self.release_mbid}",
                "recordings+artist-credits",
                legacy_release,
            ),
        ])
        with api_cache.cache_db() as connection:
            connection.execute("DELETE FROM track_search_relations")
            connection.execute(
                "INSERT OR REPLACE INTO track_search_meta (key, value) "
                "VALUES ('schema-version', '3')"
            )

        with patch.object(track_search_index, "_initialized", False):
            track_search_index.initialize()

        matches = track_search_index.search_artist_tracks(
            self.artist_mbid,
            "more than words",
        )
        self.assertEqual(
            [match["release_group_mbid"] for match in matches],
            [self.release_group_mbid],
        )

    def test_cached_release_can_backfill_a_missing_track_relation(self):
        cache_key = musicbrainz.metadata_cache_key(
            f"/release/{self.release_mbid}",
            "recordings+artist-credits",
        )
        legacy_release = self._release()
        legacy_release.pop("release-group")
        track_search_index.index_release_group_page(
            {"release-groups": [self._group()]},
            "track-search-test:groups",
        )
        commit_json_responses([
            musicbrainz.metadata_cache_record(
                f"/release/{self.release_mbid}",
                "recordings+artist-credits",
                legacy_release,
            ),
        ])

        self.assertTrue(track_search_index.index_cached_release(cache_key))
        self.assertEqual(
            track_search_index.search_artist_tracks(
                self.artist_mbid,
                "more than words",
            )[0]["release_group_mbid"],
            self.release_group_mbid,
        )

    def test_artist_track_lookup_returns_every_matching_release_group(self):
        self._seed_complete_index()
        single_group_id = "55555555-5555-4555-8555-555555555555"
        single = self._release()
        single["id"] = "66666666-6666-4666-8666-666666666666"
        single["release-group"] = {
            **self._group(),
            "id": single_group_id,
            "title": "more than words",
            "primary-type": "Single",
        }
        track_search_index.index_release(single, "track-search-test:single")

        matches = track_search_index.search_artist_tracks(
            self.artist_mbid,
            "more than words",
        )

        self.assertEqual(
            {match["release_group_mbid"] for match in matches},
            {self.release_group_mbid, single_group_id},
        )
        self.assertEqual(
            track_search_index.search_artist_tracks(self.artist_mbid, "more words"),
            [],
        )
        self.assertEqual(
            track_search_index.search_artist_tracks(
                self.second_artist_mbid,
                "more than words",
            ),
            [],
        )

    def test_artist_track_lookup_matches_contiguous_phrase_in_both_indexes(self):
        releases = []
        for number, title in enumerate(
            ("Calling My Name", "SMALL TOWN FAME", "Call Me", "All Me"),
            start=1,
        ):
            release = self._release()
            release["id"] = f"44444444-4444-4444-8444-{number:012d}"
            release["release-group"]["id"] = (
                f"22222222-2222-4222-8222-{number:012d}"
            )
            release["title"] = f"Phrase regression {number}"
            release["release-group"]["title"] = release["title"]
            track = release["media"][0]["tracks"][0]
            track["title"] = title
            track["recording"]["title"] = title
            track["recording"]["id"] = (
                f"33333333-3333-4333-8333-{number:012d}"
            )
            releases.append(release)
            track_search_index.index_release(
                release, f"track-search-test:phrase:{number}",
            )

        expected_group = releases[-1]["release-group"]["id"]
        for has_snapshot in (False, True):
            with self.subTest(has_snapshot=has_snapshot):
                if has_snapshot:
                    track_search_index.replace_artist_track_snapshot(
                        self.artist_mbid, releases,
                        release_count=4, recording_count=4,
                    )
                for query in ("All me", "all m"):
                    self.assertEqual(
                        [match["release_group_mbid"] for match in
                         track_search_index.search_artist_tracks(
                             self.artist_mbid, query,
                         )],
                        [expected_group],
                    )
                self.assertEqual(
                    track_search_index.search_artist_tracks(
                        self.artist_mbid, "me all",
                    ),
                    [],
                )

    def test_artist_recording_fallback_requires_contiguous_phrase(self):
        recordings = []
        for number, title in enumerate(
            ("Calling My Name", "SMALL TOWN FAME", "Call Me", "All Me"),
            start=1,
        ):
            recordings.append({
                "title": title,
                "artist-credit": self._group()["artist-credit"],
                "releases": [{"release-group": {
                    "id": f"22222222-2222-4222-8222-{number:012d}",
                }}],
            })

        self.assertEqual(
            track_search_index.recording_search_matches(
                {"recordings": recordings}, self.artist_mbid, "All me",
            ),
            [{
                "normalized_title": "all me",
                "release_group_mbid": "22222222-2222-4222-8222-000000000004",
            }],
        )

    def test_recording_search_populates_track_release_group_relations(self):
        group = self._group()
        recording = {
            "id": self.recording_mbid,
            "title": "more than words",
            "artist-credit": group["artist-credit"],
            "releases": [{
                "id": self.release_mbid,
                "title": group["title"],
                "release-group": group,
            }],
        }

        track_search_index.index_recording_search({"recordings": [recording]})

        matches = track_search_index.search_artist_tracks(
            self.artist_mbid,
            "more than words",
        )
        self.assertEqual(
            [match["release_group_mbid"] for match in matches],
            [self.release_group_mbid],
        )

    def test_romanized_track_and_recording_alias_find_canonical_title(self):
        release = self._release()
        track = release["media"][0]["tracks"][0]
        track["title"] = "幸せ。"
        track["recording"]["title"] = "幸せ。"
        track["recording"]["aliases"] = [{"name": "Happiness"}]
        track_search_index.index_release(release, "track-search-test:shiawase")

        for query in ("幸せ", "shiawase", "Happiness"):
            with self.subTest(query=query):
                matches = track_search_index.search_artist_tracks(
                    self.artist_mbid, query,
                )
                self.assertEqual(matches, [{
                    "normalized_title": "幸せ",
                    "release_group_mbid": self.release_group_mbid,
                }])
        self.assertEqual(
            track_search_index.exact_track_matches(
                self.artist_mbid, "shiawase",
            )[0]["normalized_title"],
            "幸せ",
        )
        self.assertEqual(
            track_search_index.search_artist_tracks(
                self.second_artist_mbid, "shiawase",
            ),
            [],
        )

    def test_version_five_migration_preserves_uncached_track_relations(self):
        release = self._release()
        track = release["media"][0]["tracks"][0]
        track["title"] = "幸せ。"
        track["recording"]["title"] = "幸せ。"
        track_search_index.index_release(release, "")
        with api_cache.cache_db() as connection:
            connection.execute("DELETE FROM track_search_title_keys")
            connection.execute(
                "UPDATE track_search_meta SET value = '5' "
                "WHERE key = 'schema-version'"
            )

        with patch.object(track_search_index, "_initialized", False):
            track_search_index.initialize()

        matches = track_search_index.search_artist_tracks(
            self.artist_mbid, "shiawase",
        )
        self.assertEqual(
            [match["release_group_mbid"] for match in matches],
            [self.release_group_mbid],
        )

    def test_cached_group_uses_compact_metadata_after_source_cache_expires(self):
        self._seed_complete_index()
        cache_key = api_cache.document_cache_key(
            "track-search-test",
            "groups",
        )
        with api_cache.cache_db() as connection:
            connection.execute(
                "DELETE FROM api_cache WHERE cache_key = ?",
                (cache_key,),
            )

        groups = track_search_index.cached_release_groups([
            self.release_group_mbid,
        ])

        self.assertEqual(
            groups[self.release_group_mbid]["title"],
            "12 hugs (like butterflies)",
        )
        self.assertEqual(groups[self.release_group_mbid]["primary-type"], "Album")
        self.assertEqual(
            groups[self.release_group_mbid]["artist-credit"][0]["artist"]["id"],
            self.artist_mbid,
        )

    @patch("backend.services.musicbrainz.search")
    def test_transliterated_and_canonical_queries_use_zero_musicbrainz_calls(
        self,
        search,
    ):
        self._seed_complete_index()
        app = Flask(__name__)
        queries = (
            "more%20than%20words%20Hitsujibungaku",
            "more%20than%20words%20Hitsuji%20Bungaku",
            "more%20than%20words%20%E7%BE%8A%E6%96%87%E5%AD%A6",
        )
        responses = []
        for query in queries:
            with app.test_request_context(f"/api/search?q={query}&type=track"):
                responses.append(discovery.search.__wrapped__().get_json())

        self.assertEqual(
            [payload["results"][0]["id"] for payload in responses],
            [self.release_group_mbid] * 3,
        )
        self.assertEqual(
            responses[0]["results"][0]["name"],
            "12 hugs (like butterflies)",
        )
        self.assertTrue(all(
            payload["results"][0]["coverArt"]
            == f"/api/artwork/release-group/{self.release_group_mbid}?size=thumb"
            for payload in responses
        ))
        self.assertTrue(all(payload["source"] == "local" for payload in responses))
        search.assert_not_called()
        stats = track_search_index.stats()
        self.assertEqual(stats["trackRelationRows"], 1)

    @patch("backend.search.ranking.has_strong_recording_match", return_value=True)
    @patch("backend.services.musicbrainz.search")
    def test_explicit_musicbrainz_track_search_bypasses_local_hit(
        self, search, strong_match
    ):
        self._seed_complete_index()
        remote_group = {
            **self._group(),
            "id": "55555555-5555-4555-8555-555555555555",
            "title": "More Than Words (Live)",
        }
        remote_recording = {
            "id": "66666666-6666-4666-8666-666666666666",
            "title": "more than words",
            "artist-credit": remote_group["artist-credit"],
            "releases": [{
                "id": "77777777-7777-4777-8777-777777777777",
                "title": remote_group["title"],
                "release-group": remote_group,
                "artist-credit": remote_group["artist-credit"],
            }],
        }
        search.side_effect = [
            {"recordings": [remote_recording]},
            {"release-groups": [remote_group]},
        ]
        app = Flask(__name__)
        query = "more%20than%20words%20Hitsujibungaku"
        with app.test_request_context(f"/api/search?q={query}&type=track"):
            local = discovery.search.__wrapped__()
        with app.test_request_context(
            f"/api/search?q={query}&type=track&musicbrainz=1"
        ):
            direct = discovery.search.__wrapped__()

        self.assertEqual(local.get_json()["source"], "local")
        self.assertEqual(local.get_json()["results"][0]["id"], self.release_group_mbid)
        self.assertEqual(direct.status_code, 200)
        self.assertEqual(direct.get_json()["source"], "musicbrainz")
        self.assertEqual(direct.get_json()["results"][0]["id"], remote_group["id"])
        self.assertEqual([call.args[1] for call in search.call_args_list], ["track", "album"])
        self.assertIn(f"arid:{self.artist_mbid}", search.call_args_list[0].args[0])
        strong_match.assert_called_once()

    @patch(
        "backend.search.providers.recording_release_group_results",
        return_value=[],
    )
    @patch("backend.services.musicbrainz.search")
    def test_ambiguous_alias_is_not_guessed(self, search, release_results):
        track_search_index.index_artist(self._artist())
        track_search_index.index_artist(self._artist(
            self.second_artist_mbid,
            name="Hitsujibungaku",
            aliases=[],
        ))
        search.side_effect = [
            {"recordings": []},
            {"recordings": []},
            {"release-groups": []},
            {"artists": [self._artist(), self._artist(self.second_artist_mbid)]},
        ]
        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=more%20than%20words%20Hitsujibungaku&type=track"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("arid:", search.call_args_list[0].args[0])
        self.assertEqual(len(search.call_args_list), 4)
        self.assertEqual(search.call_args_list[2].args[1], "album")
        self.assertEqual(search.call_args_list[3].args[1], "artist")
        release_results.assert_called_once()

    @patch(
        "backend.search.providers.recording_release_group_results",
        return_value=[],
    )
    @patch("backend.services.musicbrainz.search")
    def test_incomplete_local_track_index_falls_back_with_resolved_artist(
        self,
        search,
        release_results,
    ):
        track_search_index.index_artist(self._artist())
        search.return_value = {"recordings": []}
        app = Flask(__name__)
        with app.test_request_context(
            "/api/search?q=more%20than%20words%20Hitsujibungaku&type=track"
        ):
            response = discovery.search.__wrapped__()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(search.call_count, 3)
        self.assertIn(f"arid:{self.artist_mbid}", search.call_args_list[0].args[0])
        self.assertEqual(search.call_args_list[0].args[1], "track")
        self.assertEqual(search.call_args_list[1].args, ('recording:"more than words Hitsujibungaku"', "track"))
        self.assertIn(f"arid:{self.artist_mbid}", search.call_args_list[2].args[0])
        self.assertEqual(search.call_args_list[2].args[1], "album")
        release_results.assert_called_once()

    @patch(
        "backend.search.providers.recording_release_group_results",
        return_value=[],
    )
    @patch("backend.services.musicbrainz.search")
    def test_alias_fallback_is_cached_for_the_next_search(
        self,
        search,
        release_results,
    ):
        search.side_effect = [
            {"recordings": []},
            {"recordings": []},
            {"release-groups": []},
            {"artists": [self._artist()]},
            {"recordings": []},
        ]
        app = Flask(__name__)
        url = "/api/search?q=more%20than%20words%20Hitsujibungaku&type=track"
        with app.test_request_context(url):
            first = discovery.search.__wrapped__()

        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(search.call_args_list), 5)
        self.assertEqual(search.call_args_list[2].args[1], "album")
        self.assertEqual(search.call_args_list[3].args[1], "artist")

        search.reset_mock()
        search.side_effect = None
        search.return_value = {"recordings": []}
        with app.test_request_context(url):
            second = discovery.search.__wrapped__()

        self.assertEqual(second.status_code, 200)
        self.assertEqual(search.call_count, 3)
        self.assertIn(f"arid:{self.artist_mbid}", search.call_args_list[0].args[0])
        self.assertEqual(search.call_args_list[1].args, ('recording:"more than words Hitsujibungaku"', "track"))
        self.assertIn(f"arid:{self.artist_mbid}", search.call_args_list[2].args[0])
        release_results.assert_called()


class LocalAlbumSearchIndexTests(unittest.TestCase):
    coldplay_mbid = "11111111-1111-4111-8111-111111111111"
    hitsuji_mbid = "22222222-2222-4222-8222-222222222222"
    ludwig_mbid = "33333333-3333-4333-8333-333333333333"
    other_mbid = "44444444-4444-4444-8444-444444444444"

    def setUp(self):
        api_cache.init_cache_db()
        track_search_index.initialize()
        with api_cache.cache_db() as connection:
            connection.execute("DELETE FROM track_search_artist_discography_groups")
            connection.execute("DELETE FROM track_search_release_group_artists")
            connection.execute("DELETE FROM track_search_release_groups")
            connection.execute("DELETE FROM track_search_artist_names")

    def tearDown(self):
        with api_cache.cache_db() as connection:
            connection.execute("DELETE FROM track_search_artist_discography_groups")
            connection.execute("DELETE FROM track_search_release_group_artists")
            connection.execute("DELETE FROM track_search_release_groups")
            connection.execute("DELETE FROM track_search_artist_names")

    @staticmethod
    def _artist(mbid, name, aliases=None):
        return {
            "id": mbid,
            "name": name,
            "sort-name": name,
            "aliases": aliases or [],
        }

    def _group(
        self,
        mbid,
        title,
        artist,
        *,
        primary_type="Album",
        secondary_types=None,
        date="2020-01-01",
    ):
        return {
            "id": mbid,
            "title": title,
            "first-release-date": date,
            "primary-type": primary_type,
            "secondary-types": secondary_types or [],
            "artist-credit": [{"name": artist["name"], "artist": artist}],
        }

    def _search(self, query, *, musicbrainz=False):
        app = Flask(__name__)
        direct = "&musicbrainz=1" if musicbrainz else ""
        with app.test_request_context(f"/api/search?q={query}&type=album{direct}"):
            return discovery.search.__wrapped__()

    @patch("backend.services.musicbrainz.search")
    def test_exact_local_album_uses_no_musicbrainz_request(self, search):
        coldplay = self._artist(self.coldplay_mbid, "Coldplay")
        group = self._group(
            "1dc4c347-a1db-32aa-b14f-bc9cc507b843",
            "Parachutes",
            coldplay,
            date="2000-07-10",
        )
        track_search_index.index_release_groups(
            [group],
            source_mask=track_search_index.SOURCE_LIDARR,
        )

        response = self._search("Parachutes")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()["results"][0]
        self.assertEqual(result["id"], group["id"])
        self.assertEqual(result["artist"], "Coldplay")
        self.assertEqual(response.get_json()["source"], "local")
        self.assertEqual(
            result["coverArt"],
            f"/api/artwork/release-group/{group['id']}?size=thumb",
        )
        search.assert_not_called()

    @patch("backend.workers.artist_metadata.request_revalidation")
    @patch("backend.services.musicbrainz.search")
    def test_explicit_musicbrainz_search_bypasses_local_hit(
        self, search, request_revalidation
    ):
        coldplay = self._artist(self.coldplay_mbid, "Coldplay")
        other = self._artist(self.other_mbid, "Other Artist")
        local = self._group(
            "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "Parachutes",
            coldplay,
        )
        remote = self._group(
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "Parachutes",
            other,
        )
        track_search_index.index_release_groups(
            [local], source_mask=track_search_index.SOURCE_LIDARR
        )
        search.return_value = {"release-groups": [remote]}

        initial = self._search("Parachutes%20Coldplay")
        direct = self._search("Parachutes%20Coldplay", musicbrainz=True)

        self.assertEqual(initial.get_json()["source"], "local")
        self.assertEqual(direct.status_code, 200)
        self.assertEqual(direct.get_json()["source"], "musicbrainz")
        self.assertEqual(direct.get_json()["results"][0]["id"], remote["id"])
        search.assert_called_once()
        self.assertEqual(search.call_args.args[1], "album")
        request_revalidation.assert_called_once_with(self.coldplay_mbid)

    @patch("backend.workers.artist_metadata.request_revalidation")
    @patch("backend.services.musicbrainz.search")
    def test_artist_qualified_and_romanized_album_searches_are_local(
        self, search, request_revalidation
    ):
        hitsuji = self._artist(
            self.hitsuji_mbid,
            "羊文学",
            aliases=[{"name": "Hitsuji Bungaku", "locale": "en"}],
        )
        group = self._group(
            "55555555-5555-4555-8555-555555555555",
            "12 hugs (like butterflies)",
            hitsuji,
            date="2023-12-06",
        )
        track_search_index.index_release_groups([group])

        spaced = self._search("12%20hugs%20like%20butterflies%20Hitsujibungaku")
        canonical = self._search(
            "12%20hugs%20like%20butterflies%20%E7%BE%8A%E6%96%87%E5%AD%A6"
        )

        self.assertEqual(spaced.get_json()["results"][0]["id"], group["id"])
        self.assertEqual(canonical.get_json()["results"][0]["id"], group["id"])
        search.assert_not_called()
        self.assertEqual(request_revalidation.call_count, 2)
        request_revalidation.assert_any_call(self.hitsuji_mbid)

    @patch("backend.services.musicbrainz.search")
    def test_soundtrack_intent_requires_matching_local_metadata(self, search):
        ludwig = self._artist(self.ludwig_mbid, "Ludwig Göransson")
        generic = self._group(
            "66666666-6666-4666-8666-666666666666",
            "The Odyssey",
            ludwig,
        )
        soundtrack = self._group(
            "77777777-7777-4777-8777-777777777777",
            "The Odyssey: Original Motion Picture Soundtrack",
            ludwig,
            secondary_types=["Soundtrack"],
            date="2026-03-20",
        )
        track_search_index.index_release_groups([generic])
        search.return_value = {"release-groups": []}

        fallback = self._search("The%20Odyssey%20soundtrack")

        self.assertEqual(fallback.status_code, 200)
        search.assert_called_once()

        search.reset_mock()
        track_search_index.index_release_groups(
            [soundtrack],
            source_mask=track_search_index.SOURCE_LIDARR,
        )
        local = self._search("The%20Odyssey%20soundtrack")

        self.assertEqual(local.get_json()["results"][0]["id"], soundtrack["id"])
        search.assert_not_called()

    @patch("backend.services.musicbrainz.search")
    def test_weak_and_unknown_local_album_matches_fall_back(self, search):
        coldplay = self._artist(self.coldplay_mbid, "Coldplay")
        track_search_index.index_release_groups([self._group(
            "88888888-8888-4888-8888-888888888888",
            "Parachutes Live Sessions",
            coldplay,
        )])
        search.return_value = {"release-groups": []}

        weak = self._search("Parachutes")
        unknown = self._search("Unknown%20Album")

        self.assertEqual(weak.status_code, 200)
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(search.call_count, 2)

    @patch("backend.services.musicbrainz.search")
    def test_ambiguous_artist_alias_falls_back_instead_of_guessing(self, search):
        first = self._artist(
            self.hitsuji_mbid,
            "羊文学",
            aliases=[{"name": "Hitsujibungaku"}],
        )
        second = self._artist(
            self.other_mbid,
            "Hitsujibungaku",
            aliases=[{"name": "Hitsujibungaku"}],
        )
        track_search_index.index_release_groups([self._group(
            "99999999-9999-4999-8999-999999999999",
            "12 hugs (like butterflies)",
            first,
        )])
        track_search_index.index_artist(second)
        search.return_value = {"release-groups": []}

        response = self._search(
            "12%20hugs%20like%20butterflies%20Hitsujibungaku"
        )

        self.assertEqual(response.status_code, 200)
        search.assert_called_once()

    @patch("backend.services.musicbrainz.search")
    def test_remote_album_candidates_enable_specific_local_followup(self, search):
        coldplay = self._artist(self.coldplay_mbid, "Coldplay")
        group = self._group(
            "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "A Rush of Blood to the Head",
            coldplay,
        )
        search.return_value = {"release-groups": [group]}

        first = self._search("A%20Rush%20of%20Blood%20to%20the%20Head")
        self.assertEqual(first.status_code, 200)
        search.assert_called_once()

        search.reset_mock()
        second = self._search(
            "A%20Rush%20of%20Blood%20to%20the%20Head%20Coldplay"
        )

        self.assertEqual(second.get_json()["results"][0]["id"], group["id"])
        search.assert_not_called()
        self.assertEqual(track_search_index.stats()["releaseGroupRows"], 1)

    @patch("backend.services.musicbrainz.search")
    def test_generic_title_does_not_short_circuit_from_local_rows(self, search):
        artist = self._artist(self.coldplay_mbid, "Example Artist")
        track_search_index.index_release_groups(
            [self._group(
                "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                "Greatest Hits",
                artist,
            )],
            source_mask=track_search_index.SOURCE_LIDARR,
        )
        search.return_value = {"release-groups": []}

        response = self._search("Greatest%20Hits")

        self.assertEqual(response.status_code, 200)
        search.assert_called_once()

    @patch(
        "backend.workers.artist_metadata.discography_is_fresh",
        return_value=True,
    )
    @patch("backend.services.musicbrainz.search")
    def test_fresh_complete_discography_allows_distinctive_title_fast_path(
        self, search, discography_is_fresh
    ):
        coldplay = self._artist(self.coldplay_mbid, "Coldplay")
        group = self._group(
            "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            "Parachutes",
            coldplay,
        )
        track_search_index.replace_musicbrainz_artist_discography(
            self.coldplay_mbid,
            [({"release-groups": [group]}, "discography-page")],
        )

        response = self._search("Parachutes")

        self.assertEqual(response.get_json()["results"][0]["id"], group["id"])
        search.assert_not_called()
        discography_is_fresh.assert_called_once_with(self.coldplay_mbid)

    @patch(
        "backend.workers.artist_metadata.discography_is_fresh",
        return_value=False,
    )
    @patch("backend.services.musicbrainz.search")
    def test_stale_discography_title_falls_back_to_musicbrainz(
        self, search, discography_is_fresh
    ):
        coldplay = self._artist(self.coldplay_mbid, "Coldplay")
        track_search_index.replace_musicbrainz_artist_discography(
            self.coldplay_mbid,
            [({"release-groups": [self._group(
                "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
                "Parachutes",
                coldplay,
            )]}, "discography-page")],
        )
        search.return_value = {"release-groups": []}

        response = self._search("Parachutes")

        self.assertEqual(response.status_code, 200)
        search.assert_called_once()
        discography_is_fresh.assert_called_once_with(self.coldplay_mbid)

    @patch("backend.services.musicbrainz.search")
    def test_album_query_length_is_bounded(self, search):
        response, status = self._search("a" * 201)

        self.assertEqual(status, 400)
        self.assertIn("200 characters", response.get_json()["error"])
        search.assert_not_called()

    def test_artist_discography_replacement_prunes_only_musicbrainz_rows(self):
        artist = self._artist(self.coldplay_mbid, "Coldplay")
        retained = self._group(
            "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            "Retained",
            artist,
        )
        removed = self._group(
            "ffffffff-ffff-4fff-8fff-ffffffffffff",
            "Removed",
            artist,
        )
        replacement = self._group(
            "12121212-1212-4212-8212-121212121212",
            "Replacement",
            artist,
        )
        track_search_index.replace_musicbrainz_artist_discography(
            self.coldplay_mbid,
            [({"release-groups": [retained, removed]}, "old-page")],
        )
        track_search_index.index_release_groups(
            [removed],
            source_mask=track_search_index.SOURCE_LIDARR,
        )

        track_search_index.replace_musicbrainz_artist_discography(
            self.coldplay_mbid,
            [({"release-groups": [retained, replacement]}, "new-page")],
            obsolete_cache_keys={"old-page"},
        )

        self.assertEqual(
            [group["id"] for group in track_search_index.search_release_groups(
                "Retained"
            )],
            [retained["id"]],
        )
        self.assertEqual(
            [group["id"] for group in track_search_index.search_release_groups(
                "Replacement"
            )],
            [replacement["id"]],
        )
        preserved = track_search_index.search_release_groups("Removed")
        self.assertEqual([group["id"] for group in preserved], [removed["id"]])
        self.assertEqual(
            preserved[0]["sourceMask"],
            track_search_index.SOURCE_LIDARR,
        )
        self.assertEqual(
            track_search_index.stats()["artistDiscographyRows"],
            2,
        )

    def test_compact_index_deduplicates_and_removes_stale_lidarr_groups(self):
        payload = {
            "artists": {
                self.coldplay_mbid: {"name": "Coldplay"},
            },
            "albums": {
                "1dc4c347-a1db-32aa-b14f-bc9cc507b843": {
                    "title": "Parachutes",
                    "artistMbid": self.coldplay_mbid,
                    "artistName": "Coldplay",
                    "type": "Album",
                    "releaseDate": "2000-07-10",
                },
            },
        }
        track_search_index.index_lidarr_library(payload)
        track_search_index.index_lidarr_library(payload)

        stats = track_search_index.stats()
        self.assertEqual(stats["releaseGroupRows"], 1)
        self.assertEqual(stats["releaseGroupArtistRows"], 1)
        with api_cache.cache_db() as connection:
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(track_search_release_groups)"
                )
            }
        self.assertNotIn("artwork", columns)
        self.assertNotIn("payload", columns)

        track_search_index.index_lidarr_library({"artists": {}, "albums": {}})

        self.assertEqual(track_search_index.stats()["releaseGroupRows"], 0)
