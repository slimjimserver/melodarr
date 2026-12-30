"""Follow-based Discover rows. Provider work runs only in the refresh worker."""

import hashlib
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
POOL_SIZE = ROW_SIZE * 6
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


def _rotation_day():
    return datetime.now(timezone.utc).date().toordinal()


def _rank_pool(items, lane, user_id, day, size, *, caching=False):
    """A stable personal catalog ring, advanced only when the UTC date changes."""
    hits = sorted(items, key=_order, reverse=True)
    if len(hits) <= size:
        return hits
    seed = f"{user_id}:{lane}:".encode()
    ring = sorted(hits, key=lambda item: hashlib.blake2b(seed + item["id"].encode(), digest_size=8).digest())
    step = min(max(1, size // 2), len(ring) - size)
    start = day * step % len(ring)
    rotate = iter(ring[start:] + ring[:start])
    newest = iter(sorted(hits, key=lambda item: item.get("date", ""), reverse=True))
    # The worker keeps hits and new releases even when the full catalogs are
    # much larger than our cache. On reads, give most slots to the rotating
    # catalog, with a regular slot for a recent eligible release.
    sources = (iter(hits), newest, rotate, rotate) if caching else (newest, rotate, rotate, rotate)
    result, seen = [], set()
    while len(seen) < len(hits):
        before = len(seen)
        for source in sources:
            for item in source:
                if item["id"] not in seen:
                    seen.add(item["id"])
                    result.append(item)
                    break
        if len(seen) == before:
            break
    return result


def select_sections(items, *, user_id, day, size=ROW_SIZE):
    """Round-robin eligible artists and share overlapping albums between lanes."""
    pools = {lane: [] for lane in ROWS}
    for item in items:
        if item.get("lane") in pools:
            pools[item["lane"]].append(item)
    pools = {lane: _rank_pool(pool, lane, user_id, day, size) for lane, pool in pools.items()}
    picks = {lane: [] for lane in ROWS}
    used = set()
    # Give a short lane first choice so the larger one cannot consume its
    # only eligible album when it has alternatives of its own.
    lane_order = sorted(pools, key=lambda lane: min(size, len(pools[lane])))
    while True:
        count = len(used)
        rounds = {lane: _take_round(pools[lane], used) for lane in lane_order if len(picks[lane]) < size}
        # Alternate individual picks, not whole shelves: even a short shared
        # catalog gets represented in both rows when there are two releases.
        while rounds:
            for lane, turn in list(rounds.items()):
                item = next(turn, None)
                if item is not None:
                    picks[lane].append(item)
                if item is None or len(picks[lane]) == size:
                    del rounds[lane]
        if len(used) == count:
            break
    return [{"id": lane, "title": title, "description": description, "items": picks[lane]}
            for lane, (title, description) in ROWS.items() if picks[lane]]


def _candidate_pool(catalogs, closest, discoveries, follows, *, user_id, day):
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
    for lane, items in pools.items():
        ranked = _rank_pool(items, lane, user_id, day, POOL_SIZE, caching=True)
        used = set()
        while len(used) < POOL_SIZE:
            before = len(used)
            candidates.extend(islice(_take_round(ranked, used), POOL_SIZE - before))
            if len(used) == before:
                break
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
    today = datetime.now(timezone.utc).date()
    catalogs, closest, discoveries = {}, {}, set()
    failed = False
    preview_due = time.monotonic() + 15

    def load_catalog(mbid, name):
        nonlocal failed
        if mbid in catalogs:
            return
        catalogs[mbid] = []
        try:
            albums, partial = _artist_albums(mbid, follows.get(mbid, name), today.isoformat())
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
                    "candidates": _candidate_pool(catalogs, closest, discoveries, follows, user_id=user_id, day=today.toordinal()),
                })

    candidates = _candidate_pool(catalogs, closest, discoveries, follows, user_id=user_id, day=today.toordinal())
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
    candidates = payload.get("candidates", [])
    pending = pending_lidarr_search_mbids(item["id"] for item in candidates if item["kind"] == "release-group")
    result = []
    for item in candidates:
        if item["id"].casefold() in requested or item["kind"] != "release-group":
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
        result.append({**item, "availability": "partial" if status.get("trackFileCount") else "missing"})
    sections = select_sections(result, user_id=user_id, day=_rotation_day())

    # Like the editorial selection, chart membership is determined by provider
    # rank and matching, not by this listener's library or request history.
    # Use the same cached availability and exact-release request semantics.
    from .routes.music import followed_release_availability

    chart_items = [item for item in payload.get("popularCandidates", []) if item["kind"] == "release-group"]
    states = followed_release_availability(list(dict.fromkeys(item["id"] for item in chart_items)), lidarr_groups=albums)
    popular = [{**item, **states[item["id"]]} for item in chart_items]
    if chart_trace is not None:
        for item in popular:
            availability = item["availability"]
            chart_trace[(item.get("chartCountry", "us"), item.get("chartRank"))] = {
                "exclusions": [], "availability": availability,
                "disposition": "final_requestable" if availability in ("missing", "partial") else "visible_" + availability,
            }
    return {**{key: value for key, value in payload.items() if key not in {"candidates", "popularCandidates", "followedIds"}},
            "sections": sections,
            "popularAlbums": [item for item in popular if item.get("chartCountry", "us") == "us"],
            "popularAlbumsByCountry": {
                country: [item for item in popular if item.get("chartCountry", "us") == country]
                for country in charts.CHART_COUNTRIES
            }}
