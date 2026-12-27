"""Conservative AnimeThemes song-to-MusicBrainz mapping.

The resolver deliberately favors a missing mapping over a plausible but wrong
one.  AnimeThemes song identifiers and normalized artist credits form the
stable cache identity, so one resolved theme can be reused by every anime that
features the same song.
"""

import json
import re
import time
import unicodedata
from functools import partial
from uuid import UUID

import requests

from ..api_cache import get_cache_document, set_cache_document
from ..media_urls import release_group_cover_art
from ..storage import db
from . import _anime_title_readings, anime_mapping_registry, musicbrainz

CACHE_SCHEMA_VERSION = 4
CACHE_NAMESPACE = f"anime-musicbrainz-mapping-v{CACHE_SCHEMA_VERSION}"
RESOLVED_CACHE_TTL = 30 * 24 * 60 * 60
AMBIGUOUS_CACHE_TTL = 7 * 24 * 60 * 60
UNMATCHED_CACHE_TTL = 24 * 60 * 60
FAILED_CACHE_TTL = 60 * 60
MAX_SOURCE_ARTISTS = 3
MAX_ARTIST_CANDIDATES = 3
MAX_RECORDING_SEARCHES = 3
MAX_RECORDING_CANDIDATES = 5
MAX_RELEASE_GROUP_CANDIDATES = 8
RELEASE_GROUP_BROWSE_LIMIT = 100
MAX_RELEASE_GROUP_BROWSE_PAGES = 3

_PRIMARY_TYPE_RANK = {
    "single": 0,
    "ep": 1,
    "album": 2,
    "broadcast": 3,
    "other": 4,
}
_LOW_PRIORITY_SECONDARY_TYPES = {"compilation", "live", "djmix", "remix"}
_UNKNOWN_ARTIST_NAMES = {"unknown", "unknownartist"}
_ARTIST_RETRY_REASONS = {
    "artist-not-found", "no-exact-recording", "no-requestable-release",
    "multiple-exact-recordings", "multiple-exact-release-groups", "possible-katakana-spelling",
}
# A description can just say "live". In a song title that word needs
# context, otherwise even "ALIVE" and "Live to Survive" get rejected.
_VERSION_DESCRIPTION = re.compile(
    r"\b(?:live|cover|remix|karaoke|instrumental|acoustic|concert|mv|pv|"
    r"music[\s-]*video|dj[\s-]*mix(?:ed)?|off[\s-]*vocal|re[\s-]*record(?:ed|ing)|"
    r"(?:tv|short)[\s-]*(?:size|edit|ver(?:sion)?|mix))\b"
    r"|(?:TV|テレビ)[\s-]*(?:サイズ|版|バージョン|エディット|用)"
    r"|ショート(?:版|サイズ|バージョン)|ライブ|ライヴ|コンサート|カラオケ|"
    r"インスト(?:ゥルメンタル)?|アコースティック|リミックス|弾き語り|ミュージックビデオ",
    re.IGNORECASE,
)
_TITLE_QUALIFIER = re.compile(r"[\[(【「~〜～:：]|(?:^|\s)[–—-]\s*")
_VERSION_SUFFIX = re.compile(
    r"\s(?:live(?:\s+(?:at|in|from|ver(?:sion)?)\b.*)?|cover|instrumental|karaoke|"
    r"acoustic|remix|off[\s-]*vocal|(?:tv|short)[\s-]*(?:size|edit|ver(?:sion)?|mix)|"
    r"(?:live|cover|instrumental|acoustic|karaoke)\s+ver(?:sion)?)\.?$",
    re.IGNORECASE,
)
_HEPBURN_LONG_VOWELS = {
    "ā": ("aa",),
    "ī": ("ii",),
    "ū": ("uu",),
    "ē": ("ei", "ee"),
    "ō": ("ou", "oo"),
}

# These two mappings were verified against the corresponding MusicBrainz
# release-group pages. They intentionally match the observed AnimeThemes title
# and complete artist credit instead of guessing or depending on numeric song
# IDs. A match is promoted under the numeric ID supplied by AnimeThemes at
# runtime using the registry's insert-if-absent path, so local choices win.
_VERIFIED_SEEDS = (
    {
        "title": "Shayou",
        "artists": ("Yorushika",),
        "target": {
            "releaseGroupId": "6259b4f8-39b2-4b46-98e0-5dd433630abc",
            "releaseGroupTitle": "斜陽",
            "artistName": "ヨルシカ",
            "primaryType": "Single",
            "firstReleaseDate": "2023-05-08",
            "recordingIds": [],
            "artistIds": ["dfc6a151-3792-4695-8fda-f64723eaa788"],
            "preferred": True,
        },
    },
    {
        "title": "Suu Sentimental",
        "artists": ("Lam Kohana",),
        "target": {
            "releaseGroupId": "7dc293e7-192e-4762-9217-db117a2ea705",
            "releaseGroupTitle": "数センチメンタル",
            "artistName": "こはならむ",
            "primaryType": "Single",
            "firstReleaseDate": "2023-04-10",
            "recordingIds": [],
            "artistIds": ["cb9266b4-8537-4687-8763-5129c583be53"],
            "preferred": True,
        },
    },
)


def normalize_text(value):
    """Return a comparison-only Unicode, case, and punctuation-normalized key."""
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    value = "".join(
        character
        for character in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(character)
    )
    return "".join(character for character in value if character.isalnum())


def _is_latin_text(value):
    letters = [character for character in str(value or "") if character.isalpha()]
    return bool(letters) and all(
        "LATIN" in unicodedata.name(character, "") for character in letters
    )


def _comparison_key(value):
    # The legacy cache key folds diacritics. For actual comparisons retain
    # Japanese voicing marks, otherwise か and が would be identical.
    folded = unicodedata.normalize("NFKC", str(value or "")).casefold()
    if _is_latin_text(folded):
        return normalize_text(folded)
    return "".join(character for character in folded if character.isalnum())


def _title_comparison_keys(value):
    """Return exact title keys plus standard Hepburn long-vowel spellings."""
    folded = unicodedata.normalize("NFKC", str(value or "")).casefold()
    variants = {folded}
    for character, replacements in _HEPBURN_LONG_VOWELS.items():
        if character not in folded:
            continue
        variants.update(
            variant.replace(character, replacement)
            for variant in tuple(variants)
            for replacement in replacements
        )
    return {_comparison_key(variant) for variant in variants} - {""}


def _song(theme):
    song = theme.get("song") if isinstance(theme, dict) else None
    return song if isinstance(song, dict) else {}


def _song_titles(theme):
    song = _song(theme)
    titles = (str(song.get(key) or "").strip() for key in ("title", "nativeTitle"))
    return tuple(dict.fromkeys(title for title in titles if title))


def _artist_names(theme):
    names = []
    for artist in _song(theme).get("artists") or []:
        if not isinstance(artist, dict):
            continue
        name = str(artist.get("name") or "").strip()
        if name and _comparison_key(name) not in {_comparison_key(item) for item in names}:
            names.append(name)
    return names


def _has_missing_artist_credit(artists):
    """Return whether artist credits are absent or explicitly unknown."""
    return not artists or any(
        normalize_text(name) in _UNKNOWN_ARTIST_NAMES for name in artists
    )


def _year(value):
    match = re.fullmatch(r"([1-9][0-9]{3})(?:-[0-9]{2}(?:-[0-9]{2})?)?", str(value or "").strip())
    return int(match[1]) if match else None


def theme_mapping_key(theme):
    """Build the version-independent document id for a normalized theme."""
    song = _song(theme)
    source_song_id = str(song.get("id") or "").strip()
    if not source_song_id:
        source_song_id = f"title:{normalize_text(song.get('title'))}"
    artists = _artist_names(theme)
    credits = sorted({normalize_text(name) for name in artists if name})
    identity = {"sourceSongId": source_song_id, "credits": credits}
    # Only uncredited suggestions depend on the production's broadcast year.
    # Credited songs and registry decisions remain shared across appearances.
    year = _year(theme.get("animeYear")) if isinstance(theme, dict) else None
    if year and _has_missing_artist_credit(artists):
        identity["animeYear"] = year
    return json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def cached_mapping(theme):
    """Read a fresh cached mapping for one theme, if present."""
    return _usable_automatic_mapping(get_cache_document(CACHE_NAMESPACE, theme_mapping_key(theme)))


def cache_mapping(theme, mapping):
    """Persist a mapping with a state-appropriate refresh interval."""
    if mapping.get("mappingSource") in {"local", "seed"}:
        return
    ttl = {
        "resolved": RESOLVED_CACHE_TTL,
        "ambiguous": AMBIGUOUS_CACHE_TTL,
        "unmatched": UNMATCHED_CACHE_TTL,
        "failed": FAILED_CACHE_TTL,
    }.get(mapping.get("state"), FAILED_CACHE_TTL)
    if mapping.get("reason") == "artist-recording-catalog-incomplete":
        ttl = 5 * 60
    with db() as connection:
        connection.execute(
            "INSERT INTO anime_automatic_matches VALUES (?, ?, ?, ?) "
            "ON CONFLICT(mapping_key) DO UPDATE SET payload=excluded.payload, "
            "retry_at=excluded.retry_at, updated_at=excluded.updated_at "
            "WHERE anime_automatic_matches.retry_at IS NOT NULL OR excluded.retry_at IS NULL",
            (theme_mapping_key(theme), json.dumps(mapping),
             None if mapping.get("state") == "resolved" else time.time() + ttl, time.time()),
        )
    set_cache_document(CACHE_NAMESPACE, theme_mapping_key(theme), mapping, ttl)
    confirm_unique_single(theme, mapping)


def _mapping_base(theme):
    song = _song(theme)
    return {
        "schemaVersion": CACHE_SCHEMA_VERSION,
        "themeKey": theme_mapping_key(theme),
        "sourceSongId": str(song.get("id") or "").strip(),
        "songTitle": str(song.get("title") or "").strip(),
        "sourceArtists": _artist_names(theme),
        "recordingId": "",
        "recordingTitle": "",
        "artistIds": [],
        "confidence": 0,
        "matchMethod": "",
        "releaseGroups": [],
    }


def _result(theme, state, reason="", **changes):
    result = {**_mapping_base(theme), "state": state, "reason": reason}
    result.update(changes)
    return result


def _document_value(document, *names, default=None):
    if not isinstance(document, dict):
        return default
    for name in names:
        if name in document:
            return document[name]
    return default


def _registry_song_id(theme):
    """Return a valid observed AnimeThemes song ID, without guessing one."""
    value = _song(theme).get("id")
    if isinstance(value, bool):
        return None
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _verified_seed_for(theme):
    title = normalize_text(_song(theme).get("title"))
    artists = tuple(sorted(normalize_text(name) for name in _artist_names(theme)))
    for seed in _VERIFIED_SEEDS:
        seed_artists = tuple(
            sorted(normalize_text(name) for name in seed["artists"])
        )
        if title == normalize_text(seed["title"]) and artists == seed_artists:
            return seed
    return None


def _registry_target_card(target, source_title="", default_scope="unknown"):
    group_id = str(
        _document_value(
            target,
            "releaseGroupId",
            "releaseGroupMbid",
            "release_group_id",
            "release_group_mbid",
            default="",
        )
        or ""
    ).strip()
    title = str(
        _document_value(
            target,
            "releaseGroupTitle",
            "release_group_title",
            default=source_title,
        )
        or source_title
    ).strip()
    source_romanization = (
        str(source_title).strip()
        if source_title
        and _is_latin_text(source_title)
        and not _is_latin_text(title)
        and normalize_text(source_title) != normalize_text(title)
        else ""
    )
    return {
        "id": group_id,
        "name": title,
        "title": title,
        "romanizedTitle": source_romanization
        or musicbrainz.romanized_release_group_title({"title": title}),
        "artist": str(
            _document_value(
                target,
                "artistName",
                "artist_name",
                default="",
            )
            or ""
        ).strip(),
        "date": str(
            _document_value(
                target,
                "firstReleaseDate",
                "first_release_date",
                default="",
            )
            or ""
        ),
        "type": str(
            _document_value(
                target,
                "primaryType",
                "primary_type",
                default="Other",
            )
            or "Other"
        ),
        "mappingScope": str(
            _document_value(
                target,
                "scope",
                "mappingScope",
                "mapping_scope",
                default=default_scope,
            )
            or default_scope
        ),
        "secondaryTypes": [],
        "releaseId": "",
        "coverArt": release_group_cover_art(group_id),
        "preferred": bool(
            _document_value(target, "preferred", "is_preferred", default=False)
        ),
    }


def _mapping_from_registry(theme, document):
    """Project durable registry state into the existing resolver response."""
    provenance = str(document.get("provenance") or "").strip()
    mapping_source = "seed" if provenance == "builtin-seed" else "local"
    match_method = "verified-seed" if mapping_source == "seed" else "local-registry"
    source_title = str(document.get("title") or _song(theme).get("title") or "")
    preferred_document = document.get("preferredTarget") or {}
    preferred_id = str(
        _document_value(
            preferred_document,
            "releaseGroupId",
            "releaseGroupMbid",
            "release_group_id",
            "release_group_mbid",
            default="",
        )
        or ""
    )
    target_documents = [
        target
        for target in document.get("targets") or []
        if isinstance(target, dict)
    ]
    target_documents.sort(
        key=lambda target: (
            0
            if str(
                _document_value(
                    target,
                    "releaseGroupId",
                    "releaseGroupMbid",
                    "release_group_id",
                    "release_group_mbid",
                    default="",
                )
            )
            == preferred_id
            else 1,
            str(
                _document_value(
                    target,
                    "releaseGroupId",
                    "releaseGroupMbid",
                    "release_group_id",
                    "release_group_mbid",
                    default="",
                )
            ),
        )
    )
    groups = [
        _registry_target_card(
            target,
            source_title,
            str(document.get("scope") or "unknown"),
        )
        for target in target_documents
        if _document_value(
            target,
            "releaseGroupId",
            "releaseGroupMbid",
            "release_group_id",
            "release_group_mbid",
        )
    ]
    status = str(document.get("status") or "").casefold()
    if status == "rejected":
        state = "unmatched"
        reason = "registry-rejected"
    elif status == "confirmed" and groups:
        state = "resolved"
        reason = ""
    else:
        state = "ambiguous"
        reason = "registry-proposed"
    preferred = target_documents[0] if target_documents else {}
    recording_ids = _document_value(
        preferred,
        "recordingIds",
        "recordingMbids",
        "recording_ids",
        "recording_mbids",
        default=[],
    )
    if isinstance(recording_ids, str):
        recording_ids = [recording_ids]
    elif not isinstance(recording_ids, (list, tuple)):
        recording_ids = []
    all_recording_ids = set()
    for target in target_documents:
        target_recording_ids = _document_value(
            target,
            "recordingIds",
            "recordingMbids",
            "recording_ids",
            "recording_mbids",
            default=[],
        )
        if isinstance(target_recording_ids, str):
            target_recording_ids = [target_recording_ids]
        if isinstance(target_recording_ids, (list, tuple)):
            all_recording_ids.update(
                str(value) for value in target_recording_ids if value
            )
    artist_ids = _document_value(
        preferred,
        "artistIds",
        "artistMbids",
        "artist_ids",
        "artist_mbids",
        default=[],
    )
    if isinstance(artist_ids, str):
        artist_ids = [artist_ids]
    elif not isinstance(artist_ids, (list, tuple)):
        artist_ids = []
    return _result(
        theme,
        state,
        reason,
        recordingId=(str(recording_ids[0]) if len(recording_ids) == 1 else ""),
        recordingIds=sorted(all_recording_ids),
        recordingTitle=source_title,
        artistIds=sorted({str(value) for value in artist_ids if value}),
        confidence=100 if state == "resolved" else 0,
        matchMethod=match_method,
        mappingSource=mapping_source,
        registryStatus=status,
        registryProvenance=provenance,
        mappingScope=str(document.get("scope") or ""),
        releaseGroups=groups,
    )


def registered_mapping(theme):
    """Return a permanent local mapping, lazily promoting verified seeds."""
    song_id = _registry_song_id(theme)
    if song_id is None:
        return None
    document = anime_mapping_registry.get_mapping(song_id)
    if document is None:
        seed = _verified_seed_for(theme)
        if seed is not None:
            target = seed["target"]
            document = anime_mapping_registry.create_mapping_if_absent(
                song_id,
                title=seed["title"],
                artists=list(seed["artists"]),
                status="confirmed",
                provenance="builtin-seed",
                scope="commercial_full",
                targets=[target],
                preferred_release_group_mbid=target["releaseGroupId"],
            )
    return _mapping_from_registry(theme, document) if document is not None else None


def confirm_unique_single(theme, mapping):
    """Apply the single-release policy without overwriting any reviewed decision."""
    if not mapping or mapping.get("state") != "resolved" or mapping.get("reason"):
        return mapping
    if mapping.get("mappingSource") or mapping.get("registryStatus") or mapping.get("incompleteReleases"):
        return mapping
    if mapping.get("matchMethod") not in {"recording-search", "artist-discography-title"}:
        return mapping
    song_id = _registry_song_id(theme)
    groups = mapping.get("releaseGroups") or []
    if song_id is None or not groups or any(
        not isinstance(group, dict) or str(group.get("type") or "").casefold() not in {"single", "album", "ep"}
        for group in groups
    ):
        return mapping
    singles = {group.get("id"): group for group in groups if str(group.get("type")).casefold() == "single"}
    if len(singles) != 1:
        return mapping
    group = next(iter(singles.values()))
    if not _can_recommend(group):
        return mapping
    recording_id = mapping.get("recordingId")
    if mapping.get("matchMethod") == "recording-search" and not recording_id:
        return mapping
    try:
        group_id = str(UUID(str(group.get("id"))))
        recording_ids = [str(UUID(str(recording_id)))] if recording_id else []
        artist_ids = [str(UUID(str(value))) for value in mapping.get("artistIds") or []]
    except ValueError:
        return mapping
    if not artist_ids:
        return mapping
    document = anime_mapping_registry.create_mapping_if_absent(
        song_id, title=_song(theme).get("title") or "Untitled song",
        artists=_artist_names(theme), status="confirmed", provenance="automatic-unique-single",
        scope="commercial_full", preferred_release_group_mbid=group_id,
        targets=[{"releaseGroupId": group_id, "recordingIds": recording_ids,
                  "artistIds": artist_ids, "releaseGroupTitle": group.get("title") or group.get("name") or "",
                  "artistName": group.get("artist") or " · ".join(_artist_names(theme)),
                  "primaryType": "Single", "firstReleaseDate": group.get("date") or "",
                  "scope": "commercial_full", "preferred": True}],
    )
    if document.get("provenance") == "automatic-unique-single":
        # Keep the original recording evidence and alternatives for inspection.
        with db() as connection:
            connection.execute(
                "INSERT INTO anime_automatic_matches VALUES (?, ?, NULL, ?) "
                "ON CONFLICT(mapping_key) DO UPDATE SET payload=excluded.payload, "
                "retry_at=NULL, updated_at=excluded.updated_at "
                "WHERE anime_automatic_matches.retry_at IS NOT NULL",
                (theme_mapping_key(theme), json.dumps(mapping), time.time()),
            )
    return _mapping_from_registry(theme, document)


def stored_mapping(theme, *, verified_artists=None):
    """Read permanent local state before the expiring automated cache."""
    manual = registered_mapping(theme)
    if manual:
        return manual
    mapping = saved_automatic_mapping(theme) or cached_mapping(theme)
    # An exact artist ID unlocks recording-catalog matching that a name-only
    # search could not try. Keep provider and partial-catalog cooldowns intact.
    if (
        mapping and verified_artists
        and mapping.get("reason") in _ARTIST_RETRY_REASONS
        and set(verified_artists.values()).difference(mapping.get("verifiedArtistIds") or [])
    ):
        return None
    return confirm_unique_single(theme, mapping)


def saved_automatic_mapping(theme):
    """Read original automatic evidence without promoting or changing review state."""
    with db() as connection:
        row = connection.execute(
            "SELECT payload FROM anime_automatic_matches WHERE mapping_key=? "
            "AND (retry_at IS NULL OR retry_at>?)",
            (theme_mapping_key(theme), time.time()),
        ).fetchone()
    return _usable_automatic_mapping(json.loads(row["payload"])) if row else None


def _usable_automatic_mapping(mapping):
    # The former hard cap could never succeed on a retry; discard only that
    # obsolete negative result, in both durable and disposable caches.
    if mapping and mapping.get("reason") == "artist-recording-browse-limit":
        return None
    if mapping and mapping.get("schemaVersion") == 3 and mapping.get("reason") in {
        "no-exact-recording", "no-requestable-release", "missing-artist",
    }:
        return None
    if mapping and mapping.get("schemaVersion") == 2:
        # Reconsider old misses on the next visit or worker run. Keep durable
        # successes, provider backoff and in-progress catalog scans intact.
        if mapping.get("reason") in _ARTIST_RETRY_REASONS | {"missing-artist"}:
            return None
        groups = mapping.get("releaseGroups") or []
        if mapping.get("state") == "resolved" and groups:
            groups = sorted(groups, key=lambda group: _primary_rank(group.get("type")))
            return {**mapping, "releaseGroups": groups, "preferredReleaseGroupId": groups[0]["id"]}
    return mapping


def failed_mapping(theme, reason="provider-error"):
    """Return a safe failure document without serializing provider details."""
    return _result(theme, "failed", reason)


def pending_mapping(theme, *, queued=False):
    """Return a transient public mapping for work not yet persisted."""
    return _result(theme, "pending", "", queued=bool(queued))


def _entity_names(entity):
    names = {
        _comparison_key(entity.get("name")),
        _comparison_key(entity.get("sort-name") or entity.get("sortName")),
    }
    for alias in entity.get("aliases") or []:
        if isinstance(alias, dict):
            names.add(_comparison_key(alias.get("name")))
    romanized = musicbrainz.romanized_artist_name(entity)
    if romanized:
        names.add(_comparison_key(romanized))
    names.discard("")
    return names


def _matches_title(entity, titles, *, catalog=False, credited=False):
    names = [entity.get("title")]
    names.extend(
        alias.get("name") for alias in entity.get("aliases") or [] if isinstance(alias, dict)
    )
    target = set().union(*(_title_comparison_keys(title) for title in titles))
    if any(not target.isdisjoint(_title_comparison_keys(name)) for name in names):
        return True
    # When both sources supply native titles, a generated reading alone
    # cannot disambiguate different words pronounced the same way.
    if any(not _is_latin_text(title) for title in titles):
        return False
    # A translated alias must not hide the original Japanese reading.
    for name in (names if catalog else names[:1]):
        if not name:
            continue
        if not target.isdisjoint(_title_comparison_keys(musicbrainz.romanized_track_title(name))):
            return True
        if credited and _anime_title_readings.matches_alternate_reading(name, target):
            return True
    return False


def _score(entity):
    try:
        return max(0, min(100, int(entity.get("score") or 0)))
    except (TypeError, ValueError):
        return 0


def _lucene_phrase(value):
    value = re.sub(r"([\\\"])", r"\\\1", str(value or ""))
    return f'"{value}"'


def _recording_query(titles):
    clauses = [f"recording:{_lucene_phrase(title)}" for title in titles]
    return clauses[0] if len(clauses) == 1 else f"({' OR '.join(clauses)})"


def _search(query, search_type, **options):
    response = musicbrainz.search(query, search_type, priority="background", **options)
    if not isinstance(response, dict):
        raise ValueError("MusicBrainz returned an invalid search response")
    return response


def _artist_candidates(name, credit):
    names = [name, credit.get("nativeName")]
    targets = {_comparison_key(value) for value in names if value}
    # AnimeThemes commonly uses a Latin artist name while MusicBrainz stores
    # the native-script name as canonical (for example Yorushika / ヨルシカ).
    # Search every exact-name index in one request, then retain only candidates
    # whose returned canonical name, sort name, or alias is an exact match.
    clauses = [
        f"{field}:{_lucene_phrase(value)}"
        for value in dict.fromkeys(names) if value
        for field in ("artist", "alias", "sortname")
    ]
    # A character or stage credit can help retrieve the artist. It cannot
    # establish identity by itself, especially for shared character names.
    for label in (credit.get("alias"), credit.get("as")):
        if label:
            clauses.append(f"alias:{_lucene_phrase(label)}")
    response = _search(f"({' OR '.join(dict.fromkeys(clauses))})", "artist")
    matches = []
    for artist in response.get("artists") or []:
        if not isinstance(artist, dict) or not artist.get("id"):
            continue
        artist_names = _entity_names(artist)
        if targets.isdisjoint(artist_names):
            continue
        matches.append({
            "id": str(artist["id"]),
            "name": str(artist.get("name") or name).strip(),
            "score": _score(artist),
            "names": artist_names,
        })
    matches.sort(key=lambda item: (-item["score"], item["id"]))
    return matches[:MAX_ARTIST_CANDIDATES]


def _recording_credits(recording):
    credits = []
    for credit in recording.get("artist-credit") or []:
        if not isinstance(credit, dict):
            continue
        artist = credit.get("artist") or {}
        names = {
            _comparison_key(credit.get("name")),
            _comparison_key(artist.get("name")),
            _comparison_key(artist.get("sort-name")),
        }
        for alias in artist.get("aliases") or []:
            if isinstance(alias, dict):
                names.add(_comparison_key(alias.get("name")))
        names.discard("")
        credits.append({"id": str(artist.get("id") or ""), "names": names})
    return credits


def _credits_match(source_names, source_candidates, recording):
    credits = _recording_credits(recording)
    if len(credits) != len(source_names):
        return False
    unused = set(range(len(credits)))
    for name, candidates in zip(source_names, source_candidates):
        target_name = _comparison_key(name)
        candidate_ids = {item["id"] for item in candidates}
        matched = next(
            (
                index
                for index in sorted(unused)
                if credits[index]["id"] in candidate_ids
                or (not any(item.get("verified") for item in candidates)
                    and target_name in credits[index]["names"])
            ),
            None,
        )
        if matched is None:
            return False
        unused.remove(matched)
    return not unused


def _has_version_marker(recording):
    if str(recording.get("video")).casefold() in {"true", "1"}:
        return True
    description = unicodedata.normalize("NFKC", str(recording.get("disambiguation") or ""))
    title = unicodedata.normalize("NFKC", str(recording.get("title") or "")).strip()
    return bool(
        _VERSION_DESCRIPTION.search(description)
        or _VERSION_SUFFIX.search(title)
        or any(_VERSION_DESCRIPTION.search(part) for part in _TITLE_QUALIFIER.split(title)[1:])
    )


def _artist_credit_name(entity):
    names = []
    for credit in entity.get("artist-credit") or []:
        if not isinstance(credit, dict):
            continue
        name = str(
            credit.get("name") or (credit.get("artist") or {}).get("name") or ""
        ).strip()
        if name:
            names.append(name)
    return " · ".join(names)


def _primary_rank(primary_type):
    return _PRIMARY_TYPE_RANK.get(str(primary_type or "other").casefold(), 5)


def _special_group(group):
    return any(
        normalize_text(value) in _LOW_PRIORITY_SECONDARY_TYPES
        for value in group.get("secondaryTypes") or []
    )


def _can_recommend(group):
    return not _special_group(group) and normalize_text(group.get("releaseStatus")) in {"", "official"}


def _group_rank(group, *, recording_title="", short=False):
    """Release type always wins. Break ties using evidence for the edition."""
    status = normalize_text(group.get("releaseStatus"))
    status_rank = 0 if status == "official" else (1 if not status else 2)
    return (
        _primary_rank(group.get("type")),
        status_rank,
        _special_group(group),
        short,
        _title_comparison_keys(recording_title).isdisjoint(_title_comparison_keys(group["title"])),
        group.get("date") or "9999",
        group["id"],
    )


def _release_country(release):
    countries = {str(release.get("country") or "").upper()}
    for event in release.get("release-events") or []:
        if isinstance(event, dict):
            area = event.get("area") or {}
            if isinstance(area, dict):
                countries.update(str(code).upper() for code in area.get("iso-3166-1-codes") or [])
    countries.discard("")
    return min(countries, key=lambda code: (code != "JP", code != "XW", code), default="")


def _title_only_rank(group, *, year, recording_title, short=False):
    """Rank evidence for an uncredited song. None excludes an implausible edition."""
    release_year = _year(group.get("date"))
    distance = abs(year - release_year) if year and release_year else None
    country = group.get("country") or ""
    region = 0 if country == "JP" else (1 if country in {"", "XW"} else 2)
    secondary = {normalize_text(value) for value in group.get("secondaryTypes") or []}
    if secondary.intersection({"live", "djmix", "remix"}):
        return None
    # Leave room for delayed releases and reused songs. A distant release
    # with no Japanese edition or title match has only a track name in common.
    same_title = not _title_comparison_keys(recording_title).isdisjoint(_title_comparison_keys(group["title"]))
    if distance is not None and distance > 3 and country != "JP" and not same_title:
        return None
    # Winter themes often come out the previous December. Treat adjacent
    # years as one window before preferring Japanese editions inside it.
    window = 1 if distance is None else (0 if distance <= 1 else 2)
    return (
        _primary_rank(group["type"]), not _can_recommend(group),
        window, region, distance or 0, short, not same_title,
        group.get("date") or "9999",
    )


def _release_groups(recording, *, rank_group=_group_rank):
    candidates = {}
    for release in recording.get("releases") or []:
        if not isinstance(release, dict):
            continue
        group = release.get("release-group") or {}
        group_id = str(group.get("id") or "").strip()
        if not group_id:
            continue
        title = str(
            group.get("title") or release.get("title") or recording.get("title") or ""
        ).strip()
        card = {
            "id": group_id,
            "name": title,
            "title": title,
            "romanizedTitle": musicbrainz.romanized_release_group_title(
                group or {"title": title}
            ),
            "artist": (
                _artist_credit_name(group)
                or _artist_credit_name(release)
                or _artist_credit_name(recording)
            ),
            "date": str(
                release.get("date") or group.get("first-release-date") or recording.get("first-release-date") or ""
            ),
            "type": str(group.get("primary-type") or "Other"),
            "secondaryTypes": [
                str(value) for value in group.get("secondary-types") or [] if value
            ],
            "releaseId": str(release.get("id") or ""),
            "releaseStatus": str(release.get("status") or ""),
            "coverArt": release_group_cover_art(group_id),
        }
        if country := _release_country(release):
            card["country"] = country
        rank = rank_group(card, recording_title=recording.get("title"))
        if rank is None:
            continue
        if group_id not in candidates or rank < candidates[group_id][0]:
            candidates[group_id] = (rank, card)
    ranked = sorted(candidates.values(), key=lambda item: (item[0], item[1]["id"]))
    return [card for _, card in ranked[:MAX_RELEASE_GROUP_CANDIDATES]]


def _recording_candidate(recording, *, rank_group=_group_rank):
    credits = _recording_credits(recording)
    length = recording.get("length")
    return {
        "recordingId": str(recording.get("id") or ""),
        "recordingTitle": str(recording.get("title") or "").strip(),
        "artist": _artist_credit_name(recording),
        "artistIds": sorted({credit["id"] for credit in credits if credit["id"]}),
        "score": _score(recording),
        "length": length if isinstance(length, int) and length > 0 else None,
        "releaseGroups": _release_groups(recording, rank_group=rank_group),
    }


def _release_group_card(group):
    group_id = str(group.get("id") or "").strip()
    title = str(group.get("title") or "").strip()
    return {
        "id": group_id,
        "name": title,
        "title": title,
        "romanizedTitle": musicbrainz.romanized_release_group_title(group),
        "artist": _artist_credit_name(group),
        "date": str(group.get("first-release-date") or ""),
        "type": str(group.get("primary-type") or "Other"),
        "secondaryTypes": [
            str(value) for value in group.get("secondary-types") or [] if value
        ],
        "releaseId": "",
        "coverArt": release_group_cover_art(group_id),
    }


def _browse_artist_release_groups(artist_id):
    """Return a bounded MusicBrainz release-group discography page set."""
    groups = []
    offset = 0
    for _page in range(MAX_RELEASE_GROUP_BROWSE_PAGES):
        response = musicbrainz.get(
            "/release-group",
            "artist-credits+aliases",
            priority="background",
            artist=artist_id,
            limit=RELEASE_GROUP_BROWSE_LIMIT,
            offset=offset,
        )
        if not isinstance(response, dict):
            raise ValueError("MusicBrainz returned an invalid browse response")
        page_groups = [
            group
            for group in response.get("release-groups") or []
            if isinstance(group, dict) and group.get("id")
        ]
        groups.extend(page_groups)
        offset += len(page_groups)
        try:
            total = int(response.get("release-group-count") or 0)
        except (TypeError, ValueError):
            total = 0
        if not page_groups or len(page_groups) < RELEASE_GROUP_BROWSE_LIMIT:
            break
        if total and offset >= total:
            break
    return groups


def _credited_matches(entities, titles, hints, source_artists, source_candidates, *, catalog=False):
    """Keep spelling guesses separate from matches eligible for confirmation."""
    exact, possible = {}, {}
    for entity in entities:
        if _has_version_marker(entity) or not _credits_match(source_artists, source_candidates, entity):
            continue
        if _matches_title(entity, titles, catalog=catalog, credited=True):
            exact[entity["id"]] = entity
        elif hints and _matches_title(entity, hints):
            possible[entity["id"]] = entity
    return list(exact.values()), possible


def _combined_release_groups(recording_candidates, *, rank_group=_group_rank):
    """Flatten ambiguous recordings into a stable user-selectable group list."""
    groups = {}
    longest = max((item.get("length") or 0 for item in recording_candidates), default=0)
    for candidate in recording_candidates:
        # Length is only supporting evidence. A short song can be complete.
        length = candidate.get("length") or 0
        short = 0 < length <= 110_000 and longest >= 2 * length
        for group in candidate.get("releaseGroups") or []:
            rank = rank_group(group, recording_title=candidate["recordingTitle"], short=short)
            if group["id"] not in groups or rank < groups[group["id"]][0]:
                groups[group["id"]] = (rank, group)
    ranked = sorted(groups.values(), key=lambda item: (item[0], item[1]["id"]))
    return [group for _, group in ranked[:MAX_RELEASE_GROUP_CANDIDATES]]


def _recommended_group(groups, recordings=()):
    """Suggest a release independently of recording identity, never confirm it."""
    if not groups:
        return ""
    if recordings:
        identities = {tuple(item["artistIds"]) for item in recordings}
        if len(identities) != 1 or () in identities:
            return ""
    best_type = _primary_rank(groups[0]["type"])
    choices = [group for group in groups if _primary_rank(group["type"]) == best_type]
    if recordings and (len(choices) > 1 or best_type != _PRIMARY_TYPE_RANK["single"]):
        # With competing singles or no single, require one release shared
        # by every plausible recording. Never let a common album beat a single.
        shared = set.intersection(*[
            {group["id"] for group in item["releaseGroups"]} for item in recordings
        ])
        choices = [group for group in choices if group["id"] in shared]
    if len(choices) != 1 or not _can_recommend(choices[0]):
        return ""
    return choices[0]["id"]


def _recording_rank(recording):
    # Preserve a known single before limiting the number of recording lookups.
    types = [
        _primary_rank(release["release-group"].get("primary-type"))
        for release in recording.get("releases") or []
        if isinstance(release, dict) and (release.get("release-group") or {}).get("id")
    ]
    return (
        min(types, default=6),
        -_score(recording),
        str(recording.get("first-release-date") or "9999"),
        str(recording.get("id") or ""),
    )


def _expand_recording_releases(recording):
    """Find singles omitted by search, respecting the background request budget."""
    releases = list(recording.get("releases") or [])
    offset = 0
    for _ in range(MAX_RELEASE_GROUP_BROWSE_PAGES):
        response = musicbrainz.get(
            "/release", "release-groups+artist-credits", recording=recording["id"],
            limit=RELEASE_GROUP_BROWSE_LIMIT, offset=offset, priority="background",
        )
        if not isinstance(response, dict) or not isinstance(response.get("releases"), list):
            raise TypeError("Invalid MusicBrainz recording releases")
        page = response["releases"]
        if response.get("release-offset", offset) != offset:
            raise ValueError("Unexpected MusicBrainz release offset")
        releases.extend(page)
        offset += len(page)
        # A short page can still have a next page. Use the actual row count.
        total = response.get("release-count")
        if (offset >= int(total) if total is not None else len(page) < RELEASE_GROUP_BROWSE_LIMIT):
            return {**recording, "releases": releases}
        if not page:
            raise ValueError("Incomplete MusicBrainz release page")
    return {**recording, "releases": releases, "incompleteReleases": True}


def _visible_recordings(candidates, groups):
    """The browser also displays cards nested under individual recordings."""
    visible = {group["id"] for group in groups}
    result = []
    for item in candidates:
        linked = [group for group in item["releaseGroups"] if group["id"] in visible]
        if linked:
            result.append({**item, "releaseGroups": linked})
    return result


def _title_only_candidates(theme, titles):
    """Return safe user-selectable candidates when artist credits are unknown.

    An exact title alone is never enough to resolve a theme automatically.  It
    only supplies candidates that a user can propose and an admin can confirm.
    """
    year = _year(theme.get("animeYear"))
    query = _recording_query(titles)
    if year:
        # Keep the title mandatory, boosting likely editions within the same
        # search so common names don't fill the provider page with old songs.
        query = (
            f"{query} AND (country:JP^3 OR date:{year}^4 OR "
            f"date:[{year - 1} TO {year + 1}]^2 OR primarytype:single^2 OR {query})"
        )
        response = _search(query, "recording", limit=100)
    else:
        response = _search(query, "recording")
    recordings = {}
    for recording in response.get("recordings") or []:
        if not isinstance(recording, dict) or not recording.get("id"):
            continue
        if not _matches_title(recording, titles):
            continue
        if _has_version_marker(recording):
            continue
        recording_id = str(recording["id"])
        previous = recordings.get(recording_id)
        if previous is None or _score(recording) > _score(previous):
            recordings[recording_id] = recording

    rank_group = partial(_title_only_rank, year=year)
    candidates = [_recording_candidate(item, rank_group=rank_group) for item in recordings.values()]
    requestable = [item for item in candidates if item["releaseGroups"]]
    if requestable:
        # Rank before either cap, including recordings whose search score was
        # low. Keep nested candidates consistent with the cards shown in the UI.
        requestable.sort(key=lambda item: (
            rank_group(item["releaseGroups"][0], recording_title=item["recordingTitle"]),
            -item["score"], item["recordingId"],
        ))
        requestable = requestable[:MAX_RECORDING_CANDIDATES]
        groups = _combined_release_groups(requestable, rank_group=rank_group)
        return _result(
            theme,
            "ambiguous",
            "missing-artist",
            confidence=0,
            matchMethod="title-only-recording-search",
            releaseGroups=groups,
            recordingCandidates=_visible_recordings(requestable, groups),
        )
    if candidates:
        return _result(
            theme,
            "unmatched",
            "no-requestable-release",
            recordingCandidates=candidates[:MAX_RECORDING_CANDIDATES],
        )
    return _result(theme, "unmatched", "missing-artist")


def _recording_catalog(artist_id):
    """Advance at most ten pages, saving progress for all songs by this artist."""
    now = time.time()
    with db() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO anime_recording_catalogs (artist_mbid, generation, updated_at) VALUES (?, ?, ?)",
            (artist_id, now, now),
        )
        connection.execute(
            "UPDATE anime_recording_catalogs SET recordings_json='{}', next_offset=0, complete=0, "
            "generation=?, updated_at=? WHERE artist_mbid=? AND complete=1 AND updated_at<?",
            (now, now, artist_id, now - 86400),
        )
    for _page in range(10):
        with db() as connection:
            row = connection.execute("SELECT * FROM anime_recording_catalogs WHERE artist_mbid=?", (artist_id,)).fetchone()
        records = json.loads(row["recordings_json"])
        if row["complete"]:
            return list(records.values()), True
        offset = row["next_offset"]
        response = musicbrainz.get(
            "/recording", "artist-credits+aliases", artist=artist_id,
            limit=100, offset=offset, priority="background", cache_ttl=86400,
        )
        if not isinstance(response, dict) or not isinstance(response.get("recordings"), list):
            raise ValueError("Invalid MusicBrainz recording catalog response")
        page = response["recordings"]
        total = response.get("recording-count")
        next_offset = offset + len(page)
        if not page and total is not None and offset < int(total):
            raise ValueError("Incomplete MusicBrainz recording catalog page")
        complete = next_offset >= int(total) if total is not None else len(page) < 100
        for recording in page:
            if not isinstance(recording, dict) or not recording.get("id"):
                raise ValueError("Invalid MusicBrainz recording")
            records[str(recording["id"])] = recording
        with db() as connection:
            # A simultaneous request may have advanced this catalog already.
            # Never overwrite its progress or a newer catalog generation.
            connection.execute(
                "UPDATE anime_recording_catalogs SET recordings_json=?, next_offset=?, complete=?, updated_at=? "
                "WHERE artist_mbid=? AND next_offset=? AND generation=?",
                (json.dumps(records), next_offset, int(complete), time.time(),
                 artist_id, offset, row["generation"]),
            )
    with db() as connection:
        row = connection.execute("SELECT * FROM anime_recording_catalogs WHERE artist_mbid=?", (artist_id,)).fetchone()
    return list(json.loads(row["recordings_json"]).values()), bool(row["complete"])


def _spelling_choices(theme, recordings, groups, *, verified):
    """A generated spelling may surface a requestable release, never confirm it."""
    selected = sorted(recordings.values(), key=_recording_rank)[:MAX_RECORDING_CANDIDATES]
    if verified:
        selected = [_expand_recording_releases(item) for item in selected]
    candidates = [_recording_candidate(item) for item in selected]
    candidates = [item for item in candidates if item["releaseGroups"]]
    cards = {group["id"]: _release_group_card(group) for group in groups.values()}
    for card in _combined_release_groups(candidates):
        cards[card["id"]] = card
    if not cards:
        return _result(theme, "unmatched", "no-exact-recording")
    identities = {
        tuple(sorted(credit["id"] for credit in _recording_credits(group) if credit["id"]))
        for group in groups.values()
    }
    identities.update(tuple(item["artistIds"]) for item in candidates)
    ranked = sorted(cards.values(), key=_group_rank)[:MAX_RELEASE_GROUP_CANDIDATES]
    return _result(
        theme, "ambiguous", "possible-katakana-spelling",
        matchMethod="artist-katakana-spelling",
        artistIds=list(next(iter(identities))) if len(identities) == 1 else [],
        releaseGroups=ranked,
        recordingCandidates=_visible_recordings(candidates, ranked),
    )


def verified_artist_credits(theme):
    """Use the same saved identities for page and artist background matching."""
    from . import anime_artist_links

    artists = _song(theme).get("artists") or []
    identities = anime_artist_links.musicbrainz_links(artists)
    return {
        artist["name"]: identities[str(artist["id"])]
        for artist in artists if isinstance(artist, dict) and artist.get("name")
        and str(artist.get("id")) in identities
    }


def _resolve_theme_live(theme, *, verified_artists):
    """Resolve one normalized AnimeThemes theme without reading local state."""
    titles = _song_titles(theme)
    source_artists = _artist_names(theme)
    if not titles:
        return _result(theme, "unmatched", "missing-title")

    try:
        if _has_missing_artist_credit(source_artists):
            return _title_only_candidates(theme, titles)
        if len(source_artists) > MAX_SOURCE_ARTISTS:
            return _result(theme, "unmatched", "too-many-artists")
        credits = {
            str(artist.get("name") or "").strip(): artist
            for artist in _song(theme).get("artists") or [] if isinstance(artist, dict)
        }
        source_candidates = [
            [{"id": verified_artists[name], "name": name, "score": 100,
              "names": {normalize_text(name)}, "verified": True}]
            if name in verified_artists else _artist_candidates(name, credits[name])
            for name in source_artists
        ]
        if any(not candidates for candidates in source_candidates):
            return _result(theme, "unmatched", "artist-not-found")

        # Prefer a verified identity even when it is a featured collaborator.
        # Every returned recording is still checked against all source credits.
        search_candidates = next(
            (items for items in source_candidates if any(item.get("verified") for item in items)),
            source_candidates[0],
        )
        hints = _anime_title_readings.katakana_hints(titles)
        match_credits = partial(
            _credited_matches, titles=titles, hints=hints,
            source_artists=source_artists, source_candidates=source_candidates,
        )
        recordings = {}
        for artist in search_candidates[:MAX_RECORDING_SEARCHES]:
            query = f"{_recording_query(titles + hints)} AND arid:{artist['id']}"
            response = _search(query, "recording")
            for recording in response.get("recordings") or []:
                if not isinstance(recording, dict) or not recording.get("id"):
                    continue
                recording_id = str(recording["id"])
                previous = recordings.get(recording_id)
                if previous is None or _score(recording) > _score(previous):
                    recordings[recording_id] = recording

        exact, possible = match_credits(recordings.values())
        used_artist_recordings = False
        if not exact and verified_artists:
            verified_id = next(item["id"] for item in search_candidates if item.get("verified"))
            records, complete = _recording_catalog(verified_id)
            if not complete:
                return _result(theme, "unmatched", "artist-recording-catalog-incomplete")
            exact, catalog_hints = match_credits(records, catalog=True)
            exact = [{**recording, "score": 100} for recording in exact]
            possible = {**catalog_hints, **possible}
            used_artist_recordings = True
        exact.sort(key=_recording_rank)
        if not exact:
            exact_groups, possible_groups = match_credits(
                group for artist in source_candidates[0][:MAX_ARTIST_CANDIDATES]
                for group in _browse_artist_release_groups(artist["id"])
            )
            if not exact_groups:
                return _spelling_choices(theme, possible, possible_groups, verified=bool(verified_artists))

            group_cards = sorted(map(_release_group_card, exact_groups), key=_group_rank)
            if len(exact_groups) > 1:
                identities = {
                    tuple(sorted(credit["id"] for credit in _recording_credits(group) if credit["id"]))
                    for group in exact_groups
                }
                artist_ids = list(next(iter(identities))) if len(identities) == 1 else []
                return _result(
                    theme,
                    "ambiguous",
                    "multiple-exact-release-groups",
                    matchMethod="artist-discography-title",
                    artistIds=artist_ids,
                    releaseGroups=group_cards[:MAX_RELEASE_GROUP_CANDIDATES],
                    recommendedReleaseGroupId=_recommended_group(group_cards) if artist_ids else "",
                )

            credits = _recording_credits(exact_groups[0])
            return _result(
                theme,
                "resolved",
                "",
                recordingTitle=str(exact_groups[0].get("title") or "").strip(),
                artistIds=sorted(
                    {credit["id"] for credit in credits if credit["id"]}
                ),
                confidence=min(
                    max(item["score"] for item in candidates)
                    for candidates in source_candidates
                ),
                matchMethod="artist-discography-title",
                releaseGroups=group_cards,
                preferredReleaseGroupId=group_cards[0]["id"],
            )

        selected = exact[:MAX_RECORDING_CANDIDATES]
        if verified_artists:
            selected = [_expand_recording_releases(item) for item in selected]
        incomplete = any(item.get("incompleteReleases") for item in selected)
        candidates = [_recording_candidate(item) for item in selected]
        requestable = [item for item in candidates if item["releaseGroups"]]
        if not requestable:
            return _result(
                theme,
                "unmatched",
                "no-requestable-release",
                recordingCandidates=candidates,
            )

        # Search relevance is not recording identity. Two exact recordings
        # can still point to a single useful acquisition target.
        if len(exact) > 1:
            groups = _combined_release_groups(requestable)
            recommendation = (
                _recommended_group(groups, requestable)
                if not incomplete and len(requestable) == len(exact) else ""
            )
            return _result(
                theme,
                "ambiguous",
                "multiple-exact-recordings",
                matchMethod="recording-search",
                recommendedReleaseGroupId=recommendation,
                releaseGroups=groups,
                recordingCandidates=requestable,
            )

        top = requestable[0]
        title_method = "artist-recording-romanization" if used_artist_recordings else "recording-search"
        native_title = _song(theme).get("nativeTitle")
        if native_title and not _title_comparison_keys(native_title).isdisjoint(
            _title_comparison_keys(top["recordingTitle"])
        ):
            title_method = "native-title"
        return _result(
            theme,
            "resolved",
            "",
            recordingId=top["recordingId"],
            recordingTitle=top["recordingTitle"],
            artistIds=top["artistIds"],
            confidence=top["score"],
            matchMethod="recording-search",
            titleMatchMethod=title_method,
            sourceSongTitle=titles[0],
            incompleteReleases=incomplete,
            releaseGroups=top["releaseGroups"],
            preferredReleaseGroupId=top["releaseGroups"][0]["id"],
        )
    except (requests.RequestException, ValueError, TypeError):
        return failed_mapping(theme)


def resolve_theme(theme, *, verified_artists=None):
    """Resolve a theme using registry, cache, then live MusicBrainz lookup."""
    existing = stored_mapping(theme, verified_artists=verified_artists)
    if existing is not None:
        return existing
    if verified_artists is None:
        verified_artists = verified_artist_credits(theme)
    result = _resolve_theme_live(theme, verified_artists=verified_artists)
    if verified_artists and result.get("reason") in _ARTIST_RETRY_REASONS:
        result["verifiedArtistIds"] = sorted(set(verified_artists.values()))
    return confirm_unique_single(theme, result)
