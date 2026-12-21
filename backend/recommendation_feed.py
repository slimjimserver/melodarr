"""Follow-based Discover rows. Provider work runs only in the refresh worker."""

import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from itertools import islice

import requests

from . import artist_follows
from .media_urls import release_group_cover_art
from .services import artist_discovery, charts, lidarr, musicbrainz, plex
from .storage import (
    get_recommendation_cache,
    get_service,
    pending_lidarr_search_mbids,
    requested_album_ids,
    save_recommendation_cache,
)
from .workers import similar_artists

logger = logging.getLogger(__name__)
DAY = 86400
FEED_VERSION = 8
ROW_SIZE = 12
POOL_SIZE = ROW_SIZE * 3
SIMILAR_LIMIT = 3
# Keep the existing layout keys so saved visibility settings continue to work.
ROWS = {
    "requests": ("Similar to artists you follow", "Albums from the three closest matches for each artist you follow."),
    "discovery": ("Try something new", "Albums from similar artists who aren’t in Lidarr yet."),
}
LOOKUP_ERRORS = (requests.RequestException, ValueError, sqlite3.Error)


def _similar_picks(artist_id, in_lidarr):
    """Select independently. A tracked artist consumes only an overall slot."""
    _, candidates = artist_discovery.similar_artists(artist_id, priority="background")
    seen = {artist_id}
    overall, new = [], []
    for candidate in candidates:
        artist = candidate if candidate["id"] else similar_artists.resolve(candidate)
        mbid = artist["id"]
        if not mbid or mbid in seen or musicbrainz.is_library_only_artist(mbid):
            continue
        seen.add(mbid)
        if len(overall) < SIMILAR_LIMIT:
            overall.append(artist)
        if mbid not in in_lidarr:
            new.append(artist)
            if len(new) == SIMILAR_LIMIT:
                break
    return overall, new


def _discography(artist_id):
    """Browse albums even for artists nobody has opened or added to Lidarr."""
    albums, seen = [], set()
    while True:
        offset = len(seen)
        page = musicbrainz.get(
            "/release-group", "", type="album", artist=artist_id, limit=100, offset=offset,
            priority="background", cache_ttl=DAY,
        )
        if not isinstance(page, dict) or "release-groups" not in page:
            raise ValueError("Invalid artist album response")
        batch = page["release-groups"]
        if not isinstance(batch, list) or page.get("release-group-offset", offset) != offset:
            raise ValueError("Invalid artist album page")
        for group in batch:
            mbid = group.get("id") if isinstance(group, dict) else None
            if not isinstance(mbid, str) or not mbid or mbid in seen:
                raise ValueError("Invalid or repeated release group")
            seen.add(mbid)
            if group.get("primary-type") == "Album" and group.get("title"):
                albums.append({
                    "release_group_mbid": mbid, "title": group["title"],
                    "first_release_date": group.get("first-release-date") or "",
                    "secondary": group.get("secondary-types") or [],
                })
        count = page.get("release-group-count", len(seen))
        if type(count) is not int or count < len(seen):
            raise ValueError("Invalid release-group count")
        if len(seen) == count:
            return albums
        if not batch:
            raise ValueError("Incomplete artist album page")


def _artist_albums(artist_id, name, today):
    albums = _discography(artist_id)
    try:
        counts = artist_discovery.album_fan_counts(artist_id, albums)
        failed = False
    except LOOKUP_ERRORS as exc:
        logger.warning("Deezer album popularity unavailable (%s)", type(exc).__name__)
        counts, failed = {}, True

    result = []
    for album in albums:
        date = album["first_release_date"]
        if not date or date > today or {"Compilation", "Live", "Remix", "DJ-mix"}.intersection(album["secondary"]):
            continue
        mbid = album["release_group_mbid"]
        result.append({
            "kind": "release-group", "id": mbid, "name": album["title"], "type": "Album",
            "date": date, "artistId": artist_id, "artist": name,
            "fans": counts.get(mbid, 0), "coverArt": release_group_cover_art(mbid),
        })
    return result, failed


def _take_round(items, used):
    """Pick the highest-ranked remaining album from each artist."""
    artists = set()
    for item in items:
        artist = item.get("artistId") or item["artist"].casefold()
        if item["id"] in used or artist in artists:
            continue
        artists.add(artist)
        used.add(item["id"])
        yield item


def _order(item):
    # The release ID keeps exact ties stable across catalog fetches.
    return item.get("fans", 0), item.get("date", ""), item["id"]


def select_sections(items, *, size=ROW_SIZE):
    """Take one album per artist per round, most Deezer fans first."""
    pools = {lane: [] for lane in ROWS}
    for item in sorted(items, key=_order, reverse=True):
        if item.get("lane") in pools:
            pools[item["lane"]].append(item)
    picks = {lane: [] for lane in ROWS}
    used = set()
    # Alternate passes because both rows may share the same three artists.
    for _ in range(size):
        count = len(used)
        for lane, pool in pools.items():
            remaining = size - len(picks[lane])
            picks[lane].extend(islice(_take_round(pool, used), remaining))
        if len(used) == count:
            break
    return [{"id": lane, "title": title, "description": description, "items": picks[lane]}
            for lane, (title, description) in ROWS.items() if picks[lane]]


def _candidate_pool(catalogs, closest, discoveries, follows):
    pools = {lane: [] for lane in ROWS}
    for mbid, albums in catalogs.items():
        if mbid in closest:
            _, source_id = closest[mbid]
            pools["requests"].extend(
                {**album, "lane": "requests", "similarTo": follows[source_id]} for album in albums
            )
        if mbid in discoveries:
            pools["discovery"].extend({**album, "lane": "discovery"} for album in albums)

    # Keep alternates for read-time changes. An album can still qualify for
    # both related rows until the final availability and deduplication pass.
    candidates = []
    for items in pools.values():
        for section in select_sections(items, size=POOL_SIZE):
            candidates.extend(section["items"])
    return candidates


def matches_follows(payload, follows):
    return payload.get("feedVersion") == FEED_VERSION and payload.get("followedIds") == list(follows)


def personal_snapshot(user_id):
    row = get_recommendation_cache(user_id)
    payload = json.loads(row["value"]) if row else {}
    # A follow can change while a slow worker is still building the old list.
    # Never serve a previous generation or a different set of follows.
    follows = artist_follows.recommendation_artists(user_id)
    current = matches_follows(payload, follows)
    if not current:
        payload = {"feedVersion": FEED_VERSION, "candidates": []}
    pending = not current or payload.get("catalogStatus") == "building"
    return {**payload, "pending": pending, "refreshedAt": row["refreshed_at"] if row else 0}


def build_personal_feed(user, *, shared_exclusions):
    """Use follows to find similar artists and load each match's catalog once."""
    user_id = user["id"]
    follows = artist_follows.recommendation_artists(user_id)
    base = {"feedVersion": FEED_VERSION, "followedIds": list(follows)}
    if not follows:
        return {**base, "catalogStatus": "ok", "candidates": []}

    in_lidarr = {key.casefold() for key in lidarr.cached_artist_availability()}
    in_lidarr.update(shared_exclusions.get("lidarr_artist_ids", ()))
    excluded_ids = {key.casefold() for key in shared_exclusions["album_ids"]}
    excluded_ids.update(requested_album_ids(user_id))
    excluded_names = {(a.casefold(), b.casefold()) for a, b in shared_exclusions["album_names"]}
    today = datetime.now(timezone.utc).date().isoformat()
    catalogs, closest, discoveries = {}, {}, set()
    failed = False
    preview_due = time.monotonic() + 15

    def load_catalog(mbid, name):
        nonlocal failed
        if mbid in catalogs:
            return
        catalogs[mbid] = []
        try:
            albums, partial = _artist_albums(mbid, follows.get(mbid, name), today)
            failed |= partial
        except LOOKUP_ERRORS as exc:
            logger.warning("Artist album lookup failed (%s)", type(exc).__name__)
            failed = True
            return
        catalogs[mbid] = [
            album for album in albums if album["id"].casefold() not in excluded_ids
            and (album["artist"].casefold(), album["name"].casefold()) not in excluded_names
        ]

    for position, artist_id in enumerate(follows, 1):
        try:
            overall, new = _similar_picks(artist_id, in_lidarr)
        except LOOKUP_ERRORS as exc:
            logger.warning("Similar artist lookup failed (%s)", type(exc).__name__)
            failed = True
            overall, new = [], []
        for rank, match in enumerate(overall):
            mbid = match["id"]
            if mbid not in closest or rank < closest[mbid][0]:
                closest[mbid] = (rank, artist_id)
            load_catalog(mbid, match["name"])
        for match in new:
            discoveries.add(match["id"])
            load_catalog(match["id"], match["name"])

        # On a cold install the paced catalog requests for hundreds of follows
        # can take a long time. Publish one usable preview, never replacing a
        # complete feed for the same follows while a scheduled refresh runs.
        if position < len(follows) and preview_due and time.monotonic() >= preview_due and any(catalogs.values()):
            preview_due = None
            cached = get_recommendation_cache(user_id)
            if not cached or not matches_follows(json.loads(cached["value"]), follows):
                save_recommendation_cache(user_id, {
                    **base, "catalogStatus": "building",
                    "candidates": _candidate_pool(catalogs, closest, discoveries, follows),
                })

    candidates = _candidate_pool(catalogs, closest, discoveries, follows)
    return {**base, "candidates": candidates,
            "catalogStatus": ("partial" if candidates else "unavailable") if failed else "ok"}


def current_feed(user_id, payload, *, chart_trace=None):
    """Apply current availability and request exclusions without upstream HTTP calls."""
    requested = requested_album_ids(user_id)
    albums = lidarr.cached_library_availability()
    artists = {mbid.casefold() for mbid in lidarr.cached_artist_availability()}
    downloads = lidarr.cached_download_availability()
    config = get_service("plex")
    plex_index = plex.cached_library_index(config) if config else {}
    plex_albums = plex_index.get("releaseGroupsByMbid", {})
    plex_names = {(item.get("artistName", "").casefold(), item.get("name", "").casefold())
                  for item in plex_index.get("snapshot", {}).get("releaseGroups", [])}
    candidates = [*payload.get("candidates", []), *payload.get("popularCandidates", [])]
    pending = pending_lidarr_search_mbids(item["id"] for item in candidates if item["kind"] == "release-group")
    result = []
    for item in candidates:
        is_requested = item["id"].casefold() in requested
        if chart_trace is not None and item.get("lane") == "popular":
            mbid = item["id"]
            status = albums.get(mbid.casefold(), {})
            reasons = []
            if is_requested:
                reasons.append("requested")
            if status.get("fullyAvailable"):
                reasons.append("lidarr_available")
            if mbid.casefold() in pending:
                reasons.append("lidarr_search_pending")
            if mbid.casefold() in downloads:
                reasons.append("download_pending")
            if mbid in plex_albums:
                reasons.append("plex_mbid")
            if (item.get("artist", "").casefold(), item["name"].casefold()) in plex_names:
                reasons.append("plex_name")
            chart_trace[(item.get("chartCountry", "us"), item.get("chartRank"))] = {
                "exclusions": reasons, "disposition": reasons[0] if reasons else "candidate",
            }
        if is_requested or item["kind"] != "release-group":
            continue
        if item.get("lane") == "discovery" and item.get("artistId") in artists:
            continue
        status = albums.get(item["id"].casefold(), {})
        if (
            status.get("fullyAvailable") or item["id"].casefold() in pending
            or item["id"].casefold() in downloads
            or item["id"] in plex_albums
            or (item.get("artist", "").casefold(), item["name"].casefold()) in plex_names
        ):
            continue
        availability = "partial" if status.get("trackFileCount") else "missing"
        if not status and item.get("lane") == "popular":
            availability = "unknown"
        result.append({**item, "availability": availability})
    sections = select_sections(item for item in result if item.get("lane") != "popular")
    featured = {(item["kind"], item["id"]) for section in sections for item in section["items"]}
    popular = [item for item in result if item.get("lane") == "popular"
               and (item["kind"], item["id"]) not in featured]
    if chart_trace is not None:
        for item in result:
            if item.get("lane") != "popular":
                continue
            outcome = chart_trace[(item.get("chartCountry", "us"), item.get("chartRank"))]
            if (item["kind"], item["id"]) in featured:
                outcome["exclusions"].append("featured_elsewhere")
                outcome["disposition"] = "featured_elsewhere"
            else:
                outcome["disposition"] = "final_requestable"
    return {**{key: value for key, value in payload.items() if key not in {"candidates", "popularCandidates", "followedIds"}},
            "sections": sections,
            "popularAlbums": [item for item in popular if item.get("chartCountry", "us") == "us"],
            "popularAlbumsByCountry": {
                country: [item for item in popular if item.get("chartCountry", "us") == country]
                for country in charts.CHART_COUNTRIES
            }}
