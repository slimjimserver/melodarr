"""Account-scoped recommendation caches."""

import json
import time

from .. import storage


def recommendation_users():
    """Return the user fields needed to assemble recommendation caches."""
    with storage.db() as connection:
        return connection.execute(
            "SELECT id, username, listenbrainz_username, lastfm_username, plex_id "
            "FROM users"
        ).fetchall()


def get_recommendation_cache(user_id):
    """Return one user's current recommendation payload and refresh time."""
    with storage.db() as connection:
        return connection.execute(
            "SELECT value, refreshed_at FROM recommendation_cache WHERE user_id = ?",
            (user_id,),
        ).fetchone()


def save_recommendation_cache(user_id, value):
    """Replace one user's assembled recommendation cache."""
    with storage.db() as connection:
        cursor = connection.execute(
            "INSERT OR REPLACE INTO recommendation_cache "
            "(user_id, value, refreshed_at) "
            "SELECT ?, ?, ? WHERE EXISTS "
            "(SELECT 1 FROM users WHERE id = ?)",
            (
                user_id,
                json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                time.time(),
                user_id,
            ),
        )
        return bool(cursor.rowcount)


def delete_recommendation_cache(user_id):
    """Invalidate one user's assembled cache after their recommendation inputs change."""
    with storage.db() as connection:
        connection.execute(
            "DELETE FROM recommendation_cache WHERE user_id = ?",
            (user_id,),
        )


def recommendation_cache_stats():
    """Summarize assembled per-user recommendation payloads."""
    with storage.db() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS entries, "
            "COALESCE(SUM(LENGTH(CAST(value AS BLOB))), 0) AS value_bytes, "
            "MIN(refreshed_at) AS oldest_refresh, MAX(refreshed_at) AS newest_refresh "
            "FROM recommendation_cache"
        ).fetchone()
    return dict(row)


def clear_recommendation_cache():
    """Invalidate assembled recommendations for every user."""
    with storage.db() as connection:
        cursor = connection.execute("DELETE FROM recommendation_cache")
        return cursor.rowcount
