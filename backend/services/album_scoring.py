"""Conservative candidate scoring for external albums.

Only an Album/EP with an identical punctuation-insensitive original or recognized
base title, a credible artist identity, MusicBrainz relevance >= 80, a total
score >= 80, and >= 15 points over the next eligible candidate is automatic.
Scores: title 60 (original) or 50 (known edition base); artist 25 (complete
credited/canonical name) or 18 (primary cast credit); MB relevance 0..10;
Album/EP 5; matching release date 0..5. Dates never penalize an edition of an
older release group. Untyped groups and Singles are never automatic matches.
"""

import re
import unicodedata
from datetime import date

from ..search.identity import valid_mbid
from ..search.planning import lucene_phrase

# Keep unknown qualifiers, especially live, remix and recording versions.
_KNOWN_SUFFIX = re.compile(
    r"\s*(?:[\[(](?:Video Version|spilled|The Til Dawn Edition|"
    r"Original Broadway Cast Recording|Director['’]s Cut|"
    r"Soundtrack from the Netflix Film|deluxe(?: edition| version)?|"
    r"expanded(?: edition)?|(?:\d+(?:st|nd|rd|th) )?anniversary(?: edition)?|"
    r"remaster(?:ed)?(?: \d{4})?)[\])]|\s+-\s+EP)$",
    re.IGNORECASE,
)
_CAMEL_BOUNDARY = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-z])(?=[A-Z])")
MIN_MB_SCORE = 80
MIN_TOTAL_SCORE = 80
MIN_MARGIN = 15


def identity(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    # Symbol-only titles such as + and = must never collapse to the same empty string.
    return "".join(character for character in text if character.isalnum()) or text


def title_identities(entity):
    """Use MusicBrainz's preferred localized titles, excluding search hints."""
    titles = {identity(entity.get("title"))}
    for alias in entity.get("aliases") or []:
        if alias.get("primary") is True and alias.get("locale") and alias.get("type") != "Search hint":
            titles.add(identity(alias.get("name")))
    titles.discard("")
    return titles


def credited_name(group, *, canonical=False):
    return "".join(
        str(((credit.get("artist") or {}).get("name") if canonical else credit.get("name"))
            or credit.get("name") or (credit.get("artist") or {}).get("name") or "")
        + str(credit.get("joinphrase") or "")
        for credit in group.get("artist-credit") or []
    )


def _primary_artist(value, title):
    # A list of performers may be credited to one primary MusicBrainz artist.
    # Do not split ordinary comma-containing solo names such as Tyler, the Creator.
    if "," in value and "&" in value and title.casefold().endswith("(original broadway cast recording)"):
        return value.split(",", 1)[0].strip()
    return value


def base_title(value):
    return _KNOWN_SUFFIX.sub("", value).strip()


def artist_identity(group, artist, *, cast_title=""):
    """Return (points, evidence); aliases apply only to one-artist credits."""
    full = identity(artist)
    credited = identity(credited_name(group))
    canonical = identity(credited_name(group, canonical=True))
    if full and full == credited:
        return 25, "credited_name"
    if full and full == canonical:
        return 25, "canonical_name"
    credits = group.get("artist-credit") or []
    if len(credits) == 1 and isinstance(credits[0], dict):
        mb_artist = credits[0].get("artist") or {}
        if any(alias.get("type") == "Artist name" and identity(alias.get("name")) == full
               for alias in mb_artist.get("aliases") or []):
            return 25, "artist_alias"
    if cast_title:
        primary = identity(_primary_artist(artist, cast_title))
        if primary != full and primary in {credited, canonical}:
            return 18, "primary_cast_credit"
    return 0, "none"


def _query_plan(title, artist):
    base = base_title(title)
    primary = _primary_artist(artist, title)
    query_title = _CAMEL_BOUNDARY.sub(" ", base)
    if query_title != title or primary != artist:
        title_query = f"releasegroup:{lucene_phrase(query_title)}"
        if query_title != base:
            title_query = f"({title_query} OR releasegroup:{lucene_phrase(base)})"
        query = f"{title_query} AND artist:{lucene_phrase(primary)}"
        interpretation = ("recognized_qualifier" if base != title else "original_title")
        if query_title != base:
            interpretation += "+split_compound"
        if primary != artist:
            interpretation += "+primary_artist"
        return {"query": query, "interpretation": interpretation, "plainSearch": False}
    return {"query": f"{title} {artist}", "interpretation": "broader_text", "plainSearch": True}


def _date_bonus(source_date, group_date):
    try:
        source = date.fromisoformat(str(source_date)[:10])
        group = date.fromisoformat(str(group_date)[:10])
    except ValueError:
        return 0
    days = abs((source - group).days)
    return 5 if days <= 30 else 2 if days <= 365 else 0


def score_candidate(group, *, title, artist, source_date=""):
    original = identity(title)
    base = identity(base_title(title))
    titles = title_identities(group)
    title_score = 60 if original in titles else 50 if base in titles else 0
    artist_score, artist_evidence = artist_identity(
        group, artist, cast_title=title)
    try:
        mb_score = max(0, min(100, int(group.get("score") or 0)))
    except (TypeError, ValueError):
        mb_score = 0
    release_type = group.get("primary-type") or ""
    typed = release_type in {"Album", "EP"}
    date_score = _date_bonus(source_date, group.get("first-release-date"))
    total = title_score + artist_score + mb_score // 10 + (5 if typed else 0) + date_score
    return {
        "id": group.get("id", ""), "title": group.get("title", ""),
        "artistCredit": credited_name(group), "canonicalArtist": credited_name(group, canonical=True),
        "releaseType": release_type, "firstReleaseDate": group.get("first-release-date", ""),
        "musicBrainzScore": mb_score, "titleScore": title_score,
        "artistScore": artist_score, "artistEvidence": artist_evidence,
        "dateScore": date_score, "finalScore": total,
        "eligible": bool(group.get("id") and typed and title_score and artist_score
                         and mb_score >= MIN_MB_SCORE),
    }


def resolve(album, search):
    """Return (selected group or None, detailed trace, unresolved classification)."""
    title, artist = album.title, album.artist
    trace = {"sourceTitle": title, "sourceArtist": artist,
             "queries": [], "candidates": [], "candidateMbids": [],
             "bestScore": 0, "runnerUpScore": 0, "decision": "no_acceptable_candidate"}
    plan = _query_plan(title, artist)
    response = search("scoredFallbackSearch", plan["query"], "album",
                      plain_search=plan["plainSearch"], limit=100)
    found = response.get("release-groups") or []
    trace["queries"].append({**plan, "resultCount": len(found)})
    if response.get("count", len(found)) > len(found):
        trace["decision"] = "truncated"
        return None, trace, "ambiguous"
    groups = {group["id"]: group for group in found if valid_mbid(group.get("id")) and group.get("title")}

    scored = [score_candidate(group, title=title, artist=artist,
                              source_date=album.date)
              for group in groups.values()]
    scored.sort(key=lambda candidate: (-candidate["finalScore"], candidate["id"]))
    trace["candidates"] = scored
    trace["candidateMbids"] = [candidate["id"] for candidate in scored]
    eligible = [candidate for candidate in scored if candidate["eligible"]]
    trace["bestScore"] = eligible[0]["finalScore"] if eligible else 0
    trace["runnerUpScore"] = eligible[1]["finalScore"] if len(eligible) > 1 else 0
    if eligible and eligible[0]["finalScore"] >= MIN_TOTAL_SCORE:
        if len(eligible) > 1 and eligible[0]["finalScore"] - eligible[1]["finalScore"] < MIN_MARGIN:
            trace["decision"] = "ambiguous"
            return None, trace, "ambiguous"
        trace["decision"] = "auto_matched"
        trace["selectedMbid"] = eligible[0]["id"]
        return groups[eligible[0]["id"]], trace, "matched"
    if any(candidate["titleScore"] and candidate["artistScore"]
           and candidate["releaseType"] not in {"Album", "EP"} for candidate in scored):
        return None, trace, "invalid_release_type"
    return None, trace, "no_match"
