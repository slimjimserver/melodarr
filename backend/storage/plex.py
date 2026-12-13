"""Import, query, and prune Plex listening history."""

from .. import storage


def insert_plex_listens(listens):
    """Insert normalized Plex play events, ignoring previously imported history."""
    values = [
        (
            listen["server_id"],
            listen["history_key"],
            listen["user_id"],
            listen["artist_rating_key"],
            listen.get("album_rating_key"),
            listen["played_at"],
            listen["user_id"],
        )
        for listen in listens
    ]
    if not values:
        return 0
    with storage.db() as connection:
        cursor = connection.executemany(
            "INSERT OR IGNORE INTO plex_listens "
            "(server_id, history_key, user_id, artist_rating_key, "
            "album_rating_key, played_at) "
            "SELECT ?, ?, ?, ?, ?, ? WHERE EXISTS "
            "(SELECT 1 FROM users WHERE id = ?)",
            values,
        )
        return cursor.rowcount


def get_plex_listens(user_id, since, *, server_id=None):
    """Return one user's resolvable Plex play keys within a rolling window."""
    query = (
        "SELECT server_id, history_key, user_id, artist_rating_key, "
        "album_rating_key, played_at FROM plex_listens "
        "WHERE user_id = ? AND played_at >= ?"
    )
    parameters = [user_id, since]
    if server_id is not None:
        query += " AND server_id = ?"
        parameters.append(server_id)
    query += " ORDER BY played_at DESC, id DESC"
    with storage.db() as connection:
        return connection.execute(query, parameters).fetchall()


def prune_plex_listens(before):
    """Delete Plex play events older than the rolling retention cutoff."""
    with storage.db() as connection:
        cursor = connection.execute(
            "DELETE FROM plex_listens WHERE played_at < ?",
            (before,),
        )
        return cursor.rowcount


def plex_listen_stats(*, user_id=None, server_id=None):
    """Summarize stored Plex play events for jobs and diagnostics."""
    conditions = []
    parameters = []
    if user_id is not None:
        conditions.append("user_id = ?")
        parameters.append(user_id)
    if server_id is not None:
        conditions.append("server_id = ?")
        parameters.append(server_id)
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    with storage.db() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS count, COUNT(DISTINCT user_id) AS users, "
            "MIN(played_at) AS oldest_played_at, "
            "MAX(played_at) AS newest_played_at "
            f"FROM plex_listens{where}",
            parameters,
        ).fetchone()
    return dict(row)
