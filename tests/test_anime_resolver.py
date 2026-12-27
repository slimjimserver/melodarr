"""Focused tests for conservative anime-song MusicBrainz resolution."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import os
import tempfile
import unittest
from unittest.mock import patch

import requests

from backend import api_cache, storage
from backend.services import anime_mapping_registry, anime_musicbrainz
from backend.workers import anime_metadata


def theme(
    song_id="song-1",
    title="Haruka Kanata",
    artists=("ASIAN KUNG-FU GENERATION",),
):
    return {
        "id": "theme-1",
        "type": "OP",
        "sequence": 2,
        "song": {
            "id": song_id,
            "title": title,
            "artists": [{"name": name} for name in artists],
        },
    }


def artist_result(name="ASIAN KUNG-FU GENERATION", artist_id="artist-1", score=100):
    return {
        "id": artist_id,
        "name": name,
        "sort-name": name,
        "score": score,
        "aliases": [],
    }


def release(
    group_id,
    title,
    *,
    primary_type="Single",
    secondary_types=(),
    date="2003-01-01",
    status="Official",
):
    return {
        "id": f"release-{group_id}",
        "title": title,
        "date": date,
        "status": status,
        "release-group": {
            "id": group_id,
            "title": title,
            "primary-type": primary_type,
            "secondary-types": list(secondary_types),
        },
    }


def recording(
    recording_id="recording-1",
    title="Haruka Kanata",
    artist_name="ASIAN KUNG-FU GENERATION",
    artist_id="artist-1",
    score=100,
    releases=None,
    disambiguation="",
    aliases=(),
):
    return {
        "id": recording_id,
        "title": title,
        "score": score,
        "disambiguation": disambiguation,
        "aliases": [{"name": value} for value in aliases],
        "artist-credit": [
            {
                "name": artist_name,
                "artist": {
                    "id": artist_id,
                    "name": artist_name,
                    "sort-name": artist_name,
                },
            }
        ],
        "releases": releases
        if releases is not None
        else [release("group-1", title)],
    }


def release_group(
    group_id="6259b4f8-39b2-4b46-98e0-5dd433630abc",
    title="斜陽",
    *,
    artist_name="ヨルシカ",
    artist_id="dfc6a151-3792-4695-8fda-f64723eaa788",
    sort_name="Yorushika",
    date="2023-05-08",
    primary_type="Single",
    secondary_types=(),
):
    return {
        "id": group_id,
        "title": title,
        "first-release-date": date,
        "primary-type": primary_type,
        "secondary-types": list(secondary_types),
        "aliases": [],
        "artist-credit": [
            {
                "name": artist_name,
                "artist": {
                    "id": artist_id,
                    "name": artist_name,
                    "sort-name": sort_name,
                },
            }
        ],
    }


def registry_document(
    song_id=12183,
    *,
    status="confirmed",
    provenance="manual-review",
    group_id="6259b4f8-39b2-4b46-98e0-5dd433630abc",
    title="Shayou",
    source_artist="Yorushika",
    group_title="斜陽",
    group_artist="ヨルシカ",
):
    target = {
        "releaseGroupId": group_id,
        "recordingIds": [],
        "artistIds": ["dfc6a151-3792-4695-8fda-f64723eaa788"],
        "releaseGroupTitle": group_title,
        "artistName": group_artist,
        "primaryType": "Single",
        "firstReleaseDate": "2023-05-08",
        "preferred": True,
    }
    return {
        "songId": song_id,
        "title": title,
        "artists": [source_artist],
        "status": status,
        "provenance": provenance,
        "scope": "commercial_full",
        "targets": [target],
        "preferredTarget": target,
        "schemaVersion": 1,
    }


class AnimeMusicBrainzResolverTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="melodarr-anime-tests-")
        database_patch = patch.object(storage, "DATABASE", os.path.join(self.temporary.name, "app.db"))
        database_patch.start()
        self.addCleanup(database_patch.stop)
        storage.init_db()
        self.original_cache_database = api_cache.CACHE_DATABASE
        api_cache.CACHE_DATABASE = os.path.join(self.temporary.name, "metadata.db")
        api_cache.init_cache_db()
        with anime_metadata.queue_lock:
            anime_metadata.queued_themes.clear()
            anime_metadata.active_theme_keys.clear()
            anime_metadata.job_state.update(
                running=False,
                queued=0,
                completed=0,
                total=0,
                lastCompletedAt=None,
            )
        anime_metadata.wake_requested.clear()
        self.musicbrainz_get_patcher = patch(
            "backend.services.anime_musicbrainz.musicbrainz.get",
            return_value={"release-groups": [], "release-group-count": 0},
        )
        self.musicbrainz_get = self.musicbrainz_get_patcher.start()
        self.registry_get_patcher = patch(
            "backend.services.anime_musicbrainz.anime_mapping_registry.get_mapping",
            return_value=None,
        )
        self.registry_get = self.registry_get_patcher.start()
        self.registry_create_patcher = patch(
            "backend.services.anime_musicbrainz.anime_mapping_registry."
            "create_mapping_if_absent",
        )
        self.registry_create = self.registry_create_patcher.start()

    def tearDown(self):
        self.registry_create_patcher.stop()
        self.registry_get_patcher.stop()
        self.musicbrainz_get_patcher.stop()
        api_cache.CACHE_DATABASE = self.original_cache_database
        self.temporary.cleanup()

    def test_title_comparison_handles_explicit_hepburn_long_vowels_only(self):
        self.assertFalse(
            anime_musicbrainz._title_comparison_keys("Shayō").isdisjoint(
                anime_musicbrainz._title_comparison_keys("Shayou")
            )
        )
        self.assertFalse(
            anime_musicbrainz._title_comparison_keys("Tōkyō").isdisjoint(
                anime_musicbrainz._title_comparison_keys("Toukyou")
            )
        )
        self.assertTrue(
            anime_musicbrainz._title_comparison_keys("Shayo").isdisjoint(
                anime_musicbrainz._title_comparison_keys("Shayou")
            )
        )

    def test_native_title_keeps_voiced_kana_and_rejects_generated_homophones(self):
        self.assertFalse(anime_musicbrainz._matches_title({"title": "か"}, ("Ga", "が")))
        self.assertTrue(anime_musicbrainz._matches_title({"title": "か\u3099"}, ("Ga", "が")))
        self.assertFalse(anime_musicbrainz._matches_title({"title": "箸"}, ("Hashi", "橋")))
        self.assertTrue(anime_musicbrainz._matches_title({"title": "箸"}, ("Hashi",)))

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_alternate_kanji_reading_finds_credited_single_in_discography(self, search):
        source = theme(title="Tsukiumi no Yurikago", artists=("Mia REGINA",))
        search.side_effect = [{"artists": [artist_result("Mia REGINA")]}, {"recordings": []}]
        single = release_group("cradle", "月海の揺り籠", artist_name="Mia REGINA", artist_id="artist-1")
        self.musicbrainz_get.return_value = {"release-groups": [
            single, {**single, "id": "other", "title": "月海の歌"},
            {**single, "id": "tv", "disambiguation": "TV size"},
        ]}
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual([g["id"] for g in result["releaseGroups"]], ["cradle"])
        self.assertEqual(result["state"], "resolved")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_loanword_query_recovers_album_track_as_an_unconfirmed_choice(self, search):
        source = theme(song_id=1234, title="Mellow", artists=("Keina Suda",))
        match = recording("mellow", "メロウ", "須田景凪", releases=[
            release("ghost-pop", "Ghost Pop", primary_type="Album", date="2023-05-24")])
        search.side_effect = [{"artists": [artist_result("Keina Suda")]}, {"recordings": [
            match, {**match, "id": "live", "disambiguation": "live"},
            recording("unrelated", "メロウ", "Someone else", "other"),
            recording("partial", "メロウな夜", "須田景凪"),
        ]}]
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual(result["state"], "ambiguous")
        self.assertEqual([g["id"] for g in result["releaseGroups"]], ["ghost-pop"])
        self.assertIn('recording:"メロウ"', search.call_args.args[0])
        self.assertIn("arid:artist-1", search.call_args.args[0])
        self.assertEqual(result["recordingId"], "")
        self.registry_create.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_exact_credit_and_title_beat_a_generated_loanword(self, search):
        search.side_effect = [{"artists": [artist_result()]}, {"recordings": [
            recording("alternate", "メロウ"), recording("exact", "Mellow"),
        ]}]
        result = anime_musicbrainz.resolve_theme(theme(title="Mellow"))
        self.assertEqual(result["recordingId"], "exact")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_native_title_conflict_prevents_generated_readings(self, search):
        source = theme(title="Tsukiumi no Yurikago")
        source["song"]["nativeTitle"] = "月海の別の曲"
        search.side_effect = [{"artists": [artist_result()]}, {"recordings": [
            recording("wrong", "月海の揺り籠"),
        ]}]
        self.assertEqual(anime_musicbrainz.resolve_theme(source)["state"], "unmatched")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_katakana_discography_choice_requires_all_collaborators(self, search):
        source = theme(song_id=1234, title="Nostalgic Rainfall", artists=("CHiCO", "HoneyWorks"))
        search.side_effect = [
            {"artists": [artist_result("CHiCO", "singer")]},
            {"artists": [artist_result("HoneyWorks", "band")]},
            {"recordings": []},
        ]
        solo = release_group("solo", "ノスタルジックレインフォール", artist_name="CHiCO", artist_id="singer")
        joint = {**solo, "id": "joint", "artist-credit": [
            *solo["artist-credit"], {"artist": artist_result("HoneyWorks", "band")},
        ]}
        self.musicbrainz_get.return_value = {"release-groups": [solo, joint]}
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual(result["state"], "ambiguous")
        self.assertEqual([g["id"] for g in result["releaseGroups"]], ["joint"])
        self.assertEqual(result["artistIds"], ["band", "singer"])
        self.assertFalse(result.get("recommendedReleaseGroupId"))
        self.registry_create.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_generated_spellings_are_not_used_for_unknown_artists(self, search):
        search.return_value = {"recordings": [recording(title="メロウ")]}
        result = anime_musicbrainz.resolve_theme(theme(title="Mellow", artists=()))
        self.assertEqual(result["state"], "unmatched")
        self.assertNotIn("メロウ", search.call_args.args[0])
        self.assertFalse(anime_musicbrainz._matches_title({"title": "月海の揺り籠"}, ("Tsukiumi no Yurikago",)))

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_verified_shayou_seed_is_promoted_without_live_or_cache_use(self, search):
        document = registry_document(provenance="builtin-seed")
        self.registry_create.return_value = document
        seeded_theme = theme(
            song_id=12183,
            title="Shayou",
            artists=("Yorushika",),
        )

        mapping = anime_musicbrainz.resolve_theme(seeded_theme)

        self.assertEqual(mapping["state"], "resolved")
        self.assertEqual(mapping["mappingSource"], "seed")
        self.assertEqual(mapping["matchMethod"], "verified-seed")
        self.assertEqual(mapping["registryStatus"], "confirmed")
        self.assertEqual(
            mapping["releaseGroups"][0]["id"],
            "6259b4f8-39b2-4b46-98e0-5dd433630abc",
        )
        self.registry_get.assert_called_once_with(12183)
        self.registry_create.assert_called_once_with(
            12183,
            title="Shayou",
            artists=["Yorushika"],
            status="confirmed",
            provenance="builtin-seed",
            scope="commercial_full",
            targets=[anime_musicbrainz._VERIFIED_SEEDS[0]["target"]],
            preferred_release_group_mbid=(
                "6259b4f8-39b2-4b46-98e0-5dd433630abc"
            ),
        )
        search.assert_not_called()
        self.assertIsNone(anime_musicbrainz.cached_mapping(seeded_theme))

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_verified_suu_sentimental_seed_uses_observed_song_id(self, search):
        document = registry_document(
            song_id=12237,
            provenance="builtin-seed",
            group_id="7dc293e7-192e-4762-9217-db117a2ea705",
            title="Suu Sentimental",
            source_artist="Lam Kohana",
            group_title="数センチメンタル",
            group_artist="こはならむ",
        )
        document["targets"][0]["artistIds"] = [
            "cb9266b4-8537-4687-8763-5129c583be53"
        ]
        self.registry_create.return_value = document

        mapping = anime_musicbrainz.resolve_theme(
            theme(
                song_id="12237",
                title="Suu Sentimental",
                artists=("Lam Kohana",),
            )
        )

        self.assertEqual(mapping["state"], "resolved")
        self.assertEqual(
            mapping["releaseGroups"][0]["id"],
            "7dc293e7-192e-4762-9217-db117a2ea705",
        )
        self.assertEqual(
            mapping["releaseGroups"][0]["romanizedTitle"],
            "Suu Sentimental",
        )
        self.registry_create.assert_called_once()
        create_call = self.registry_create.call_args
        self.assertEqual(create_call.args, (12237,))
        self.assertEqual(create_call.kwargs["title"], "Suu Sentimental")
        self.assertEqual(create_call.kwargs["artists"], ["Lam Kohana"])
        search.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_local_registry_precedes_cache_and_preserves_user_choice(self, search):
        source = theme(song_id=12183, title="Shayou", artists=("Yorushika",))
        anime_musicbrainz.cache_mapping(
            source,
            anime_musicbrainz._result(source, "unmatched", "old-cache-miss"),
        )
        local_group = "11111111-2222-4333-8444-555555555555"
        self.registry_get.return_value = registry_document(
            provenance="manual-review",
            group_id=local_group,
            group_title="User selected edition",
        )

        mapping = anime_musicbrainz.resolve_theme(source)

        self.assertEqual(mapping["mappingSource"], "local")
        self.assertEqual(mapping["matchMethod"], "local-registry")
        self.assertEqual(mapping["releaseGroups"][0]["id"], local_group)
        self.registry_create.assert_not_called()
        search.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_cached_automated_mapping_precedes_live_resolution(self, search):
        source = theme(song_id=4242)
        cached = anime_musicbrainz._result(
            source,
            "resolved",
            "",
            matchMethod="recording-search",
            releaseGroups=[{"id": "cached-group", "name": "Cached"}],
        )
        anime_musicbrainz.cache_mapping(source, cached)

        mapping = anime_musicbrainz.resolve_theme(source)

        self.assertEqual(mapping, cached)
        self.registry_get.assert_called_once_with(4242)
        search.assert_not_called()

    def test_proposed_registry_mapping_remains_ambiguous(self):
        self.registry_get.return_value = registry_document(status="proposed")

        mapping = anime_musicbrainz.registered_mapping(
            theme(song_id=12183, title="Shayou", artists=("Yorushika",))
        )

        self.assertEqual(mapping["state"], "ambiguous")
        self.assertEqual(mapping["reason"], "registry-proposed")
        self.assertEqual(mapping["confidence"], 0)
        self.assertEqual(
            mapping["releaseGroups"][0]["mappingScope"],
            "commercial_full",
        )
        self.registry_create.assert_not_called()

    def test_rejected_registry_mapping_suppresses_seed_and_automatic_lookup(self):
        self.registry_get.return_value = registry_document(
            status="rejected",
            provenance="manual-rejection",
        ) | {"targets": [], "preferredTarget": None}

        mapping = anime_musicbrainz.registered_mapping(
            theme(song_id=12183, title="Shayou", artists=("Yorushika",))
        )

        self.assertEqual(mapping["state"], "unmatched")
        self.assertEqual(mapping["reason"], "registry-rejected")
        self.assertEqual(mapping["releaseGroups"], [])
        self.registry_create.assert_not_called()

    def test_invalid_song_ids_bypass_registry_and_seed_promotion(self):
        for song_id in (None, "", "song-shayou", 0, -1, True):
            with self.subTest(song_id=song_id):
                mapping = anime_musicbrainz.registered_mapping(
                    theme(
                        song_id=song_id,
                        title="Shayou",
                        artists=("Yorushika",),
                    )
                )
                self.assertIsNone(mapping)
        self.registry_get.assert_not_called()
        self.registry_create.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_exact_recording_resolves_and_ranks_requestable_release_groups(self, search):
        search.side_effect = [
            {"artists": [artist_result()]},
            {
                "recordings": [
                    recording(
                        releases=[
                            release(
                                "group-compilation",
                                "Anime Hits",
                                primary_type="Album",
                                secondary_types=("Compilation",),
                                date="2008-01-01",
                            ),
                            release(
                                "group-single",
                                "Haruka Kanata",
                                primary_type="Single",
                            ),
                        ]
                    )
                ]
            },
        ]

        mapping = anime_musicbrainz.resolve_theme(theme())

        self.assertEqual(mapping["state"], "resolved")
        self.assertEqual(mapping["recordingId"], "recording-1")
        self.assertEqual(mapping["artistIds"], ["artist-1"])
        self.assertEqual(
            [item["id"] for item in mapping["releaseGroups"]],
            ["group-single", "group-compilation"],
        )
        first = mapping["releaseGroups"][0]
        self.assertEqual(first["name"], "Haruka Kanata")
        self.assertEqual(first["title"], first["name"])
        self.assertEqual(
            first["coverArt"],
            "/api/artwork/release-group/group-single?size=thumb",
        )
        self.assertEqual(search.call_count, 2)
        self.assertTrue(
            all(call.kwargs["priority"] == "background" for call in search.call_args_list)
        )
        self.assertIn("arid:artist-1", search.call_args_list[1].args[0])
        self.assertIn("alias:", search.call_args_list[0].args[0])
        self.musicbrainz_get.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_verified_identity_skips_name_search_and_expands_recording_releases(self, search):
        search.return_value = {"recordings": [recording(releases=[])]}
        self.musicbrainz_get.return_value = {"releases": [
            release("album", "Album", primary_type="Album"), release("single", "Single")]}
        result = anime_musicbrainz.resolve_theme(
            theme(), verified_artists={"ASIAN KUNG-FU GENERATION": "artist-1"})
        self.assertEqual(result["state"], "resolved")
        self.assertEqual(result["preferredReleaseGroupId"], "single")
        self.assertEqual(search.call_count, 1)
        self.musicbrainz_get.assert_called_once_with(
            "/release", "release-groups+artist-credits", recording="recording-1",
            limit=100, offset=0, priority="background")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_short_release_page_still_finds_the_later_single(self, search):
        search.return_value = {"recordings": [recording(releases=[])]}
        self.musicbrainz_get.side_effect = [
            {"release-count": 2, "releases": [release("album", "Album", primary_type="Album")]},
            {"release-count": 2, "release-offset": 1, "releases": [release("single", "Single")]},
        ]
        result = anime_musicbrainz.resolve_theme(
            theme(), verified_artists={"ASIAN KUNG-FU GENERATION": "artist-1"},
        )
        self.assertEqual(result["preferredReleaseGroupId"], "single")
        self.assertEqual([call.kwargs["offset"] for call in self.musicbrainz_get.call_args_list], [0, 1])

    def test_tv_edits_are_not_automatically_selected_as_studio_recordings(self):
        for version in ("TV size", "TV edit", "TV version", "short version"):
            with self.subTest(version=version):
                self.assertTrue(anime_musicbrainz._has_version_marker(recording(disambiguation=version)))

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_song_names_containing_version_words_are_still_matchable(self, search):
        for title in ("ALIVE", "Live to Survive", "Discovered", "Live and Learn"):
            with self.subTest(title=title):
                search.side_effect = [
                    {"artists": [artist_result()]},
                    {"recordings": [recording(title=title)]},
                ]
                result = anime_musicbrainz.resolve_theme(theme(title=title))
                self.assertEqual(result["recordingId"], "recording-1")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_studio_recording_beats_video_dj_mix_and_alternate_versions(self, search):
        variants = [
            {"video": True}, {"disambiguation": "Music Video"},
            {"disambiguation": "DJ-mixed: NON-STOP MIX"},
            {"disambiguation": "ライブ音源"}, {"disambiguation": "TVサイズ"},
            {"disambiguation": "ショートバージョン"}, {"disambiguation": "off vocal"},
            {"title": "My World (カラオケ)"}, {"title": "My World - TV ver."},
            {"title": "My World (Acoustic ver.)"}, {"title": "My World (Live at Budokan)"},
        ]
        search.side_effect = [
            {"artists": [artist_result()]},
            {"recordings": [
                *[{**recording(str(i), title="My World", aliases=["My World"]), **v}
                  for i, v in enumerate(variants)],
                recording("studio", title="My World"),
            ]},
        ]
        result = anime_musicbrainz.resolve_theme(theme(title="My World"))
        self.assertEqual(result["recordingId"], "studio")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_direct_native_song_and_artist_lookup_with_no_romanization(self, search):
        source = theme(title="Unexpected Reading", artists=("Stage Name",))
        source["song"]["nativeTitle"] = "銀世界"
        source["song"]["artists"][0].update({"nativeName": "歌手", "alias": "Alias", "as": "Role"})
        search.side_effect = [
            {"artists": [artist_result(name="歌手")]},
            {"recordings": [recording(title="銀世界", artist_name="歌手")]},
        ]
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual(result["recordingId"], "recording-1")
        self.assertEqual(result["titleMatchMethod"], "native-title")
        artist_query, recording_query = [call.args[0] for call in search.call_args_list]
        self.assertIn('artist:"歌手"', artist_query)
        self.assertIn('alias:"Alias"', artist_query)
        self.assertIn('alias:"Role"', artist_query)
        self.assertIn('recording:"銀世界"', recording_query)
        self.assertIn('recording:"Unexpected Reading"', recording_query)
        self.assertIn('AND arid:artist-1', recording_query)
        self.musicbrainz_get.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_character_credit_alone_cannot_establish_the_artist(self, search):
        source = theme(artists=("Singer",))
        source["song"]["artists"][0]["as"] = "Character"
        search.return_value = {"artists": [artist_result(name="Character")]}
        self.assertEqual(anime_musicbrainz.resolve_theme(source)["reason"], "artist-not-found")
        self.assertEqual(search.call_count, 1)

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_native_title_can_identify_an_artists_single_without_a_recording(self, search):
        source = theme(title="Unusual Reading", artists=("Yorushika",))
        source["song"]["nativeTitle"] = "銀世界"
        search.side_effect = [
            {"artists": [artist_result("Yorushika")]}, {"recordings": []},
        ]
        self.musicbrainz_get.return_value = {"release-groups": [
            release_group(title="銀世界", artist_id="artist-1"),
        ]}
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual(result["matchMethod"], "artist-discography-title")
        self.assertEqual(result["releaseGroups"][0]["title"], "銀世界")
        self.assertEqual(result["recordingId"], "")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_missing_artist_native_title_is_candidate_only_and_excludes_videos(self, search):
        source = theme(title="Unusual Reading", artists=())
        source["song"]["nativeTitle"] = "銀世界"
        search.return_value = {"recordings": [
            recording("audio", title="銀世界"), {**recording("video", title="銀世界"), "video": True},
        ]}
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual(result["state"], "ambiguous")
        self.assertFalse(result.get("recommendedReleaseGroupId"))
        self.assertEqual([c["recordingId"] for c in result["recordingCandidates"]], ["audio"])
        self.assertIn('recording:"銀世界"', search.call_args.args[0])

    def test_verified_identity_rejects_same_name_with_different_mbid(self):
        self.assertFalse(anime_musicbrainz._credits_match(
            ["ALI"], [[{"id": "correct", "verified": True}]],
            recording(artist_name="ALI", artist_id="wrong")))

    def test_release_groups_prioritize_all_singles_and_sort_within_type(self):
        groups = anime_musicbrainz._release_groups(
            recording(
                releases=[
                    release("group-album", "Album", primary_type="Album"),
                    release("group-ep", "EP", primary_type="EP"),
                    release("group-single", "Single"),
                    release("group-unknown", "Unknown status", status=""),
                    release(
                        "group-compilation",
                        "Compilation single",
                        secondary_types=("Compilation",),
                    ),
                    release(
                        "group-live",
                        "Live single",
                        secondary_types=("Live",),
                    ),
                    release(
                        "group-dj-mix",
                        "DJ-mix single",
                        secondary_types=("DJ-mix",),
                    ),
                ]
            )
        )

        self.assertEqual(
            [group["id"] for group in groups],
            [
                "group-single",
                "group-compilation",
                "group-dj-mix",
                "group-live",
                "group-unknown",
                "group-ep",
                "group-album",
            ],
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_shayou_resolves_by_exact_artist_discography_romanization(self, search):
        artist_id = "dfc6a151-3792-4695-8fda-f64723eaa788"
        group_id = "6259b4f8-39b2-4b46-98e0-5dd433630abc"
        search.side_effect = [
            {
                "artists": [
                    {
                        "id": artist_id,
                        "name": "ヨルシカ",
                        "sort-name": "Yorushika",
                        "score": 100,
                        "aliases": [
                            {"name": "Yorushika", "locale": "en", "primary": True}
                        ],
                    }
                ]
            },
            {"recordings": []},
        ]
        self.musicbrainz_get.return_value = {
            "release-groups": [release_group()],
            "release-group-count": 43,
            "release-group-offset": 0,
        }

        mapping = anime_musicbrainz.resolve_theme(
            theme(song_id="song-shayou", title="Shayou", artists=("Yorushika",))
        )

        self.assertEqual(mapping["state"], "resolved")
        self.assertEqual(mapping["matchMethod"], "artist-discography-title")
        self.assertEqual(mapping["recordingId"], "")
        self.assertEqual(mapping["recordingTitle"], "斜陽")
        self.assertEqual(mapping["artistIds"], [artist_id])
        self.assertEqual(mapping["releaseGroups"][0]["id"], group_id)
        self.assertEqual(mapping["releaseGroups"][0]["romanizedTitle"], "Shayou")
        self.assertEqual(mapping["releaseGroups"][0]["artist"], "ヨルシカ")
        artist_query = search.call_args_list[0].args[0]
        self.assertIn('alias:"Yorushika"', artist_query)
        self.assertIn('sortname:"Yorushika"', artist_query)
        self.musicbrainz_get.assert_called_once_with(
            "/release-group",
            "artist-credits+aliases",
            priority="background",
            artist=artist_id,
            limit=anime_musicbrainz.RELEASE_GROUP_BROWSE_LIMIT,
            offset=0,
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_multiple_exact_romanized_release_groups_remain_ambiguous(self, search):
        artist_id = "dfc6a151-3792-4695-8fda-f64723eaa788"
        search.side_effect = [
            {
                "artists": [
                    artist_result("ヨルシカ", artist_id, score=100)
                    | {"sort-name": "Yorushika"}
                ]
            },
            {"recordings": []},
        ]
        self.musicbrainz_get.return_value = {
            "release-groups": [
                release_group(group_id="group-single"),
                release_group(
                    group_id="group-album",
                    date="2024-01-01",
                    primary_type="Album",
                ),
            ],
            "release-group-count": 2,
        }

        mapping = anime_musicbrainz.resolve_theme(
            theme(title="Shayou", artists=("Yorushika",))
        )

        self.assertEqual(mapping["state"], "ambiguous")
        self.assertEqual(mapping["reason"], "multiple-exact-release-groups")
        self.assertEqual(mapping["recommendedReleaseGroupId"], "group-single")
        self.assertEqual(
            [item["id"] for item in mapping["releaseGroups"]],
            ["group-single", "group-album"],
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_romanized_alias_can_supply_an_exact_title_match(self, search):
        search.side_effect = [
            {"artists": [artist_result("LiSA", "artist-lisa")]},
            {
                "recordings": [
                    recording(
                        title="紅蓮華",
                        artist_name="LiSA",
                        artist_id="artist-lisa",
                        aliases=("Gurenge",),
                        releases=[release("group-gurenge", "紅蓮華")],
                    )
                ]
            },
        ]

        mapping = anime_musicbrainz.resolve_theme(
            theme(title="Gurenge", artists=("LiSA",))
        )

        self.assertEqual(mapping["state"], "resolved")
        self.assertEqual(mapping["recordingTitle"], "紅蓮華")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_version_markers_are_not_auto_resolved(self, search):
        search.side_effect = [
            {"artists": [artist_result()]},
            {
                "recordings": [
                    recording(disambiguation="live at Budokan"),
                    recording(
                        recording_id="recording-cover",
                        disambiguation="cover version",
                        score=99,
                    ),
                ]
            },
        ]

        mapping = anime_musicbrainz.resolve_theme(theme())

        self.assertEqual(mapping["state"], "unmatched")
        self.assertEqual(mapping["reason"], "no-exact-recording")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_multiple_equally_strong_exact_recordings_remain_ambiguous(self, search):
        search.side_effect = [
            {"artists": [artist_result()]},
            {
                "recordings": [
                    recording("recording-1", releases=[release("group-1", "Song")]),
                    recording("recording-2", releases=[release("group-2", "Song")]),
                ]
            },
        ]

        mapping = anime_musicbrainz.resolve_theme(theme())

        self.assertEqual(mapping["state"], "ambiguous")
        self.assertEqual(mapping["matchMethod"], "recording-search")
        self.assertEqual(mapping["recordingId"], "")
        self.assertFalse(mapping.get("recommendedReleaseGroupId"))
        self.assertEqual(
            {item["recordingId"] for item in mapping["recordingCandidates"]},
            {"recording-1", "recording-2"},
        )
        self.assertEqual(
            [item["name"] for item in mapping["releaseGroups"]],
            ["Song", "Song"],
        )
        self.assertTrue(
            all(item["coverArt"] for item in mapping["releaseGroups"])
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_one_single_is_recommended_even_when_the_album_recording_scores_higher(self, search):
        search.side_effect = [
            {"artists": [artist_result()]},
            {"recordings": [
                recording("higher-score", releases=[release("album", "Album", primary_type="Album")]),
                recording("lower-score", score=70, releases=[release("single", "Single")]),
            ]},
        ]
        result = anime_musicbrainz.resolve_theme(theme(song_id=1477))
        self.assertEqual(result["state"], "ambiguous")
        self.assertEqual(result["recordingId"], "")
        self.assertEqual(result["recommendedReleaseGroupId"], "single")
        self.assertEqual([g["id"] for g in result["releaseGroups"]], ["single", "album"])
        self.registry_create.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_shared_album_cannot_beat_competing_singles_and_length_only_orders_ties(self, search):
        shared = release("shared", "Album", primary_type="Album")
        search.side_effect = [
            {"artists": [artist_result()]},
            {"recordings": [
                {**recording("short", releases=[shared, release("a", "First")]), "length": 90000},
                {**recording("full", releases=[shared, release("b", "Second")]), "length": 230000},
            ]},
        ]
        result = anime_musicbrainz.resolve_theme(theme())
        self.assertEqual(result["state"], "ambiguous")
        self.assertEqual([g["id"] for g in result["releaseGroups"]], ["b", "a", "shared"])
        self.assertFalse(result["recommendedReleaseGroupId"])

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_a_single_from_a_different_same_named_artist_is_not_recommended(self, search):
        search.side_effect = [
            {"artists": [artist_result(), artist_result(artist_id="artist-2")]},
            {"recordings": [
                recording("one", releases=[release("album", "Album", primary_type="Album")]),
            ]},
            {"recordings": [
                recording("two", artist_id="artist-2", releases=[release("single", "Single")]),
            ]},
        ]
        result = anime_musicbrainz.resolve_theme(theme())
        self.assertEqual(result["state"], "ambiguous")
        self.assertFalse(result["recommendedReleaseGroupId"])

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_wrong_artist_credit_is_rejected_even_with_exact_title(self, search):
        search.side_effect = [
            {"artists": [artist_result()]},
            {
                "recordings": [
                    recording(artist_name="Different Artist", artist_id="artist-other")
                ]
            },
        ]

        mapping = anime_musicbrainz.resolve_theme(theme())

        self.assertEqual(mapping["state"], "unmatched")
        self.assertEqual(mapping["reason"], "no-exact-recording")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_title_only_worker_ranks_by_year_country_and_type_before_limits(self, search):
        source = {**theme(song_id=899, title="I & I", artists=()), "animeYear": 2016}

        def hit(key, year, country, kind="Single", score=100):
            edition = {**release(key, "I & I", primary_type=kind, date=year), "country": country}
            return recording(key, "I & I", artist_id=key, score=score, releases=[edition])

        search.return_value = {"recordings": [
            *[hit(f"old-{i}", "1999", "US") for i in range(7)],
            hit("album", "2016", "JP", "Album"),
            hit("world", "2016-03", "XW"),
            hit("foreign", "2016", "GB"),
            hit("jp", "2015-12", "JP"),
            hit("leola", "2016-11-18", "JP", score=50),
        ]}
        anime_metadata.request_resolution("fune_wo_amu", [source])
        self.assertEqual(anime_metadata._drain_queue(), 1)
        result = anime_musicbrainz.stored_mapping(source)
        self.assertEqual(result["state"], "ambiguous")
        self.assertEqual(result["recordingCandidates"][0]["recordingId"], "leola")
        self.assertEqual([g["id"] for g in result["releaseGroups"]][:4],
                         ["leola", "jp", "world", "foreign"])
        self.assertFalse(result.get("recommendedReleaseGroupId"))
        self.assertIn("country:JP", search.call_args.args[0])
        self.assertIn("2016", search.call_args.args[0])
        self.assertIsNone(anime_musicbrainz.stored_mapping({**source, "animeYear": 2005}))
        self.registry_create.assert_not_called()

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_title_only_ranks_editions_before_group_cap_and_keeps_singles_first(self, search):
        source = {**theme(title="I & I", artists=()), "animeYear": 2016}
        jp = {**release("target", "I & I", date="2016-11-23"),
              "release-events": [{"area": {"iso-3166-1-codes": ["JP"]}}]}
        search.return_value = {"recordings": [recording(title="I & I", releases=[
            *[release(f"older-{i}", "I & I", date="1999") for i in range(9)],
            release("target", "I & I", date="2000"), jp,
            {**release("album", "Album", primary_type="Album", date="2016"), "country": "JP"},
        ])]}
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual(result["releaseGroups"][0]["id"], "target")
        self.assertEqual(result["releaseGroups"][0]["date"], "2016-11-23")
        self.assertEqual(result["releaseGroups"][0]["country"], "JP")
        self.assertEqual(len(result["releaseGroups"]), anime_musicbrainz.MAX_RELEASE_GROUP_CANDIDATES)
        self.assertTrue(all(group["type"] == "Single" for group in result["releaseGroups"]))

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_title_only_drops_unrelated_old_albums_and_keeps_plausible_single(self, search):
        source = {**theme(title="Sweet Darwin", artists=()), "animeYear": "2016"}
        releases = [
            release("old", "Unrelated", primary_type="Album", date="1995"),
            release("concert", "Live", primary_type="Album", secondary_types=["Live"], date="2016"),
            {**release("goodwarp", "bravo! bravo! bravo!", date="2016-11-16"),
             "release-events": [{"area": {"iso-3166-1-codes": ["JP"]}}]},
        ]
        search.return_value = {"recordings": [recording(title="Sweet Darwin", releases=releases)]}
        result = anime_musicbrainz.resolve_theme(source)
        self.assertEqual([g["id"] for g in result["releaseGroups"]], ["goodwarp"])
        self.assertEqual(result["recordingCandidates"][0]["releaseGroups"], result["releaseGroups"])
        self.assertEqual(result["state"], "ambiguous")
        releases.pop()
        self.assertEqual(anime_musicbrainz.resolve_theme(source)["state"], "unmatched")

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_missing_artist_searches_exact_title_without_artist_lookup(self, search):
        search.return_value = {"recordings": []}

        mapping = anime_musicbrainz.resolve_theme(theme(artists=()))

        self.assertEqual(mapping["state"], "unmatched")
        self.assertEqual(mapping["reason"], "missing-artist")
        search.assert_called_once_with(
            'recording:"Haruka Kanata"',
            "recording",
            priority="background",
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_unknown_artist_exact_title_is_candidate_only_and_never_resolved(
        self,
        search,
    ):
        search.return_value = {
            "recordings": [
                recording(
                    score=100,
                    releases=[release("group-single", "Haruka Kanata")],
                )
            ]
        }

        mapping = anime_musicbrainz.resolve_theme(theme(artists=("Unknown Artist",)))

        self.assertEqual(mapping["state"], "ambiguous")
        self.assertEqual(mapping["reason"], "missing-artist")
        self.assertEqual(mapping["matchMethod"], "title-only-recording-search")
        self.assertEqual(mapping["confidence"], 0)
        self.assertEqual(mapping["recordingId"], "")
        self.assertEqual(mapping["artistIds"], [])
        self.assertEqual(mapping["releaseGroups"][0]["id"], "group-single")
        self.assertEqual(
            mapping["recordingCandidates"][0]["recordingId"],
            "recording-1",
        )
        self.assertNotIn("arid:", search.call_args.args[0])

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_title_only_search_filters_versions_and_caps_high_collision_results(
        self,
        search,
    ):
        search.return_value = {
            "recordings": [
                recording(
                    recording_id="recording-live",
                    disambiguation="live version",
                ),
                *[
                    recording(
                        recording_id=f"recording-{index}",
                        artist_name=f"Artist {index}",
                        artist_id=f"artist-{index}",
                        score=100 - index,
                        releases=[release(f"group-{index}", "Haruka Kanata")],
                    )
                    for index in range(7)
                ],
            ]
        }

        mapping = anime_musicbrainz.resolve_theme(theme(artists=()))

        self.assertEqual(mapping["state"], "ambiguous")
        self.assertEqual(mapping["recordingId"], "")
        self.assertEqual(
            len(mapping["recordingCandidates"]),
            anime_musicbrainz.MAX_RECORDING_CANDIDATES,
        )
        self.assertNotIn(
            "recording-live",
            {candidate["recordingId"] for candidate in mapping["recordingCandidates"]},
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_title_only_search_finds_requestable_result_below_unusable_hits(
        self,
        search,
    ):
        search.return_value = {
            "recordings": [
                *[
                    recording(
                        recording_id=f"unusable-{index}",
                        score=100 - index,
                        releases=[],
                    )
                    for index in range(anime_musicbrainz.MAX_RECORDING_CANDIDATES)
                ],
                recording(
                    recording_id="requestable",
                    score=50,
                    releases=[release("requestable-group", "Haruka Kanata")],
                ),
            ]
        }

        mapping = anime_musicbrainz.resolve_theme(theme(artists=()))

        self.assertEqual(mapping["state"], "ambiguous")
        self.assertEqual(
            [candidate["recordingId"] for candidate in mapping["recordingCandidates"]],
            ["requestable"],
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_provider_failure_has_a_safe_short_lived_state(self, search):
        search.side_effect = requests.Timeout("private upstream detail")

        mapping = anime_musicbrainz.resolve_theme(theme())

        self.assertEqual(mapping["state"], "failed")
        self.assertEqual(mapping["reason"], "provider-error")
        self.assertNotIn("private", str(mapping))

    def test_cache_identity_uses_source_song_and_normalized_credits(self):
        self.assertEqual(anime_musicbrainz.CACHE_SCHEMA_VERSION, 4)
        first = theme(artists=("ASIAN KUNG-FU GENERATION",))
        second = theme(artists=("asian kung fu generation",))
        second["animeYear"] = 2016
        self.assertEqual(
            anime_musicbrainz.theme_mapping_key(first),
            anime_musicbrainz.theme_mapping_key(second),
        )
        document = anime_musicbrainz.failed_mapping(first)

        anime_musicbrainz.cache_mapping(first, document)

        self.assertEqual(anime_musicbrainz.cached_mapping(second), document)
        with api_cache.cache_db() as connection:
            key = connection.execute("SELECT cache_key FROM api_cache").fetchone()[0]
        self.assertTrue(key.startswith(f"{anime_musicbrainz.CACHE_NAMESPACE}:"))

    def test_version_three_misses_retry_without_losing_durable_successes_or_backoff(self):
        source = theme(song_id=1234)
        for reason in ("missing-artist", "no-exact-recording", "no-requestable-release"):
            prior = anime_musicbrainz._result(source, "unmatched", reason, schemaVersion=3)
            anime_musicbrainz.cache_mapping(source, prior)
            self.assertIsNone(anime_musicbrainz.stored_mapping(source))
        for state, reason in (("failed", "provider-error"), ("unmatched", "artist-recording-catalog-incomplete"),
                              ("resolved", "")):
            prior = anime_musicbrainz._result(source, state, reason, schemaVersion=3)
            anime_musicbrainz.cache_mapping(source, prior)
            self.assertEqual(anime_musicbrainz.saved_automatic_mapping(source), prior)

    def test_previous_ambiguous_results_are_retried_once_and_successes_survive(self):
        source = theme(song_id=1234)
        old = anime_musicbrainz._result(
            source, "ambiguous", "multiple-exact-recordings", schemaVersion=2,
        )
        anime_musicbrainz.cache_mapping(source, old)
        self.assertIsNone(anime_musicbrainz.stored_mapping(source))
        new = anime_musicbrainz._result(source, "ambiguous", "multiple-exact-recordings")
        anime_musicbrainz.cache_mapping(source, new)
        self.assertEqual(anime_musicbrainz.stored_mapping(source), new)
        for state, reason in [
            ("failed", "provider-error"), ("unmatched", "artist-recording-catalog-incomplete"),
        ]:
            backoff = anime_musicbrainz._result(source, state, reason, schemaVersion=2)
            anime_musicbrainz.cache_mapping(source, backoff)
            self.assertEqual(anime_musicbrainz.stored_mapping(source), backoff)
        successful = anime_musicbrainz._result(
            source, "resolved", schemaVersion=2, recordingId="saved", preferredReleaseGroupId="album",
            releaseGroups=[{"id": "album", "type": "Album"}, {"id": "single", "type": "Single"}],
        )
        anime_musicbrainz.cache_mapping(source, successful)
        storage.init_db()
        saved = anime_musicbrainz.stored_mapping(source)
        self.assertEqual(saved["recordingId"], "saved")
        self.assertEqual(saved["preferredReleaseGroupId"], "single")
        self.assertEqual([g["id"] for g in saved["releaseGroups"]], ["single", "album"])

    def test_worker_rechecks_registry_before_live_resolution(self):
        source = theme(song_id=4242)
        queued = anime_metadata.request_resolution("naruto", [source])
        self.assertTrue(queued["polling"])
        self.registry_get.return_value = registry_document(
            song_id=4242,
            title="Haruka Kanata",
            source_artist="ASIAN KUNG-FU GENERATION",
            provenance="manual-review",
        )

        with patch.object(anime_musicbrainz, "resolve_theme") as resolve:
            self.assertEqual(anime_metadata._drain_queue(), 1)

        resolve.assert_not_called()
        self.assertIsNone(anime_musicbrainz.cached_mapping(source))
        completed = anime_metadata.status("naruto", [source])
        mapping = next(iter(completed["mappings"].values()))
        self.assertEqual(mapping["mappingSource"], "local")
        self.assertFalse(completed["polling"])

    def test_worker_deduplicates_shared_song_and_reuses_cached_result(self):
        first = theme()
        second = {
            **theme(),
            "id": "theme-another-anime",
            "type": "ED",
            "sequence": 1,
        }
        resolved = {
            **anime_musicbrainz.pending_mapping(first),
            "state": "resolved",
            "queued": False,
            "recordingId": "recording-1",
            "releaseGroups": [{"id": "group-1", "name": "Haruka Kanata"}],
        }

        first_status = anime_metadata.request_resolution("naruto", [first])
        second_status = anime_metadata.request_resolution("other-anime", [second])

        self.assertTrue(first_status["polling"])
        self.assertTrue(second_status["polling"])
        with anime_metadata.queue_lock:
            self.assertEqual(len(anime_metadata.queued_themes), 1)

        with patch.object(anime_musicbrainz, "resolve_theme", return_value=resolved) as resolve:
            self.assertEqual(anime_metadata._drain_queue(), 1)

        resolve.assert_called_once()
        completed = anime_metadata.status("naruto", [first])
        self.assertEqual(completed["status"], "complete")
        self.assertFalse(completed["polling"])
        self.assertEqual(
            next(iter(completed["mappings"].values()))["recordingId"],
            "recording-1",
        )

        anime_metadata.request_resolution("naruto", [first])
        with anime_metadata.queue_lock:
            self.assertFalse(anime_metadata.queued_themes)

    def test_worker_explicit_ids_queue_only_selected_but_report_all_themes(self):
        first = theme(song_id="song-1")
        second = {
            **theme(song_id="song-2", title="Second Song"),
            "id": "theme-2",
        }

        result = anime_metadata.request_resolution(
            "naruto",
            [first, second],
            requested_theme_ids=["theme-2"],
        )

        first_key = anime_musicbrainz.theme_mapping_key(first)
        second_key = anime_musicbrainz.theme_mapping_key(second)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["queued"], 1)
        self.assertFalse(result["mappings"][first_key]["queued"])
        self.assertTrue(result["mappings"][second_key]["queued"])
        with anime_metadata.queue_lock:
            self.assertEqual(set(anime_metadata.queued_themes), {second_key})

    def test_worker_explicit_mapping_key_selects_theme_and_empty_list_queues_none(self):
        first = theme(song_id="song-1")
        second = {
            **theme(song_id="song-2", title="Second Song"),
            "id": "theme-2",
        }
        second_key = anime_musicbrainz.theme_mapping_key(second)

        empty = anime_metadata.request_resolution(
            "naruto",
            [first, second],
            requested_theme_ids=[],
        )

        self.assertEqual(empty["total"], 2)
        self.assertEqual(empty["queued"], 0)
        self.assertFalse(empty["polling"])
        with anime_metadata.queue_lock:
            self.assertFalse(anime_metadata.queued_themes)

        selected = anime_metadata.request_resolution(
            "naruto",
            [first, second],
            requested_theme_ids=[second_key],
        )
        self.assertEqual(selected["queued"], 1)
        with anime_metadata.queue_lock:
            self.assertEqual(set(anime_metadata.queued_themes), {second_key})


class AnimeMusicBrainzRegistryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="melodarr-seed-tests-")
        self.addCleanup(self.temporary.cleanup)
        database = os.path.join(self.temporary.name, "melodarr.db")
        settings = os.path.join(self.temporary.name, "settings.json")
        database_patch = patch.object(storage, "DATABASE", database)
        settings_patch = patch.object(storage, "SETTINGS_FILE", settings)
        database_patch.start()
        settings_patch.start()
        self.addCleanup(database_patch.stop)
        self.addCleanup(settings_patch.stop)
        storage.init_db()

        self.original_cache_database = api_cache.CACHE_DATABASE
        api_cache.CACHE_DATABASE = os.path.join(self.temporary.name, "metadata.db")
        api_cache.init_cache_db()
        self.addCleanup(
            setattr,
            api_cache,
            "CACHE_DATABASE",
            self.original_cache_database,
        )

    @patch("backend.services.anime_musicbrainz.musicbrainz.search")
    def test_seed_is_durable_and_a_later_local_choice_has_precedence(self, search):
        source = theme(
            song_id=12183,
            title="Shayou",
            artists=("Yorushika",),
        )

        seeded = anime_musicbrainz.resolve_theme(source)
        stored = anime_mapping_registry.get_mapping(12183)

        self.assertEqual(seeded["mappingSource"], "seed")
        self.assertEqual(stored["status"], "confirmed")
        self.assertEqual(stored["provenance"], "builtin-seed")
        self.assertEqual(stored["scope"], "commercial_full")
        self.assertEqual(
            stored["preferredTarget"]["releaseGroupId"],
            "6259b4f8-39b2-4b46-98e0-5dd433630abc",
        )
        self.assertIsNone(anime_musicbrainz.cached_mapping(source))
        search.assert_not_called()

        local_group = "11111111-2222-4333-8444-555555555555"
        anime_mapping_registry.upsert_mapping(
            12183,
            title="Shayou",
            artists=["Yorushika"],
            status="confirmed",
            provenance="manual-review",
            scope="song",
            targets=[{
                "releaseGroupId": local_group,
                "releaseGroupTitle": "User selected edition",
                "artistName": "Yorushika",
                "recordingIds": [],
                "artistIds": [],
                "primaryType": "Single",
                "firstReleaseDate": "",
                "preferred": True,
            }],
        )

        local = anime_musicbrainz.resolve_theme(source)

        self.assertEqual(local["mappingSource"], "local")
        self.assertEqual(local["releaseGroups"][0]["id"], local_group)
        search.assert_not_called()


if __name__ == "__main__":
    unittest.main()
