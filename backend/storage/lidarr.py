"""Lidarr queue queries, progress, and retry scheduling."""

import time

from .. import storage


def pending_lidarr_search(mbid):
    with storage.db() as connection:
        return connection.execute(
            "SELECT * FROM pending_lidarr_searches WHERE mbid = ?", (mbid,)
        ).fetchone()


def pending_lidarr_search_mbids(mbids):
    """Return pending release groups in one bounded query for history pages."""
    normalized = {str(mbid).casefold() for mbid in mbids if mbid}
    if not normalized:
        return set()
    placeholders = ", ".join("?" for _ in normalized)
    with storage.db() as connection:
        rows = connection.execute(
            "SELECT mbid FROM pending_lidarr_searches "
            f"WHERE lower(mbid) IN ({placeholders})",
            tuple(normalized),
        ).fetchall()
    return {str(row["mbid"]).casefold() for row in rows}


def due_lidarr_searches(limit=20):
    with storage.db() as connection:
        return connection.execute(
            "SELECT * FROM pending_lidarr_searches WHERE next_attempt_at <= ? "
            "ORDER BY created_at LIMIT ?",
            (time.time(), limit),
        ).fetchall()


def set_lidarr_refresh_command(job_ids, command_id):
    """Attach one metadata-refresh command to an exact batch of jobs."""
    job_ids = list(job_ids)
    if not job_ids:
        return
    placeholders = ", ".join("?" for _ in job_ids)
    with storage.db() as connection:
        connection.execute(
            "UPDATE pending_lidarr_searches SET refresh_command_id = ?, "
            f"attempts = 0, last_error = NULL, next_attempt_at = ? "
            f"WHERE id IN ({placeholders})",
            (command_id, time.time(), *job_ids),
        )


def set_lidarr_search_command(job_id, command_id):
    with storage.db() as connection:
        connection.execute(
            "UPDATE pending_lidarr_searches SET search_command_id = ?, "
            "last_error = NULL, next_attempt_at = ? WHERE id = ?",
            (command_id, time.time(), job_id),
        )


def defer_lidarr_search(job_id, error, reset_refresh=False):
    """Retry transient Lidarr work with bounded exponential backoff."""
    with storage.db() as connection:
        row = connection.execute(
            "SELECT attempts, refresh_command_id "
            "FROM pending_lidarr_searches WHERE id = ?",
            (job_id,),
        ).fetchone()
        if not row:
            return
        attempts = row["attempts"] + 1
        delay = min(5 * (2 ** min(attempts - 1, 6)), 300)
        refresh_command_id = None if reset_refresh else row["refresh_command_id"]
        connection.execute(
            "UPDATE pending_lidarr_searches SET refresh_command_id = ?, attempts = ?, "
            "last_error = ?, next_attempt_at = ? WHERE id = ?",
            (refresh_command_id, attempts, str(error)[:500], time.time() + delay, job_id),
        )


def schedule_lidarr_search_poll(job_id, delay=2):
    with storage.db() as connection:
        connection.execute(
            "UPDATE pending_lidarr_searches SET next_attempt_at = ? WHERE id = ?",
            (time.time() + delay, job_id),
        )


def complete_lidarr_search(job_id):
    with storage.db() as connection:
        connection.execute("DELETE FROM pending_lidarr_searches WHERE id = ?", (job_id,))


def pending_lidarr_search_stats():
    """Summarize durable Lidarr follow-up work for the admin jobs page."""
    with storage.db() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS queued, MIN(next_attempt_at) AS next_attempt, "
            "COALESCE(SUM(CASE WHEN last_error IS NOT NULL THEN 1 ELSE 0 END), 0) "
            "AS retrying FROM pending_lidarr_searches"
        ).fetchone()
    return dict(row)


def retrying_lidarr_searches():
    """Return a bounded, consistent snapshot of the queue errors for admins."""
    with storage.db() as connection:
        connection.execute("BEGIN")
        total = connection.execute(
            "SELECT COUNT(*) FROM pending_lidarr_searches WHERE last_error IS NOT NULL"
        ).fetchone()[0]
        rows = connection.execute(
            "SELECT id, name, refresh_command_id, search_command_id, attempts, "
            "last_error, next_attempt_at FROM pending_lidarr_searches "
            "WHERE last_error IS NOT NULL ORDER BY next_attempt_at, id LIMIT 100"
        ).fetchall()
    return rows, total


def remove_retrying_lidarr_search(job_id):
    """Remove one stalled job while it is in backoff, not during a worker pass."""
    with storage.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        deleted = connection.execute(
            "DELETE FROM pending_lidarr_searches WHERE id = ? AND last_error IS NOT NULL "
            "AND search_command_id IS NULL AND next_attempt_at > ?",
            (job_id, time.time()),
        ).rowcount
        if deleted:
            return "removed"
        exists = connection.execute(
            "SELECT 1 FROM pending_lidarr_searches WHERE id = ?", (job_id,),
        ).fetchone()
        return "busy" if exists else "gone"
