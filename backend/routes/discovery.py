"""Discovery, recommendations, charts, and search routes."""

import logging

import requests
from flask import Blueprint, jsonify, request

from .. import discover_home, recommendation_feed
from .. import recommendations as recommendation_engine
from ..media_urls import artist_cover_art, release_group_cover_art
from ..responses import api_error, request_json_object
from ..search import planning, service
from ..search.identity import normalize_text
from ..security import current_user, login_or_api_key_required, login_required
from ..services import animethemes, charts, lastfm, musicbrainz, weekly_albums
from ..storage import get_lastfm_api_key
from ..workers import recommendations as recommendation_worker
from ._safe_errors import public_exception_message
from .music import followed_release_availability

blueprint = Blueprint("discovery", __name__)
logger = logging.getLogger(__name__)

_MAX_ALBUM_SEARCH_CHARACTERS = 200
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
    payload = recommendation_feed.personal_snapshot(user_id)
    if payload["pending"] and not recommendation_worker.running.is_set():
        recommendation_worker.request_refresh()
    return payload


@blueprint.get("/api/discover")
@login_required
def cached_discover():
    user_id = current_user()["id"]
    payload = charts.with_cached_charts(_personal_snapshot(user_id))
    return jsonify(recommendation_feed.current_feed(user_id, payload))


@blueprint.get("/api/discover/albums-of-the-week")
@login_required
def albums_of_the_week():
    # Editorial selections are not missing-album recommendations. Availability
    # determines each card's action, never its membership or position.
    data = weekly_albums.snapshot()
    states = followed_release_availability([item["id"] for item in data["items"]])
    items = [{**item, **states[item["id"]]} for item in data["items"]]
    response = jsonify({**data, "items": items})
    response.cache_control.no_store = True
    return response


@blueprint.get("/api/discover/charts")
@login_required
def cached_discover_charts():
    user_id = current_user()["id"]
    result = recommendation_feed.current_feed(user_id, charts.with_cached_charts(_personal_snapshot(user_id)))
    return jsonify({key: result[key] for key in
                    ("popularChart", "popularCharts", "popularAlbums", "popularAlbumsByCountry")})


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
        return api_error(public_exception_message(
            exc, (musicbrainz.SEARCH_UNAVAILABLE_MESSAGE, service.MUSICBRAINZ_UNREACHABLE),
            "Catalog search could not be completed. Try again shortly.",
            context="Catalog search",
        ), 502)
    if include_album_links and search_type in {"album", "track"}:
        service.add_plex_album_links(payload)
    return jsonify(payload)
