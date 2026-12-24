"""Evidence gates for Apple URL and contained-release chart resolution."""

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import unittest
from unittest.mock import patch
from uuid import UUID

from backend.services import album_scoring, charts, musicbrainz
from backend.services.album_matching import Album, match_albums


def key(number):
    return str(UUID(int=number))


def credit(name, mbid="artist-id", *, canonical=None):
    return [{"name": name, "artist": {"id": mbid, "name": canonical or name}}]


def group(mbid, title, name="Artist", kind="Album", score=100):
    return {"id": mbid, "title": title, "artist-credit": credit(name),
            "primary-type": kind, "score": score}


class ChartEvidenceTests(unittest.TestCase):
    def test_canonical_resource_requires_apple_id_and_original_url_to_agree(self):
        item = {"id": "12345", "url": "https://music.apple.com/us/album/a-slug/12345"}
        self.assertEqual(charts.canonical_apple_resource(item, "us"),
                         "https://music.apple.com/us/album/12345")
        self.assertEqual(charts.canonical_apple_resource({**item, "id": "67890"}, "us"), "")
        self.assertEqual(charts.canonical_apple_resource({**item, "url": item["url"].replace("/us/", "/jp/")}, "us"), "")

    @patch.object(musicbrainz, "search")
    @patch.object(musicbrainz, "lookup_urls")
    def test_urls_are_batched_and_require_unique_parent(self, lookup, search):
        albums = [Album("Edition", "Artist", resource=f"https://example.org/album/{i}") for i in (1, 2)]
        lookup.return_value = {"urls": [
            {"resource": album.resource, "relations": [
                {"target-type": "release", "release": {"id": key(n)}} for n in ids]}
            for album, ids in zip(albums, [[1], [2, 3]])
        ]}
        search.side_effect = [
            {"releases": [{"id": key(n), "title": "Edition", "artist-credit": credit("Artist"),
                           "release-group": {"id": key(10 + n)}} for n in (1, 2, 3)]},
            {"release-groups": [group(key(11), "Edition")]},
        ]
        first, second = match_albums(albums)
        lookup.assert_called_once()
        self.assertEqual(search.call_count, 2)
        self.assertEqual(first.group["id"], key(11))
        self.assertIsNone(second.group)
        self.assertEqual(second.trace["url"]["decision"], "multiple_parent_groups")

    @patch.object(musicbrainz, "search")
    @patch.object(musicbrainz, "lookup_urls")
    def test_url_rejects_title_artist_and_type_conflicts(self, lookup, search):
        album = Album("Full Title", "Artist", resource="https://example.org/album/1")
        lookup.return_value = {"resource": album.resource, "relations": [
            {"target-type": "release", "release": {"id": key(1)}}]}
        release = {"id": key(1), "title": "Other Title", "artist-credit": credit("Artist"),
                   "release-group": {"id": key(2)}}
        parent = group(key(2), "Other Title")
        search.return_value = {"releases": [release], "release-groups": [parent]}
        self.assertIsNone(match_albums([album])[0].group)
        release["title"] = album.title
        release["artist-credit"] = credit("Someone Else", "other-id")
        self.assertIsNone(match_albums([album])[0].group)
        release["artist-credit"] = credit("Artist")
        parent["primary-type"] = None
        self.assertIsNone(match_albums([album])[0].group)

    def test_single_artist_canonical_identity_does_not_weaken_multi_credit(self):
        solo = group("g", "Something", "MILEY")
        solo["artist-credit"] = credit("MILEY", "miley-id", canonical="Miley Cyrus")
        self.assertEqual(album_scoring.artist_identity(solo, "Miley Cyrus"), (25, "canonical_name"))
        solo["artist-credit"].append({"name": "Guest", "artist": {"id": "guest-id", "name": "Guest"}})
        self.assertEqual(album_scoring.artist_identity(solo, "Miley Cyrus"), (0, "none"))

    @patch.object(musicbrainz, "search")
    def test_release_title_requires_unique_typed_parent_and_full_credit(self, search):
        album = Album("Album: Edition", "Artist")
        edition = {"title": album.title, "artist-credit": credit("Artist"), "release-group": {"id": key(1)}}
        for kind in ("Album", None, "Single"):
            with self.subTest(kind=kind):
                search.side_effect = [{}, {"releases": [edition]}, {"release-groups": [group(key(1), "Album", kind=kind)]}]
                match = match_albums([album])[0]
                self.assertEqual(bool(match.group), kind == "Album")
                self.assertIn('release:"Album: Edition"', match.trace["releaseTitle"]["query"])
        search.side_effect = [{}, {"releases": [edition, {**edition, "release-group": {"id": key(2)}}]}]
        self.assertEqual(match_albums([album])[0].trace["resolution"], "ambiguous")
        search.side_effect = [{}, {"releases": [{**edition, "artist-credit": credit("Other")}]}, {}]
        self.assertIsNone(match_albums([album])[0].group)

    @patch.object(musicbrainz, "search")
    def test_stick_season_edition_uses_release_title_without_a_title_exception(self, search):
        album = Album("Stick Season (Forever)", "Noah Kahan")
        search.side_effect = [
            {}, {"releases": [{"title": album.title, "artist-credit": credit(album.artist),
                               "release-group": {"id": key(1)}}]},
            {"release-groups": [group(key(1), "Stick Season", album.artist)]},
        ]
        match = match_albums([album])[0]
        self.assertEqual(match.group["id"], key(1))
        self.assertIn('release:"Stick Season (Forever)"', match.trace["releaseTitle"]["query"])
        self.assertEqual(album_scoring.base_title(album.title), album.title)


if __name__ == "__main__":
    unittest.main()
