"""Durable, single-item background enrichment of verified anime artists.

SQLite leases coordinate web/worker processes. Successful matches have no expiry;
provider failures and negative matches retain their own retry cooldowns.
"""
import json
import logging
import time

from .. import detail_cache
from ..health import job_result
from ..provider_limits import ProviderDeferred, cooldown
from ..services import (
    anime_artist_links,
    anime_artist_queue,
    anime_musicbrainz,
    anime_theme_links,
    animethemes,
)
from ..storage import db

logger = logging.getLogger(__name__)
REFRESH_INTERVAL = 24 * 60 * 60
LEASE_SECONDS = 60 * 60


def discover():
    """Backfill existing identities and pick up newly verified links each poll."""
    with db() as connection:
        anime_artist_links.queue_verified_artists(connection)
        connection.execute("""DELETE FROM anime_artist_refresh_jobs WHERE artist_id NOT IN
            (SELECT animethemes_artist_id FROM anime_artist_links WHERE verified=1
             GROUP BY animethemes_artist_id HAVING COUNT(DISTINCT artist_mbid)=1)""")


def _claim(table, *, initial_only=False, job_ids=None):
    now = time.time()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        guard = ""
        parameters = (0 if initial_only else now, now)
        if table == "anime_performance_jobs":
            guard = ("AND song_id NOT IN (SELECT song_id FROM anime_performance_jobs "
                     "WHERE lease_until>?) ")
            parameters += (now,)
        if job_ids is not None:
            guard += "AND rowid IN (SELECT value FROM json_each(?)) "
            parameters += (json.dumps(list(job_ids)),)
        row = connection.execute(
            f"SELECT rowid AS job_id, * FROM {table} WHERE due_at<=? AND lease_until<=? "
            + guard + "ORDER BY due_at, rowid LIMIT 1", parameters,
        ).fetchone()
        if row:
            connection.execute(f"UPDATE {table} SET lease_until=? WHERE rowid=?",
                               (now + LEASE_SECONDS, row["job_id"]))
    return dict(row) if row else None


def refresh_artist(job):
    detail = animethemes.artist_detail(job["slug"], force_refresh=True)
    if not detail or detail.get("id") != job["artist_id"]:
        raise ValueError("AnimeThemes artist identity changed or is unavailable")
    now = time.time()
    with db() as connection:
        for anime in detail.get("anime") or []:
            for performance in anime.get("performances") or []:
                if not performance.get("songId"):
                    continue
                # A new song starts at due_at=0, ahead of periodic checks.
                # A first verified collaborator also adds evidence to an
                # existing song. Keep provider failure backoff on rediscovery.
                connection.execute("""INSERT INTO anime_performance_jobs
                    (anime_slug, theme_id, song_id) VALUES (?, ?, ?)
                    ON CONFLICT(anime_slug, theme_id) DO UPDATE SET
                    song_id=excluded.song_id, due_at=0, failures=0
                    WHERE anime_performance_jobs.song_id!=excluded.song_id
                       OR (? AND failures=0 AND lease_until<=?)""",
                    (anime["slug"], performance["themeId"], performance["songId"],
                     not job.get("snapshot"), now))
        connection.execute("""UPDATE anime_artist_refresh_jobs SET snapshot=?, updated_at=?,
            due_at=?, lease_until=0, failures=0 WHERE artist_id=?""",
            (json.dumps(detail), now, now + REFRESH_INTERVAL, job["artist_id"]))
    detail_cache.invalidate_kind("artist")


def match_performance(job):
    # Full anime metadata supplies every collaborator, rather than inventing
    # a single-artist credit from the artist's performance listing.
    anime = animethemes.detail(job["anime_slug"])
    theme = next((item for item in (anime or {}).get("themes", [])
                  if item["id"] == job["theme_id"]), None)
    if theme is None or (theme.get("song") or {}).get("id") != job["song_id"]:
        raise ValueError("Performance metadata not yet available")
    verified = anime_musicbrainz.verified_artist_credits(theme)
    mapping = anime_musicbrainz.stored_mapping(theme, verified_artists=verified)
    if mapping is None:
        mapping = anime_musicbrainz.resolve_theme(theme, verified_artists=verified)
        anime_musicbrainz.cache_mapping(theme, mapping)
    elif mapping.get("mappingSource") not in {"local", "seed"}:
        # Promote pre-existing disposable results without searching again.
        if mapping.get("state") == "resolved":
            anime_musicbrainz.cache_mapping(theme, mapping)
    # Re-read manual state after network work so user review takes precedence.
    mapping = anime_musicbrainz.registered_mapping(theme) or mapping
    anime_theme_links.sync_anime_theme_mapping(anime, theme, mapping)
    with db() as connection:
        now = time.time()
        due = now + REFRESH_INTERVAL
        if mapping.get("mappingSource") not in {"local", "seed"} and mapping.get("state") != "resolved":
            retry = connection.execute(
                "SELECT retry_at FROM anime_automatic_matches WHERE mapping_key=? AND retry_at>?",
                (anime_musicbrainz.theme_mapping_key(theme), now),
            ).fetchone()
            if retry:
                due = max(now + 60, retry["retry_at"])
        connection.execute("""UPDATE anime_performance_jobs SET due_at=?, lease_until=0,
            failures=0 WHERE anime_slug=? AND theme_id=?""",
            (due, job["anime_slug"], job["theme_id"]))


def tick():
    """Process at most one artist refresh or one performance per iteration."""
    # Do not claim or penalize unrelated queued rows during a provider outage.
    if cooldown("AnimeThemes"):
        return False
    discover()
    for table, initial_only, job_ids in anime_artist_queue.claim_order():
        job = _claim(table, initial_only=initial_only, job_ids=job_ids)
        if not job:
            continue
        try:
            handler = refresh_artist if table == "anime_artist_refresh_jobs" else match_performance
            handler(job)
            job_result("anime-artists")
        except ProviderDeferred as exc:
            job_result("anime-artists", failed=True, retry_after=exc.retry_after)
            with db() as connection:
                connection.execute(f"UPDATE {table} SET due_at=?, lease_until=0 WHERE rowid=?",
                                   (time.time() + exc.retry_after, job["job_id"]))
        except Exception:
            logger.exception("Anime artist enrichment failed (%s, job %s)", table, job["job_id"])
            delay = min(REFRESH_INTERVAL, 300 * 2 ** min(job["failures"], 8))
            job_result("anime-artists", failed=True, retry_after=delay)
            with db() as connection:
                connection.execute(f"UPDATE {table} SET due_at=?, lease_until=0, failures=failures+1 "
                                   "WHERE rowid=?", (time.time() + delay, job["job_id"]))
        return True
    return False


def run():
    wake = anime_artist_links.enrichment_requested
    while True:
        wake.clear()
        try:
            worked = tick()
        except Exception:
            job_result("anime-artists", failed=True, retry_after=60)
            logger.exception("Could not poll anime artist enrichment jobs")
            worked = False
        wake.wait(5 if worked else 60)
