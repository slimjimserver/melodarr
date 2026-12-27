"""Read the local index and cached catalog to match artists, tracks and releases."""

import json
import time

from ..search.identity import normalize_isrcs, normalize_text, valid_mbid
from . import metadata
from .metadata import SOURCE_MUSICBRAINZ_DISCOGRAPHY


def recording_search_matches(response, artist_mbid, title):
    """Read a fresh recording-search response without trusting old local rows."""
    artist_mbid = str(artist_mbid or "").casefold()
    normalized = normalize_text(title)
    if not valid_mbid(artist_mbid) or not normalized:
        return []
    matches = set()
    for recording in (response or {}).get("recordings") or []:
        if not isinstance(recording, dict):
            continue
        canonical = normalize_text(recording.get("title"))
        keys = metadata.title_keys(recording.get("title"))
        for alias in recording.get("aliases") or []:
            if isinstance(alias, dict):
                keys.update(metadata.title_keys(alias.get("name")))
        if not canonical or not any(
            f" {normalized}" in f" {key}" for key in keys
        ):
            continue
        for release in recording.get("releases") or []:
            if not isinstance(release, dict):
                continue
            credits = metadata.credit_artists(recording) or metadata.credit_artists(release)
            if artist_mbid not in {
                str(artist.get("id") or "").casefold() for artist in credits
            }:
                continue
            group_id = str((release.get("release-group") or {}).get("id") or "").casefold()
            if valid_mbid(group_id):
                matches.add((canonical, group_id))
    return [
        {"normalized_title": normalized, "release_group_mbid": group_id}
        for normalized, group_id in sorted(matches)
    ]


def cached_recordings_by_isrc(connection, isrc):
    """Return local candidates and whether an exact ISRC lookup covers the full set.

    A lone recording on a cached album is not evidence of ISRC uniqueness.
    """
    rows = connection.execute(
        "SELECT DISTINCT c.value FROM track_search_recording_refs r JOIN api_cache c "
        "ON c.cache_key = r.cache_key WHERE r.isrc = ? AND c.expires_at > ?",
        (isrc, time.time()),
    ).fetchall()
    candidates, complete = {}, False
    for row in rows:
        try:
            payload = json.loads(row["value"])
        except (TypeError, ValueError):
            continue
        entities = metadata.recording_entities(payload)
        if payload.get("isrc") == isrc and payload.get("recording-count", len(entities)) == len(entities):
            # Complete lookup takes precedence over partial album documents.
            return entities, True
        for recording in entities:
            if isrc in normalize_isrcs(recording.get("isrcs")):
                candidates[recording["id"]] = recording
    return list(candidates.values()), complete


def cached_recording_metadata(connection, recording_mbid):
    """Read full recording evidence from existing recording/release documents."""
    rows = connection.execute(
        "SELECT DISTINCT c.value FROM track_search_recording_refs r JOIN api_cache c "
        "ON c.cache_key = r.cache_key WHERE r.recording_mbid = ? AND c.expires_at > ?",
        (recording_mbid.casefold(), time.time()),
    ).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["value"])
        except (TypeError, ValueError):
            continue
        for recording in metadata.recording_entities(payload):
            if recording["id"].casefold() == recording_mbid.casefold() and recording.get("artist-credit") and recording.get("length"):
                return recording
    return None


def cached_musicbrainz_release(connection, release_mbid):
    """Find a fresh, ISRC-capable release document regardless of include spelling."""
    rows = connection.execute(
        "SELECT c.value FROM track_search_release_refs r JOIN api_cache c "
        "ON c.cache_key = r.cache_key WHERE r.release_mbid = ? AND c.expires_at > ? "
        "ORDER BY c.expires_at DESC, c.cache_key",
        (release_mbid.casefold(), time.time()),
    )
    for row in rows:
        try:
            payload = json.loads(row["value"])
        except (TypeError, ValueError):
            continue
        recordings = [
            track.get("recording") or {} for medium in payload.get("media", [])
            for track in medium.get("tracks", [])
        ]
        if recordings and all("isrcs" in recording for recording in recordings):
            return payload
    return None


def resolve_artist(connection, name):
    """Resolve an exact normalized alias only when it identifies one MBID."""
    normalized = normalize_text(name)
    if not normalized:
        return {"status": "miss", "mbid": ""}
    keys = {normalized, normalized.replace(" ", "")}
    placeholders = ",".join("?" for _ in keys)
    rows = connection.execute(
        "SELECT artist_mbid FROM track_search_artist_names "
        f"WHERE normalized_name IN ({placeholders}) "
        "GROUP BY artist_mbid ORDER BY artist_mbid",
        tuple(sorted(keys)),
    ).fetchall()
    mbids = [row["artist_mbid"] for row in rows]
    if len(mbids) == 1:
        return {"status": "unique", "mbid": mbids[0]}
    return {"status": "ambiguous" if mbids else "miss", "mbid": ""}


def exact_track_matches(connection, artist_mbid, normalized):
    """Return deduplicated exact-key relations for one canonical artist."""
    snapshot = connection.execute(
        "SELECT 1 FROM track_search_artist_snapshot_meta WHERE artist_mbid = ?",
        (artist_mbid.casefold(),),
    ).fetchone()
    if snapshot:
        rows = connection.execute(
            "SELECT DISTINCT normalized_title, recording_mbid, "
            "release_group_mbid, ? AS source_mask "
            "FROM track_search_artist_snapshot_tracks "
            "WHERE artist_mbid = ? AND search_key = ? "
            "ORDER BY release_group_mbid, recording_mbid",
            (SOURCE_MUSICBRAINZ_DISCOGRAPHY, artist_mbid.casefold(), normalized),
        ).fetchall()
        return [dict(row) for row in rows]
    rows = connection.execute(
        """
        SELECT relations.normalized_title, relations.recording_mbid,
               relations.release_group_mbid, relations.source_mask
        FROM track_search_title_keys AS keys
        JOIN track_search_relations AS relations
          ON relations.normalized_title = keys.normalized_title
         AND relations.artist_mbid = keys.artist_mbid
         AND relations.recording_mbid = keys.recording_mbid
         AND relations.release_group_mbid = keys.release_group_mbid
        WHERE keys.artist_mbid = ? AND keys.search_key = ?
        ORDER BY relations.release_group_mbid, relations.recording_mbid
        """,
        (artist_mbid.casefold(), normalized),
    ).fetchall()
    return [dict(row) for row in rows]


def search_artist_tracks(connection, artist_mbid, title):
    """Return cached track-title relations for one artist without provider I/O."""
    normalized = normalize_text(title)
    artist_mbid = str(artist_mbid or "").casefold()
    if not normalized or not valid_mbid(artist_mbid):
        return []
    parameters = [artist_mbid, normalized, normalized]
    snapshot = connection.execute(
        "SELECT 1 FROM track_search_artist_snapshot_meta WHERE artist_mbid = ?",
        (artist_mbid,),
    ).fetchone()
    table = (
        "track_search_artist_snapshot_tracks"
        if snapshot else "track_search_title_keys"
    )
    rows = connection.execute(
        f"""
        SELECT normalized_title, release_group_mbid
        FROM {table}
        WHERE artist_mbid = ? AND instr(' ' || search_key, ' ' || ?) > 0
        GROUP BY normalized_title, release_group_mbid
        ORDER BY MIN(CASE WHEN search_key = ? THEN 0 ELSE 1 END),
                 normalized_title, release_group_mbid
        """,
        parameters,
    ).fetchall()
    return [dict(row) for row in rows]


def search_release_groups(connection, title, artist_mbid="", limit=250):
    """Return compact locally known groups matching all normalized title terms."""
    normalized = normalize_text(title)
    if not normalized:
        return []
    artist_mbid = str(artist_mbid or "").casefold()
    if artist_mbid and not valid_mbid(artist_mbid):
        return []
    terms = normalized.split()
    title_conditions = []
    parameters = []
    for field in ("normalized_title", "normalized_romanized_title"):
        title_conditions.append(
            "(" + " AND ".join(f"{field} LIKE ?" for _term in terms) + ")"
        )
        parameters.extend(f"%{term}%" for term in terms)
    artist_condition = ""
    if artist_mbid:
        artist_condition = """
            AND EXISTS (
                SELECT 1 FROM track_search_release_group_artists AS artists
                WHERE artists.release_group_mbid = groups.release_group_mbid
                  AND artists.artist_mbid = ?
            )
        """
        parameters.append(artist_mbid)
    parameters.append(max(1, min(int(limit), 500)))
    rows = connection.execute(
        f"""
        SELECT groups.*
        FROM track_search_release_groups AS groups
        WHERE ({' OR '.join(title_conditions)})
        {artist_condition}
        ORDER BY groups.release_group_mbid
        LIMIT ?
        """,
        parameters,
    ).fetchall()
    group_ids = [row["release_group_mbid"] for row in rows]
    artist_rows = []
    discography_rows = []
    if group_ids:
        placeholders = ",".join("?" for _group_id in group_ids)
        artist_rows = connection.execute(
            "SELECT * FROM track_search_release_group_artists "
            f"WHERE release_group_mbid IN ({placeholders}) "
            "ORDER BY release_group_mbid, artist_mbid",
            group_ids,
        ).fetchall()
        discography_rows = connection.execute(
            "SELECT artist_mbid, release_group_mbid "
            "FROM track_search_artist_discography_groups "
            f"WHERE release_group_mbid IN ({placeholders}) "
            "ORDER BY release_group_mbid, artist_mbid",
            group_ids,
        ).fetchall()
    artists_by_group = {}
    for row in artist_rows:
        artists_by_group.setdefault(row["release_group_mbid"], []).append({
            "name": row["credit_name"],
            "artist": {
                "id": row["artist_mbid"],
                "name": row["credit_name"],
            },
        })
    discography_artists_by_group = {}
    for row in discography_rows:
        discography_artists_by_group.setdefault(
            row["release_group_mbid"],
            [],
        ).append(row["artist_mbid"])
    results = []
    for row in rows:
        aliases = []
        if row["romanized_title"]:
            aliases.append({"name": row["romanized_title"], "locale": "en"})
        credits = artists_by_group.get(row["release_group_mbid"], [])
        if not credits and row["artist_name"]:
            credits = [{
                "name": row["artist_name"],
                "artist": {"name": row["artist_name"]},
            }]
        try:
            secondary_types = json.loads(row["secondary_types"])
        except (TypeError, json.JSONDecodeError):
            secondary_types = []
        results.append({
            "id": row["release_group_mbid"],
            "title": row["title"],
            "aliases": aliases,
            "artist-credit": credits,
            "primary-type": row["primary_type"],
            "secondary-types": secondary_types,
            "first-release-date": row["first_release_date"],
            "disambiguation": row["disambiguation"],
            "romanizedTitle": row["romanized_title"],
            "sourceMask": row["source_mask"],
            "discographyArtistIds": discography_artists_by_group.get(
                row["release_group_mbid"],
                [],
            ),
        })
    return results


def discography_candidates(connection, titles):
    """Read only groups still present in a saved MusicBrainz artist discography."""
    keys = {normalize_text(title) for title in titles}
    keys.discard("")
    if not keys:
        return []
    placeholders = ",".join("?" for _ in keys)
    return connection.execute(
        f"""
        SELECT release_group_mbid AS release_mbid, title, artist_name AS artist_credit,
               first_release_date AS release_date, primary_type AS release_type
        FROM track_search_release_groups AS g
        WHERE normalized_title IN ({placeholders})
          AND EXISTS (SELECT 1 FROM track_search_artist_discography_groups AS d
                      WHERE d.release_group_mbid = g.release_group_mbid)
        """,
        tuple(keys),
    ).fetchall()


def artist_discography_albums(connection, artist_mbid):
    """Read the artist's indexed MusicBrainz albums without refreshing the catalog."""
    return connection.execute(
        "SELECT album.release_group_mbid, album.title, album.first_release_date "
        "FROM track_search_artist_discography_groups AS discography "
        "JOIN track_search_release_groups AS album USING (release_group_mbid) "
        "WHERE discography.artist_mbid = ? AND album.primary_type = 'Album'",
        (artist_mbid,),
    ).fetchall()


def cached_release_groups(connection, wanted):
    """Read group display metadata from raw or compact cached metadata."""
    placeholders = ",".join("?" for _ in wanted)
    rows = connection.execute(
        f"""
        SELECT refs.release_group_mbid, cache.value
        FROM track_search_release_group_refs AS refs
        JOIN api_cache AS cache ON cache.cache_key = refs.cache_key
        WHERE refs.release_group_mbid IN ({placeholders})
        ORDER BY refs.release_group_mbid, refs.cache_key
        """,
        tuple(sorted(wanted)),
    ).fetchall()

    groups = {}
    for row in rows:
        group_mbid = row["release_group_mbid"]
        if group_mbid in groups:
            continue
        try:
            payload = json.loads(row["value"])
        except (TypeError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        candidates = []
        if payload.get("id") == group_mbid and payload.get("primary-type"):
            candidates.append(payload)
        candidates.extend(payload.get("release-groups") or [])
        release_group = payload.get("release-group")
        if isinstance(release_group, dict):
            candidates.append(release_group)
        match = next((
            group
            for group in candidates
            if str(group.get("id") or "").casefold() == group_mbid
        ), None)
        if match is not None and match.get("primary-type"):
            groups[group_mbid] = match

    missing = wanted.difference(groups)
    if missing:
        placeholders = ",".join("?" for _ in missing)
        compact_rows = connection.execute(
            "SELECT * FROM track_search_release_groups "
            f"WHERE release_group_mbid IN ({placeholders}) "
            "ORDER BY release_group_mbid",
            tuple(sorted(missing)),
        ).fetchall()
        artist_rows = connection.execute(
            "SELECT * FROM track_search_release_group_artists "
            f"WHERE release_group_mbid IN ({placeholders}) "
            "ORDER BY release_group_mbid, artist_mbid",
            tuple(sorted(missing)),
        ).fetchall()
        artists_by_group = {}
        for row in artist_rows:
            artists_by_group.setdefault(row["release_group_mbid"], []).append({
                "name": row["credit_name"],
                "artist": {
                    "id": row["artist_mbid"],
                    "name": row["credit_name"],
                },
            })
        for row in compact_rows:
            try:
                secondary_types = json.loads(row["secondary_types"])
            except (TypeError, json.JSONDecodeError):
                secondary_types = []
            aliases = []
            if row["romanized_title"]:
                aliases.append({
                    "name": row["romanized_title"],
                    "locale": "en",
                })
            groups[row["release_group_mbid"]] = {
                "id": row["release_group_mbid"],
                "title": row["title"],
                "aliases": aliases,
                "artist-credit": artists_by_group.get(
                    row["release_group_mbid"],
                    [],
                ),
                "primary-type": row["primary_type"],
                "secondary-types": secondary_types,
                "first-release-date": row["first_release_date"],
                "disambiguation": row["disambiguation"],
            }
    return groups
