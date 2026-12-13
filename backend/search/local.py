"""Resolve confident album and track matches from the compact local catalog."""

import requests

from .. import track_search_index
from ..media_urls import release_group_cover_art
from ..services import musicbrainz
from ..workers import artist_metadata as artist_metadata_worker
from .identity import (
    artist_credit_ids,
    artist_credit_name,
    normalize_text,
    recording_mbid,
)
from .planning import (
    album_base_title,
    album_intents,
    album_query_interpretations,
    with_resolved_artist,
)
from .ranking import (
    PRIMARY_RELEASE_TYPE_RANK,
    SEARCH_RESULT_LIMIT,
    diversify_release_group_titles,
    release_group_title_quality,
    release_group_type_quality,
    release_group_year,
)

_GENERIC_ALBUM_TITLES = {
    "anthology",
    "best of",
    "collection",
    "greatest hits",
    "singles",
    "the best of",
    "the collection",
    "the singles",
}


def _release_group_intents_satisfied(group, intents):
    if not intents:
        return True
    primary = normalize_text(group.get("primary-type"))
    secondary = {
        normalize_text(value)
        for value in group.get("secondary-types") or []
    }
    descriptive_words = set(normalize_text(" ".join((
        str(group.get("title") or ""),
        str(group.get("disambiguation") or ""),
        " ".join(str(value) for value in group.get("secondary-types") or []),
    ))).split())
    checks = {
        "soundtrack": "soundtrack" in secondary
        or bool(descriptive_words.intersection({"soundtrack", "ost"})),
        "compilation": "compilation" in secondary or primary == "compilation",
        "album": primary == "album",
        "ep": primary == "ep",
        "single": primary == "single",
    }
    return all(checks[intent] for intent in intents)


def _local_album_interpretations(query):
    """Return literal and locally validated title/artist interpretations."""
    literal_intents = album_intents(query)
    interpretations = [{
        "title": str(query).strip(),
        "baseTitle": album_base_title(query, literal_intents),
        "artist": "",
        "artistMbid": "",
        "intents": literal_intents,
        "source": "literal",
    }]
    for title, artist in album_query_interpretations(query)[1:]:
        resolution = track_search_index.resolve_artist(artist)
        if resolution["status"] != "unique":
            continue
        intents = album_intents(title)
        interpretations.append({
            "title": title,
            "baseTitle": album_base_title(title, intents),
            "artist": artist,
            "artistMbid": resolution["mbid"],
            "intents": intents,
            "source": "artist-qualified",
        })
    return interpretations


def _local_album_match(group, interpretation):
    title_quality = max(
        release_group_title_quality(group, interpretation["title"]),
        release_group_title_quality(group, interpretation["baseTitle"]),
    )
    artist_quality = 0
    artist_mbid = interpretation["artistMbid"]
    if artist_mbid:
        if artist_mbid not in artist_credit_ids(group):
            return None
        artist_quality = 4
    intents_satisfied = _release_group_intents_satisfied(
        group,
        interpretation["intents"],
    )
    return {
        "titleQuality": title_quality,
        "artistQuality": artist_quality,
        "intentsSatisfied": intents_satisfied,
        "intentCount": len(interpretation["intents"]),
    }


def _local_album_rank(group, match):
    return (
        -match["titleQuality"],
        -match["artistQuality"],
        -match["intentCount"],
        -release_group_type_quality(group),
        -release_group_year(group),
        str(group.get("id") or ""),
    )


def _confident_local_album_match(match):
    if not match or not match["intentsSatisfied"]:
        return False
    if match["titleQuality"] == 4:
        return True
    return bool(
        match["titleQuality"] >= 3
        and (match["artistQuality"] == 4 or match["intentCount"])
    )


def local_album_resolution(query):
    """Return ranked local groups only when the strongest match is confident."""
    candidates = {}
    for interpretation in _local_album_interpretations(query):
        groups = track_search_index.search_release_groups(
            interpretation["baseTitle"],
            interpretation["artistMbid"],
        )
        for group in groups:
            match = _local_album_match(group, interpretation)
            if (
                match is None
                or not match["titleQuality"]
                or not match["intentsSatisfied"]
            ):
                continue
            rank = _local_album_rank(group, match)
            existing = candidates.get(group["id"])
            if existing is None or rank < existing["rank"]:
                candidates[group["id"]] = {
                    "group": group,
                    "match": match,
                    "rank": rank,
                    "interpretation": interpretation,
                }
    ranked = sorted(candidates.values(), key=lambda candidate: candidate["rank"])
    if not ranked or not _confident_local_album_match(ranked[0]["match"]):
        return None
    groups = diversify_release_group_titles([
        candidate["group"] for candidate in ranked
    ])[:100]
    results = [
        {
            "id": group["id"],
            "name": group.get("title", "Untitled release"),
            "romanizedTitle": (
                group.get("romanizedTitle")
                or musicbrainz.romanized_release_group_title(group)
            ),
            "artist": artist_credit_name(group),
            "date": group.get("first-release-date", ""),
            "type": group.get("primary-type") or "Album",
            "secondaryTypes": [
                name for name in group.get("secondary-types") or [] if name
            ],
            "disambiguation": group.get("disambiguation", ""),
            "score": 0,
            "coverArt": release_group_cover_art(group["id"]),
        }
        for group in groups
    ]
    top = ranked[0]
    return {
        "results": results,
        "matchCount": len(ranked),
        "artistMbid": top["interpretation"]["artistMbid"],
        "interpretedTitle": top["interpretation"]["baseTitle"],
        "sourceMask": int(top["group"].get("sourceMask") or 0),
        "discographyArtistIds": tuple(
            top["group"].get("discographyArtistIds") or ()
        ),
    }


def _generic_album_title(value):
    return normalize_text(value) in _GENERIC_ALBUM_TITLES


def local_album_can_short_circuit(resolution):
    """Use local results only when the query or source establishes confidence."""
    artist_mbid = resolution["artistMbid"]
    if artist_mbid:
        try:
            artist_metadata_worker.request_revalidation(artist_mbid)
        except (OSError, ValueError, requests.RequestException):
            # Search remains useful when optional background freshness state is
            # unavailable; the exact title/artist identity is already strong.
            pass
        return True
    if (
        resolution["matchCount"] != 1
        or _generic_album_title(resolution["interpretedTitle"])
    ):
        return False
    if resolution["sourceMask"] & (
        track_search_index.SOURCE_LIDARR | track_search_index.SOURCE_PLEX
    ):
        return True
    return any(
        artist_metadata_worker.discography_is_fresh(artist_mbid)
        for artist_mbid in resolution["discographyArtistIds"]
    )


def _local_release_group_rank(group):
    secondary_types = {
        normalize_text(value)
        for value in group.get("secondary-types") or []
    }
    if "compilation" in secondary_types:
        secondary_rank = 2
    elif secondary_types:
        secondary_rank = 1
    else:
        secondary_rank = 0
    primary_type = normalize_text(group.get("primary-type") or "other")
    return (
        secondary_rank,
        PRIMARY_RELEASE_TYPE_RANK.get(primary_type, 5),
        group.get("first-release-date") or "9999",
        str(group.get("id") or ""),
    )


def local_track_resolution(plan):
    """Resolve exact local title+artist hits without making provider requests."""
    resolved = []
    for interpretation in plan["interpretations"]:
        artist_query = interpretation["artist"]
        if not artist_query:
            continue
        resolution = track_search_index.resolve_artist(artist_query)
        if resolution["status"] != "unique":
            continue
        resolved.append((interpretation, resolution["mbid"]))

    distinct_artists = {artist_mbid for _, artist_mbid in resolved}
    if len(distinct_artists) != 1:
        return {"plan": plan, "results": []}
    artist_mbid = next(iter(distinct_artists))
    matches = []
    chosen_interpretation = None
    for interpretation, _ in sorted(
        resolved,
        key=lambda item: -len(normalize_text(item[0]["title"])),
    ):
        candidate_matches = track_search_index.exact_track_matches(
            artist_mbid,
            interpretation["title"],
        )
        if candidate_matches:
            chosen_interpretation = interpretation
            matches = candidate_matches
            break
    fallback_interpretation = max(
        (interpretation for interpretation, _ in resolved),
        key=lambda item: len(normalize_text(item["title"])),
    )
    resolved_plan = with_resolved_artist(
        plan,
        chosen_interpretation or fallback_interpretation,
        artist_mbid,
    )
    if not matches or chosen_interpretation is None:
        return {"plan": resolved_plan, "results": []}

    group_ids = {match["release_group_mbid"] for match in matches}
    groups = track_search_index.cached_release_groups(group_ids)
    recording_ids = {}
    for match in sorted(matches, key=lambda item: item.get("recording_mbid") or ""):
        recording_id = recording_mbid(match.get("recording_mbid"))
        if recording_id:
            recording_ids.setdefault(match["release_group_mbid"], recording_id)
    results = []
    for group_id in sorted(group_ids):
        group = groups.get(group_id)
        if not group:
            continue
        artist_name = artist_credit_name(group)
        if not group.get("title") or not artist_name:
            continue
        results.append({
            "id": group_id,
            "name": group["title"],
            "romanizedTitle": musicbrainz.romanized_release_group_title(group),
            "artist": artist_name,
            "date": group.get("first-release-date") or "",
            "type": group.get("primary-type") or "Other",
            "secondaryTypes": [
                name for name in group.get("secondary-types") or [] if name
            ],
            "disambiguation": group.get("disambiguation") or "",
            "score": 100,
            "coverArt": release_group_cover_art(group_id),
            "matchedTrack": chosen_interpretation["title"],
            "matchedTrackArtist": artist_name,
            **({"recordingMbid": recording_ids[group_id]} if group_id in recording_ids else {}),
            "_rank": _local_release_group_rank(group),
        })
    results.sort(key=lambda result: result["_rank"])
    for result in results:
        result.pop("_rank", None)
    return {"plan": resolved_plan, "results": results[:SEARCH_RESULT_LIMIT]}
