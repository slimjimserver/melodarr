"""A follow, two catalog refreshes, and delivery through the normal account settings."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

if __package__:
    from ._test_environment import TEST_ROOT
    from .test_backend import DatabaseTestCase
else:
    from _test_environment import TEST_ROOT  # noqa: F401
    from test_backend import DatabaseTestCase
from backend import notifications
from backend.storage import db
from backend.workers import followed_releases
from backend.workers import notifications as delivery

ARTIST = "80d3a261-92f2-41d6-ae6b-0822b1e336eb"
BASELINE = "af1a7653-e07c-47a4-9944-c137893a93db"
NEW_EP = "caba4be1-1cc1-48af-8f6f-33db85162aba"


class FollowReleaseAlertTests(DatabaseTestCase):
    def clear_events(self):
        with db() as connection:
            connection.execute("DELETE FROM notification_events WHERE event_type='followed-release'")

    def setUp(self):
        super().setUp()
        self.clear_events()
        self.addCleanup(self.clear_events)
        self.headers = {"X-CSRF-Token": self.register()}
        self.path = f"/api/me/followed-artists/{ARTIST}"
        # No network, real account, catalog, feed, preferences, and delivery tables.
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected network call")))
        self.enterContext(patch.object(notifications, "global_channels", return_value=(True, True, False)))
        self.enterContext(patch.object(delivery, "global_channels", return_value=(True, True, False)))
        self.catalog = self.enterContext(patch.object(followed_releases.musicbrainz, "get"))
        self.catalog.return_value = {"id": ARTIST, "name": "Fixture Artist"}
        self.assertTrue(self.client.put(self.path, headers=self.headers, json={}).get_json()["following"])
        self.prefs = {"enabled": True, "emailEnabled": True, "notificationEmail": "listener@example.test"}
        self.today = datetime.now(timezone.utc).date()
        self.groups = [self.group(BASELINE, "First album", self.today - timedelta(days=1))]

    def group(self, mbid, title, day):
        return {"id": mbid, "title": title, "primary-type": "EP", "first-release-date": day.isoformat()}

    def refresh(self):
        self.catalog.return_value = {"release-group-count": len(self.groups), "release-groups": self.groups}
        self.assertEqual(followed_releases.request_refresh(), 1)
        self.assertTrue(followed_releases.refresh_one())
        self.assertEqual(followed_releases.status()["retrying"], 0)

    def preferences(self, **changes):
        response = self.client.put("/api/account/notifications", headers=self.headers, json={**self.prefs, **changes})
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def new_release(self):
        self.refresh()
        self.groups.append(self.group(NEW_EP, "Second EP", self.today))
        self.refresh()

    def test_initial_catalog_is_silent_and_new_release_is_actionable(self):
        self.assertTrue(self.preferences(followedReleases=True)["followedReleases"])
        # An older client saving a different notification field keeps this opt-in.
        self.assertTrue(self.preferences()["followedReleases"])
        self.new_release()
        self.refresh()
        feed = self.client.get("/api/me/new-releases").get_json()
        self.assertEqual([(r["id"], r["availability"]) for r in feed["items"]],
                         [(NEW_EP, "missing"), (BASELINE, "missing")])
        with db() as connection:
            events = connection.execute("SELECT release_mbid,event_type FROM notification_events WHERE event_type='followed-release'").fetchall()
            self.assertEqual([tuple(event) for event in events], [(NEW_EP, "followed-release")])
        with patch.object(delivery, "_email") as send:
            self.assertTrue(delivery.process_one())
            self.assertFalse(delivery.process_one())
        row = send.call_args.args[0]
        self.assertEqual(row["email_target"], self.prefs["notificationEmail"])
        with patch.object(delivery, "notification_config", return_value={"email": {"sender": "server@example.test"}}):
            message = delivery.build_email_message(row)
        self.assertEqual(message["Subject"], "New Release - Second EP by Fixture Artist")
        self.assertIn(f"/albums/{NEW_EP}", message.get_body(preferencelist=("plain",)).get_content())

    def test_unfollow_before_delivery_cancels_alert(self):
        self.preferences(followedReleases=True)
        self.new_release()
        self.client.delete(self.path, headers=self.headers)
        with patch.object(delivery, "_email") as send:
            self.assertTrue(delivery.process_one())
            send.assert_not_called()
        self.assertEqual(self.client.get("/api/me/new-releases").get_json()["total"], 0)

    def test_follow_alone_never_enables_catalog_email(self):
        self.assertFalse(self.preferences()["followedReleases"])
        self.new_release()
        self.assertIsNone(delivery.claim_due_delivery())

    def test_collaboration_credit_is_used_in_release_alert(self):
        self.preferences(followedReleases=True)
        self.refresh()
        self.groups.append({
            **self.group(NEW_EP, "Duet", self.today),
            "primary-type": "Single",
            "artist-credit": [{"name": "Guest", "joinphrase": " & "}, {"name": "Fixture Artist"}],
        })
        self.refresh()
        release = self.client.get("/api/me/new-releases").json["items"][0]
        self.assertEqual((release["type"], release["availability"]), ("Single", "missing"))
        self.assertEqual(delivery.claim_due_delivery()["artist_name"], "Guest & Fixture Artist")

    def test_postponed_release_leaves_feed_and_cancels_pending_alert(self):
        self.preferences(followedReleases=True)
        self.new_release()
        self.groups[-1] = self.group(NEW_EP, "Second EP", self.today + timedelta(days=30))
        self.refresh()
        self.assertEqual([r["id"] for r in self.client.get("/api/me/new-releases").json["items"]], [BASELINE])
        with patch.object(delivery, "_email") as send:
            self.assertTrue(delivery.process_one())
            send.assert_not_called()
