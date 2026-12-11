"""Read-only Deezer public API. No account, credentials, or private endpoints."""

import math
import re
import time
from threading import Lock
from urllib.parse import urlsplit

import requests

if __package__ == "backend.services":
    from ..api_cache import cache_document_lock, get_cache_document, set_cache_document
    from ..config import USER_AGENT
else:
    from api_cache import cache_document_lock, get_cache_document, set_cache_document
    from config import USER_AGENT

_lock = Lock()
_next_request_at = 0.0
TRACK_SEARCH_NAMESPACE = "deezer-track-search"
ARTIST_TRACK_RANKING_NAMESPACE = "deezer-artist-track-ranking"
ARTIST_ALBUM_FANS_NAMESPACE = "deezer-artist-album-fans"
ARTIST_ALBUM_FANS_TTL = 6 * 60 * 60
TRACK_SEARCH_TTL = 60 * 60


class ArtistUnavailable(requests.RequestException):
    """The requested public artist profile no longer identifies this artist."""


def artist_relationship_ids(relations):
    """Validate artist authorities, then reuse the existing Deezer URL parser."""
    ids = set()
    for relation in relations or []:
        resource = ((relation.get("url") or {}).get("resource")
                    if isinstance(relation, dict) and isinstance(relation.get("url"), dict) else None)
        if not isinstance(resource, str) or any(character.isspace() or ord(character) < 32 or ord(character) == 127
                                                for character in resource):
            continue
        try:
            url = urlsplit(resource)
            port = url.port
        except ValueError:
            continue
        if (url.username is not None or url.password is not None
                or port not in (None, 443 if url.scheme == "https" else 80)):
            continue
        artist_id = relationship_id([relation])
        if artist_id:
            ids.add(artist_id)
    return sorted(ids)


def relationship_id(relations, resource="artist"):
    """Accept one exact provider identity; conflicting relationships stay unknown."""
    ids = set()
    for relation in relations or []:
        if not isinstance(relation, dict) or not isinstance(relation.get("url"), dict):
            continue
        try:
            url = urlsplit(str(relation["url"].get("resource") or ""))
        except ValueError:
            continue
        if url.scheme not in {"http", "https"} or url.hostname not in {"deezer.com", "www.deezer.com"}:
            continue
        match = re.fullmatch(rf"/(?:[a-z]{{2}}/)?{resource}/([1-9][0-9]*)/?", url.path)
        if match:
            ids.add(int(match[1]))
    return next(iter(ids)) if len(ids) == 1 else None


def get(path, *, timeout=(3.05, 10), **params):
    """Bound and pace all requests, including HTTP-200 provider error objects."""
    global _next_request_at
    if not re.fullmatch(r"/(?:artist/[1-9][0-9]*(?:/top|/related|/albums)?|track/[1-9][0-9]*|search/track)", path):
        raise ValueError("Unsupported public Deezer resource")
    with _lock:
        time.sleep(max(0, _next_request_at - time.monotonic()))
        _next_request_at = time.monotonic() + 0.25
        response = requests.get(
            f"https://api.deezer.com{path}", params=params,
            headers={"User-Agent": USER_AGENT}, timeout=timeout, allow_redirects=False,
        )
        if response.status_code in {404, 410} and path.startswith("/artist/"):
            raise ArtistUnavailable("Deezer artist profile is unavailable", response=response)
        response.raise_for_status()
        if 300 <= response.status_code < 400:
            raise requests.RequestException("Deezer redirected the public API request")
        value = response.json()
        if (isinstance(value, dict) and isinstance(value.get("error"), dict)
                and value["error"].get("code") == 800 and path.startswith("/artist/")):
            raise ArtistUnavailable("Deezer artist profile is unavailable", response=response)
        if not isinstance(value, dict) or "error" in value:
            raise requests.RequestException("Deezer returned an API error")
        return value


def search_tracks(title):
    """Return track titles and ISRCs for MusicBrainz candidate lookup."""
    key = " ".join(title.casefold().split())
    with cache_document_lock(TRACK_SEARCH_NAMESPACE, key):
        cached = get_cache_document(TRACK_SEARCH_NAMESPACE, key)
        if cached is not None:
            return cached
        rows = get("/search/track", q=title, limit=25, timeout=(2, 4)).get("data")
        if not isinstance(rows, list):
            raise requests.RequestException("Deezer omitted the track search results")
        candidates = [
            {"title": row.get("title_short") or row.get("title"), "isrc": row.get("isrc")}
            for row in rows[:25] if isinstance(row, dict)
        ]
        set_cache_document(TRACK_SEARCH_NAMESPACE, key, candidates, TRACK_SEARCH_TTL)
        return candidates


def ranked_artist_tracks(artist_name, artist_id):
    """Cache ranked catalog tracks credited to a verified Deezer artist."""
    cache_id = f"{artist_id}:{artist_name.casefold()}"
    with cache_document_lock(ARTIST_TRACK_RANKING_NAMESPACE, cache_id):
        cached = get_cache_document(ARTIST_TRACK_RANKING_NAMESPACE, cache_id)
        if cached is not None:
            return cached
        rows = get("/search/track", q=artist_name, order="RANKING", limit=35, timeout=(2, 4)).get("data")
        if not isinstance(rows, list):
            raise requests.RequestException("Deezer omitted the ranked track results")
        tracks = [
            row for row in rows[:35]
            if isinstance(row, dict) and isinstance(row.get("artist"), dict)
            and str(row["artist"].get("id")) == str(artist_id)
            and type(row.get("rank")) is int
        ]
        tracks.sort(key=lambda row: row["rank"], reverse=True)
        set_cache_document(ARTIST_TRACK_RANKING_NAMESPACE, cache_id, tracks, TRACK_SEARCH_TTL)
        return tracks


def valid_artist_id(value):
    return ((isinstance(value, int) and not isinstance(value, bool) and value > 0)
            or (isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value) is not None))


def validate_artist(value, artist_id):
    """Reject wrong profiles and absent, nonnumeric, or nonfinite fan counts."""
    if not isinstance(value, dict) or not valid_artist_id(value.get("id")) or int(value["id"]) != int(artist_id):
        raise ArtistUnavailable("Deezer returned the wrong artist identity")
    fans = value.get("nb_fan")
    if (isinstance(fans, bool) or not isinstance(fans, (int, float))
            or fans < 0 or (isinstance(fans, float) and not math.isfinite(fans))):
        raise requests.RequestException("Deezer omitted a valid numeric artist fan count")
    return value


def artist(artist_id):
    if not valid_artist_id(artist_id):
        raise ValueError("Invalid public Deezer artist ID")
    return validate_artist(get(f"/artist/{int(artist_id)}"), artist_id)


def top_tracks(artist_id):
    value = get(f"/artist/{int(artist_id)}/top", limit=10)
    if not isinstance(value.get("data"), list):
        raise requests.RequestException("Deezer omitted the top tracks")
    return value["data"][:10]


def artist_album_fans(artist_id):
    """Read fan counts from the verified artist's public discography."""
    if not valid_artist_id(artist_id):
        raise ValueError("Invalid public Deezer artist ID")
    artist_id = int(artist_id)
    with cache_document_lock(ARTIST_ALBUM_FANS_NAMESPACE, artist_id):
        cached = get_cache_document(ARTIST_ALBUM_FANS_NAMESPACE, artist_id)
        if cached is not None:
            return cached
        albums, seen, offset = [], set(), 0
        while True:
            page = get(f"/artist/{artist_id}/albums", limit=100, index=offset, timeout=(2, 4))
            rows = page.get("data")
            if not isinstance(rows, list):
                raise requests.RequestException("Deezer omitted the artist discography")
            page_ids = set()
            for row in rows:
                if not isinstance(row, dict) or not valid_artist_id(row.get("id")):
                    continue
                album_id = int(row["id"])
                page_ids.add(album_id)
                fans = row.get("fans")
                if (album_id not in seen and row.get("record_type") == "album"
                        and type(fans) is int and fans > 0 and isinstance(row.get("title"), str)):
                    albums.append({"title": row["title"], "date": str(row.get("release_date") or ""), "fans": fans})
            if not rows or not page.get("next"):
                break
            if not page_ids.difference(seen):
                raise requests.RequestException("Deezer repeated an artist discography page")
            seen.update(page_ids)
            offset += len(rows)
        set_cache_document(ARTIST_ALBUM_FANS_NAMESPACE, artist_id, albums, ARTIST_ALBUM_FANS_TTL)
        return albums


def related_artists(artist_id, limit):
    if not valid_artist_id(artist_id):
        raise ValueError("Invalid public Deezer artist ID")
    value = get(f"/artist/{int(artist_id)}/related", limit=limit)
    if not isinstance(value.get("data"), list):
        raise requests.RequestException("Deezer omitted the related artists")
    return value["data"][:limit]


def track(track_id):
    value = get(f"/track/{int(track_id)}")
    if str(value.get("id")) != str(track_id):
        raise requests.RequestException("Deezer returned the wrong track")
    return value
