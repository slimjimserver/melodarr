"""Flask-independent music search shared by Discover, automation and Rooms."""

import requests

from .. import track_search_index
from ..media_urls import artist_cover_art, release_group_cover_art
from ..services import musicbrainz, plex
from ..storage import get_service
from . import local, planning, providers, ranking
from .identity import artist_credit_name


MUSICBRAINZ_UNREACHABLE = "MusicBrainz could not be reached. Try again shortly."


class SearchUnavailable(Exception):
    """A required catalog request failed after any safe fallback."""


def _results(search_type, results, source=None):
    payload = {"results": results, "type": search_type, "candidateCount": len(results)}
    if source:
        payload["source"] = source
    return payload


def _search(query, search_type, **options):
    try:
        return musicbrainz.search(query, search_type, **options)
    except requests.RequestException as exc:
        message = musicbrainz.search_error_message(exc)
        raise SearchUnavailable(message or MUSICBRAINZ_UNREACHABLE) from exc


def _plex_search_index(config):
    """Use the same cached Plex records as artist and album detail pages."""
    if not config:
        return {}
    try:
        return plex.cached_library_index(config)
    except (ValueError, requests.RequestException):
        return {}


def _plex_search_link(artist):
    if not artist:
        return None
    return {
        "url": artist.get("url", ""),
        "plexampUrl": artist.get("plexampUrl", ""),
        "plexGuid": artist.get("plexGuid", ""),
        "guids": artist.get("guids", []),
        "key": artist.get("key", ""),
    }


def add_plex_album_links(payload):
    """Decorate browser results without changing the shared catalog or ranking."""
    albums = payload["type"] == "album"
    candidates = [
        result for result in payload["results"]
        if albums or (result.get("recordingState") or {}).get("available")
    ]
    if not candidates:
        return
    config = get_service("plex")
    index = _plex_search_index(config)
    if not index:
        return

    missing = []
    for result in candidates:
        link = plex.album_link(index, result["id"])
        if link:
            result["plex"] = link
        elif not albums and result.get("recordingMbid"):
            missing.append(result)

    # A recording can be in Plex on a different edition, or its parent
    # album may have no MusicBrainz match. Resolve those parents in one batch.
    if missing and index.get("releaseGroupsByRatingKey"):
        ids = list(dict.fromkeys(result["recordingMbid"] for result in missing))
        copies = plex.recording_availabilities(config, ids, include_tracks=True)
        for result in missing:
            tracks = copies[result["recordingMbid"]]["tracks"]
            link = plex.album_link(index, tracks=tracks)
            if link:
                result["plex"] = link


def search_artists(query):
    response = _search(query, "artist", plain_search=True)
    plex_artists = _plex_search_index(get_service("plex")).get("artistsByMbid", {})
    results = [
        {
            "id": artist["id"],
            "name": artist.get("name", "Unknown artist"),
            "romanizedName": musicbrainz.romanized_artist_name(artist),
            "disambiguation": artist.get("disambiguation", ""),
            "country": artist.get("country", ""),
            "type": artist.get("type", ""),
            "score": artist.get("score", 0),
            "coverArt": artist_cover_art(artist["id"]),
            "plex": _plex_search_link(plex_artists.get(artist["id"])),
        }
        for artist in response.get("artists", [])
    ]
    return _results("artist", results)


def search_albums(query, *, force_musicbrainz=False):
    if not force_musicbrainz:
        resolution = local.local_album_resolution(query)
        if resolution and local.local_album_can_short_circuit(resolution):
            return _results("album", resolution["results"], "local")

    search_query, plain_search = planning.album_musicbrainz_query(query)
    response = _search(search_query, "album", plain_search=plain_search)
    candidates = response.get("release-groups", [])
    track_search_index.index_release_groups(candidates)
    ranked_albums = ranking.rank_release_groups(candidates, query)
    results = [
        {
            "id": album["id"],
            "name": album.get("title", "Untitled release"),
            "romanizedTitle": musicbrainz.romanized_release_group_title(album),
            "artist": artist_credit_name(album),
            "date": album.get("first-release-date", ""),
            "type": album.get("primary-type", "Album"),
            "secondaryTypes": [
                name for name in album.get("secondary-types") or [] if name
            ],
            "disambiguation": album.get("disambiguation", ""),
            "score": album.get("score", 0),
            "coverArt": release_group_cover_art(album["id"]),
        }
        for album in ranked_albums
    ]
    return _results("album", results, "musicbrainz")


def _search_recordings(plan, literal_plan):
    search_query = plan["query"]
    plain_search = plan["plainSearch"]
    if plan["resolvedArtists"]:
        resolved = plan["resolvedArtists"][-1]
        search_query = planning.artist_mbid_recording_query(resolved["title"], resolved["mbid"])
        plain_search = False
    options = {"plain_search": plain_search}
    if any(interpretation["artist"] for interpretation in plan["interpretations"]):
        options["limit"] = 50

    try:
        response = _search(search_query, "track", **options)
    except SearchUnavailable as error:
        if literal_plan is None:
            raise
        try:
            response = providers.search_literal_recording_title(literal_plan)
        except requests.RequestException:
            raise error from None
        plan = literal_plan

    if planning.track_title_can_use_popularity(plan):
        response, priority = providers.widen_track_title_candidates(response, plan)
        if priority:
            plan = {**plan, "catalogPriority": priority}
    return response, plan


def _check_recording_matches(response, plan, literal_plan):
    """Try the unsplit title before alias recovery for an inferred artist."""
    inferred_artist = literal_plan is not None and bool(plan["resolvedArtists"])
    matching_response = response
    if inferred_artist:
        matching_response = {"recordings": [
            recording for recording in response.get("recordings") or []
            if ranking.recording_has_release_group(recording)
        ]}
    if (
        ranking.has_strong_recording_match(matching_response, plan)
        or ranking.has_exact_literal_recording(matching_response, plan)
    ):
        return response, plan, True
    if inferred_artist:
        try:
            literal_response = providers.search_literal_recording_title(literal_plan)
            if any(
                ranking.recording_has_release_group(recording)
                and ranking.strict_recording_title_match(recording, literal_plan["literalTitle"])
                for recording in literal_response.get("recordings") or []
            ):
                return literal_response, literal_plan, True
        except requests.RequestException:
            # Continue with the artist and release alias fallbacks.
            pass
    return response, plan, False


def _recover_aliases(response, plan):
    """Prefer release-group aliases, then try a uniquely resolved artist."""
    try:
        aliases = providers.track_release_group_alias_results(plan)
        if aliases:
            return aliases
    except requests.RequestException:
        # Keep trying other sources if the optional release-group lookup fails.
        pass
    if not plan["resolvedArtists"]:
        try:
            resolution = providers.musicbrainz_alias_resolution(plan)
            if resolution:
                interpretation, artist_mbid = resolution
                plan = planning.with_resolved_artist(plan, interpretation, artist_mbid)
                response = musicbrainz.search(
                    planning.artist_mbid_recording_query(interpretation["title"], artist_mbid),
                    "track",
                    plain_search=False,
                    limit=50,
                )
        except requests.RequestException:
            # Preserve the original response when an optional lookup fails.
            pass
    return providers.recording_release_group_results(response, plan)


def _artist_tracks(query, mbid=None):
    mbid = mbid or providers.find_exact_search_artist(query)
    tracks = providers.popular_artist_track_results(mbid, query) if mbid else []
    return _results("track", tracks, "artist_tracks") if tracks else None


def search_room_tracks(query, plan, *, force_musicbrainz=False):
    """Allow whole-artist queries in Rooms without changing ordinary track search."""
    artist_on_miss = False
    if not (plan["artist"] or plan["versions"] or plan["isrc"]):
        artist = track_search_index.resolve_artist(query)
        if artist["status"] == "unique":
            popular = _artist_tracks(query, artist["mbid"])
            if popular:
                return popular
        artist_on_miss = artist["status"] == "miss"

    try:
        return search_tracks(
            query, plan, force_musicbrainz=force_musicbrainz,
            artist_tracks_on_miss=artist_on_miss,
        )
    except SearchUnavailable:
        if artist_on_miss:
            popular = _artist_tracks(query)
            if popular:
                return popular
        raise


def search_tracks(query, plan, *, force_musicbrainz=False, artist_tracks_on_miss=False):
    """Resolve a parsed track query with an optional whole-artist fallback for Rooms."""
    literal_plan = plan if planning.track_title_can_use_popularity(plan) else None
    resolution = local.local_track_resolution(plan)
    if resolution["results"] and not force_musicbrainz:
        results = providers.enrich_track_recording_states(resolution["results"])
        return _results("track", results, "local")

    response, plan = _search_recordings(resolution["plan"], literal_plan)
    response, plan, matched = _check_recording_matches(response, plan, literal_plan)
    if artist_tracks_on_miss and not ranking.has_exact_literal_recording(response, plan):
        popular = _artist_tracks(query)
        if popular:
            return popular

    if matched:
        results = providers.recording_release_group_results(response, plan)
    else:
        results = _recover_aliases(response, plan)
    return _results("track", providers.enrich_track_recording_states(results), "musicbrainz")
