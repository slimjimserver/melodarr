"""Shared Flask, database, and service fixtures for the backend suite."""

import io
import unittest

import requests
from PIL import Image

from backend import artwork_cache, cache_memo, detail_cache
from backend.api_cache import (
    cache_db,
)
from backend.application import create_app
from backend.storage import (
    db,
    write_settings_file,
)
from backend.workers import anime_metadata as anime_metadata_worker
from backend.workers import artist_metadata as artist_metadata_worker
from backend.workers import plex_history as plex_history_worker
from backend.workers import similar_artists as similar_artist_worker


class Response:
    """Small requests.Response stand-in for external-client tests."""

    def __init__(
        self,
        status_code=200,
        payload=None,
        content=b"",
        text="",
        headers=None,
        chunks=(),
    ):
        self.status_code = status_code
        self._payload = payload
        self.content = content
        self.text = text
        self.headers = headers or {}
        self._chunks = chunks

    def raise_for_status(self):
        if self.status_code >= 400:
            error = requests.HTTPError(f"HTTP {self.status_code}")
            error.response = self
            raise error

    def json(self):
        return self._payload

    def iter_content(self, chunk_size=None):
        return iter(self._chunks)


class _StopWorker(BaseException):
    """Test-only signal that can escape worker Exception handlers."""


class DatabaseTestCase(unittest.TestCase):
    """Create an isolated app and reset mutable database state per test."""

    def setUp(self):
        self.app = create_app({"TESTING": True, "SECRET_KEY": "test-secret"})
        self.client = self.app.test_client()
        with cache_memo._lock:
            cache_memo._entries.clear()
            cache_memo._generations.clear()
        with artwork_cache._size_lock:
            artwork_cache._cached_size_bytes = None
        with artwork_cache._key_locks_lock:
            artwork_cache._key_locks.clear()
        artwork_cache._last_trim_at = None
        detail_cache.invalidate_all()
        with detail_cache._key_locks_lock:
            detail_cache._key_locks.clear()
        with anime_metadata_worker.queue_lock:
            anime_metadata_worker.queued_themes.clear()
            anime_metadata_worker.active_theme_keys.clear()
            anime_metadata_worker.job_state.update(
                running=False,
                queued=0,
                completed=0,
                total=0,
                lastCompletedAt=None,
            )
        anime_metadata_worker.wake_requested.clear()
        with artist_metadata_worker.queue_lock:
            artist_metadata_worker.queued_artist_ids.clear()
            artist_metadata_worker.forced_track_artist_ids.clear()
            artist_metadata_worker.active_artist_phases.clear()
            artist_metadata_worker.job_state.update(
                running=False,
                queued=0,
                completed=0,
                lastCompletedAt=None,
            )
        artist_metadata_worker.wake_requested.clear()
        with similar_artist_worker.queue_lock:
            similar_artist_worker.queued_candidates.clear()
            similar_artist_worker.active_candidate_keys.clear()
            similar_artist_worker.job_state.update(
                running=False, queued=0, completed=0, lastCompletedAt=None,
            )
        similar_artist_worker.wake_requested.clear()
        with plex_history_worker.request_lock:
            plex_history_worker.sync_requested = False
            plex_history_worker.full_sync_requested = False
        plex_history_worker.wake_requested.clear()
        plex_history_worker.job_state.update(
            running=False,
            lastCompletedAt=None,
            lastSuccessfulAt=None,
            nextExecutionAt=None,
            lastError=None,
            pages=0,
            scanned=0,
            tracks=0,
            normalized=0,
            selected=0,
            sections=0,
            cachedArtists=0,
            cachedAlbums=0,
            fetched=0,
            mapped=0,
            inserted=0,
            autoFollowed=0,
            pruned=0,
            stored=0,
            users=0,
            oldestPlayedAt=None,
            newestPlayedAt=None,
        )
        with db() as connection:
            connection.execute("DELETE FROM plex_auth_flows")
            connection.execute("DELETE FROM pending_lidarr_searches")
            connection.execute("DELETE FROM recommendation_cache")
            connection.execute("DELETE FROM plex_listens")
            connection.execute("DELETE FROM request_history")
            connection.execute("DELETE FROM automation_request_history")
            connection.execute("DELETE FROM account_invitations")
            connection.execute("DELETE FROM recording_acquisitions")
            connection.execute("DELETE FROM users")
        write_settings_file({})
        with cache_db() as connection:
            connection.execute("DELETE FROM api_cache")
            connection.execute("DELETE FROM provider_budgets")
            connection.execute("DELETE FROM track_search_artist_snapshot_tracks")
            connection.execute("DELETE FROM track_search_artist_snapshot_meta")

    def register(self):
        response = self.client.post(
            "/api/auth/register",
            json={"username": "test-user", "password": "a-secure-password"},
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()["csrfToken"]


def _release_group_fixture(
    identifier,
    title,
    *,
    score=80,
    date="2020-01-01",
    artist="Example Artist",
    primary_type="Album",
    secondary_types=None,
):
    return {
        "id": identifier,
        "title": title,
        "score": score,
        "first-release-date": date,
        "primary-type": primary_type,
        "secondary-types": secondary_types or [],
        "artist-credit": [{
            "name": artist,
            "artist": {"name": artist, "sort-name": artist},
        }],
    }


def encoded_image(size, colour=(90, 30, 160)):
    """Return JPEG bytes for a square test image."""
    buffer = io.BytesIO()
    Image.new("RGB", (size, size), colour).save(buffer, format="JPEG")
    return buffer.getvalue()
