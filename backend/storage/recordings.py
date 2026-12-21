"""Immutable recording acquisition targets and their requesters."""

import time

from .. import storage


def recording_acquisition(recording_mbid):
    """Read the immutable acquisition target with one primary-key lookup."""
    with storage.db() as connection:
        row = connection.execute(
            "SELECT * FROM recording_acquisitions WHERE recording_mbid = ?",
            (recording_mbid,),
        ).fetchone()
    return dict(row) if row else None


def recording_acquisitions(recording_mbids):
    """Batch immutable targets and pending jobs through their MBID indexes.

    One SELECT/connection for a search page; chunk larger callers to stay below
    SQLite's bind limit. Pending error text is internal and must not be exposed.
    """
    identities = list(dict.fromkeys(recording_mbids))
    if not identities:
        return {}
    result = {}
    with storage.db() as connection:
        for offset in range(0, len(identities), 500):
            batch = identities[offset:offset + 500]
            placeholders = ", ".join("?" for _ in batch)
            rows = connection.execute(
                "SELECT intent.*, pending.mbid AS pending_mbid, "
                "pending.last_error AS pending_last_error "
                "FROM recording_acquisitions intent "
                "LEFT JOIN pending_lidarr_searches pending "
                "ON pending.mbid = intent.release_group_mbid "
                f"WHERE intent.recording_mbid IN ({placeholders})", batch,
            ).fetchall()
            result.update((row["recording_mbid"], dict(row)) for row in rows)
    return result


def save_recording_acquisition(recording_mbid, target, recording_title, user_id):
    """Persist accepted work and its initial requester in one short transaction.

    The caller holds the recording initiation lock. Conflict handling also
    protects the chosen target from replacement by future callers.
    """
    now = time.time()
    with storage.db() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO recording_acquisitions "
            "(recording_mbid, release_group_mbid, recording_title, target_title, "
            "artist_name, primary_type, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (recording_mbid, target["releaseGroupMbid"], recording_title,
             target.get("title") or "", target.get("artistName") or "",
             target.get("primaryType"), now, now),
        )
        _add_recording_requester(connection, recording_mbid, user_id, now)


def _add_recording_requester(connection, recording_mbid, user_id, now):
    inserted = connection.execute(
        "INSERT OR IGNORE INTO recording_acquisition_requesters "
        "(recording_mbid, user_id, requested_at, source) VALUES (?, ?, ?, ?)",
        (recording_mbid, user_id, now, "automation" if user_id is None else "user"),
    ).rowcount
    if inserted:
        connection.execute(
            "UPDATE recording_acquisitions SET updated_at = ? WHERE recording_mbid = ?",
            (now, recording_mbid),
        )
    # Keep a shared pending job associated with every interested user even if
    # its first requester deletes their account. This does not create work,
    # history rows, or duplicate notifications on repeated recording requests.
    connection.execute(
        "INSERT OR IGNORE INTO pending_lidarr_search_requesters (job_id, user_id, source) "
        "SELECT id, ?, ? FROM pending_lidarr_searches WHERE mbid = "
        "(SELECT release_group_mbid FROM recording_acquisitions WHERE recording_mbid = ?)",
        (user_id, "automation" if user_id is None else "user", recording_mbid),
    )


def add_recording_acquisition_requester(recording_mbid, user_id):
    with storage.db() as connection:
        _add_recording_requester(connection, recording_mbid, user_id, time.time())
