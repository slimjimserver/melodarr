"""Text keys and provider identities shared by search and the local index."""

import re
import unicodedata
from uuid import UUID


def normalize_text(value):
    """Return a compact, punctuation-insensitive search key."""
    decomposed = unicodedata.normalize("NFKD", str(value or "").casefold())
    without_marks = "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )
    return " ".join(re.findall(r"[^\W_]+", without_marks, flags=re.UNICODE))


def valid_mbid(value):
    return bool(re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        str(value or "").casefold(),
    ))


def normalize_isrcs(values):
    if not isinstance(values, (list, tuple)):
        return []
    return sorted({str(value).strip().upper() for value in values if str(value or "").strip()})


def recording_mbid(value):
    """Only a resolved recording identity, never a release-group/track ID."""
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def artist_credit_name(entity):
    """Return a readable MusicBrainz artist credit from a search entity."""
    names = [
        str(
            credit.get("name")
            or (credit.get("artist") or {}).get("name")
            or ""
        ).strip()
        for credit in entity.get("artist-credit") or []
    ]
    return " · ".join(name for name in names if name)


def artist_credit_ids(entity):
    return {
        str((credit.get("artist") or {}).get("id") or "").casefold()
        for credit in entity.get("artist-credit") or []
        if isinstance(credit, dict)
        and (credit.get("artist") or {}).get("id")
    }
