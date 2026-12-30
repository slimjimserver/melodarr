"""Public album charts, conservatively resolved to requestable release groups."""

import logging
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

import requests

from ..api_cache import cached_json_get, get_cache_document, set_cache_document
from ..config import USER_AGENT
from ..media_urls import release_group_cover_art
from .album_matching import Album, Evidence, match_albums

logger = logging.getLogger(__name__)
CHART_URL = "https://rss.marketingtools.apple.com/api/v2/us/music/most-played/100/albums.json"
CHART_COUNTRIES = {"us": "US", "jp": "Japan"}
CHART_TTL = 6 * 60 * 60
RETRY_TTL = 5 * 60
CACHE_NAMESPACE = "album-charts:v1"
DIAGNOSTIC_NAMESPACE = "album-charts-diagnostics:v1"


def canonical_apple_resource(item, country):
    apple_id = str(item.get("id") or "")
    source_url = str(item.get("url") or "")
    try:
        parsed = urlparse(source_url)
    except ValueError:
        return ""
    if (not apple_id.isdecimal() or not 1 <= len(apple_id) <= 20
            or parsed.scheme != "https" or parsed.netloc != "music.apple.com"
            or not parsed.path.startswith(f"/{country}/album/")
            or parsed.path.rstrip("/").split("/")[-1] != apple_id):
        return ""
    return f"https://music.apple.com/{country}/album/{apple_id}"


def _recent(value, today):
    try:
        # Prefer the original MusicBrainz date: a new deluxe edition of an old
        # album must not turn that album into a new release.
        parts = str(value).split("-")
        released = date(int(parts[0]), int(parts[1]) if len(parts) > 1 else 1,
                        int(parts[2]) if len(parts) > 2 else 1)
    except (TypeError, ValueError):
        return False
    return today - timedelta(days=180) <= released <= today


def _album(entry, country):
    return Album(str(entry.get("name") or "").strip(), str(entry.get("artistName") or "").strip(),
                 str(entry.get("releaseDate") or ""), canonical_apple_resource(entry, country))


def resolve_chart_album(item, rank, today=None, country="us", diagnostic=None, *, match=None):
    country_name = CHART_COUNTRIES[country]
    if match is None:
        match = match_albums([_album(item, country)])[0]
    if diagnostic is not None:
        diagnostic.update(match.trace)
    group = match.group
    if not group:
        return None
    artist = match.album.artist
    first_credit = (group.get("artist-credit") or [{}])[0]
    released = group.get("first-release-date") or item.get("releaseDate") or ""
    return {
        "id": group["id"], "kind": "release-group", "name": group["title"],
        "artist": artist, "artistId": (first_credit.get("artist") or {}).get("id", ""),
        "type": group["primary-type"], "date": released,
        "chartRank": rank, "recentRelease": _recent(released, today or datetime.now().astimezone().date()),
        "reason": f"#{rank} on Apple Music’s {country_name} Top 100 albums",
        "recommendationSource": f"Apple Music · {country_name} Top 100", "lane": "popular",
        "chartCountry": country,
        "coverArt": release_group_cover_art(group["id"], size="card"),
    }


def popular_albums(country="us", *, force_refresh=False):
    """Resolve once for all users; retain dated results during upstream outages."""
    if country not in CHART_COUNTRIES:
        raise ValueError("Unsupported chart country")
    namespace = CACHE_NAMESPACE if country == "us" else f"{CACHE_NAMESPACE}:{country}"
    chart_url = CHART_URL.replace("/us/", f"/{country}/")
    source = f"Apple Music · {CHART_COUNTRIES[country]} Top 100"
    cached = get_cache_document(namespace, "current")
    if cached is not None and not force_refresh:
        return cached
    previous = get_cache_document(namespace, "last-success", allow_expired=True)
    try:
        data = cached_json_get(chart_url, namespace="apple-album-chart", ttl=CHART_TTL,
                               headers={"User-Agent": USER_AGENT}, request_timeout=15, cache_response=False, reject_redirects=True)
        feed = data.get("feed") if isinstance(data, dict) else None
        entries = feed.get("results") if isinstance(feed, dict) else None
        if not isinstance(entries, list) or not entries:
            raise ValueError("Album chart is empty or malformed")
        items, seen = [], set()
        diagnostics = []
        evidence = Evidence()
        stats = evidence.stats
        rows = entries[:100]
        matches = match_albums([_album(entry if isinstance(entry, dict) else {}, country) for entry in rows],
                               evidence=evidence, allow_partial=True)
        failures = 0
        for rank, (entry, match) in enumerate(zip(rows, matches), start=1):
            row = {"rank": rank, "sourceTitle": match.album.title, "sourceArtist": match.album.artist,
                   "sourceReleaseDate": match.album.date, "resolution": "invalid_source_row"}
            diagnostics.append(row)
            if not isinstance(entry, dict):
                continue
            row.update(sourceId=entry.get("id", ""), sourceUrl=entry.get("url", ""))
            item = resolve_chart_album(entry, rank, country=country, diagnostic=row, match=match)
            if not item:
                failures += row["resolution"] in {"lookup_error", "not_attempted_after_outage"}
                continue
            row["recentRelease"] = item["recentRelease"]
            if item["id"] in seen:
                row["resolution"] = "duplicate_mbid"
                continue
            seen.add(item["id"])
            items.append(item)
        if failures and not items:
            set_cache_document(f"{DIAGNOSTIC_NAMESPACE}:{country}", "current", {
                "country": country, "updated": str(feed.get("updated") or ""),
                "sourceUrl": chart_url, "sourceRows": len(entries[:100]), "rows": diagnostics,
                "requestCounts": stats,
            }, RETRY_TTL)
            raise ValueError("Chart albums could not be resolved")
        result = {"items": items, "status": "partial" if failures else "ok",
                  "updated": str(feed.get("updated") or ""), "source": source, "country": country,
                  "sourceUrl": chart_url, "stale": False}
        if not failures:
            set_cache_document(namespace, "last-success", result, CHART_TTL)
        set_cache_document(namespace, "current", result, RETRY_TTL if failures else CHART_TTL)
        diagnostic_namespace = f"{DIAGNOSTIC_NAMESPACE}:{country}"
        set_cache_document(diagnostic_namespace, "current", {
            "country": country, "updated": result["updated"], "sourceUrl": chart_url,
            "sourceRows": len(entries[:100]), "rows": diagnostics,
            "requestCounts": stats,
        }, RETRY_TTL if failures else CHART_TTL)
        return result
    except (ValueError, requests.RequestException) as exc:
        logger.warning("Album chart refresh unavailable (%s)", type(exc).__name__)
        result = {**(previous or {"items": [], "updated": "", "source": source, "country": country, "sourceUrl": chart_url}),
                  "status": "unavailable", "stale": bool(previous and previous.get("items"))}
        set_cache_document(namespace, "current", result, RETRY_TTL)
        return result


def cached_chart_diagnostics(country):
    """Read server-side row dispositions for the latest completed chart refresh."""
    if country not in CHART_COUNTRIES:
        raise ValueError("Unsupported chart country")
    return get_cache_document(f"{DIAGNOSTIC_NAMESPACE}:{country}", "current", allow_expired=True)


def cached_popular_albums(country):
    """Read a chart snapshot without fetching or resolving upstream metadata."""
    if country not in CHART_COUNTRIES:
        raise ValueError("Unsupported chart country")
    namespace = CACHE_NAMESPACE if country == "us" else f"{CACHE_NAMESPACE}:{country}"
    fresh = get_cache_document(namespace, "current")
    if fresh is not None:
        return {**fresh, "pending": fresh.get("status") in {"partial", "unavailable"}}
    previous = (get_cache_document(namespace, "current", allow_expired=True)
                or get_cache_document(namespace, "last-success", allow_expired=True))
    return {**(previous or {"items": [], "updated": ""}), "pending": True,
            "status": "refreshing", "stale": bool(previous and previous.get("items")),
            "country": country, "source": f"Apple Music · {CHART_COUNTRIES[country]} Top 100",
            "sourceUrl": CHART_URL.replace("/us/", f"/{country}/")}


def with_cached_charts(payload):
    """Attach shared chart snapshots to a copy of a private personal feed."""
    result = {**payload, "popularCharts": {}, "popularCandidates": []}
    for country in CHART_COUNTRIES:
        chart = cached_popular_albums(country)
        result["popularCharts"][country] = {key: value for key, value in chart.items() if key != "items"}
        result["popularCandidates"].extend({**item, "chartCountry": country} for item in chart["items"])
    result["popularChart"] = result["popularCharts"]["us"]
    return result
