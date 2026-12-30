"""Deezer's public US editorial page, resolved once for all listeners."""

import json
import re
import time

import requests

from .. import health
from ..api_cache import get_cache_document, set_cache_document
from ..config import DEEZER_EDITORIAL_REFRESH_INTERVAL, USER_AGENT
from ..media_urls import release_group_cover_art
from ..provider_limits import stream_chunks
from .album_matching import Album, match_albums

PAGE = "https://www.deezer.com/us/channels/module/64ac680b-7c84-49a3-9077-38e9b653332e"
NAMESPACE = "deezer-weekly-albums:v1"
MATCH_VERSION = 3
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
        for block in stream_chunks("Deezer", response, 65536):
            html.extend(block)
            if len(html) > PAGE_LIMIT:
                raise ValueError("Oversized Deezer album page")
    return parse_albums(html.decode("utf-8"))


def resolve_albums(albums):
    matches = match_albums([
        Album(a["name"], a["artist"], a["date"], f"https://www.deezer.com/album/{a['sourceId']}")
        for a in albums
    ])
    # Preserve editorial order and different editions, even when they share an MBID.
    return [
        {**album, "id": match.group["id"], "type": match.group["primary-type"],
         "coverArt": album["coverArt"] or release_group_cover_art(match.group["id"], size="card")}
        for album, match in zip(albums, matches) if match.group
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
