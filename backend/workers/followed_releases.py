"""Refresh each followed artist once for the household, across worker restarts."""

import calendar
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from threading import Event
from uuid import UUID, uuid4

import requests

if __package__ == "backend.workers":
    from .. import notifications
    from ..artist_follows import (
        ALERT_GRACE_DAYS,
        FEED_DAYS,
        RELEASE_TYPE_FILTER,
        RELEASE_TYPES,
    )
    from ..services import musicbrainz
    from ..storage import db
else:
    import notifications
    from artist_follows import (
        ALERT_GRACE_DAYS,
        FEED_DAYS,
        RELEASE_TYPE_FILTER,
        RELEASE_TYPES,
    )
    from services import musicbrainz
    from storage import db


logger = logging.getLogger(__name__)
wake_requested = Event()
CHECK_INTERVAL = 12 * 60 * 60
LEASE_SECONDS = 15 * 60
RETRY_INTERVAL = 15 * 60
POLL_INTERVAL = 30


def _claim(now):
    token = uuid4().hex
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        artist = connection.execute("""
            SELECT mbid FROM followed_artists_catalog
            WHERE next_check_at <= ? AND lease_until <= ?
            ORDER BY next_check_at, mbid LIMIT 1
        """, (now, now)).fetchone()
        if artist is None:
            return None
        connection.execute("""
            UPDATE followed_artists_catalog SET lease_token = ?, lease_until = ? WHERE mbid = ?
        """, (token, now + LEASE_SECONDS, artist["mbid"]))
        return artist["mbid"], token


def _renew(mbid, token):
    with db() as connection:
        return connection.execute("""
            UPDATE followed_artists_catalog SET lease_until = ? WHERE mbid = ? AND lease_token = ?
        """, (time.time() + LEASE_SECONDS, mbid, token)).rowcount


def _date_bounds(value):
    """Return the earliest/latest possible day without guessing a partial date."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value):
        return None
    try:
        parts = list(map(int, value.split("-")))
        year = parts[0]
        if len(parts) == 1:
            return date(year, 1, 1), date(year, 12, 31)
        month = parts[1]
        if len(parts) == 2:
            return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
        day = date(*parts)
        return day, day
    except ValueError:
        return None


def _snapshot_row(mbid, group, group_id, cutoff):
    kind = group.get("primary-type")
    if kind not in RELEASE_TYPES:
        return None
    title = group.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    original = group.get("first-release-date")
    bounds = _date_bounds(original)
    if bounds is None or bounds[0] < cutoff:
        return None
    credits = group.get("artist-credit") or []
    display_credit = "".join(
        str(credit.get("name") or (credit.get("artist") or {}).get("name") or "")
        + str(credit.get("joinphrase") or "")
        for credit in credits if isinstance(credit, dict)
    )
    return (mbid, group_id, title.strip(), kind, original, bounds[0].isoformat(), bounds[1].isoformat(), display_credit)


def _fetch_snapshot(mbid, token, today):
    cutoff = today - timedelta(days=FEED_DAYS - 1)
    rows = []
    seen = set()
    expected = None
    offset = 0
    while True:
        if offset and not _renew(mbid, token):
            return None
        page = musicbrainz.get(
            "/release-group", "artist-credits", artist=mbid, type=RELEASE_TYPE_FILTER, limit=100, offset=offset,
            priority="background", force_refresh=True, cache_response=False,
        )
        if not isinstance(page, dict):
            raise TypeError("Invalid release-group response")
        count = page.get("release-group-count")
        batch = page.get("release-groups")
        if type(count) is not int or count < 0 or not isinstance(batch, list):
            raise ValueError("Invalid release-group page")
        if expected is not None and expected != count:
            raise ValueError("Release-group collection changed during pagination")
        if page.get("release-group-offset", offset) != offset:
            raise ValueError("Unexpected release-group page offset")
        expected = count
        for group in batch:
            group_id = str(UUID(group["id"]))
            if group_id in seen:
                raise ValueError("Duplicate release group during pagination")
            seen.add(group_id)
            row = _snapshot_row(mbid, group, group_id, cutoff)
            if row:
                rows.append(row)
        offset += len(batch)
        if offset == expected:
            return rows
        if not batch or offset > expected:
            raise ValueError("Incomplete release-group collection")


def _commit_snapshot(mbid, token, rows, now):
    today = datetime.fromtimestamp(now, timezone.utc).date()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        artist = connection.execute("""
            SELECT name, last_checked_at, scanned_types FROM followed_artists_catalog WHERE mbid = ? AND lease_token = ?
        """, (mbid, token)).fetchone()
        if artist is None:
            return
        previous = dict(connection.execute("""
            SELECT release_mbid, available_date FROM followed_artist_releases WHERE artist_mbid = ?
        """, (mbid,)))
        connection.execute("DELETE FROM followed_artist_releases WHERE artist_mbid = ?", (mbid,))
        connection.executemany("""
            INSERT INTO followed_artist_releases (
                artist_mbid, release_mbid, title, release_type, release_date, earliest_date, available_date, artist_credit
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
        if artist["last_checked_at"] is not None:
            last_check = datetime.fromtimestamp(artist["last_checked_at"], timezone.utc).date().isoformat()
            prior_types = artist["scanned_types"].split("|")
            earliest_alert = (today - timedelta(days=ALERT_GRACE_DAYS - 1)).isoformat()
            recent = []
            for _, group_id, title, kind, original, earliest, available, credit in rows:
                if earliest != available or not earliest_alert <= original <= today.isoformat():
                    continue
                # Backfill existing singles quietly. A single released since the last check is new.
                if kind.lower() not in prior_types and original <= last_check:
                    continue
                prior_date = previous.get(group_id)
                if prior_date is None or prior_date > last_check:
                    recent.append({"id": group_id, "name": title, "date": original, "artist": credit})
            if recent:
                notifications.queue_followed_releases(connection, mbid, artist["name"], recent, now)
        connection.execute("""
            UPDATE followed_artists_catalog
            SET next_check_at = ?, last_checked_at = ?, scanned_types = ?, lease_until = 0, lease_token = NULL, failures = 0
            WHERE mbid = ?
        """, (now + CHECK_INTERVAL, now, RELEASE_TYPE_FILTER, mbid))


def _retry(mbid, token):
    with db() as connection:
        connection.execute("""
            UPDATE followed_artists_catalog SET
                next_check_at = ? + MIN(?, ? * (1 << MIN(failures, 6))),
                failures = failures + 1, lease_until = 0, lease_token = NULL
            WHERE mbid = ? AND lease_token = ?
        """, (time.time(), CHECK_INTERVAL, RETRY_INTERVAL, mbid, token))


def status():
    now = time.time()
    with db() as connection:
        row = connection.execute("""
            SELECT COUNT(*) AS artists, COUNT(CASE WHEN lease_until > ? THEN 1 END) AS active,
                   COUNT(CASE WHEN next_check_at <= ? AND lease_until <= ? THEN 1 END) AS queued,
                   COUNT(CASE WHEN failures > 0 THEN 1 END) AS retrying,
                   MAX(last_checked_at) AS lastCompletedAt,
                   MIN(MAX(next_check_at, lease_until)) AS nextExecutionAt
            FROM followed_artists_catalog
        """, (now, now, now)).fetchone()
    return {**dict(row), "running": bool(row["active"])}


def request_refresh():
    """Make idle artists due across all workers, preserving any active lease."""
    now = time.time()
    with db() as connection:
        queued = connection.execute("""
            UPDATE followed_artists_catalog SET next_check_at=0 WHERE lease_until <= ?
        """, (now,)).rowcount
    wake_requested.set()
    return queued


def refresh_one():
    """Claim and refresh a single due artist, retaining the last complete snapshot on errors."""
    now = time.time()
    job = _claim(now)
    if job is None:
        return False
    mbid, token = job
    try:
        today = datetime.fromtimestamp(now, timezone.utc).date()
        rows = _fetch_snapshot(mbid, token, today)
        if rows is not None:
            _commit_snapshot(mbid, token, rows, time.time())
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
        _retry(mbid, token)
        logger.warning("Could not refresh followed artist %s (%s)", mbid, type(exc).__name__)
    except Exception:
        _retry(mbid, token)
        logger.exception("Could not update release feed for artist %s", mbid)
    return True


def run():
    while True:
        wake_requested.clear()
        try:
            if refresh_one():
                continue
        except Exception:
            logger.exception("Could not poll followed artists")
        wake_requested.wait(POLL_INTERVAL)
