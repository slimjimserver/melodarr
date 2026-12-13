"""Turn MusicBrainz, Lidarr and Plex documents into compact identity rows."""

import json
import re
import unicodedata
from dataclasses import dataclass, field

from pykakasi import kakasi

from ..search.identity import normalize_text, valid_mbid

SOURCE_MUSICBRAINZ = 1
SOURCE_LIDARR = 2
SOURCE_PLEX = 4
SOURCE_ALIAS_FALLBACK = 8
SOURCE_MUSICBRAINZ_DISCOGRAPHY = 16
SOURCE_MUSICBRAINZ_MASK = SOURCE_MUSICBRAINZ | SOURCE_MUSICBRAINZ_DISCOGRAPHY

_romanizer = kakasi()


def title_keys(value):
    """Keep the original title and its Japanese romanization searchable."""
    title = str(value or "").strip()
    normalized = normalize_text(title)
    if not normalized:
        return set()
    keys = {normalized}
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", title):
        romanized = normalize_text("".join(
            item["hepburn"] for item in _romanizer.convert(title)
        ))
        if romanized:
            keys.add(romanized)
    return keys


def _artist_names(artist):
    names = {
        str(artist.get("name") or "").strip(),
        str(artist.get("sort-name") or artist.get("sortName") or "").strip(),
    }
    names.update(
        str(alias.get("name") or "").strip()
        for alias in artist.get("aliases") or []
        if isinstance(alias, dict)
    )
    normalized = {normalize_text(name) for name in names if normalize_text(name)}
    return {
        value
        for name in normalized
        for value in (name, name.replace(" ", ""))
        if value
    }


def credit_artists(entity):
    artists = []
    for credit in entity.get("artist-credit") or []:
        if not isinstance(credit, dict):
            continue
        artist = credit.get("artist") or {}
        if not isinstance(artist, dict):
            artist = {}
        if credit.get("name") and not artist.get("name"):
            artist = {**artist, "name": credit["name"]}
        artists.append(artist)
    return artists


def _is_latin_text(value):
    letters = [character for character in str(value or "") if character.isalpha()]
    return bool(letters) and all(
        "LATIN" in unicodedata.name(character, "") for character in letters
    )


def _romanized_title(group):
    canonical = str(group.get("title") or "").strip()
    if not canonical or _is_latin_text(canonical):
        return ""
    aliases = [
        alias
        for alias in group.get("aliases") or []
        if isinstance(alias, dict)
        and _is_latin_text(alias.get("name"))
        and str(alias.get("name") or "").strip().casefold() != canonical.casefold()
    ]
    priorities = (
        lambda alias: alias.get("locale") == "en" and alias.get("primary") is True,
        lambda alias: alias.get("locale") == "en",
        lambda alias: alias.get("primary") is True,
        lambda _alias: True,
    )
    for matches in priorities:
        alias = next((item for item in aliases if matches(item)), None)
        if alias:
            return str(alias["name"]).strip()
    return ""


def _metadata_quality(source_mask):
    if source_mask & SOURCE_MUSICBRAINZ_MASK:
        return 3
    if source_mask & SOURCE_LIDARR:
        return 2
    return 1


def compact_group_payload(row, group_artist_rows):
    group_mbid = row["release_group_mbid"]
    try:
        secondary_types = json.loads(row["secondary_types"])
    except (TypeError, json.JSONDecodeError):
        secondary_types = []
    credits = []
    for (candidate_group, artist_mbid), artist_row in group_artist_rows.items():
        if candidate_group != group_mbid:
            continue
        name = artist_row["credit_name"]
        credits.append({
            "name": name,
            "artist": {"id": artist_mbid, "name": name},
        })
    return {
        "id": group_mbid,
        "title": row["title"],
        "artist-credit": credits,
        "primary-type": row["primary_type"],
        "secondary-types": secondary_types,
        "first-release-date": row["first_release_date"],
        "disambiguation": row["disambiguation"],
    }


def _lidarr_group(group_mbid, album):
    artist_mbid = str(album.get("artistMbid") or "").casefold()
    artist_name = str(album.get("artistName") or "").strip()
    credit = {"name": artist_name, "artist": {"name": artist_name}}
    if valid_mbid(artist_mbid):
        credit["artist"]["id"] = artist_mbid
    return {
        "id": group_mbid,
        "title": album.get("title") or "",
        "first-release-date": album.get("releaseDate") or "",
        "primary-type": album.get("type") or "",
        "secondary-types": album.get("secondaryTypes") or [],
        "artist-credit": [credit] if artist_name or valid_mbid(artist_mbid) else [],
    }


def _plex_groups(payload):
    artists_by_rating_key = {
        str(artist.get("ratingKey") or ""): artist
        for artist in payload.get("artists") or []
        if isinstance(artist, dict) and artist.get("ratingKey")
    }
    artists_by_name = {}
    for artist in payload.get("artists") or []:
        if not isinstance(artist, dict):
            continue
        name = normalize_text(artist.get("name"))
        if name:
            artists_by_name.setdefault(name, []).append(artist)
    for album in payload.get("releaseGroups") or []:
        if not isinstance(album, dict):
            continue
        group_mbid = str(album.get("musicbrainzReleaseGroupId") or "").casefold()
        if not valid_mbid(group_mbid):
            continue
        artist = artists_by_rating_key.get(str(album.get("artistRatingKey") or ""))
        if artist is None:
            matches = artists_by_name.get(normalize_text(album.get("artistName")), [])
            artist = matches[0] if len(matches) == 1 else {}
        artist_mbid = str((artist or {}).get("musicbrainzId") or "").casefold()
        artist_name = str(album.get("artistName") or (artist or {}).get("name") or "")
        credit_artist = {"name": artist_name}
        if valid_mbid(artist_mbid):
            credit_artist["id"] = artist_mbid
        release_type = str(album.get("releaseType") or "").strip()
        yield {
            "id": group_mbid,
            "title": album.get("name") or "",
            "first-release-date": str(album.get("year") or ""),
            "primary-type": release_type,
            "secondary-types": [],
            "artist-credit": [{
                "name": artist_name,
                "artist": credit_artist,
            }] if artist_name or valid_mbid(artist_mbid) else [],
        }


def recording_entities(payload):
    if not isinstance(payload, dict):
        return []
    recordings = list(payload.get("recordings") or [])
    if "isrcs" in payload and valid_mbid(payload.get("id")):
        recordings.append(payload)
    for release in [payload, *(payload.get("releases") or [])]:
        for medium in release.get("media") or []:
            for track in medium.get("tracks") or []:
                recording = track.get("recording") or {}
                recordings.append({
                    **recording,
                    "artist-credit": recording.get("artist-credit") or track.get("artist-credit") or [],
                    "length": recording.get("length") or track.get("length"),
                })
    return [recording for recording in recordings if isinstance(recording, dict) and valid_mbid(recording.get("id"))]


@dataclass
class IndexRows:
    """One batch of related identities to merge and write atomically."""

    artist_names: dict[tuple[str, str], int] = field(default_factory=dict)
    relations: dict[tuple[str, str, str, str], int] = field(default_factory=dict)
    group_refs: set[tuple[str, str]] = field(default_factory=set)
    groups: dict[str, dict] = field(default_factory=dict)
    group_artists: dict[tuple[str, str], dict] = field(default_factory=dict)
    alternate_title_keys: set[tuple[str, str, str, str, str]] = field(default_factory=set)

    def add_artist(self, artist, source_mask):
        artist_mbid = str(artist.get("id") or artist.get("musicbrainzId") or "").casefold()
        if not valid_mbid(artist_mbid):
            return
        for name in _artist_names(artist):
            key = (name, artist_mbid)
            self.artist_names[key] = self.artist_names.get(key, 0) | source_mask

    def _add_group_ref(self, group, cache_key):
        group_mbid = str((group or {}).get("id") or "").casefold()
        if valid_mbid(group_mbid) and cache_key:
            self.group_refs.add((group_mbid, cache_key))

    def add_release_group(self, group, source_mask, cache_key=""):
        group_mbid = str((group or {}).get("id") or "").casefold()
        title = str((group or {}).get("title") or "").strip()
        if not valid_mbid(group_mbid) or not title:
            return
        self._add_group_ref(group, cache_key)
        artists = credit_artists(group)
        for artist in artists:
            self.add_artist(artist, source_mask)
        artist_name = " · ".join(
            str(
                credit.get("name")
                or (credit.get("artist") or {}).get("name")
                or ""
            ).strip()
            for credit in group.get("artist-credit") or []
            if isinstance(credit, dict)
        )
        artist_name = " · ".join(name for name in artist_name.split(" · ") if name)
        romanized_title = _romanized_title(group)
        record = {
            "release_group_mbid": group_mbid,
            "title": title,
            "normalized_title": normalize_text(title),
            "romanized_title": romanized_title,
            "normalized_romanized_title": normalize_text(romanized_title),
            "artist_name": artist_name,
            "normalized_artist_name": normalize_text(artist_name),
            "primary_type": str(group.get("primary-type") or "").strip(),
            "secondary_types": json.dumps(
                [str(value) for value in group.get("secondary-types") or [] if value],
                separators=(",", ":"),
            ),
            "first_release_date": str(group.get("first-release-date") or "").strip(),
            "disambiguation": str(group.get("disambiguation") or "").strip(),
            "source_mask": source_mask,
            "metadata_quality": _metadata_quality(source_mask),
        }
        existing = self.groups.get(group_mbid)
        if existing is None:
            self.groups[group_mbid] = record
        else:
            existing["source_mask"] |= source_mask
            if record["metadata_quality"] >= existing["metadata_quality"]:
                for key, value in record.items():
                    if key not in {"source_mask", "release_group_mbid"} and value:
                        existing[key] = value
        for credit in group.get("artist-credit") or []:
            if not isinstance(credit, dict):
                continue
            artist = credit.get("artist") or {}
            artist_mbid = str(artist.get("id") or "").casefold()
            if not valid_mbid(artist_mbid):
                continue
            credit_name = str(credit.get("name") or artist.get("name") or "").strip()
            key = (group_mbid, artist_mbid)
            current = self.group_artists.get(key)
            if current is None:
                self.group_artists[key] = {
                    "credit_name": credit_name,
                    "normalized_credit_name": normalize_text(credit_name),
                    "source_mask": source_mask,
                }
            else:
                current["source_mask"] |= source_mask
                if credit_name:
                    current["credit_name"] = credit_name
                    current["normalized_credit_name"] = normalize_text(credit_name)

    def infer_release_group(self, release):
        """Return one safe cached group match for a legacy release payload."""
        normalized_title = normalize_text((release or {}).get("title"))
        artist_mbids = {
            str(artist.get("id") or "").casefold()
            for artist in credit_artists(release or {})
            if valid_mbid(artist.get("id"))
        }
        if not normalized_title or not artist_mbids:
            return None
        candidates = []
        for group_mbid, row in self.groups.items():
            titles = {
                row["normalized_title"],
                row["normalized_romanized_title"],
            }
            if normalized_title not in titles:
                continue
            group_artist_mbids = {
                artist_mbid
                for candidate_group, artist_mbid in self.group_artists
                if candidate_group == group_mbid
            }
            if artist_mbids.isdisjoint(group_artist_mbids):
                continue
            candidates.append(row)
            if len(candidates) > 1:
                return None
        if len(candidates) != 1:
            return None
        return compact_group_payload(candidates[0], self.group_artists)

    def add_release(self, release, cache_key):
        group = release.get("release-group") or {}
        group_mbid = str(group.get("id") or "").casefold()
        if not valid_mbid(group_mbid):
            return
        self._add_group_ref(group, cache_key)
        self.add_release_group(group, SOURCE_MUSICBRAINZ, cache_key)
        release_artists = credit_artists(release)
        for artist in [*credit_artists(group), *release_artists]:
            self.add_artist(artist, SOURCE_MUSICBRAINZ)

        for medium in release.get("media") or []:
            for track in medium.get("tracks") or []:
                recording = track.get("recording") or {}
                title = normalize_text(track.get("title") or recording.get("title"))
                if not title:
                    continue
                alternate_keys = set()
                for entity in (track, recording):
                    alternate_keys.update(title_keys(entity.get("title")))
                    for alias in entity.get("aliases") or []:
                        if isinstance(alias, dict):
                            alternate_keys.update(title_keys(alias.get("name")))
                recording_mbid = str(recording.get("id") or "").casefold()
                if not valid_mbid(recording_mbid):
                    recording_mbid = ""
                artists = (
                    credit_artists(track)
                    or credit_artists(recording)
                    or release_artists
                    or credit_artists(group)
                )
                for artist in artists:
                    self.add_artist(artist, SOURCE_MUSICBRAINZ)
                    artist_mbid = str(artist.get("id") or "").casefold()
                    if not valid_mbid(artist_mbid):
                        continue
                    key = (title, artist_mbid, recording_mbid, group_mbid)
                    self.relations[key] = (
                        self.relations.get(key, 0) | SOURCE_MUSICBRAINZ
                    )
                    self.alternate_title_keys.update((search_key, *key) for search_key in alternate_keys)

    def harvest_musicbrainz(self, payload, cache_key):
        if not isinstance(payload, dict):
            return
        if payload.get("id") and payload.get("sort-name"):
            self.add_artist(payload, SOURCE_MUSICBRAINZ)
        for artist in credit_artists(payload):
            self.add_artist(artist, SOURCE_MUSICBRAINZ)
        for artist in payload.get("artists") or []:
            if isinstance(artist, dict):
                self.add_artist(artist, SOURCE_MUSICBRAINZ)
        for group in payload.get("release-groups") or []:
            if not isinstance(group, dict):
                continue
            self.add_release_group(group, SOURCE_MUSICBRAINZ, cache_key)
        if payload.get("primary-type") and payload.get("id"):
            self.add_release_group(payload, SOURCE_MUSICBRAINZ, cache_key)
        if payload.get("release-group") and payload.get("media"):
            self.add_release(payload, cache_key)

    def harvest_local_document(self, payload, namespace):
        if not isinstance(payload, dict):
            return
        if namespace == "lidarr-library":
            for artist_mbid, artist in (payload.get("artists") or {}).items():
                if isinstance(artist, dict):
                    self.add_artist({**artist, "id": artist_mbid}, SOURCE_LIDARR)
            for group_mbid, album in (payload.get("albums") or {}).items():
                if isinstance(album, dict):
                    self.add_release_group(_lidarr_group(group_mbid, album), SOURCE_LIDARR)
        elif namespace == "plex-library":
            for artist in payload.get("artists") or []:
                if isinstance(artist, dict):
                    self.add_artist(artist, SOURCE_PLEX)
            for group in _plex_groups(payload):
                self.add_release_group(group, SOURCE_PLEX)
