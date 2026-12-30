"""Provider admission/recovery; all wire calls are fakes and all storage is temporary."""
from tests._test_environment import TEST_ROOT  # noqa: F401

import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from backend import api_cache, artwork_cache, health, provider_limits as limits
from backend.services import _animethemes_graphql as graphql
from backend.services import animethemes, charts, deezer, lastfm, lidarr, listenbrainz, musicbrainz
from backend.services import plex_auth, weekly_albums, wikipedia
from backend.workers import notifications
from backend.workers import anime_artist_enrichment as worker
from tests.helpers import Response


class ProviderBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = str(Path(self.temp) / "metadata.db")
        self.enterContext(patch.object(api_cache, "CACHE_DATABASE", self.path))
        api_cache.init_cache_db()
        self.now = 1700000000.
        for name in ("time", "monotonic"):
            self.enterContext(patch.object(limits, name, side_effect=lambda: self.now))
        self.sleeps = self.enterContext(patch.object(limits, "sleep", side_effect=self.advance))

    def advance(self, duration):
        self.now += duration

    def test_every_service_is_spaced_but_other_providers_are_independent(self):
        for name, spacing in limits.INTERVAL.items():
            with self.subTest(provider=name):
                seen = []
                def wire():
                    seen.append(self.now)
                    return Response(payload={})
                before = self.now
                limits.limited_request(name, wire)
                limits.limited_request(name, wire)
                self.assertEqual(seen[0], before)
                self.assertAlmostEqual(seen[1] - seen[0], spacing, places=5)

    def test_refusal_is_shared_across_processes_and_respects_http_date(self):
        date = format_datetime(datetime.fromtimestamp(self.now + 191, timezone.utc), usegmt=True)
        send = Mock(return_value=Response(429, headers={"Retry-After": date}))
        with self.assertRaises(limits.ProviderDeferred) as caught:
            limits.limited_request("AnimeThemes", send)
        self.assertTrue(caught.exception.attempted)
        self.assertEqual(caught.exception.retry_after, 191)
        program = """
import sys
from backend import api_cache, provider_limits as limits
api_cache.CACHE_DATABASE = sys.argv[1]
limits.time = lambda: float(sys.argv[2])
def forbidden():
    raise AssertionError('second process attempted a network request')
try:
    limits.limited_request('AnimeThemes', forbidden)
except limits.ProviderDeferred as e:
    assert not e.attempted and e.retry_after == 191
else:
    raise AssertionError('expected shared cooldown')
"""
        subprocess.run([sys.executable, "-c", program, self.path, str(self.now)],
                       capture_output=True, text=True, check=True, timeout=10)
        self.sleeps.assert_not_called()
        self.advance(191)
        self.assertEqual(limits.limited_request("AnimeThemes", lambda: Response(payload={"data": {}})).status_code, 200)
        self.assertEqual(limits.cooldown("AnimeThemes"), 0)

    def test_busy_lease_is_bounded_and_older_completion_cannot_cancel_a_newer_refusal(self):
        first = limits._acquire("AnimeThemes")
        unused = Mock()
        with self.assertRaises(limits.ProviderDeferred) as caught:
            limits.limited_request("AnimeThemes", unused)
        self.assertFalse(caught.exception.attempted)
        unused.assert_not_called()
        self.advance(limits.LEASE_SECONDS + 1)
        second = limits._acquire("AnimeThemes")
        limits._finish("AnimeThemes", second, backoff=60, server_delay=350)
        limits._finish("AnimeThemes", first, success=True)
        self.assertEqual(limits.cooldown("AnimeThemes"), 350)

    def test_timeout_and_transient_http_errors_back_off_without_job_retries(self):
        send = Mock(side_effect=[requests.Timeout(), Response(503), Response(500), Response()])
        for delay in (15, 30, 60):
            with self.assertRaises(limits.ProviderDeferred) as first:
                limits.limited_request("ListenBrainz", send)
            self.assertTrue(first.exception.attempted)
            self.assertEqual(first.exception.retry_after, delay)
            for _ in range(8):
                with self.assertRaises(limits.ProviderDeferred) as blocked:
                    limits.limited_request("ListenBrainz", send)
                self.assertFalse(blocked.exception.attempted)
            self.advance(delay)
        limits.limited_request("ListenBrainz", send)
        self.assertEqual(send.call_count, 4)

    def test_documented_listenbrainz_headers_protect_next_caller_without_losing_success(self):
        response = Response(payload={"count": 4}, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-In": "93"})
        with patch.object(listenbrainz.requests, "get", return_value=response) as send:
            self.assertIs(listenbrainz.user_listen_count("name"), response)
            with self.assertRaises(limits.ProviderDeferred):
                listenbrainz.recording_recommendations("other-name")
            send.assert_called_once()

    def test_rate_limit_envelopes_never_poison_json_cache(self):
        for name, payload, ns in [
            ("Last.fm", {"error": 29}, "lastfm:public"),
            ("AnimeThemes", {"errors": [{"extensions": {"code":"RATE_LIMITED"}}]}, "animethemes-search"),
            ("Deezer", {"error": {"code": 4}}, "deezer"),
        ]:
            with self.subTest(provider=name):
                send = Mock(return_value=Response(payload=payload))
                with self.assertRaises(limits.ProviderDeferred) as result:
                    if name == "Last.fm":
                        api_cache.cached_json_get("https://fixture.invalid", namespace=ns, ttl=300, request_get=send)
                    else:
                        limits.limited_request(name, send)
                self.assertEqual(result.exception.retry_after, 60)
                self.assertEqual(limits.cooldown(name), 60)
        with api_cache.cache_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM api_cache").fetchone()[0], 0)

    def test_queue_skips_during_refusal_but_cached_anime_remains_readable(self):
        send = Mock(side_effect=[Response(payload={"data":{"search":{"anime":{"data":[]}}}}),
                                 Response(429, headers={"Retry-After":"490"})])
        with patch.object(graphql.requests, "post", send):
            self.assertEqual(animethemes.search("cached"), [])
            with self.assertRaises(limits.ProviderDeferred):
                animethemes.search("uncached")
            with patch.object(worker, "discover", side_effect=AssertionError("touched queue during cooldown")):
                for _ in range(10):
                    self.assertFalse(worker.tick())
            self.assertEqual(animethemes.search("cached"), [])
        self.assertEqual(send.call_count, 2)
        self.assertEqual(limits.cooldown("AnimeThemes"), 490)

    def test_public_mb_timeout_is_charged_once_for_json_and_xml_and_shared_by_priorities(self):
        config = {"baseUrl": "https://musicbrainz.org/ws/2", "userAgent": "test", "requestIntervalMs": 0}
        session = Mock()
        session.get.side_effect = requests.Timeout("fixture")
        with (patch.object(musicbrainz, "configuration", return_value=config),
              patch.object(musicbrainz._session_state, "session", session, create=True),
              patch.object(musicbrainz, "_wait_for_request_slot", return_value=0),
              patch.object(musicbrainz, "_pause_background_requests") as pause,
              patch.object(musicbrainz, "_record_background_failure") as duplicate):
            for fetch in (lambda: musicbrainz.search("unique", "artist", priority="background"),
                          lambda: musicbrainz.artist_entity_counts("test", priority="background")):
                with self.assertRaises(limits.ProviderTimeout):
                    fetch()
                with self.assertRaises(limits.ProviderDeferred) as refused:
                    musicbrainz.search("urgent", "artist", priority="critical")
                self.assertFalse(refused.exception.attempted)
                self.advance(100)
            self.assertEqual(session.get.call_count, 2)
            self.assertEqual(pause.call_count, 2)
            duplicate.assert_not_called()

    def test_private_musicbrainz_and_local_services_do_not_take_public_slots(self):
        forbidden = Mock(side_effect=AssertionError("self-hosted call entered public gate"))
        with patch.object(limits, "limited_request", forbidden):
            for name in ("Lidarr","Plex","MusicBrainz"):
                health.timed_request(name, lambda url: Response(), "https://home.example/resource")
        for name in ("MusicBrainz","Plex Cloud","Lidarr Metadata"):
            with self.subTest(provider=name), patch.object(limits, "limited_request", return_value=Response()) as gate:
                health.timed_request(name, Mock(), "https://musicbrainz.org/ws/2/artist")
                self.assertEqual(gate.call_args.args[0], name)

    def test_real_service_entrypoints_consult_their_gate_before_any_wire_attempt(self):
        def stop(name):
            raise limits.ProviderDeferred(name, 93)
        cases = (
            ("AnimeThemes", lambda: animethemes.search("new")),
            ("Deezer", lambda: deezer.get("/track/1")),
            ("Deezer", weekly_albums._fetch),
            ("ListenBrainz", lambda: listenbrainz.recording_listener_counts(["test"])),
            ("ListenBrainz", lambda: listenbrainz.similar_artists("test")),
            ("Last.fm", lambda: lastfm.get_public("artist.getInfo", "secret", artist="fixture")),
            ("Wikipedia", lambda: wikipedia._get("https://www.wikidata.org/w/api.php")),
            ("Lidarr Metadata", lambda: lidarr._metadata_artist("sample")),
            ("Plex Cloud", lambda: plex_auth.create_pin("client")),
            ("MusicBrainz", lambda: musicbrainz._background_http_get("https://musicbrainz.org/ws/2/artist")),
            ("Web Push", lambda: notifications.NoRedirectSession().post("https://example.invalid")),
            ("SMTP", lambda: notifications._email({})),
        )
        with (patch.object(limits, "_acquire", side_effect=stop) as admitted,
              patch.object(requests.Session, "send", side_effect=AssertionError("wire attempt"))):
            for name, call in cases:
                with self.subTest(provider=name, caller=call), self.assertRaises(limits.ProviderDeferred):
                    call()
                self.assertEqual(admitted.call_args.args, (name,))
            # Charts deliberately retain the previous last-good snapshot.
            charts.popular_albums("us")
            self.assertEqual(admitted.call_args.args, ("Apple Music",))

    def test_stream_timeout_defers_other_artwork_without_a_browser_redirect(self):
        response = Mock(status_code=200, headers={"Content-Type": "image/jpeg"})
        response.iter_content.side_effect = requests.ConnectionError("redact-me")
        with (patch.object(artwork_cache.requests, "get", return_value=response) as send,
              patch.object(artwork_cache, "ARTWORK_CACHE_DIRECTORY", self.temp)):
            for key in ("first", "other"):
                reply = artwork_cache.cached_artwork(key, "https://coverartarchive.org/example")
                self.assertEqual(reply[1], 503)
                self.assertNotIn("Location", reply[2])
            send.assert_called_once()

    def test_notification_defer_is_not_a_delivery_attempt(self):
        delivery = {"channel": "web-push"}
        with (patch.object(notifications, "claim_due_delivery", return_value=delivery),
              patch.object(notifications, "_channel_enabled", return_value=True),
              patch.object(notifications, "_cancel_obsolete_delivery", return_value=False),
              patch.object(notifications, "complete_delivery") as complete,
              patch.object(notifications, "pause_delivery") as pause,
              patch.object(notifications, "_push") as push):
            push.side_effect = limits.ProviderDeferred("Web Push", 45)
            self.assertFalse(notifications.process_one())
            pause.assert_called_once_with(delivery, delay=45)
            complete.assert_not_called()
            err = limits.ProviderDeferred("Web Push", 45, attempted=True)
            push.side_effect = err
            self.assertFalse(notifications.process_one())
            complete.assert_called_once_with(delivery, error=err)
            self.assertEqual(pause.call_count, 1)

    def test_artwork_redirect_and_cooldown_cannot_bypass_budget(self):
        redirected = Response(307, headers={"Location":"https://archive.org/a.jpg"})
        redirected.close = Mock()
        with patch.object(artwork_cache.requests, "get", side_effect=[
            redirected, Response(429, headers={"Retry-After":"120"})]) as send:
            with self.assertRaises(limits.ProviderDeferred):
                artwork_cache._public_artwork_get("https://coverartarchive.org/sample", stream=True)
            self.assertEqual(send.call_count, 2)
            self.assertTrue(all(c.kwargs["allow_redirects"] is False for c in send.call_args_list))
            with patch.object(artwork_cache, "ARTWORK_CACHE_DIRECTORY", self.temp):
                response = artwork_cache.cached_artwork("example", "https://coverartarchive.org/other")
                self.assertEqual(response[1], 503)
                self.assertNotIn("Location", response[2])
                self.assertEqual(response[2]["Retry-After"], "120")
                self.assertFalse((Path(self.temp) / "example.miss").exists())
                self.assertEqual(send.call_count, 2)

    def test_validation_log_exposes_only_bounded_static_schema_names(self):
        response = Response(payload={"errors":[
            {"message": 'Cannot query field "animethemes" on type "Anime". Was token Bearer secret123 present?'},
            {"message": 'Unknown argument "sort" on field "entries" of type "Theme".', "path":["private-user"]},
            {"message": 'Unknown field "my_private_note" on type "PrivateDocument".'},
            {"message": 'Could not parse a query called {"variables":{"slug":"private-name"}}'},
            {"message": 'Unknown field "animethemes" on type "Anime".'},
        ]})
        with self.assertLogs("backend.provider_limits", "WARNING") as log, self.assertRaises(limits.ProviderDeferred):
            limits.limited_request("AnimeThemes", lambda: response)
        line = " ".join(log.output)
        self.assertIn("field=Anime.animethemes, arg=entries.sort", line)
        self.assertEqual(line.count("Anime.animethemes"), 1)
        for private in ("secret123", "private", "Bearer", "PrivateDocument", "variables"):
            self.assertNotIn(private, line)
        self.assertEqual(limits.cooldown("AnimeThemes"), 300)

    def test_retry_after_ignores_invalid_or_past_values(self):
        for bad in ("NaN", "inf", "-1", "", None, "not a date", "9"*1000):
            self.assertEqual(limits.retry_after(bad), 0)
        self.assertEqual(limits.retry_after("120"), 120)
        self.assertEqual(limits.retry_after("Wed, 21 Oct 2015 07:28:00 GMT"),0)
