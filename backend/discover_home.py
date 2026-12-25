"""Listener-specific Discover layout and short, cache-only album lists."""

import json
from heapq import nlargest

from . import storage
from .media_urls import release_group_cover_art
from .services import lidarr, plex

BASE_SECTIONS = ("followed", "upcoming", "pending", "recent")
RECOMMENDATION_ROWS = ("weekly", "requests", "discovery", "charts")
SECTIONS = BASE_SECTIONS + RECOMMENDATION_ROWS
LEGACY_SECTIONS = BASE_SECTIONS + ("recommendations",)
LIMIT = 12


def _expand_layout(layout):
    """Replace the old group in place, respecting both group and row visibility."""
    def expand(values):
        return list(dict.fromkeys(
            section for key in values if isinstance(key, str)
            for section in (RECOMMENDATION_ROWS if key == "recommendations" else (key,))
            if section in SECTIONS
        ))
    order = expand(layout.get("order", []))
    return {"order": order + [key for key in SECTIONS if key not in order],
            "hidden": expand(layout.get("hidden", []))}


def layout_for(user_id):
    with storage.db() as connection:
        row = connection.execute(
            "SELECT layout_json FROM discover_layouts WHERE user_id=?", (user_id,),
        ).fetchone()
    if not row:
        return {"order": list(SECTIONS), "hidden": []}
    return _expand_layout(json.loads(row[0]))


def save_layout(user_id, layout):
    """Accept one entry for every independent section; normalize older clients."""
    if not isinstance(layout, dict) or set(layout) != {"order", "hidden"}:
        return False
    order, hidden = layout["order"], layout["hidden"]
    if not isinstance(order, list) or not isinstance(hidden, list):
        return False
    if any(not isinstance(key, str) for key in order + hidden):
        return False
    if len(order) != len(set(order)) or len(hidden) != len(set(hidden)):
        return False
    if set(order) == set(LEGACY_SECTIONS):
        if not set(hidden) <= set(LEGACY_SECTIONS + RECOMMENDATION_ROWS):
            return False
        layout = _expand_layout(layout)
    elif set(order) != set(SECTIONS) or not set(hidden) <= set(SECTIONS):
        return False
    with storage.db() as connection:
        connection.execute("""
            INSERT INTO discover_layouts (user_id, layout_json) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET layout_json=excluded.layout_json
        """, (user_id, json.dumps(layout)))
    return True


def _recent(plex_index):
    # Use Plex's actual addition time. Older snapshots have no reliable order.
    latest = {}
    for album in plex_index.get("releaseGroupsByRatingKey", {}).values():
        added = album.get("addedAt")
        if not isinstance(added, int) or added <= 0 or not album.get("url"):
            continue
        key = album.get("musicbrainzReleaseGroupId") or album["ratingKey"]
        if key not in latest or latest[key]["addedAt"] < added:
            latest[key] = album
    items = []
    for album in nlargest(LIMIT, latest.values(), key=lambda item: item["addedAt"]):
        mbid = album.get("musicbrainzReleaseGroupId")
        items.append({
            "id": mbid or "", "name": album.get("name") or "Untitled",
            "artist": album.get("artistName") or "", "type": album.get("releaseType") or "Album",
            "addedAt": album["addedAt"], "coverArt": release_group_cover_art(mbid) if mbid else "",
            "plexUrl": album["url"], "plexampUrl": album.get("plexampUrl") or "",
        })
    return items


def _pending(user_id, plex_groups):
    albums = lidarr.cached_library_availability()
    selected = {}
    with storage.db() as connection:
        rows = connection.execute("""
            SELECT mbid, name, artist_name, release_date, release_type
            FROM request_history WHERE user_id=? AND kind='release-group'
            ORDER BY created_at DESC, id DESC
        """, (user_id,))
        for row in rows:
            key = row["mbid"].casefold()
            if key in selected or key in plex_groups or albums.get(key, {}).get("fullyAvailable"):
                continue
            selected[key] = row
            if len(selected) == LIMIT:
                break
    if not selected:
        return []
    downloads = lidarr.cached_download_availability()
    pending = storage.pending_lidarr_search_mbids(selected)
    items = []
    for key, row in selected.items():
        status, download = lidarr.release_group_lifecycle(albums.get(key), downloads.get(key), key in pending)
        items.append({
            "id": key, "name": row["name"], "artist": row["artist_name"] or "",
            "date": row["release_date"] or "", "type": row["release_type"] or "Album",
            "coverArt": release_group_cover_art(key), "availability": status,
            "requestStatus": status, "downloadStatus": download,
        })
    return items


def home(user_id):
    layout = layout_for(user_id)
    hidden = layout["hidden"]
    config = storage.get_service("plex") if "recent" not in hidden or "pending" not in hidden else None
    index = plex.cached_library_index(config) if config else {}
    return {
        "layout": layout,
        "recent": _recent(index) if "recent" not in hidden else [],
        "pending": _pending(user_id, index.get("releaseGroupsByMbid", {})) if "pending" not in hidden else [],
    }
