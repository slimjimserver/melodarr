"""Account-specific layout, private pending requests and cached additions."""

import json
from unittest.mock import patch
from uuid import UUID

from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

from backend import discover_home, storage
from backend.services import lidarr, plex
from tests.helpers import DatabaseTestCase

HOME = "/api/me/discover"
LAYOUT = HOME + "/layout"


class DiscoverHomeTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = {"X-CSRF-Token": self.register()}
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")))
        with storage.db() as conn:
            self.user = conn.execute("SELECT id FROM users").fetchone()[0]
            self.other = conn.execute(
                "INSERT INTO users(username, password_hash, role, created_at) VALUES('other','x','user',0)"
            ).lastrowid

    def test_layout_is_private_validated_and_independent_of_taste_preferences(self):
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get(HOME).status_code, 401)
        defaults = self.client.get(HOME).get_json()["layout"]
        custom = {"order": list(reversed(defaults["order"])), "hidden": ["upcoming", "requests"]}
        self.assertEqual(self.client.put(LAYOUT, json=custom).status_code, 403)
        self.assertEqual(self.client.put(LAYOUT, json=custom, headers=self.headers).status_code, 200)
        for value in [[], {}, {**custom, "order": ["recent"] * 5}, {**custom, "hidden": ["unknown"]},
                      {**custom, "hidden": [[]]}, {**custom, "user_id": self.other}]:
            self.assertEqual(self.client.put(LAYOUT, json=value, headers=self.headers).status_code, 400)
        response = self.client.get(HOME)
        self.assertEqual(response.get_json()["layout"], custom)
        self.assertIn("no-store", response.headers["Cache-Control"])
        with anonymous.session_transaction() as session:
            session.update(user_id=self.other, csrf_token="other")
        self.assertEqual(anonymous.get(HOME).get_json()["layout"], defaults)
        with storage.db() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM recommendation_preferences").fetchone())
            conn.execute("DELETE FROM users WHERE id=?", (self.user,))
            self.assertIsNone(conn.execute("SELECT 1 FROM discover_layouts").fetchone())

    def test_retired_hidden_row_does_not_reset_or_prevent_saving_a_custom_layout(self):
        order = list(reversed(discover_home.SECTIONS))
        saved = {"order": order, "hidden": ["recent", "familiar", "discovery"]}
        with storage.db() as conn:
            conn.execute("INSERT INTO discover_layouts VALUES (?, ?)", (self.user, json.dumps(saved)))
        layout = self.client.get(HOME).get_json()["layout"]
        self.assertEqual(layout, {"order": order, "hidden": ["recent", "discovery"]})
        self.assertEqual(self.client.put(LAYOUT, json=layout, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(HOME).get_json()["layout"], layout)
        self.assertEqual(self.client.put(LAYOUT, json=saved, headers=self.headers).status_code, 400)

    def test_legacy_group_expands_in_place_and_preserves_hidden_rows(self):
        legacy_order = ["recent", "recommendations", "followed", "upcoming", "pending"]
        with storage.db() as conn:
            conn.execute("INSERT INTO discover_layouts VALUES (?, ?)", (self.user, json.dumps({
                "order": legacy_order, "hidden": ["discovery", "upcoming", "familiar"],
            })))
        expanded = ["recent", "weekly", "requests", "discovery", "charts", "followed", "upcoming", "pending"]
        self.assertEqual(self.client.get(HOME).get_json()["layout"], {
            "order": expanded, "hidden": ["discovery", "upcoming"],
        })
        legacy_hidden = {"order": legacy_order, "hidden": ["recommendations", "weekly", "pending"]}
        self.assertEqual(self.client.put(LAYOUT, json=legacy_hidden, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(HOME).get_json()["layout"], {
            "order": expanded, "hidden": ["weekly", "requests", "discovery", "charts", "pending"],
        })
        custom = {"order": ["charts", "recent", "requests", "pending", "weekly", "upcoming", "discovery", "followed"],
                  "hidden": ["weekly"]}
        self.assertEqual(self.client.put(LAYOUT, json=custom, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(HOME).get_json()["layout"], custom)
        self.assertEqual(self.client.put(LAYOUT, json={**custom, "hidden": ["recommendations"]},
                                        headers=self.headers).status_code, 400)

    def test_pending_is_filtered_before_limit_and_excludes_other_people(self):
        def insert(conn, owner, number, timestamp):
            conn.execute("""
                INSERT INTO request_history(user_id, kind, mbid, name, artist_name, created_at)
                VALUES (?, 'release-group', ?, ?, 'Singer', ?)
            """, (owner, str(UUID(int=number)), f"Album {number}", timestamp))
        with storage.db() as conn:
            insert(conn, self.other, 90, 500)
            conn.execute("INSERT INTO request_history(user_id,kind,mbid,name,created_at) "
                         "VALUES (?,'artist',?,'Requested Artist',600)", (self.user, str(UUID(int=91))))
            insert(conn, self.user, 1, 10)
            insert(conn, self.user, 2, 12)
            insert(conn, self.user, 2, 13)
            for i in range(3, 21):
                insert(conn, self.user, i, i + 100)
        storage.save_service("plex", {"url": "http://plex", "machineIdentifier": "test"})
        with (
            patch.object(plex, "cached_library_index", return_value={"releaseGroupsByMbid": {str(UUID(int=3)): [{}]}}),
            patch.object(lidarr, "cached_library_availability", return_value={
                **{str(UUID(int=i)): {"fullyAvailable": True} for i in range(4, 21)},
                str(UUID(int=92)): {"monitored": True, "artistMbid": str(UUID(int=91))},
            }),
            patch.object(lidarr, "cached_download_availability", return_value={
                str(UUID(int=1)): {"progress": 72, "status": "downloading", "path": "/private"},
            }),
        ):
            result = self.client.get(HOME).get_json()
        self.assertEqual([item["name"] for item in result["pending"]], ["Album 2", "Album 1"])
        self.assertEqual([item["availability"] for item in result["pending"]], ["requested", "downloading"])
        self.assertEqual(result["pending"][1]["downloadStatus"]["progress"], 72)
        self.assertNotIn("/private", str(result))

    def test_recent_uses_real_addition_times_and_deduplicates_editions_without_serializing_plex_ids(self):
        config = {"url": "http://plex", "machineIdentifier": "test", "token": "never-share"}
        storage.save_service("plex", config)
        albums = {}
        for i in range(17):
            album = plex._normalize_release_group(config, {"title": "Music"}, {
                "ratingKey": str(i), "title": f"Album {i}", "key": f"/library/metadata/{i}",
                "guid": "plex://album/owned" if i == 15 else "",
                "parentTitle": "Artist", "addedAt": str(1700000000 + i) if i != 16 else None,
            })
            if i in (13, 14):
                album["musicbrainzReleaseGroupId"] = str(UUID(int=9))
            albums[str(i)] = album
        with patch.object(plex, "cached_library_index", return_value={"releaseGroupsByRatingKey": albums}):
            result = self.client.get(HOME).get_json()["recent"]
        self.assertEqual(len(result), 12)
        self.assertEqual([item["name"] for item in result[:3]], ["Album 15", "Album 14", "Album 12"])
        self.assertEqual([item["id"] for item in result[:3]], ["", str(UUID(int=9)), ""])
        self.assertEqual(result[0]["plexampUrl"], "https://listen.plex.tv/album/owned?source=test&key=%2Flibrary%2Fmetadata%2F15")
        self.assertEqual(result[1]["plexampUrl"], "")
        self.assertNotIn("never-share", str(result))
        self.assertNotIn("ratingKey", str(result))

    def test_hiding_both_local_shelves_skips_library_reads(self):
        storage.save_service("plex", {"url": "http://plex", "machineIdentifier": "test"})
        layout = {"order": list(discover_home.SECTIONS), "hidden": ["pending", "recent"]}
        self.client.put(LAYOUT, json=layout, headers=self.headers)
        with (
            patch.object(plex, "cached_library_index", side_effect=AssertionError("Hidden Plex shelf")),
            patch.object(lidarr, "cached_library_availability", side_effect=AssertionError("Hidden requests")),
        ):
            self.assertEqual(self.client.get(HOME).get_json(), {"layout": layout, "recent": [], "pending": []})
