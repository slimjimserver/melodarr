"""Personal artist follows and the shared catalog behind the new-release feed."""

import time
from datetime import datetime, timedelta, timezone

from .search.identity import normalize_text
from .storage import _wake_recommendations, db

FEED_DAYS = 90
ALERT_GRACE_DAYS = 7
MAX_FOLLOWS = 500
RELEASE_TYPES = ("Album", "EP", "Single")
RELEASE_TYPE_FILTER = "|".join(RELEASE_TYPES).lower()


def migrate(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS followed_artists_catalog (
            mbid TEXT PRIMARY KEY, name TEXT NOT NULL, last_checked_at REAL,
            next_check_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
            lease_token TEXT, failures INTEGER NOT NULL DEFAULT 0,
            scanned_types TEXT NOT NULL DEFAULT ''
        )
    """)
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(followed_artists_catalog)")}
    if "scanned_types" not in columns:
        # Keep the last good feed visible while existing catalogs pick up singles.
        connection.execute("ALTER TABLE followed_artists_catalog ADD COLUMN scanned_types TEXT NOT NULL DEFAULT ''")
        connection.execute("""
            UPDATE followed_artists_catalog SET scanned_types='album|ep', next_check_at=0
            WHERE last_checked_at IS NOT NULL
        """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS followed_artists_due
        ON followed_artists_catalog(next_check_at, lease_until)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS artist_follows (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            artist_mbid TEXT NOT NULL REFERENCES followed_artists_catalog(mbid) ON DELETE CASCADE,
            followed_at REAL NOT NULL, PRIMARY KEY(user_id, artist_mbid)
        )
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS artist_followers ON artist_follows(artist_mbid, user_id)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS followed_artist_releases (
            artist_mbid TEXT NOT NULL REFERENCES followed_artists_catalog(mbid) ON DELETE CASCADE,
            release_mbid TEXT NOT NULL, title TEXT NOT NULL, release_type TEXT NOT NULL,
            release_date TEXT NOT NULL, earliest_date TEXT NOT NULL, available_date TEXT NOT NULL,
            artist_credit TEXT NOT NULL, PRIMARY KEY (artist_mbid, release_mbid)
        )
    """)
    # Also runs when deleting an account. A worker holding a lease cannot
    # resurrect the catalog if an artist loses their last follower mid-fetch.
    connection.execute("""
        CREATE TRIGGER IF NOT EXISTS remove_unfollowed_artist
        AFTER DELETE ON artist_follows
        WHEN NOT EXISTS (SELECT 1 FROM artist_follows WHERE artist_mbid = OLD.artist_mbid)
        BEGIN
            DELETE FROM followed_artists_catalog WHERE mbid = OLD.artist_mbid;
        END
    """)


def is_following(user_id, mbid):
    with db() as connection:
        return connection.execute(
            "SELECT 1 FROM artist_follows WHERE user_id = ? AND artist_mbid = ?",
            (user_id, mbid.casefold()),
        ).fetchone() is not None


def follow_artist(user_id, mbid, name):
    """Follow a validated artist without modifying the household library."""
    mbid = mbid.casefold()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "SELECT 1 FROM artist_follows WHERE user_id = ? AND artist_mbid = ?", (user_id, mbid),
        ).fetchone():
            return False
        count = connection.execute("SELECT COUNT(*) FROM artist_follows WHERE user_id = ?", (user_id,)).fetchone()[0]
        if count >= MAX_FOLLOWS:
            raise ValueError(f"You can follow up to {MAX_FOLLOWS} artists.")
        _insert_follow(connection, user_id, mbid, name, time.time(), automatic=False)
    from .workers.followed_releases import wake_requested
    wake_requested.set()
    _wake_recommendations()
    return True


def _insert_follow(connection, user_id, mbid, name, now, *, automatic):
    # Preserve an existing, potentially more authoritative catalog name when
    # the new follow is based on Plex metadata.
    conflict = "DO NOTHING" if automatic else "DO UPDATE SET name = excluded.name"
    connection.execute(
        "INSERT INTO followed_artists_catalog (mbid, name) VALUES (?, ?) "
        f"ON CONFLICT(mbid) {conflict}", (mbid, name),
    )
    connection.execute(
        "INSERT INTO artist_follows (user_id, artist_mbid, followed_at) VALUES (?, ?, ?)",
        (user_id, mbid, now),
    )


def follow_plex_artists(user_id, candidates, now):
    """Insert eligible auto-follows without undoing a concurrent manual unfollow."""
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        linked = connection.execute(
            "SELECT plex_auto_follow_days FROM users WHERE id = ? AND plex_id IS NOT NULL", (user_id,),
        ).fetchone()
        if not linked:
            return 0
        existing = {row[0] for row in connection.execute(
            "SELECT artist_mbid FROM artist_follows WHERE user_id = ?", (user_id,),
        )}
        excluded = {row[0] for row in connection.execute(
            "SELECT artist_mbid FROM artist_auto_follow_exclusions WHERE user_id = ?", (user_id,),
        )}
        added = 0
        for mbid, name, listening_days in candidates:
            if len(existing) >= MAX_FOLLOWS:
                break
            if listening_days < linked[0] or mbid in existing or mbid in excluded:
                continue
            _insert_follow(connection, user_id, mbid, name, now, automatic=True)
            existing.add(mbid)
            added += 1
    if added:
        from .workers.followed_releases import wake_requested
        wake_requested.set()
        _wake_recommendations()
    return added


def unfollow_artist(user_id, mbid):
    mbid = mbid.casefold()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "INSERT OR IGNORE INTO artist_auto_follow_exclusions (user_id, artist_mbid) "
            "SELECT id, ? FROM users WHERE id = ?", (mbid, user_id),
        )
        removed = bool(connection.execute(
            "DELETE FROM artist_follows WHERE user_id = ? AND artist_mbid = ?", (user_id, mbid),
        ).rowcount)
    if removed:
        _wake_recommendations()
    return removed


def recommendation_artists(user_id):
    """Snapshot every follow, independent of the paginated Following view."""
    with db() as connection:
        return dict(connection.execute("""
            SELECT a.mbid, a.name FROM artist_follows f
            JOIN followed_artists_catalog a ON a.mbid = f.artist_mbid
            WHERE f.user_id = ? ORDER BY a.mbid
        """, (user_id,)))


def _register_search(connection, query):
    # Match Discover's accent folding, but preserve artists named entirely
    # with punctuation, such as !!!. Wildcards are always treated as text.
    key = normalize_text(query)
    if key:
        def matches(value):
            return key in normalize_text(value)
    else:
        def matches(value):
            return query.casefold() in value.casefold()
    connection.create_function("follow_matches", 1, matches, deterministic=True)


def list_followed_artists(user_id, *, limit=24, offset=0, query=""):
    with db() as connection:
        connection.execute("BEGIN")
        source = """
            FROM artist_follows f JOIN followed_artists_catalog a ON a.mbid = f.artist_mbid
            WHERE f.user_id = ?
        """
        if query:
            _register_search(connection, query)
            source += " AND follow_matches(a.name)"
        total = connection.execute("SELECT COUNT(*) " + source, (user_id,)).fetchone()[0]
        rows = connection.execute("""
            SELECT a.mbid AS id, a.name, f.followed_at AS followedAt, a.last_checked_at AS lastCheckedAt,
                   CASE WHEN a.failures > 0 THEN 'retrying'
                        WHEN a.scanned_types <> ? THEN 'pending' ELSE 'ready' END AS status
        """ + source + """
            ORDER BY a.name COLLATE NOCASE, a.mbid LIMIT ? OFFSET ?
        """, (RELEASE_TYPE_FILTER, user_id, limit, offset))
        return {"items": [dict(row) for row in rows], "total": total}


_FEED_SOURCE = """
    FROM artist_follows f
    JOIN followed_artist_releases r ON r.artist_mbid = f.artist_mbid
    JOIN followed_artists_catalog a ON a.mbid = f.artist_mbid
    WHERE f.user_id = ?
"""


def _feed_window(user_id, upcoming=False):
    today = datetime.fromtimestamp(time.time(), timezone.utc).date()
    # A month or year without a known day is upcoming only while the
    # entire range is in the future. Never guess a release day.
    if upcoming:
        return _FEED_SOURCE + " AND r.earliest_date > ?", (user_id, today.isoformat())
    cutoff = today - timedelta(days=FEED_DAYS - 1)
    return (
        _FEED_SOURCE + " AND r.earliest_date >= ? AND r.available_date <= ?",
        (user_id, cutoff.isoformat(), today.isoformat()),
    )


def catalog_releases_on(dates):
    """Return public MusicBrainz credits and group IDs, independent of who follows whom."""
    if not dates:
        return []
    placeholders = ", ".join("?" for _ in dates)
    with db() as connection:
        return connection.execute(
            f"""SELECT DISTINCT release_mbid, title, artist_credit, release_date, release_type
                FROM followed_artist_releases WHERE release_date IN ({placeholders})""",
            tuple(dates),
        ).fetchall()


def feed_release_ids(user_id, mbids):
    """Restrict a status refresh to the listener's current feed without paging it."""
    if not mbids:
        return []
    source, params = _feed_window(user_id)
    placeholders = ", ".join("?" for _ in mbids)
    with db() as connection:
        rows = connection.execute(
            "SELECT DISTINCT r.release_mbid " + source
            + f" AND r.release_mbid IN ({placeholders})",
            (*params, *mbids),
        )
        return [row["release_mbid"] for row in rows]


def requested_release_ids(mbids):
    """Check for requests without returning household or automation identities."""
    ids = sorted({str(mbid).casefold() for mbid in mbids if mbid})
    if not ids:
        return set()
    requested = set()
    with db() as connection:
        # Large artist discographies also use this lookup. Each ID is bound
        # twice, so keep each query below SQLite's traditional 999-variable limit.
        for offset in range(0, len(ids), 400):
            batch = ids[offset:offset + 400]
            placeholders = ", ".join("?" for _ in batch)
            rows = connection.execute(
                f"""SELECT mbid FROM request_history
                    WHERE kind = 'release-group' AND mbid COLLATE NOCASE IN ({placeholders})
                    UNION SELECT mbid FROM automation_request_history
                    WHERE kind = 'release-group' AND mbid COLLATE NOCASE IN ({placeholders})""",
                (*batch, *batch),
            )
            requested.update(row["mbid"].casefold() for row in rows)
    return requested


def list_new_releases(user_id, *, limit=24, offset=0, upcoming=False, release_type="", query=""):
    """Read one chronological page from a consistent local snapshot."""
    source, params = _feed_window(user_id, upcoming)
    order = "date ASC" if upcoming else "date DESC"
    if release_type:
        source += " AND r.release_type = ?"
        params = (*params, release_type)
    with db() as connection:
        connection.execute("BEGIN")
        if query:
            _register_search(connection, query)
            source += " AND (follow_matches(a.name) OR follow_matches(r.artist_credit) OR follow_matches(r.title))"
        status = connection.execute("""
            SELECT COUNT(*) AS followedCount,
                   COUNT(CASE WHEN scanned_types <> ? AND failures = 0 THEN 1 END) AS pendingArtists,
                   COUNT(CASE WHEN failures > 0 THEN 1 END) AS retryingArtists
            FROM artist_follows f JOIN followed_artists_catalog a ON a.mbid = f.artist_mbid
            WHERE f.user_id = ?
        """, (RELEASE_TYPE_FILTER, user_id)).fetchone()
        total = connection.execute("SELECT COUNT(DISTINCT r.release_mbid) " + source, params).fetchone()[0]
        # A collaboration may belong to several followed discographies. Choose
        # one stable link to a followed artist and preserve the full credit.
        rows = connection.execute("""
            SELECT id, name, artistId, artist, type, date FROM (
                SELECT r.release_mbid AS id, r.title AS name, a.mbid AS artistId,
                       COALESCE(NULLIF(r.artist_credit, ''), a.name) AS artist,
                       r.release_type AS type, r.release_date AS date,
                       ROW_NUMBER() OVER (PARTITION BY r.release_mbid
                                          ORDER BY a.last_checked_at DESC, a.mbid) AS position
        """ + source + f"""
            ) WHERE position = 1 ORDER BY {order}, id LIMIT ? OFFSET ?
        """, (*params, limit, offset))
        return {**dict(status), "items": [dict(row) for row in rows], "total": total}
