"""Turn repeated, identified Plex listening into ordinary artist follows."""

from uuid import UUID

from .artist_follows import follow_plex_artists
from .services import musicbrainz, plex
from .storage import db

DAY = 86400
WINDOW_DAYS = 30
MIN_LISTENING_DAYS = 5
TOP_ARTISTS = 10


def _candidates(user_id, server_id, now, artists_by_key):
    with db() as connection:
        plays = connection.execute("""
            SELECT artist_rating_key, CAST(played_at / ? AS INTEGER) AS day,
                   COUNT(*) AS play_count, MAX(played_at) AS latest
            FROM plex_listens
            WHERE user_id = ? AND server_id = ? AND played_at BETWEEN ? AND ?
            GROUP BY artist_rating_key, day
            ORDER BY latest DESC, artist_rating_key
        """, (DAY, user_id, server_id, now - WINDOW_DAYS * DAY, now)).fetchall()

    artists = {}
    for play in plays:
        artist = artists_by_key.get(play["artist_rating_key"], {})
        name = str(artist.get("name") or "").strip()
        try:
            mbid = str(UUID(str(artist.get("musicbrainzId") or "")))
        except ValueError:
            continue
        if not name or musicbrainz.is_library_only_artist(mbid):
            continue
        # Different Plex library keys can represent the same artist. Count a
        # UTC day only once across all keys, keeping the latest artist name.
        entry = artists.setdefault(mbid, {"name": name, "days": set(), "plays": 0})
        entry["days"].add(play["day"])
        entry["plays"] += play["play_count"]

    ranked = sorted(
        (mbid for mbid, artist in artists.items() if len(artist["days"]) >= MIN_LISTENING_DAYS),
        key=lambda mbid: (-len(artists[mbid]["days"]), -artists[mbid]["plays"], mbid),
    )
    return [(mbid, artists[mbid]["name"]) for mbid in ranked[:TOP_ARTISTS]]


def sync_auto_follows(config, server_id, user_ids, now):
    """Reconsider the current top ten after each completed Plex history sync."""
    if not user_ids:
        return 0
    artists_by_key = plex.cached_library_index(config).get("artistsByRatingKey", {})
    if not artists_by_key:
        return 0
    added = 0
    for user_id in sorted(set(user_ids)):
        candidates = _candidates(user_id, server_id, now, artists_by_key)
        if candidates:
            added += follow_plex_artists(user_id, candidates, now)
    return added
