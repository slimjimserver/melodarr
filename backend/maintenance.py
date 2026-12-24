"""Read-only administrator diagnostics. No provider calls or library parsing."""

import os
import time

from . import health
from .config import ARTWORK_CACHE_LIMIT_BYTES, DATABASE
from .services import anime_artist_queue
from .services.charts import CHART_COUNTRIES
from .storage import db, get_service
from .workers import (
    anime_metadata,
    artist_metadata,
    artist_summary,
    lidarr_downloads,
    similar_artists,
)


def _database_size():
    total = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            total += os.path.getsize(f"{DATABASE}{suffix}")
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return total


def _deliveries(connection):
    # Never select a recipient, device, payload, requester or raw error message.
    recent = connection.execute("""
        SELECT d.channel, d.status, d.attempts, d.updated_at AS updatedAt,
               CASE WHEN d.status='pending' AND d.attempts>0
                    THEN d.next_attempt_at END AS retryAt,
               CASE WHEN e.event_type IN ('availability','request','followed-release')
                    THEN e.event_type ELSE 'notification' END AS kind
        FROM notification_deliveries d JOIN notification_events e ON e.id=d.event_id
        ORDER BY d.updated_at DESC, d.id DESC LIMIT 10
    """)
    pending = connection.execute("""
        SELECT COUNT(*) AS queued, COUNT(last_error) AS retrying,
               MIN(CASE WHEN last_error IS NOT NULL THEN next_attempt_at END) AS retryAt
        FROM notification_deliveries WHERE status='pending'
    """).fetchone()
    return [dict(row) for row in recent], dict(pending)


def _queue_state(worker):
    with worker.queue_lock:
        return {key: worker.job_state[key] for key in ("running", "queued")}


def _automatic_jobs(delivery_status, anime_status):
    return [
        {"id": "lidarr-downloads", "name": "Lidarr download queue", **lidarr_downloads.status()},
        {"id": "notifications", "name": "Notification delivery", **delivery_status},
        {"id": "rooms", "name": "Room synchronization"},
        {"id": "artist-metadata", "name": "Artist revalidation", **_queue_state(artist_metadata)},
        {"id": "artist-summary", "name": "Artist summaries", "queued": artist_summary.jobs.qsize()},
        {"id": "similar-artists", "name": "Similar artist matching", **_queue_state(similar_artists)},
        {"id": "anime-metadata", "name": "Anime recording matching", **_queue_state(anime_metadata)},
        *({"id": f"chart-{country}", "name": f"Album charts · {name}"}
          for country, name in CHART_COUNTRIES.items()),
        {"id": "anime-artists", "name": "Anime theme matching", **anime_status},
        {"id": "weekly-albums", "name": "Albums of the week · Deezer"},
    ]


def health_summary(jobs, artwork):
    """Add safe outcomes to the existing runnable jobs and list automatic jobs."""
    with db() as connection:
        deliveries, delivery_status = _deliveries(connection)
        anime_status = anime_artist_queue.status(connection)
        follow_retry = connection.execute("""
            SELECT MIN(MAX(next_check_at, lease_until))
            FROM followed_artists_catalog WHERE failures>0
        """).fetchone()[0]
        lidarr_retry = connection.execute("""
            SELECT MIN(next_attempt_at) FROM pending_lidarr_searches WHERE last_error IS NOT NULL
        """).fetchone()[0]
    automatic = _automatic_jobs(delivery_status, anime_status)
    outcomes, providers = health.snapshot()
    for job in [*jobs, *automatic]:
        identity = job["id"]
        # Persisted items can be retrying even if the most recent poll succeeded.
        outcome = outcomes.get(identity, {})
        retry_at = job.get("retryAt")
        job.update(outcome)
        if identity == "plex-history":
            # This worker records the original provider exception internally.
            job["failed"] = bool(job.pop("lastError", None))
        elif identity == "followed-releases":
            job["lastSuccessfulAt"] = job["lastCompletedAt"]
            retry_at = follow_retry
        elif identity == "lidarr-followups":
            # Historical item errors are no longer active after dismissal.
            job["failed"] = bool(job.pop("passFailed", False) or lidarr_retry is not None)
            retry_at = lidarr_retry
        elif identity == "plex-metadata":
            job["phase"] = job.get("phase", "idle").split(" · ", 1)[0]
        job.setdefault("lastSuccessfulAt", None)
        job.setdefault("failed", False)
        if job["failed"]:
            retry_at = retry_at or job.get("retryAt") or job.get("nextExecutionAt")
        job["retryAt"] = retry_at

    return {
        "observedAt": time.time(),
        "workers": automatic,
        "providers": providers,
        "deliveries": deliveries,
        "configured": {name: bool(get_service(name)) for name in ("plex", "lidarr")},
        "databaseBytes": _database_size(),
        "artworkBytes": artwork["valueBytes"],
        "artworkLimitBytes": ARTWORK_CACHE_LIMIT_BYTES,
    }
