"""Build bounded album and recording interpretations and MusicBrainz queries."""

import re

from .identity import normalize_text

_INFERRED_ARTIST_QUERY_BOOST = 2
_MAX_ALBUM_QUERY_INTERPRETATIONS = 8
TRACK_VERSION_INTENTS = {
    "radio edit": ("radio edit",),
    "instrumental": ("instrumental",),
    "acoustic": ("acoustic", "unplugged"),
    "remaster": ("remaster", "remastered"),
    "remix": ("remix",),
    "live": ("live",),
    "demo": ("demo",),
}
_ALBUM_INTENT_ALIASES = {
    "soundtrack": ("soundtrack", "ost"),
    "compilation": ("compilation",),
    "album": ("album", "lp"),
    "ep": ("ep",),
    "single": ("single",),
}
_ISRC_PATTERN = re.compile(
    r"^(?:ISRC[\s:-]*)?([A-Z]{2})[-\s]?([A-Z0-9]{3})[-\s]?(\d{2})[-\s]?(\d{5})$",
    re.IGNORECASE,
)


def album_query_interpretations(query):
    """Return the literal query plus bounded, likely title/artist splits."""
    words = str(query or "").split()
    interpretations = [(str(query or "").strip(), "")]
    if len(words) < 2:
        return interpretations
    # Prefer short artist suffixes. They are the most common qualified-album
    # shape and keep pasted or garbage input from producing quadratic URLs.
    split_points = list(range(len(words) - 1, 0, -1))[
        :_MAX_ALBUM_QUERY_INTERPRETATIONS - 1
    ]
    for split_at in split_points:
        interpretations.append((
            " ".join(words[:split_at]),
            " ".join(words[split_at:]),
        ))
    return interpretations


def lucene_phrase(value):
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _lucene_all_words(value):
    return "(" + " AND ".join(
        lucene_phrase(word) for word in normalize_text(value).split()
    ) + ")"


def _lucene_fuzzy_words(value):
    """Allow one edit on substantial title words without broad fuzzy matching."""
    return "(" + " AND ".join(
        f"{word}~1" if len(word) >= 4 else lucene_phrase(word)
        for word in normalize_text(value).split()
    ) + ")"


def album_musicbrainz_query(query):
    """Build one fielded query when an artist suffix can be inferred safely."""
    interpretations = album_query_interpretations(query)
    if len(interpretations) == 1:
        return query, True
    literal_query = interpretations[0][0]
    literal_clause = (
        f"(releasegroup:{lucene_phrase(literal_query)} OR "
        f"releasegroup:{_lucene_all_words(literal_query)} OR "
        f"releasegroup:{_lucene_fuzzy_words(literal_query)})"
    )
    clauses = [literal_clause]
    clauses.extend(
        f"(releasegroup:{lucene_phrase(title)} AND "
        f"artist:{lucene_phrase(artist)})"
        for title, artist in interpretations[1:]
    )
    return " OR ".join(clauses), False


def album_intents(query):
    words = set(normalize_text(query).split())
    return tuple(
        intent
        for intent, aliases in _ALBUM_INTENT_ALIASES.items()
        if words.intersection(aliases)
    )


def album_base_title(query, intents):
    words = normalize_text(query).split()
    ignored = {
        alias
        for intent in intents
        for alias in _ALBUM_INTENT_ALIASES[intent]
    }
    base = " ".join(word for word in words if word not in ignored)
    return base or normalize_text(query)


def normalized_isrc(query):
    match = _ISRC_PATTERN.fullmatch(str(query or "").strip())
    return "".join(match.groups()).upper() if match else ""


def explicit_track_artist(query):
    """Split only unambiguous song/artist separators."""
    value = str(query or "").strip()
    for index, character in enumerate(value):
        if (
            character in "-–—"
            and 0 < index < len(value) - 1
            and value[index - 1].isspace()
            and value[index + 1].isspace()
        ):
            title, artist = value[:index].strip(), value[index + 1:].strip()
            return (title, artist) if title and artist else (value, "")

    for index in range(1, len(value) - 2):
        if (
            value[index:index + 2].lower() == "by"
            and value[index - 1].isspace()
            and value[index + 2].isspace()
        ):
            title, artist = value[:index].strip(), value[index + 2:].strip()
            if not title or not artist:
                return value, ""
            if len(artist.split()) < 2 and " by " not in value:
                return value, ""
            return title, artist
    return value, ""


def track_version_intents(query):
    normalized = normalize_text(query)
    padded = f" {normalized} "
    return tuple(
        intent
        for intent, aliases in TRACK_VERSION_INTENTS.items()
        if any(f" {alias} " in padded for alias in aliases)
    )


def track_base_title(query, intents):
    normalized = normalize_text(query)
    for intent in intents:
        for alias in TRACK_VERSION_INTENTS[intent]:
            normalized = re.sub(
                rf"(?:^|\s){re.escape(alias)}(?:$|\s)",
                " ",
                normalized,
            )
    return " ".join(normalized.split()) or normalize_text(query)


def track_search_plan(query):
    """Describe one MusicBrainz query and the local ranking intent."""
    isrc = normalized_isrc(query)
    if isrc:
        return {
            "query": f"isrc:{isrc}",
            "plainSearch": False,
            "title": "",
            "artist": "",
            "versions": (),
            "isrc": isrc,
            "literalTitle": "",
            "interpretations": (),
            "resolvedArtists": (),
        }

    title, artist = explicit_track_artist(query)
    interpretations = [{
        "title": str(query).strip(),
        "artist": "",
        "source": "literal",
    }]
    if artist:
        interpretations.append({
            "title": title,
            "artist": artist,
            "source": "explicit",
        })
    else:
        words = str(query).split()
        interpretations.extend(
            {
                "title": " ".join(words[:split_at]),
                "artist": " ".join(words[split_at:]),
                "source": "inferred",
            }
            for split_at in range(1, len(words))
        )

    search_query = query
    plain_search = True
    artist_interpretations = [
        interpretation
        for interpretation in interpretations
        if interpretation["artist"]
    ]
    if artist_interpretations:
        artist_clauses = [
            f"((recording:{lucene_phrase(interpretation['title'])} OR "
            f"release:{lucene_phrase(interpretation['title'])}) AND "
            f"(artist:{lucene_phrase(interpretation['artist'])} OR "
            f"artistname:{lucene_phrase(interpretation['artist'])}))"
            for interpretation in artist_interpretations
        ]
        if artist:
            search_query = " OR ".join(artist_clauses)
        else:
            literal_clause = (
                f"(recording:{lucene_phrase(query)} OR "
                f"recording:{_lucene_all_words(query)})"
            )
            boosted_artist_clauses = [
                f"({clause}^{_INFERRED_ARTIST_QUERY_BOOST})"
                for clause in artist_clauses
            ]
            search_query = " OR ".join([
                literal_clause,
                *boosted_artist_clauses,
            ])
        plain_search = False
    versions = track_version_intents(title)
    return {
        "query": search_query,
        "plainSearch": plain_search,
        "title": title,
        "artist": artist,
        "versions": versions,
        "isrc": "",
        "literalTitle": str(query).strip(),
        "interpretations": tuple(interpretations),
        "resolvedArtists": (),
    }


def resolved_artist_mbid(plan, artist_query):
    normalized = normalize_text(artist_query)
    return next((
        resolved["mbid"]
        for resolved in plan.get("resolvedArtists") or ()
        if normalize_text(resolved["artist"]) == normalized
    ), "")


def with_resolved_artist(plan, interpretation, artist_mbid):
    resolved = {
        "title": interpretation["title"],
        "artist": interpretation["artist"],
        "mbid": artist_mbid.casefold(),
    }
    return {
        **plan,
        "resolvedArtists": (
            *(plan.get("resolvedArtists") or ()),
            resolved,
        ),
    }


def artist_mbid_recording_query(title, artist_mbid):
    return (
        f"(recording:{lucene_phrase(title)} OR "
        f"recording:{_lucene_all_words(title)} OR "
        f"release:{lucene_phrase(title)}) AND arid:{artist_mbid}"
    )


def track_title_can_use_popularity(plan):
    return not (plan["artist"] or plan["resolvedArtists"] or plan["versions"] or plan["isrc"])
