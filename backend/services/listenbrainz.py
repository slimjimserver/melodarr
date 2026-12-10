"""ListenBrainz account, recommendation, and popularity client operations."""

from urllib.parse import quote

import requests

if __package__ == "backend.services":
    from ..api_cache import (
        cache_document_lock,
        cached_json_get,
        get_cache_document,
        set_cache_document,
    )
    from ..config import (
        LISTENBRAINZ_METADATA_CACHE_TTL,
        LISTENBRAINZ_URL,
        USER_AGENT,
    )
else:  # Support the existing `python backend/app.py` entry point.
    from api_cache import cache_document_lock, cached_json_get, get_cache_document, set_cache_document
    from config import LISTENBRAINZ_METADATA_CACHE_TTL, LISTENBRAINZ_URL, USER_AGENT


SIMILAR_ARTISTS_URL = "https://labs.api.listenbrainz.org/similar-artists/json"
SIMILAR_ARTISTS_ALGORITHM = (
    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
)
RECORDING_POPULARITY_NAMESPACE = "listenbrainz-recording-popularity"


def recording_listener_counts(recording_mbids):
    """Fetch public unique-listener counts in a single cached batch."""
    recording_mbids = sorted(set(recording_mbids))
    cache_id = ",".join(recording_mbids)
    with cache_document_lock(RECORDING_POPULARITY_NAMESPACE, cache_id):
        cached = get_cache_document(RECORDING_POPULARITY_NAMESPACE, cache_id)
        if cached is not None:
            return cached

        response = requests.post(
            f"{LISTENBRAINZ_URL}/popularity/recording",
            json={"recording_mbids": recording_mbids},
            headers={"User-Agent": USER_AGENT},
            timeout=(2, 5),
            allow_redirects=False,
        )
        response.raise_for_status()
        if response.status_code != 200:
            raise requests.RequestException("ListenBrainz returned an unexpected popularity status")
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError("ListenBrainz returned an invalid recording popularity list")

        counts = {}
        requested = set(recording_mbids)
        for row in rows:
            if not isinstance(row, dict):
                continue
            mbid = row.get("recording_mbid")
            count = row.get("total_user_count")
            if isinstance(mbid, str) and mbid in requested and type(count) is int and count > 0:
                counts[mbid] = count
        set_cache_document(
            RECORDING_POPULARITY_NAMESPACE, cache_id, counts, LISTENBRAINZ_METADATA_CACHE_TTL,
        )
        return counts


def similar_artists(artist_mbid):
    """Return the ranked MusicBrainz artists from ListenBrainz Labs."""
    rows = cached_json_get(
        SIMILAR_ARTISTS_URL,
        params={"artist_mbids": artist_mbid, "algorithm": SIMILAR_ARTISTS_ALGORITHM},
        headers={"User-Agent": USER_AGENT},
        namespace="listenbrainz-similar-artists",
        ttl=LISTENBRAINZ_METADATA_CACHE_TTL,
        request_timeout=(3.05, 8),
        reject_redirects=True,
    )
    if not isinstance(rows, list):
        raise ValueError("ListenBrainz returned an invalid similar-artist list")
    return rows


def user_listen_count(username):
    """Return the ListenBrainz response used to validate a linked username."""
    return requests.get(
        f"{LISTENBRAINZ_URL}/user/{quote(username, safe='')}/listen-count",
        headers={"User-Agent": USER_AGENT},
        timeout=12,
    )


def recording_recommendations(username, count=50):
    """Load collaborative-filtering recording recommendations for a user."""
    response = requests.get(
        f"{LISTENBRAINZ_URL}/cf/recommendation/user/{quote(username, safe='')}/recording",
        params={"count": count},
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    if response.status_code == 204:
        return []
    response.raise_for_status()
    return response.json().get("payload", {}).get("mbids", [])


def recording_metadata(recording_mbids):
    """Resolve recording IDs to cached artist and release metadata."""
    return cached_json_get(
        f"{LISTENBRAINZ_URL}/metadata/recording/",
        params={"recording_mbids": ",".join(recording_mbids), "inc": "artist release"},
        headers={"User-Agent": USER_AGENT},
        namespace="listenbrainz-metadata",
        ttl=LISTENBRAINZ_METADATA_CACHE_TTL,
    )
