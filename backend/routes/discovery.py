"""Discovery, recommendations, charts, and search routes."""

import json
import logging

import requests
from flask import Blueprint, jsonify, request

from .. import (
    discover_home,
    recommendation_activity,
    recommendation_feed,
    recommendation_preferences,
)
from .. import recommendations as recommendation_engine
from ..media_urls import artist_cover_art, release_group_cover_art
from ..responses import api_error, request_json_object
from ..search import planning, service
from ..search.identity import normalize_text
from ..security import current_user, login_or_api_key_required, login_required
from ..services import animethemes, charts, lastfm
from ..storage import get_lastfm_api_key, get_recommendation_cache
from ..workers import recommendations as recommendation_worker
from ._safe_errors import public_exception_message

blueprint = Blueprint("discovery", __name__)
logger = logging.getLogger(__name__)

_MAX_ALBUM_SEARCH_CHARACTERS = 200
_TASTE_VALIDATION_MESSAGES = (
    "Choose familiar, balanced, or discovery recommendations.",
    "Choose up to five favorite artists.",
    "Choose an artist from the search results.",
    "Choose up to five different artists from the search results.",
)
_ANIME_SEARCH_VALIDATION_MESSAGES = (
    "Anime search query must be text.",
    "Enter at least two characters.",
    "Anime search query must be 200 characters or fewer.",
    "Anime search limit must be a whole number.",
    "Anime search limit must be between 1 and 50.",
)


@blueprint.get("/api/me/discover")
@login_required
def discover_sections():
    response = jsonify(discover_home.home(current_user()["id"]))
    response.cache_control.no_store = True
    return response


@blueprint.put("/api/me/discover/layout")
@login_required
def save_discover_layout():
    layout = request_json_object()
    if not discover_home.save_layout(current_user()["id"], layout):
        return api_error("Choose each Discover section once and use only known section names.")
    return jsonify(layout)


@blueprint.get("/api/recommendations")
@login_required
def recommendations():
    user = current_user()
    username = user["listenbrainz_username"]
    if not username:
        return api_error(
            "Add your ListenBrainz username in the account menu to get recommendations.",
            503,
        )
    try:
        artists, albums = recommendation_engine.listenbrainz_recommendations(username)
        return jsonify({"username": username, "artists": artists, "albums": albums})
    except requests.RequestException:
        return api_error(
            "ListenBrainz recommendations could not be loaded. Try again shortly.",
            502,
        )


@blueprint.get("/api/recommendations/lastfm")
@login_required
def lastfm_recommendations():
    user = current_user()
    api_key = get_lastfm_api_key()
    if not api_key:
        return api_error(
            "Last.fm is not configured. Ask an administrator to add the API key.",
            503,
        )
    if not user["lastfm_username"]:
        return api_error(
            "Add your Last.fm username in Linked accounts to get recommendations.",
            503,
        )
    try:
        artists, albums = recommendation_engine.lastfm_recommendations(
            user["lastfm_username"], api_key
        )
        return jsonify({
            "username": user["lastfm_username"],
            "artists": artists,
            "albums": albums,
        })
    except ValueError as exc:
        logger.warning("Last.fm recommendations failed (%s)", type(exc).__name__)
        return api_error("Last.fm recommendations could not be loaded. Try again shortly.", 502)
    except requests.RequestException:
        return api_error(
            "Last.fm recommendations could not be loaded. Try again shortly.",
            502,
        )


@blueprint.get("/api/charts/lastfm")
@login_required
def lastfm_charts():
    api_key = get_lastfm_api_key()
    if not api_key:
        return api_error(
            "Last.fm is not configured. Ask an administrator to add the API key.",
            503,
        )
    try:
        artists_data = lastfm.get(
            "chart.gettopartists",
            "melodarr",
            api_key,
            limit=20,
        )
        artists = [
            {
                "id": artist.get("mbid"),
                "name": artist.get("name"),
                "type": "Last.fm global chart",
                "coverArt": artist_cover_art(artist["mbid"]),
                "url": artist.get("url", ""),
            }
            for artist in artists_data.get("artists", {}).get("artist", [])
            if artist.get("mbid") and artist.get("name")
        ]
        return jsonify({"artists": artists})
    except (ValueError, requests.RequestException):
        return api_error("Last.fm charts could not be loaded. Try again shortly.", 502)


@blueprint.get("/api/charts/lastfm/tags")
@login_required
def lastfm_tags():
    user = current_user()
    api_key = get_lastfm_api_key()
    if not api_key:
        return api_error(
            "Last.fm is not configured. Ask an administrator to add the API key.",
            503,
        )
    if not user["lastfm_username"]:
        return api_error(
            "Add your Last.fm username in Linked accounts to load tag charts.",
            503,
        )
    try:
        tags = recommendation_engine.lastfm_top_tags(
            user["lastfm_username"], api_key, limit=10
        )
        return jsonify({"tags": [tag["name"] for tag in tags[:10] if tag.get("name")]})
    except (ValueError, requests.RequestException):
        return api_error("Last.fm tag charts could not be loaded. Try again shortly.", 502)


@blueprint.get("/api/charts/lastfm/tag-albums")
@login_required
def lastfm_tag_albums():
    user = current_user()
    tag_name = request.args.get("tag", "").strip()
    api_key = get_lastfm_api_key()
    if not api_key:
        return api_error(
            "Last.fm is not configured. Ask an administrator to add the API key.",
            503,
        )
    if not user["lastfm_username"]:
        return api_error(
            "Add your Last.fm username in Linked accounts to load tag charts.",
            503,
        )
    if not tag_name or len(tag_name) > 100:
        return api_error("A valid Last.fm tag is required.")
    try:
        albums = lastfm.get(
            "tag.gettopalbums",
            user["lastfm_username"],
            api_key,
            tag=tag_name,
            limit=10,
        ).get("albums", {}).get("album", [])
        mapped = []
        for album in albums:
            mbid = recommendation_engine.lastfm_album_mbid(
                album, user["lastfm_username"], api_key
            )
            if mbid and album.get("name"):
                mapped.append({
                    "id": mbid,
                    "name": album["name"],
                    "artist": (album.get("artist") or {}).get("name", ""),
                    "type": f"Top {tag_name} album",
                    "date": "",
                    "coverArt": release_group_cover_art(mbid),
                })
        return jsonify({"tag": tag_name, "albums": mapped})
    except (ValueError, requests.RequestException):
        return api_error(f"Last.fm albums for {tag_name} could not be loaded.", 502)


def _personal_snapshot(user_id):
    row = get_recommendation_cache(user_id)
    preferences = recommendation_preferences.preferences_for(user_id)
    payload = json.loads(row["value"]) if row else {}
    # A worker may finish an older build after a taste setting was saved. Never
    # display that build as if it reflects the user's new inputs.
    pending = row is None or payload.get("tasteRevision", 0) != preferences["revision"]
    if pending:
        payload = {"feedVersion": recommendation_feed.FEED_VERSION, "candidates": [], "sections": []}
    outdated = payload.get("feedVersion") != recommendation_feed.FEED_VERSION
    if (pending or outdated) and not recommendation_worker.running.is_set():
        recommendation_worker.request_refresh()
    return row, preferences, payload, pending


@blueprint.get("/api/discover")
@login_required
def cached_discover():
    user_id = current_user()["id"]
    row, preferences, payload, pending = _personal_snapshot(user_id)
    payload = charts.with_cached_charts(payload)
    payload = recommendation_feed.current_feed(user_id, payload)
    return jsonify({**payload, "pending": pending, "tastePreferences": preferences,
                    "refreshedAt": row["refreshed_at"] if row else 0})


@blueprint.get("/api/discover/charts")
@login_required
def cached_discover_charts():
    user_id = current_user()["id"]
    _, _, payload, _ = _personal_snapshot(user_id)
    result = recommendation_feed.current_feed(user_id, charts.with_cached_charts(payload))
    return jsonify({key: result[key] for key in
                    ("popularChart", "popularCharts", "popularAlbums", "popularAlbumsByCountry")})


@blueprint.get("/api/discover/preferences")
@login_required
def discover_preferences():
    return jsonify(recommendation_preferences.preferences_for(current_user()["id"]))


@blueprint.post("/api/discover/preferences")
@login_required
def save_discover_preferences():
    try:
        result = recommendation_preferences.save_preferences(current_user()["id"], request.get_json(silent=True))
        return jsonify({**result, "message": "Taste preferences saved. Your picks are being refreshed."})
    except ValueError as exc:
        return api_error(public_exception_message(
            exc, _TASTE_VALIDATION_MESSAGES, "Could not save taste preferences.",
            context="Discovery taste preferences",
        ))


@blueprint.post("/api/discover/request-influence")
@login_required
def request_influence():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return api_error("A request preference is required.")
    try:
        found = recommendation_preferences.set_request_influence(
            current_user()["id"], body.get("requestId"), body.get("useForRecommendations"))
    except ValueError as exc:
        return api_error(public_exception_message(
            exc,
            ("A request ID and a boolean recommendation preference are required.",),
            "Could not save request preference.",
            context="Discovery request preference",
        ))
    if not found:
        return api_error("Request not found.", 404)
    return jsonify({"message": "Request preference saved. Your picks are being refreshed."})


@blueprint.post("/api/discover/refresh")
@login_required
def refresh_discover():
    recommendation_worker.request_refresh()
    return jsonify({"message": "Refreshing your picks. New suggestions will appear when ready."}), 202


@blueprint.post("/api/discover/activity")
@login_required
def discover_activity():
    body = request.get_json(silent=True)
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list) or not 1 <= len(events) <= 24:
        return api_error("Send between 1 and 24 recommendation events.")
    user_id = current_user()["id"]
    row = get_recommendation_cache(user_id)
    payload = charts.with_cached_charts(json.loads(row["value"]) if row else {})
    candidates = {(item["kind"], item["id"]): item for item in [
        *payload.get("candidates", []), *payload.get("popularCandidates", []),
    ]}
    resolved = []
    for event in events:
        if not isinstance(event, dict):
            return api_error("Invalid recommendation event.")
        action, kind, mbid = event.get("action"), event.get("kind"), event.get("id")
        if (not isinstance(action, str) or action not in {"impression", "open", "listen", "dismiss", "more", "undo"}
                or not isinstance(kind, str) or kind not in {"artist", "release-group"}
                or not isinstance(mbid, str) or not 1 <= len(mbid) <= 100):
            return api_error("Invalid recommendation event.")
        item = candidates.get((kind, mbid))
        if item is None and action == "undo":
            item = recommendation_activity.prior_item(user_id, kind, mbid)
        if item is None:
            return api_error("This suggestion has expired. Refresh your recommendations.", 409)
        resolved.append((item, action))
    for item, action in resolved:
        recommendation_activity.record_activity(user_id, item, action)
    if any(action in {"dismiss", "more", "undo"} for _, action in resolved):
        recommendation_worker.request_refresh()
    return jsonify({"ok": True})


@blueprint.get("/api/discover/metrics")
@login_required
def discover_metrics():
    return jsonify(recommendation_activity.metrics_for(current_user()["id"]))


@blueprint.get("/api/search")
@login_required
def search():
    return _search_response(include_album_links=True)


@blueprint.get("/api/v1/search")
@login_or_api_key_required
def machine_search():
    return _search_response()


def _search_response(*, include_album_links=False):
    query = request.args.get("q", "").strip()
    search_type = request.args.get("type", "artist")
    if len(query) < 2:
        return api_error("Enter at least two characters.")
    if search_type not in {"artist", "album", "track", "anime"}:
        return api_error("Search type must be artist, album, track, or anime.")
    if search_type == "anime":
        try:
            return jsonify({"results": animethemes.search(query), "type": search_type})
        except ValueError as exc:
            return api_error(public_exception_message(
                exc, _ANIME_SEARCH_VALIDATION_MESSAGES,
                "AnimeThemes search could not be completed.",
                context="AnimeThemes search",
            ))
        except requests.RequestException:
            return api_error(
                "AnimeThemes could not be reached. Try again shortly.", 502
            )
    if search_type == "album" and (
        len(query) > _MAX_ALBUM_SEARCH_CHARACTERS
        or len(normalize_text(query)) > _MAX_ALBUM_SEARCH_CHARACTERS
    ):
        return api_error(
            f"Album searches must be {_MAX_ALBUM_SEARCH_CHARACTERS} "
            "characters or fewer."
        )
    force_musicbrainz = request.args.get("musicbrainz") == "1"
    try:
        if search_type == "track":
            payload = service.search_tracks(
                query, planning.track_search_plan(query), force_musicbrainz=force_musicbrainz,
            )
        elif search_type == "album":
            payload = service.search_albums(query, force_musicbrainz=force_musicbrainz)
        else:
            payload = service.search_artists(query)
    except service.SearchUnavailable as exc:
        return api_error(str(exc), 502)
    if include_album_links and search_type in {"album", "track"}:
        service.add_plex_album_links(payload)
    return jsonify(payload)
