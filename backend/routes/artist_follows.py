"""Personal artist follows and the signed-in listener's new-release feed."""

from uuid import UUID

import requests
from flask import Blueprint, jsonify, request

if __package__ == "backend.routes":
    from .. import artist_follows
    from ..media_urls import release_group_cover_art
    from ..responses import api_error, request_json_object
    from ..security import current_user, login_required
    from ..services import lidarr, musicbrainz
    from ..storage import db
else:
    import artist_follows
    from media_urls import release_group_cover_art
    from responses import api_error, request_json_object
    from security import current_user, login_required
    from services import lidarr, musicbrainz
    from storage import db

from .music import _release_group_availability

blueprint = Blueprint("artist_follows", __name__)


def _private_response(payload):
    response = jsonify(payload)
    response.cache_control.no_store = True
    return response


def _canonical_artist_name(mbid):
    # A follow from another household member has already verified this artist.
    # Preserve that local path if the metadata cache expires during an outage.
    with db() as connection:
        existing = connection.execute("SELECT name FROM followed_artists_catalog WHERE mbid=?", (mbid,)).fetchone()
    if existing:
        return existing["name"]
    artist = musicbrainz.cached_artist_metadata(mbid)
    if not artist:
        local_name = (lidarr.cached_artist_availability().get(mbid) or {}).get("name")
        if local_name:
            return local_name
        artist = musicbrainz.get(f"/artist/{mbid}", "aliases+url-rels+genres")
    if isinstance(artist, dict) and str(artist.get("id")).casefold() == mbid:
        name = artist.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


@blueprint.get("/api/me/followed-artists/<mbid>")
@blueprint.put("/api/me/followed-artists/<mbid>")
@blueprint.delete("/api/me/followed-artists/<mbid>")
@login_required
def artist_follow(mbid):
    try:
        mbid = str(UUID(mbid))
    except ValueError:
        return api_error("Invalid MusicBrainz artist ID.")
    user_id = current_user()["id"]
    if request.method == "DELETE":
        artist_follows.unfollow_artist(user_id, mbid)
        return _private_response({"following": False})
    if request.method != "PUT":
        return _private_response({"following": artist_follows.is_following(user_id, mbid)})
    if request_json_object() is None:
        return api_error("Request body must be a JSON object.")
    if musicbrainz.is_library_only_artist(mbid):
        return api_error("This artist has a library-only catalog and cannot be followed.")
    if not artist_follows.is_following(user_id, mbid):
        try:
            name = _canonical_artist_name(mbid)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return api_error("This artist could not be found in MusicBrainz.", 404)
            return api_error("Artist details are temporarily unavailable. Try again shortly.", 502)
        except (ValueError, requests.RequestException):
            return api_error("Artist details are temporarily unavailable. Try again shortly.", 502)
        if not name:
            return api_error("This artist could not be verified in MusicBrainz.", 404)
        try:
            artist_follows.follow_artist(user_id, mbid, name)
        except ValueError:
            return api_error(f"You can follow up to {artist_follows.MAX_FOLLOWS} artists.")
    return _private_response({"following": True})


def _paginated(read_page):
    try:
        page = int(request.args.get("page", 1))
        limit = int(request.args.get("limit", 20))
    except ValueError:
        return api_error("Page and limit must be integers.")
    offset = (page - 1) * limit
    if page < 1 or not 1 <= limit <= 50 or offset > 2**63 - 1:
        return api_error("Use a positive page number and a limit between 1 and 50.")
    result = read_page(current_user()["id"], limit=limit, offset=offset)
    return _private_response({
        **result, "page": page, "limit": limit,
        "hasMore": offset + len(result["items"]) < result["total"],
    })


def _requested_groups(mbids):
    """Find household and automation requests without exposing requester identities."""
    placeholders = ", ".join("?" for _ in mbids)
    with db() as connection:
        rows = connection.execute(
            f"""SELECT mbid FROM request_history
                WHERE kind = 'release-group' AND mbid COLLATE NOCASE IN ({placeholders})
                UNION SELECT mbid FROM automation_request_history
                WHERE kind = 'release-group' AND mbid COLLATE NOCASE IN ({placeholders})""",
            (*mbids, *mbids),
        )
        return {row["mbid"].casefold() for row in rows}


def _availability(state, album, requested):
    if state["availableInPlex"] or state["fullyAvailableInLidarr"]:
        return "available"
    if state["requestStatus"] in ("downloading", "queued"):
        return state["requestStatus"]
    if album.get("trackFileCount"):
        return "partial"
    if requested or album.get("monitored"):
        return "requested"
    return "missing"


def _decorate_releases(items):
    if not items:
        return
    mbids = [item["id"] for item in items]
    albums = lidarr.cached_library_availability()
    states = _release_group_availability(mbids, include_plex_releases=True, lidarr_groups=albums)
    requested = _requested_groups(mbids)
    for item in items:
        mbid = item["id"]
        state = states[mbid]
        availability = _availability(state, albums.get(mbid) or {}, mbid in requested)
        # The detail endpoint's lifecycle defaults to "requested". A discovery
        # row also exists before a request, so only expose that state with evidence.
        if state["requestStatus"] == "requested" and mbid not in requested and availability != "requested":
            state["requestStatus"] = None
        copy = next((release for release in state["plexReleases"] if release.get("url")), {})
        item.update(
            state,
            availability=availability,
            coverArt=release_group_cover_art(mbid),
            plexUrl=copy.get("url") or "",
            plexampUrl=copy.get("plexampUrl") or "",
        )


def _new_releases(user_id, *, limit, offset):
    result = artist_follows.list_new_releases(user_id, limit=limit, offset=offset)
    result["pendingCount"] = result.pop("pendingArtists")
    result["retryingCount"] = result.pop("retryingArtists")
    _decorate_releases(result["items"])
    return result


@blueprint.get("/api/me/new-releases")
@login_required
def new_releases():
    return _paginated(_new_releases)


@blueprint.get("/api/me/followed-artists")
@login_required
def followed_artists():
    return _paginated(artist_follows.list_followed_artists)
