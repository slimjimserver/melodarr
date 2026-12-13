"""Baseline for fresh installs and all pre-versioned Melodarr databases."""

from . import accounts, anime, notifications, requests


def upgrade(connection):
    # These feature modules also import the storage API.
    from .... import artist_follows, request_history_search, room_storage

    accounts.create_accounts(connection)
    room_storage.migrate(connection)
    artist_follows.migrate(connection)
    accounts.create_recommendations(connection)
    notifications.migrate(connection)
    anime.create_jobs(connection)
    anime.create_mappings(connection)
    requests.create_history(connection)
    requests.create_acquisitions(connection)
    _delete_legacy_orphans(connection)
    if request_history_search.initialize(connection):
        request_history_search.backfill(connection)
    accounts.move_settings_to_json(connection)


def _delete_legacy_orphans(connection):
    """Remove rows written before every connection enforced foreign keys."""
    for table, column in (
        ("plex_auth_flows", "user_id"),
        ("request_history", "user_id"),
        ("recommendation_cache", "user_id"),
        ("plex_listens", "user_id"),
        ("account_invitations", "created_by"),
    ):
        connection.execute(
            f"DELETE FROM {table} WHERE {column} IS NOT NULL "
            f"AND NOT EXISTS (SELECT 1 FROM users WHERE id = {table}.{column})"
        )
    connection.execute(
        "DELETE FROM pending_lidarr_search_requesters "
        "WHERE (user_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM users "
        "WHERE users.id = pending_lidarr_search_requesters.user_id)) "
        "OR NOT EXISTS (SELECT 1 FROM pending_lidarr_searches "
        "WHERE pending_lidarr_searches.id = "
        "pending_lidarr_search_requesters.job_id)"
    )
    connection.execute(
        "DELETE FROM pending_lidarr_searches "
        "WHERE NOT EXISTS (SELECT 1 FROM pending_lidarr_search_requesters "
        "WHERE pending_lidarr_search_requesters.job_id = "
        "pending_lidarr_searches.id)"
    )
    violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            "The Melodarr database contains unresolved foreign-key violations."
        )
