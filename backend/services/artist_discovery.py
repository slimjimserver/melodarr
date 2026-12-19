"""Shared similar-artist ordering and Deezer album matching for Discover and artist pages."""

import logging
import sqlite3
from collections import defaultdict
from uuid import UUID

import requests

from ..search.identity import normalize_text
from ..storage import get_lastfm_api_key
from . import deezer, deezer_artist, lastfm, listenbrainz

logger = logging.getLogger(__name__)

SIMILAR_ARTIST_CANDIDATE_LIMIT = 50
SIMILAR_ARTIST_PROVIDERS = {
    "lastfm": "Last.fm",
    "listenbrainz": "ListenBrainz",
    "deezer": "Deezer",
}


def _similar_artist_candidates(items, current_artist_id, provider):
    """Preserve the provider's order while deduplicating navigable artists."""
    if not isinstance(items, list):
        raise TypeError("Invalid similar-artist list")
    candidates = []
    seen_ids = {current_artist_id.casefold()}
    seen_names = set()
    for item in items[:SIMILAR_ARTIST_CANDIDATE_LIMIT]:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or "").strip().split())
        normalized_name = name.casefold()
        if not name or normalized_name in seen_names:
            continue
        try:
            artist_id = str(UUID(str(item.get("mbid") or item.get("artist_mbid") or "")))
        except (TypeError, ValueError, AttributeError):
            if provider != "lastfm":
                continue
            artist_id = ""
        normalized_id = artist_id.casefold()
        if normalized_id and normalized_id in seen_ids:
            continue
        seen_names.add(normalized_name)
        if normalized_id:
            seen_ids.add(normalized_id)
        try:
            match = max(0.0, min(1.0, float(item.get("match") or 0)))
        except (TypeError, ValueError):
            match = 0.0
        candidates.append(
            {
                "id": artist_id,
                "name": name,
                "url": str(item.get("url") or "").strip()[:500],
                "match": round(match, 4),
            }
        )
    return candidates


def _lastfm_similar_artists(artist_id, api_key):
    return lastfm.get_public(
        "artist.getsimilar",
        api_key,
        mbid=artist_id,
        limit=SIMILAR_ARTIST_CANDIDATE_LIMIT,
        autocorrect=1,
    ).get("similarartists", {}).get("artist", [])


def similar_artists(artist_id, requested_provider=None, *, priority="interactive"):
    """Select a provider for a new list or continue pagination on the same one."""
    api_key = get_lastfm_api_key() if requested_provider in (None, "lastfm") else ""
    providers = {
        "listenbrainz": lambda: listenbrainz.similar_artists(artist_id),
        "deezer": lambda: deezer_artist.related_artists(artist_id, priority=priority),
    }
    if api_key:
        providers = {"lastfm": lambda: _lastfm_similar_artists(artist_id, api_key), **providers}
    if requested_provider and requested_provider not in providers:
        raise requests.RequestException("Similar-artist provider is unavailable")

    failed = False
    completed_lookup = False
    provider_order = (requested_provider,) if requested_provider else providers
    for provider in provider_order:
        try:
            items = providers[provider]()
            if items is None:
                continue
            candidates = _similar_artist_candidates(items, artist_id, provider)
        except (ValueError, requests.RequestException, TypeError, AttributeError, sqlite3.Error) as exc:
            logger.debug("Similar artists from %s failed (%s)", provider, type(exc).__name__)
            failed = True
            continue
        if candidates:
            return provider, candidates
        completed_lookup = True

    if failed and not completed_lookup:
        raise requests.RequestException("Similar-artist providers are unavailable")
    return requested_provider, []


def album_fan_counts(artist_id, discography):
    """Use the same verified profile, title and year matching on both surfaces."""
    albums = defaultdict(list)
    for album in discography:
        albums[normalize_text(album["title"])].append(album)
    if not albums:
        return {}
    deezer_id = deezer_artist.select(artist_id).get("deezer_artist_id")
    if not deezer_id:
        return {}

    counts = {}
    for album in deezer.artist_album_fans(deezer_id):
        title = normalize_text(album["title"])
        matches = albums.get(title, []) if title else []
        if len(matches) > 1 and album["date"]:
            matches = [
                match for match in matches
                if (match["first_release_date"] or "")[:4] == album["date"][:4]
            ]
        if len(matches) == 1:
            group_id = matches[0]["release_group_mbid"]
            counts[group_id] = max(counts.get(group_id, 0), album["fans"])
    return counts
