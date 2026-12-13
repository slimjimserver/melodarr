"""Deterministic release and recording ranking, with no provider or database I/O."""

import re

from .identity import (
    artist_credit_ids,
    artist_credit_name,
    normalize_text,
    recording_mbid,
)
from .planning import (
    TRACK_VERSION_INTENTS,
    album_query_interpretations,
    resolved_artist_mbid,
    track_base_title,
    track_version_intents,
)

SEARCH_RESULT_LIMIT = 25
_DUPLICATE_TITLE_LIMIT = 2
PRIMARY_RELEASE_TYPE_RANK = {
    "single": 0,
    "album": 1,
    "ep": 2,
    "broadcast": 3,
    "other": 4,
}


def _text_match_quality(query, value):
    query = normalize_text(query)
    value = normalize_text(value)
    if not query or not value:
        return 0
    if value == query:
        return 4
    if value.startswith(f"{query} "):
        return 3
    if f" {query} " in f" {value} ":
        return 2
    query_words = query.split()
    value_words = set(value.split())
    if len(query_words) > 1 and all(word in value_words for word in query_words):
        return 1
    return 0


def _release_group_artist_names(group):
    names = []
    for credit in group.get("artist-credit") or []:
        artist = credit.get("artist") or {}
        names.extend((
            credit.get("name"),
            artist.get("name"),
            artist.get("sort-name"),
        ))
        names.extend(alias.get("name") for alias in artist.get("aliases") or [])
    return [name for name in names if name]


def release_group_title_quality(group, query):
    titles = [group.get("title")]
    titles.extend(alias.get("name") for alias in group.get("aliases") or [])
    return max(
        (_text_match_quality(query, title) for title in titles if title),
        default=0,
    )


def release_group_artist_quality(group, query):
    return max(
        (_text_match_quality(query, name) for name in _release_group_artist_names(group)),
        default=0,
    )


def release_group_search_score(group):
    try:
        return max(0, min(100, int(group.get("score") or 0)))
    except (TypeError, ValueError):
        return 0


def release_group_type_quality(group):
    primary_type = normalize_text(group.get("primary-type"))
    secondary_types = {
        normalize_text(value)
        for value in group.get("secondary-types") or []
    }
    quality = {
        "album": 3,
        "ep": 2,
        "single": 1,
    }.get(primary_type, 0)
    if "soundtrack" in secondary_types:
        quality += 1
    if "compilation" in secondary_types:
        quality -= 1
    return quality


def release_group_year(group):
    match = re.match(r"\d{4}", str(group.get("first-release-date") or ""))
    return int(match.group()) if match else 0


def _release_group_rank(group, interpretations, position):
    """Sort by title, artist, MusicBrainz score, type, then release year."""
    match = max(
        (
            release_group_title_quality(group, title_query),
            release_group_artist_quality(group, artist_query) if artist_query else 0,
        )
        for title_query, artist_query in interpretations
    )
    return (
        -match[0],
        -match[1],
        -release_group_search_score(group),
        -release_group_type_quality(group),
        -release_group_year(group),
        position,
        str(group.get("id") or ""),
    )


def diversify_release_group_titles(groups):
    """Keep repeated normalized titles from consuming the first result page."""
    first_page_indices = []
    title_counts = {}
    for position, group in enumerate(groups):
        title_key = normalize_text(group.get("title"))
        if title_key and title_counts.get(title_key, 0) >= _DUPLICATE_TITLE_LIMIT:
            continue
        first_page_indices.append(position)
        title_counts[title_key] = title_counts.get(title_key, 0) + 1
        if len(first_page_indices) == SEARCH_RESULT_LIMIT:
            break

    target_size = min(SEARCH_RESULT_LIMIT, len(groups))
    selected = set(first_page_indices)
    if len(selected) < target_size:
        for position in range(len(groups)):
            if position in selected:
                continue
            first_page_indices.append(position)
            selected.add(position)
            if len(selected) == target_size:
                break
    return [
        *(groups[position] for position in first_page_indices),
        *(group for position, group in enumerate(groups) if position not in selected),
    ]


def rank_release_groups(groups, query):
    """Rerank MusicBrainz candidates without discarding its relevance score."""
    interpretations = album_query_interpretations(query)
    ranked = sorted(
        enumerate(groups),
        key=lambda item: _release_group_rank(item[1], interpretations, item[0]),
    )
    return diversify_release_group_titles([group for _, group in ranked])


def _recording_score(recording):
    try:
        return int(recording.get("score") or 0)
    except (TypeError, ValueError):
        return 0


def _recording_title_quality(recording, title_query, versions=()):
    if not title_query:
        return 0
    base_query = track_base_title(title_query, versions)
    titles = [recording.get("title")]
    titles.extend(alias.get("name") for alias in recording.get("aliases") or [])
    return max(
        (
            max(
                _text_match_quality(title_query, title),
                _text_match_quality(base_query, title),
            )
            for title in titles
            if title
        ),
        default=0,
    )


def _release_title_quality(release, title_query, versions=()):
    """Score a title against the specific release represented by this row."""
    if not title_query:
        return 0
    base_query = track_base_title(title_query, versions)
    group = release.get("release-group") or {}
    titles = [release.get("title"), group.get("title")]
    return max(
        (
            max(
                _text_match_quality(title_query, title),
                _text_match_quality(base_query, title),
            )
            for title in titles
            if title
        ),
        default=0,
    )


def strict_recording_title_match(recording, title_query):
    """Protect true literal titles without erasing meaningful punctuation."""
    query = " ".join(str(title_query or "").casefold().split())
    if not query:
        return False
    titles = [recording.get("title")]
    titles.extend(alias.get("name") for alias in recording.get("aliases") or [])
    return any(
        " ".join(str(title).casefold().split()) == query
        for title in titles
        if title
    )


def _recording_artist_quality(recording, artist_query):
    if not artist_query:
        return 0
    return max(
        (
            _text_match_quality(artist_query, name)
            for name in _release_group_artist_names(recording)
        ),
        default=0,
    )


def _recording_interpretation_quality(recording, release, plan):
    """Choose the strongest validated title/artist interpretation."""
    literal_quality = _recording_title_quality(
        recording,
        plan["literalTitle"],
    )
    best = (literal_quality, literal_quality, literal_quality, 0)
    if not plan["artist"] and strict_recording_title_match(recording, plan["literalTitle"]):
        return (1, *best)

    for interpretation in plan["interpretations"]:
        artist_query = interpretation["artist"]
        if not artist_query:
            continue
        versions = track_version_intents(interpretation["title"])
        recording_title_quality = _recording_title_quality(
            recording,
            interpretation["title"],
            versions,
        )
        title_quality = max(
            recording_title_quality,
            _release_title_quality(
                release,
                interpretation["title"],
                versions,
            ),
        )
        resolved_mbid = resolved_artist_mbid(plan, artist_query)
        artist_quality = (
            4
            if resolved_mbid and resolved_mbid in artist_credit_ids(recording)
            else _recording_artist_quality(recording, artist_query)
        )
        if not title_quality or artist_quality < 2:
            continue
        best = max(
            best,
            (
                title_quality + artist_quality,
                recording_title_quality,
                title_quality,
                artist_quality,
            ),
        )
    return (0, *best)


def _track_release_artist_quality(recording, release, plan):
    """Prefer release groups whose credit supports a validated artist split."""
    group = release.get("release-group") or {}
    release_artist_names = [
        *_release_group_artist_names(group),
        *_release_group_artist_names(release),
    ]
    if not release_artist_names:
        return 0

    quality = 0
    for interpretation in plan["interpretations"]:
        artist_query = interpretation["artist"]
        if not artist_query:
            continue
        versions = track_version_intents(interpretation["title"])
        title_quality = max(
            _recording_title_quality(
                recording,
                interpretation["title"],
                versions,
            ),
            _release_title_quality(
                release,
                interpretation["title"],
                versions,
            ),
        )
        recording_artist_quality = _recording_artist_quality(
            recording,
            artist_query,
        )
        resolved_mbid = resolved_artist_mbid(plan, artist_query)
        if resolved_mbid and resolved_mbid in artist_credit_ids(recording):
            recording_artist_quality = 4
        if not title_quality or recording_artist_quality < 2:
            continue
        release_artist_quality = max(
            (
                _text_match_quality(artist_query, name)
                for name in release_artist_names
            ),
            default=0,
        )
        if resolved_mbid and resolved_mbid in {
            *artist_credit_ids(group),
            *artist_credit_ids(release),
        }:
            release_artist_quality = 4
        quality = max(quality, release_artist_quality)
    return quality


def has_strong_recording_match(response, plan):
    for recording in response.get("recordings") or []:
        for interpretation in plan["interpretations"]:
            if not interpretation["artist"]:
                continue
            versions = track_version_intents(interpretation["title"])
            title_quality = max(
                _recording_title_quality(
                    recording,
                    interpretation["title"],
                    versions,
                ),
                max(
                    (
                        _release_title_quality(
                            release,
                            interpretation["title"],
                            versions,
                        )
                        for release in recording.get("releases") or []
                    ),
                    default=0,
                ),
            )
            artist_quality = _recording_artist_quality(
                recording,
                interpretation["artist"],
            )
            if title_quality >= 3 and artist_quality >= 2:
                return True
    return False


def has_exact_literal_recording(response, plan):
    return any(
        strict_recording_title_match(recording, plan["literalTitle"])
        for recording in response.get("recordings") or []
    )


def recording_has_release_group(recording):
    return any((release.get("release-group") or {}).get("id")
               for release in recording.get("releases") or [])


def _track_version_quality(recording, release, intents):
    if not intents:
        return 0
    group = release.get("release-group") or {}
    version_text = normalize_text(" ".join((
        str(recording.get("title") or ""),
        str(recording.get("disambiguation") or ""),
        str(release.get("title") or ""),
        str(release.get("disambiguation") or ""),
        " ".join(str(value) for value in group.get("secondary-types") or []),
    )))
    padded = f" {version_text} "
    return sum(
        any(
            f" {normalize_text(alias)} " in padded
            for alias in TRACK_VERSION_INTENTS[intent]
        )
        for intent in intents
    )


def _track_release_rank(
    recording,
    release,
    recording_position,
    release_position,
    plan,
):
    """Keep text relevance ahead of popularity and edition preferences."""
    group = release.get("release-group") or {}
    secondary_types = [
        str(name).casefold() for name in group.get("secondary-types") or []
    ]
    if "compilation" in secondary_types:
        secondary_type_rank = 2
    elif secondary_types:
        secondary_type_rank = 1
    else:
        secondary_type_rank = 0

    status = str(release.get("status") or "").casefold()
    status_rank = 0 if status == "official" else (1 if not status else 2)
    primary_type = str(group.get("primary-type") or "other").casefold()
    interpretation_quality = _recording_interpretation_quality(
        recording,
        release,
        plan,
    )
    release_artist_quality = (
        0 if interpretation_quality[0] else _track_release_artist_quality(recording, release, plan)
    )
    return (
        (
            *(-value for value in interpretation_quality),
            -release_artist_quality,
            -_track_version_quality(recording, release, plan["versions"]),
        ),
        -_recording_score(recording),
        secondary_type_rank,
        status_rank,
        PRIMARY_RELEASE_TYPE_RANK.get(primary_type, 5),
        release.get("date") or recording.get("first-release-date") or "9999",
        recording_position,
        release_position,
    )


def rank_recording_release_groups(recordings, plan, popularity):
    """Flatten recording releases and retain the best edition per release group."""
    candidates = {}
    for recording_position, recording in enumerate(recordings):
        recording_id = recording_mbid(recording.get("id"))
        recording_popularity = popularity.get(recording_id, 0)
        ranked_releases = []
        for release_position, release in enumerate(recording.get("releases") or []):
            group = release.get("release-group") or {}
            group_id = str(group.get("id") or "").strip()
            if not group_id:
                continue

            rank = _track_release_rank(
                recording,
                release,
                recording_position,
                release_position,
                plan,
            )
            ranked_releases.append((rank, release, group, group_id))

        if recording_popularity:
            ranked_releases.sort(key=lambda item: item[0])
        for position, (rank, release, group, group_id) in enumerate(ranked_releases):
            relevance, *edition_rank = rank
            # Boost one release per recording so a popular track's compilations
            # do not fill the first page.
            rank = (relevance, -recording_popularity if position == 0 else 0, *edition_rank)
            existing = candidates.get(group_id)
            if existing and existing["rank"] <= rank:
                continue

            title = str(
                group.get("title")
                or release.get("title")
                or recording.get("title")
                or "Untitled release"
            ).strip()
            candidates[group_id] = {
                "id": group_id,
                "name": title,
                "artist": (
                    artist_credit_name(group)
                    or artist_credit_name(release)
                    or artist_credit_name(recording)
                ),
                "date": (
                    release.get("date")
                    or recording.get("first-release-date")
                    or ""
                ),
                "type": group.get("primary-type") or "Other",
                "secondaryTypes": [
                    name for name in group.get("secondary-types") or [] if name
                ],
                "disambiguation": "",
                "score": _recording_score(recording),
                "matchedTrack": recording.get("title") or "Untitled track",
                "matchedTrackArtist": artist_credit_name(recording),
                "recordingMbid": recording_id,
                "rank": rank,
            }

    return sorted(candidates.values(), key=lambda item: item["rank"])[
        :SEARCH_RESULT_LIMIT
    ]
