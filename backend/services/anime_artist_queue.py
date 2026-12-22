"""Queue visibility for the artist page, worker and local admin diagnostics."""

import json
import time
from threading import Lock

# The open Anime section polls every five seconds. Keep this preference short
# lived and separate from durable due dates, retries and song leases.
_watch_lock = Lock()
_watching = {}


def watch(mbid, refreshes, themes):
    now = time.monotonic()
    with _watch_lock:
        first = mbid not in _watching or _watching[mbid][0] <= now
        _watching[mbid] = (now + 20, tuple(refreshes), tuple(themes))
        return first


def claim_order():
    """Use the same priority rules to pick the next job and list queued artists."""
    now = time.monotonic()
    refreshes, themes = set(), set()
    with _watch_lock:
        for mbid, (expires, artist_ids, theme_ids) in list(_watching.items()):
            if expires <= now:
                del _watching[mbid]
            else:
                refreshes.update(artist_ids)
                themes.update(theme_ids)
    if refreshes:
        yield "anime_artist_refresh_jobs", False, refreshes
    if themes:
        yield "anime_performance_jobs", False, themes
    # A steady backlog of periodic checks must not block a first artist link.
    yield "anime_artist_refresh_jobs", True, None
    yield "anime_performance_jobs", False, None
    yield "anime_artist_refresh_jobs", False, None


def progress(refreshes, themes, now):
    """Summarize due work and failed jobs in backoff, excluding routine future checks."""
    jobs = [*refreshes.values(), *themes.values()]
    if not jobs:
        return None
    if any(row["lease_until"] > now for row in themes.values()):
        state = "matching"
    elif any(row["lease_until"] > now for row in refreshes.values()):
        state = "refreshing"
    elif any(row["due_at"] <= now for row in jobs):
        state = "queued"
    else:
        state = "retrying"
    result = {"state": state, "pendingThemes": sum(row["due_at"] <= now for row in themes.values())}
    retries = [row["due_at"] for row in jobs if row["due_at"] > now]
    if retries:
        result["retryAt"] = min(retries)
    return result


def status(connection):
    """Group actual queue items by saved artist credit, including shared performances."""
    now = time.time()
    performances = {
        (row["anime_slug"], row["theme_id"], row["song_id"]): row
        for row in connection.execute("""
            SELECT rowid AS job_id, * FROM anime_performance_jobs WHERE due_at<=? OR failures>0
        """, (now,))
    }
    refreshes = {}
    artists = {}
    # Before the first refresh, the name is only available from the verified link.
    for row in connection.execute("""
        SELECT artist_id, artist_mbid, slug, snapshot, due_at, lease_until, failures,
            CASE WHEN snapshot IS NULL THEN (
                SELECT artist_name FROM anime_artist_links
                WHERE animethemes_artist_id=j.artist_id AND artist_mbid=j.artist_mbid AND verified=1
                LIMIT 1
            ) END AS credit
        FROM anime_artist_refresh_jobs j WHERE due_at<=? OR failures>0 OR ?
    """, (now, bool(performances))):
        try:
            detail = json.loads(row["snapshot"] or "{}")
        except json.JSONDecodeError:
            # A damaged snapshot must not hide the remaining maintenance jobs.
            detail = {}
        themes = {}
        for anime in detail.get("anime") or []:
            for item in anime.get("performances") or []:
                job = performances.get((anime["slug"], item["themeId"], item.get("songId")))
                if job:
                    themes[job["job_id"]] = job
        due = row["due_at"] <= now or row["failures"]
        if not due and not themes:
            continue
        name = detail.get("name") or row["credit"] or row["slug"]
        _, artist_jobs, theme_jobs = artists.setdefault(row["artist_mbid"], (name, {}, {}))
        if due:
            refreshes[row["artist_id"]] = row
            artist_jobs[row["artist_id"]] = row
        theme_jobs.update(themes)

    stages = list(claim_order())

    def order(table, job_id, job):
        if job["lease_until"] > now:
            return (0, 0, job_id)
        if job["due_at"] <= now:
            for rank, (source, initial_only, ids) in enumerate(stages, start=1):
                if source != table or (initial_only and job["due_at"] > 0):
                    continue
                if ids is None or job_id in ids:
                    return (rank, job["due_at"], job_id)
        return (len(stages) + 1, job["due_at"], job_id)

    def position(mbid):
        _, updates, themes = artists[mbid]
        return min(
            [order("anime_artist_refresh_jobs", key, row) for key, row in updates.items()]
            + [order("anime_performance_jobs", key, row) for key, row in themes.items()]
        )

    queue = []
    for mbid in sorted(artists, key=position):
        name, updates, themes = artists[mbid]
        queue.append({"mbid": mbid, "name": name, **progress(updates, themes, now)})
    # Count shared themes once globally even when several artists appear above.
    jobs = [*refreshes.values(), *performances.values()]
    retries = [row["due_at"] for row in jobs if row["due_at"] > now]
    return {
        "artists": queue,
        "running": any(row["lease_until"] > now for row in jobs),
        "queued": sum(row["due_at"] <= now and row["lease_until"] <= now for row in jobs),
        "retrying": len(retries),
        "retryAt": min(retries, default=None),
    }
