"""Resolve recording candidates and aliases using the configured music providers."""

import logging

import requests

from .. import track_search_index
from ..media_urls import release_group_cover_art
from ..services import (
    artist_summary,
    deezer,
    deezer_artist,
    listenbrainz,
    musicbrainz,
    recording_requests,
)
from .identity import (
    artist_credit_ids,
    artist_credit_name,
    normalize_text,
    recording_mbid,
)
from .planning import (
    lucene_phrase,
    normalized_isrc,
    resolved_artist_mbid,
    track_search_plan,
    track_title_can_use_popularity,
)
from .ranking import (
    SEARCH_RESULT_LIMIT,
    has_exact_literal_recording,
    has_strong_recording_match,
    rank_recording_release_groups,
    recording_has_release_group,
    release_group_artist_quality,
    release_group_search_score,
    release_group_title_quality,
    strict_recording_title_match,
)

logger = logging.getLogger(__name__)

_TRACK_TITLE_CANDIDATE_LIMIT = 100
_TRACK_TITLE_ISRC_LIMIT = 10
_ARTIST_POPULAR_TRACK_LIMIT = 15


def search_literal_recording_title(plan):
    return musicbrainz.search(
        f"recording:{lucene_phrase(plan['literalTitle'])}",
        "track",
        limit=_TRACK_TITLE_CANDIDATE_LIMIT,
    )


def _catalog_recordings_for_title(title):
    """Use catalog ISRCs to recover recordings outside MusicBrainz's title results."""
    try:
        tracks = deezer.search_tracks(title)
        normalized_title = normalize_text(title)
        isrcs = list(dict.fromkeys(
            isrc for track in tracks
            if normalize_text(track.get("title")) == normalized_title
            and (isrc := normalized_isrc(track.get("isrc")))
        ))[:_TRACK_TITLE_ISRC_LIMIT]
        if isrcs:
            query = " OR ".join(f"isrc:{isrc}" for isrc in isrcs)
            response = musicbrainz.search(query, "track", limit=50)
            recordings = [
                recording for recording in response.get("recordings") or []
                if strict_recording_title_match(recording, title)
            ]
            catalog_order = {isrc: len(isrcs) - index for index, isrc in enumerate(isrcs)}
            priority = {
                recording_mbid(recording.get("id")): max(
                    (catalog_order.get(isrc, 0) for isrc in recording.get("isrcs") or []),
                    default=0,
                )
                for recording in recordings if recording.get("id")
            }
            return recordings, priority
    except requests.RequestException:
        pass
    return [], {}


def widen_track_title_candidates(response, plan):
    """Recover exact recordings when the broad search misses usable matches."""
    recordings = response.get("recordings") or []
    count = response.get("count")
    truncated = isinstance(count, int) and count > len(recordings)
    has_releases = any(recording_has_release_group(recording) for recording in recordings)
    if has_releases:
        if not truncated:
            return response, {}
        if not has_exact_literal_recording(response, plan) and has_strong_recording_match(response, plan):
            return response, {}

    extra_recordings = []
    catalog_priority = {}
    if truncated and count > _TRACK_TITLE_CANDIDATE_LIMIT:
        extra_recordings, catalog_priority = _catalog_recordings_for_title(plan["literalTitle"])
    if not extra_recordings:
        try:
            title_results = search_literal_recording_title(plan)
        except requests.RequestException:
            return response, {}
        extra_recordings = [
            recording for recording in title_results.get("recordings") or []
            if strict_recording_title_match(recording, plan["literalTitle"])
        ]

    if not has_releases and extra_recordings:
        return {**response, "recordings": extra_recordings}, catalog_priority

    seen = {recording.get("id") for recording in recordings}
    return {
        **response,
        "recordings": [
            *recordings,
            *(recording for recording in extra_recordings if recording.get("id") not in seen),
        ],
    }, catalog_priority


def _track_listener_counts(recordings, plan):
    if not track_title_can_use_popularity(plan):
        return {}

    artists = set()
    recording_ids = set()
    for recording in recordings:
        recording_id = recording_mbid(recording.get("id"))
        if not recording_id or not strict_recording_title_match(recording, plan["literalTitle"]):
            continue
        if not recording_has_release_group(recording):
            continue
        artist = normalize_text(artist_credit_name(recording))
        if artist:
            artists.add(artist)
            recording_ids.add(recording_id)
    if len(artists) < 2:
        return {}
    try:
        return listenbrainz.recording_listener_counts(recording_ids)
    except (requests.RequestException, ValueError):
        return {}


def _romanized_release_group_title_quality(group, title_query):
    """Match common spaced Hepburn input to compact local romanization."""
    romanized = (
        group.get("romanizedTitle")
        or musicbrainz.romanized_release_group_title(group)
    )
    if not romanized:
        return 0
    query_tokens = normalize_text(title_query).split()
    value_tokens = normalize_text(romanized).split()
    if not query_tokens or not value_tokens:
        return 0
    query_forms = {
        "".join(query_tokens),
        "".join(
            {"wa": "ha", "e": "he", "o": "wo"}.get(token, token)
            for token in query_tokens
        ),
    }
    value = "".join(value_tokens)
    if value in query_forms:
        return 4
    if any(value.startswith(query) for query in query_forms):
        return 3
    if any(query in value for query in query_forms):
        return 2
    return 0


def track_release_group_alias_results(plan):
    """Recover romanized single/EP titles absent from the recording index."""
    interpretations = [
        interpretation
        for interpretation in plan["interpretations"]
        if interpretation["artist"]
    ]
    if not interpretations:
        return []
    clauses = []
    for interpretation in interpretations:
        resolved_mbid = resolved_artist_mbid(plan, interpretation["artist"])
        artist_clause = (
            f"arid:{resolved_mbid}"
            if resolved_mbid
            else (
                f"(artist:{lucene_phrase(interpretation['artist'])} OR "
                f"artistname:{lucene_phrase(interpretation['artist'])})"
            )
        )
        clauses.append(
            f"((alias:{lucene_phrase(interpretation['title'])} AND "
            f"{artist_clause}) OR ({artist_clause} AND "
            f"(primarytype:single OR primarytype:ep)))"
        )
    response = musicbrainz.search(
        " OR ".join(clauses),
        "album",
        plain_search=False,
        limit=100,
    )
    results = []
    for group in response.get("release-groups") or []:
        primary_type = normalize_text(group.get("primary-type"))
        if primary_type not in {"single", "ep"}:
            continue
        validated = []
        for interpretation in interpretations:
            title_quality = max(
                release_group_title_quality(group, interpretation["title"]),
                _romanized_release_group_title_quality(
                    group,
                    interpretation["title"],
                ),
            )
            resolved_mbid = resolved_artist_mbid(
                plan,
                interpretation["artist"],
            )
            artist_quality = (
                4
                if resolved_mbid and resolved_mbid in artist_credit_ids(group)
                else release_group_artist_quality(
                    group,
                    interpretation["artist"],
                )
            )
            if title_quality < 3 or artist_quality < 2:
                continue
            validated.append((
                title_quality,
                artist_quality,
                len(normalize_text(interpretation["title"])),
                interpretation,
            ))
        if not validated:
            continue
        title_quality, artist_quality, _, interpretation = max(
            validated,
            key=lambda item: item[:3],
        )
        results.append({
            "id": group["id"],
            "name": group.get("title") or interpretation["title"],
            "romanizedTitle": musicbrainz.romanized_release_group_title(group),
            "artist": artist_credit_name(group),
            "date": group.get("first-release-date") or "",
            "type": group.get("primary-type") or "Single",
            "secondaryTypes": [
                name for name in group.get("secondary-types") or [] if name
            ],
            "disambiguation": group.get("disambiguation") or "",
            "score": release_group_search_score(group),
            "coverArt": release_group_cover_art(group["id"]),
            "matchedTrack": interpretation["title"],
            "matchedTrackArtist": artist_credit_name(group),
            "_rank": (
                -title_quality,
                -artist_quality,
                -release_group_search_score(group),
                0 if primary_type == "single" else 1,
                group.get("first-release-date") or "9999",
                group["id"],
            ),
        })
    results.sort(key=lambda result: result["_rank"])
    for result in results:
        result.pop("_rank", None)
    return results[:SEARCH_RESULT_LIMIT]


def _alias_fallback_interpretation(plan):
    explicit = next((
        interpretation
        for interpretation in plan["interpretations"]
        if interpretation["source"] == "explicit"
    ), None)
    if explicit:
        return explicit
    words = normalize_text(plan["literalTitle"]).split()
    if len(words) < 3:
        return None
    return next((
        interpretation
        for interpretation in reversed(plan["interpretations"])
        if interpretation["source"] == "inferred"
    ), None)


def musicbrainz_alias_resolution(plan):
    interpretation = _alias_fallback_interpretation(plan)
    if interpretation is None:
        return None
    artist_query = interpretation["artist"]
    response = musicbrainz.search(
        artist_query,
        "artist",
        plain_search=True,
        limit=10,
    )
    query_keys = {
        normalize_text(artist_query),
        normalize_text(artist_query).replace(" ", ""),
    }
    matches = []
    for artist in response.get("artists") or []:
        names = [artist.get("name"), artist.get("sort-name")]
        names.extend(
            alias.get("name")
            for alias in artist.get("aliases") or []
            if isinstance(alias, dict)
        )
        romanized = musicbrainz.romanized_artist_name(artist)
        if romanized:
            names.append(romanized)
        artist_keys = {
            value
            for name in names
            if name
            for normalized in [normalize_text(name)]
            for value in (normalized, normalized.replace(" ", ""))
            if value
        }
        if query_keys & artist_keys and artist.get("id"):
            matches.append(artist)
    unique = {artist["id"]: artist for artist in matches}
    if len(unique) != 1:
        return None
    artist = next(iter(unique.values()))
    track_search_index.cache_aliases(artist, artist_query)
    return interpretation, artist["id"]


def recording_release_group_candidates(response, plan):
    """Rank candidates using listener counts or the catalog ordering as a fallback."""
    recordings = response.get("recordings") or []
    popularity = _track_listener_counts(recordings, plan) or plan.get("catalogPriority", {})
    return rank_recording_release_groups(recordings, plan, popularity)


def recording_release_group_results(response, plan):
    """Return canonical, ranked release groups reached through recording matches."""
    candidates = recording_release_group_candidates(response, plan)
    canonical_groups = {}
    if candidates:
        query = " OR ".join(f"rgid:{candidate['id']}" for candidate in candidates)
        try:
            group_response = musicbrainz.search(query, "album")
            canonical_groups = {
                group["id"]: group
                for group in group_response.get("release-groups") or []
                if group.get("id")
            }
        except requests.RequestException as exc:
            # The recording response still contains enough release metadata to
            # offer a useful result if canonical enrichment is temporarily down.
            logger.warning(
                "Could not enrich track search release groups: %s", exc
            )

    results = []
    for candidate in candidates:
        group = canonical_groups.get(candidate["id"], {})
        title = group.get("title") or candidate["name"]
        results.append({
            "id": candidate["id"],
            "name": title,
            "romanizedTitle": musicbrainz.romanized_release_group_title(
                group or {"title": title}
            ),
            "artist": artist_credit_name(group) or candidate["artist"],
            "date": group.get("first-release-date") or candidate["date"],
            "type": group.get("primary-type") or candidate["type"],
            "secondaryTypes": [
                name
                for name in (
                    group.get("secondary-types")
                    if group.get("secondary-types") is not None
                    else candidate["secondaryTypes"]
                )
                if name
            ],
            "disambiguation": (
                group.get("disambiguation") or candidate["disambiguation"]
            ),
            "score": candidate["score"],
            "coverArt": release_group_cover_art(candidate["id"]),
            "matchedTrack": candidate["matchedTrack"],
            "matchedTrackArtist": candidate["matchedTrackArtist"],
            **({"recordingMbid": candidate["recordingMbid"]} if candidate["recordingMbid"] else {}),
        })
    return results


def find_exact_search_artist(query):
    """Accept an artist interpretation only when the full name or alias is unique."""
    phrase = lucene_phrase(query)
    normalized = normalize_text(query)
    try:
        response = musicbrainz.search(f"artist:{phrase} OR alias:{phrase}", "artist", limit=25)
    except requests.RequestException:
        return ""
    matches = {
        mbid: artist
        for artist in response.get("artists") or []
        if (mbid := recording_mbid(artist.get("id")))
        and any(
            normalize_text(name) == normalized
            for name in [artist.get("name"), *(alias.get("name") for alias in artist.get("aliases") or [])]
        )
    }
    if len(matches) != 1:
        return ""
    artist_mbid, artist = next(iter(matches.items()))
    track_search_index.cache_aliases(artist, query)
    return artist_mbid


def popular_artist_track_results(artist_mbid, query):
    """Resolve popular Deezer tracks to requestable MusicBrainz recordings."""
    try:
        selection = deezer_artist.select(artist_mbid)
        deezer_id = selection.get("deezer_artist_id")
        if not deezer_id:
            return []
        metadata = deezer_artist.artist_metadata(artist_mbid, cache_only=True) or {}
        tracks = deezer.ranked_artist_tracks(metadata.get("name") or query, deezer_id)
        ranked = {}
        for track in tracks:
            isrc = normalized_isrc(track.get("isrc"))
            if isrc:
                ranked.setdefault(isrc, track)
        if not ranked:
            return []
        codes = list(ranked)[:_ARTIST_POPULAR_TRACK_LIMIT + 1]
        code_query = " OR ".join(codes)
        response = musicbrainz.search(f"isrc:({code_query})", "track", limit=100)
    except requests.RequestException:
        return []

    recordings_by_isrc = {}
    recordings_by_id = {}
    for recording in response.get("recordings") or []:
        if artist_mbid not in artist_credit_ids(recording) or not recording_has_release_group(recording):
            continue
        recording_id = recording_mbid(recording.get("id"))
        if recording_id:
            recordings_by_id[recording_id] = recording
            for isrc in track_search_index.normalize_isrcs(recording.get("isrcs")):
                recordings_by_isrc.setdefault(isrc, []).append(recording)

    candidates, seen_titles = [], set()
    for code in codes:
        recording_id, _ = artist_summary.select_recording(
            ranked[code], recordings_by_isrc.get(code, []), artist_mbid,
        )
        if not recording_id:
            continue
        recording = recordings_by_id[recording_id]
        title = recording.get("title")
        normalized_title = normalize_text(title)
        if not normalized_title or normalized_title in seen_titles:
            continue
        releases = [
            release for release in recording_release_group_candidates(
                {"recordings": [recording]}, track_search_plan(title),
            ) if recording_mbid(release["id"])
        ]
        if releases:
            album_title = normalize_text((ranked[code].get("album") or {}).get("title"))
            preferred = next((
                release for release in releases
                if album_title and normalize_text(release["name"]) == album_title
            ), releases[0])
            candidates.append(preferred)
            seen_titles.add(normalized_title)
        if len(candidates) == _ARTIST_POPULAR_TRACK_LIMIT:
            break
    return enrich_track_recording_states(candidates)


def enrich_track_recording_states(results):
    """Attach compact local state once per unique recording on this page."""
    identities = list(dict.fromkeys(result["recordingMbid"] for result in results if result.get("recordingMbid")))
    states = recording_requests.recording_states(identities)
    fields = ("status", "available", "plexCopyCount", "downloadStatus", "target", "retrying")
    compact = {identity: {field: state[field] for field in fields} for identity, state in states.items()}
    for result in results:
        if result.get("recordingMbid") in compact:
            result["recordingState"] = compact[result["recordingMbid"]]
    return results
