"""Private request history and atomic registration of shared album jobs."""

import time

from .. import storage


def get_request_history(user_id, limit=100, offset=0, query="", *, status="all", availability=None):
    """Return the most recent private request-history rows for one user."""
    with storage.db() as connection:
        search, parameters = _request_history_filter(connection, query, status, availability)
        return connection.execute(
            "SELECT id, kind, mbid, name, artist_name, release_type, release_date, "
            "anime_slug, anime_name, theme_id, theme_label, song_id, song_title, "
            "created_at FROM request_history "
            "WHERE user_id = ?" + search + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (user_id, *parameters, limit, offset),
        ).fetchall()


def requested_album_ids(user_id):
    """Read only release-group IDs for Discover's duplicate-request filter."""
    with storage.db() as connection:
        return {row["mbid"].casefold() for row in connection.execute(
            "SELECT mbid FROM request_history WHERE user_id = ? AND kind = 'release-group'", (user_id,)
        )}


def latest_release_group_request_id(user_id, mbid):
    """Find the newest exact album request belonging to this listener."""
    with storage.db() as connection:
        row = connection.execute(
            "SELECT id FROM request_history WHERE user_id = ? "
            "AND kind = 'release-group' AND mbid = ? COLLATE NOCASE "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (user_id, mbid),
        ).fetchone()
        return row["id"] if row else None


def count_request_history(user_id, query="", *, status="all", availability=None):
    """Return the number of private request-history rows for one user."""
    with storage.db() as connection:
        search, parameters = _request_history_filter(connection, query, status, availability)
        return connection.execute(
            "SELECT COUNT(*) AS total FROM request_history WHERE user_id = ?" + search,
            (user_id, *parameters),
        ).fetchone()["total"]


def count_request_history_groups(user_id, query="", *, status="all", availability=None):
    """Count both categories across all matching history, before pagination."""
    with storage.db() as connection:
        search, parameters = _request_history_filter(connection, query, status, availability)
        counts = {"artist": 0, "release-group": 0}
        for row in connection.execute(
            "SELECT kind, COUNT(*) AS total FROM request_history WHERE user_id = ?"
            + search + " GROUP BY kind", (user_id, *parameters),
        ):
            counts[row["kind"]] = row["total"]
        return counts


def _request_history_filter(connection, query, status, availability):
    """Combine local search with a fixed availability snapshot before pagination."""
    if status not in {"all", "requested", "available"}:
        raise ValueError("Status must be all, requested, or available.")
    search, parameters = _request_search_module().predicate(connection, query)
    if status != "all":
        if availability is None:
            raise ValueError("Status filtering requires a local availability snapshot.")
        connection.create_function("request_history_available", 2, availability, deterministic=True)
        search += " AND request_history_available(kind, mbid) = ?"
        parameters += (int(status == "available"),)
    return search, parameters


def _request_search_module():
    # The search index imports storage, so resolve it only when needed.
    from .. import request_history_search

    return request_history_search


def delete_request_history(actor, history_ids, automation_ids=()):
    """Remove exactly the selected history events, leaving shared acquisition jobs alone."""
    admin = actor["role"] == "admin"
    if not admin and (automation_ids or len(history_ids) != 1):
        return False

    with storage.db() as connection:
        # Check the entire selection under the same write lock as the delete.
        # A stale list must not result in a partially applied bulk action.
        connection.execute("BEGIN IMMEDIATE")
        owners = set()
        if history_ids:
            placeholders = ",".join("?" for _ in history_ids)
            predicate = f"id IN ({placeholders})"
            parameters = tuple(history_ids)
            if not admin:
                predicate += " AND user_id = ?"
                parameters += (actor["id"],)
            rows = connection.execute(
                f"SELECT user_id FROM request_history WHERE {predicate}", parameters,
            ).fetchall()
            if len(rows) != len(history_ids):
                return False
            owners = {row["user_id"] for row in rows}
        if automation_ids:
            slots = ",".join("?" for _ in automation_ids)
            count = connection.execute(
                f"SELECT COUNT(*) FROM automation_request_history WHERE id IN ({slots})", automation_ids,
            ).fetchone()[0]
            if count != len(automation_ids):
                return False
            connection.execute(f"DELETE FROM automation_request_history WHERE id IN ({slots})", automation_ids)
        if history_ids:
            connection.execute(f"DELETE FROM request_history WHERE {predicate}", parameters)
            affected = [(owner,) for owner in owners]
            connection.executemany("DELETE FROM recommendation_cache WHERE user_id=?", affected)
    if owners:
        storage._wake_recommendations()
    return True


def record_request(
    user_id,
    kind,
    mbid,
    name,
    *,
    artist_name="",
    release_type="",
    release_date="",
    anime_slug="",
    anime_name="",
    theme_id=None,
    theme_label="",
    song_id=None,
    song_title="",
    search_metadata=(),
):
    """Record private user history or an explicit automation audit event."""
    with storage.db() as connection:
        if user_id is None:
            _record_automation_request(connection, kind, mbid, name, artist_name, release_type, release_date)
            connection.execute(
                "INSERT OR IGNORE INTO pending_lidarr_search_requesters (job_id, user_id, source) "
                "SELECT id, NULL, 'automation' FROM pending_lidarr_searches WHERE mbid = ?", (mbid,),
            )
            return
        history_cursor = connection.execute(
            "INSERT INTO request_history "
            "(user_id, kind, mbid, name, artist_name, release_type, "
            "release_date, anime_slug, anime_name, theme_id, theme_label, "
            "song_id, song_title, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                kind,
                mbid,
                name,
                artist_name or None,
                release_type or None,
                release_date or None,
                anime_slug or None,
                anime_name or None,
                theme_id,
                theme_label or None,
                song_id,
                song_title or None,
                time.time(),
            ),
        )
        _request_search_module().capture(connection, history_cursor.lastrowid, metadata=search_metadata)
        if kind == "release-group":
            connection.execute(
                "INSERT OR IGNORE INTO pending_lidarr_search_requesters "
                "(job_id, user_id) "
                "SELECT id, ? FROM pending_lidarr_searches WHERE mbid = ?",
                (user_id, mbid),
            )

    storage._wake_recommendations()


def _record_automation_request(connection, kind, mbid, name, artist_name, release_type, release_date):
    """Machine audit is durable and never belongs to a user's private history."""
    connection.execute(
        "INSERT OR IGNORE INTO automation_request_history "
        "(source, user_id, kind, mbid, name, artist_name, release_type, release_date, created_at) "
        "VALUES ('automation', NULL, ?, ?, ?, ?, ?, ?, ?)",
        (kind, mbid, name, artist_name or None, release_type or None, release_date or None, time.time()),
    )


def enqueue_lidarr_search(
    user_id,
    mbid,
    album_id,
    artist_id,
    name,
    *,
    artist_name="",
    release_type="",
    release_date="",
    anime_slug="",
    anime_name="",
    theme_id=None,
    theme_label="",
    song_id=None,
    song_title="",
    search_metadata=(),
):
    """Persist a refresh-then-search job and its user-visible request atomically."""
    now = time.time()
    with storage.db() as connection:
        cursor = connection.execute(
            "INSERT OR IGNORE INTO pending_lidarr_searches "
            "(mbid, album_id, artist_id, name, refresh_type, "
            "next_attempt_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            # Briefly hold new jobs so the request transaction is committed
            # before the background worker begins processing them.
            (mbid, album_id, artist_id, name, "album", now + 1, now),
        )
        job_id = connection.execute(
            "SELECT id FROM pending_lidarr_searches WHERE mbid = ?",
            (mbid,),
        ).fetchone()["id"]
        connection.execute(
            "INSERT OR IGNORE INTO pending_lidarr_search_requesters "
            "(job_id, user_id, source) VALUES (?, ?, ?)",
            (job_id, user_id, "automation" if user_id is None else "user"),
        )
        if user_id is None:
            _record_automation_request(connection, "release-group", mbid, name, artist_name, release_type, release_date)
            return bool(cursor.rowcount)
        # The queue is shared across users by release-group MBID, while
        # request history is private per user. Even when another request
        # already created the shared job, retain this user's action.
        history_cursor = connection.execute(
            "INSERT INTO request_history "
            "(user_id, kind, mbid, name, artist_name, release_type, "
            "release_date, anime_slug, anime_name, theme_id, theme_label, "
            "song_id, song_title, created_at) "
            "VALUES (?, 'release-group', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                mbid,
                name,
                artist_name or None,
                release_type or None,
                release_date or None,
                anime_slug or None,
                anime_name or None,
                theme_id,
                theme_label or None,
                song_id,
                song_title or None,
                now,
            ),
        )
        _request_search_module().capture(connection, history_cursor.lastrowid, metadata=search_metadata)
        inserted = bool(cursor.rowcount)
    storage._wake_recommendations()
    return inserted
