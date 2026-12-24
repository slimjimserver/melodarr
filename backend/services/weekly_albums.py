"""Deezer's public US editorial page, resolved once for all listeners."""

import json
import re
import time

import requests

from .. import artist_follows, health
from ..api_cache import get_cache_document, set_cache_document
from ..config import DEEZER_EDITORIAL_REFRESH_INTERVAL, USER_AGENT
from ..media_urls import release_group_cover_art
from ..search.identity import valid_mbid
from . import chart_fallback, musicbrainz

PAGE = "https://www.deezer.com/us/channels/module/64ac680b-7c84-49a3-9077-38e9b653332e"
NAMESPACE = "deezer-weekly-albums:v1"
MATCH_VERSION = 2
KEEP_FOR = 7 * 24 * 60 * 60
PAGE_LIMIT = 4 * 1024 * 1024


def parse_albums(html):
    """Read only the embedded JSON. Never execute scripts or follow provider-supplied URLs."""
    marker = re.search(r"window\.__DZR_APP_STATE__\s*=\s*", html)
    if not marker:
        raise ValueError("Missing Deezer page data")
    state, _ = json.JSONDecoder().raw_decode(html, marker.end())
    if not isinstance(state, dict) or state.get("title") != "Albums of the week":
        raise ValueError("Unexpected Deezer channel")
    albums = []
    for section in state.get("sections") or []:
        if not isinstance(section, dict) or section.get("layout") != "grid":
            continue
        for card in section.get("items") or []:
            if not isinstance(card, dict) or card.get("type") != "album":
                continue
            data = card.get("data")
            if not isinstance(data, dict):
                continue
            album_id = str(card.get("id") or "")
            if not re.fullmatch(r"[1-9][0-9]{0,19}", album_id) or str(data.get("ALB_ID")) != album_id:
                continue
            title, artist = card.get("title"), data.get("ART_NAME")
            if not all(isinstance(s, str) and s.strip() for s in (title, artist)):
                continue
            picture = str(data.get("ALB_PICTURE") or "")
            cover = (f"https://cdn-images.dzcdn.net/images/cover/{picture}/250x250-000000-80-0-0.jpg"
                     if re.fullmatch(r"[0-9a-f]{32}", picture) else "")
            albums.append({
                "sourceId": album_id, "name": title.strip(), "artist": artist.strip(),
                "coverArt": cover, "date": str(data.get("ORIGINAL_RELEASE_DATE") or ""),
            })
            if len(albums) == 100:
                return albums
    if not albums:
        raise ValueError("Empty Deezer album grid")
    return albums


def _fetch():
    with health.timed_request("Deezer", requests.get, PAGE, headers={"User-Agent": USER_AGENT},
                              timeout=(3.05, 15), allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise requests.RequestException("Deezer album page unavailable")
        html = bytearray()
        for block in response.iter_content(65536):
            html.extend(block)
            if len(html) > PAGE_LIMIT:
                raise ValueError("Oversized Deezer album page")
    return parse_albums(html.decode("utf-8"))


def _batches(values, size=40):
    values = sorted(values)
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _mbid(value):
    return str(value).lower() if valid_mbid(value) else None


def _linked_groups(albums):
    """Resolve exact Deezer links, including links attached to individual editions."""
    resources = {f"https://www.deezer.com/album/{a['sourceId']}": a["sourceId"] for a in albums}
    links = {}
    release_ids = set()
    for batch in _batches(resources):
        try:
            response = musicbrainz.lookup_urls(batch, priority="background")
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                continue
            raise
        for entity in response.get("urls") or [response]:
            resource = entity.get("resource")
            if resource not in batch:
                continue
            for relation in entity.get("relations") or []:
                kind = relation.get("target-type")
                if kind not in ("release-group", "release"):
                    continue
                target = _mbid((relation.get(kind) or {}).get("id"))
                if target:
                    links.setdefault(resources[resource], set()).add((kind, target))
                    if kind == "release":
                        release_ids.add(target)

    parents = {}
    for batch in _batches(release_ids):
        query = "reid:(" + " OR ".join(batch) + ")"
        result = musicbrainz.search(query, "release", priority="background", limit=100)
        for release in result.get("releases") or []:
            if release.get("id") in batch:
                parents[release["id"]] = _mbid((release.get("release-group") or {}).get("id"))

    # A URL can already link to an edition that release search hasn't indexed.
    # Look up just those editions by ID, using the paced metadata cache.
    for key in sorted(release_ids):
        if parents.get(key):
            continue
        try:
            release = musicbrainz.get(f"/release/{key}", "release-groups", priority="background")
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                continue
            raise
        if _mbid(release.get("id")) == key:
            parents[key] = _mbid((release.get("release-group") or {}).get("id"))

    matches = {}
    for source_id, targets in links.items():
        # An incomplete or conflicting link must not become a title-only guess.
        groups = {key if kind == "release-group" else parents.get(key) for kind, key in targets}
        matches[source_id] = groups.pop() if len(groups) == 1 else None
    return matches


def _title_matches(albums, matches):
    """For unlinked albums require one exact title and full artist credit."""
    unlinked = [album for album in albums if album["sourceId"] not in matches]
    # Artist browsing and text search can be at different stages of indexing.
    # Only reuse an existing group for the exact credit, title and release day.
    dates = {a["date"] for a in unlinked if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", a["date"])}
    catalog = {}
    for row in artist_follows.catalog_releases_on(dates):
        key = (row["title"].casefold(), row["artist_credit"].casefold(), row["release_date"])
        catalog.setdefault(key, set()).add(_mbid(row["release_mbid"]))

    def quoted(value):
        return value.replace("\\", "").replace('"', "")

    def search_batch(batch):
        query = " OR ".join(
            f'(releasegroup:"{quoted(a["name"])}" AND artist:"{quoted(a["artist"])}")'
            for a in batch
        )
        try:
            result = musicbrainz.search(query, "album", priority="background", limit=100)
        except requests.HTTPError as exc:
            # Some compound searches fail even when both halves succeed. Only
            # split once for a busy server, and always honor explicit backoff.
            response = exc.response
            if len(batch) <= 3 or response is None or response.status_code != 503:
                raise
            delay = response.headers.get("Retry-After", "1")
            if not re.fullmatch(r"[0-9]{1,2}", delay) or int(delay) > 10:
                raise  # Leave longer delays to the worker's retry loop.
            time.sleep(int(delay))
        else:
            groups = result.get("release-groups") or []
            if result.get("count", len(groups)) <= len(groups):
                match_candidates(batch, groups)
                return
        if len(batch) > 1:
            # Unseen results could be ambiguous. Isolate broad queries so they
            # cannot hide unrelated, uniquely matched albums in the same batch.
            middle = len(batch) // 2
            search_batch(batch[:middle])
            search_batch(batch[middle:])

    def match_candidates(batch, groups):
        for album in batch:
            title = chart_fallback.identity(album["name"])
            candidates = {
                _mbid(group.get("id")) for group in groups
                if title and chart_fallback.identity(group.get("title")) == title
                and chart_fallback.artist_identity(group, album["artist"])[0] == 25
            }
            key = (album["name"].casefold(), album["artist"].casefold(), album["date"])
            candidates.update(catalog.get(key, ()))
            if len(candidates) == 1:
                matches[album["sourceId"]] = candidates.pop()

    for start in range(0, len(unlinked), 6):
        search_batch(unlinked[start:start + 6])


def resolve_albums(albums):
    matches = _linked_groups(albums)
    _title_matches(albums, matches)
    # Preserve editorial order and different editions, even when they share an MBID.
    return [
        {**album, "id": mbid, "type": "Album",
         "coverArt": album["coverArt"] or release_group_cover_art(mbid, size="card")}
        for album in albums if (mbid := matches.get(album["sourceId"]))
    ]


def snapshot():
    data = get_cache_document(NAMESPACE, "latest", read_only=True)
    if not data:
        jobs, _ = health.snapshot()
        return {"items": [], "pending": not jobs.get("weekly-albums", {}).get("failed")}
    return {"items": data["items"], "updated": data["updated"],
            "stale": time.time() - data["updated"] >= DEEZER_EDITORIAL_REFRESH_INTERVAL}


def refresh():
    """Only the worker writes the shared list. Failed refreshes leave the last good list intact."""
    previous = get_cache_document(NAMESPACE, "latest")
    # Rebuild old matches once after an upgrade, keeping them visible until success.
    if (previous and previous.get("matchVersion") == MATCH_VERSION
            and time.time() - previous["updated"] < DEEZER_EDITORIAL_REFRESH_INTERVAL):
        return False
    # A MusicBrainz outage should not cause repeated downloads from Deezer.
    albums = get_cache_document(NAMESPACE, "source")
    if not albums:
        albums = _fetch()
        set_cache_document(NAMESPACE, "source", albums, DEEZER_EDITORIAL_REFRESH_INTERVAL)
    items = resolve_albums(albums)
    if not items:
        raise ValueError("No weekly albums matched MusicBrainz")
    set_cache_document(NAMESPACE, "latest", {
        "items": items, "updated": time.time(), "matchVersion": MATCH_VERSION,
    }, KEEP_FOR)
    return True
