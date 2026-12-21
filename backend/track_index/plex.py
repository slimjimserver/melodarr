"""Server- and section-scoped Plex track inventory and playback lookups."""

from ..search.identity import normalize_isrcs, valid_mbid
from .schema import PLEX_TRACK_COLUMNS


def write_plex_tracks(connection, server_id, tracks, *, replace=False):
    if replace:
        connection.execute("DELETE FROM track_search_plex_tracks WHERE server_id = ?", (server_id,))
        connection.execute("DELETE FROM track_search_plex_isrcs WHERE server_id = ?", (server_id,))
    columns = ", ".join(PLEX_TRACK_COLUMNS.values())
    placeholders = ", ".join("?" for _ in range(len(PLEX_TRACK_COLUMNS) + 1))
    rows = []
    identities = []
    isrc_rows = []
    for track in tracks:
        rating_key = str(track.get("ratingKey") or "")
        if not rating_key:
            continue
        values = []
        for field in PLEX_TRACK_COLUMNS:
            value = track.get(field)
            if field.startswith("musicbrainz"):
                value = str(value).casefold() if valid_mbid(value) else ""
            elif field not in {"durationMs", "trackNumber", "discNumber", "year"}:
                value = str(value or "")
            values.append(value)
        rows.append((server_id, *values))
        identities.append((server_id, rating_key))
        isrc_rows.extend((server_id, rating_key, isrc) for isrc in normalize_isrcs(track.get("isrcs")))
    if not replace:
        connection.executemany(
            "DELETE FROM track_search_plex_isrcs WHERE server_id = ? AND rating_key = ?", identities,
        )
    connection.executemany(
        f"INSERT OR REPLACE INTO track_search_plex_tracks (server_id, {columns}) VALUES ({placeholders})", rows,
    )
    connection.executemany("INSERT OR IGNORE INTO track_search_plex_isrcs VALUES (?, ?, ?)", isrc_rows)


def recording_tracks(connection, server_id, recording_mbid, *, section_ids=None):
    """Use the recording index; never parse the full snapshot on this hot path."""
    return _plex_track_lookup(
        connection,
        server_id, "t.recording_mbid = ?", [recording_mbid.casefold()], section_ids,
        recording_index=True,
    )


def recording_mbids_by_rating_key(connection, server_id, rating_keys):
    """Resolve known queue tracks using their server-scoped primary keys."""
    identities = list(dict.fromkeys(str(value) for value in rating_keys))
    if not identities:
        return {}
    result = {}
    for offset in range(0, len(identities), 500):
        batch = identities[offset:offset + 500]
        placeholders = ', '.join('?' for _ in batch)
        rows = connection.execute(
            "SELECT rating_key, recording_mbid FROM track_search_plex_tracks "
            f"WHERE server_id = ? AND rating_key IN ({placeholders}) "
            "AND recording_mbid != ''", [server_id, *batch],
        )
        result.update((row["rating_key"], row["recording_mbid"]) for row in rows)
    return result


def tracks_by_rating_key(connection, server_id, rating_keys, *, section_ids=None):
    """Resolve queue artwork identities locally, in bounded primary-key batches."""
    identities = list(dict.fromkeys(str(value) for value in rating_keys if value))
    result = {}
    for offset in range(0, len(identities), 500):
        batch = identities[offset : offset + 500]
        tracks = _plex_track_lookup(
            connection,
            server_id,
            f"t.rating_key IN ({', '.join('?' for _ in batch)})",
            batch,
            section_ids,
        )
        result.update((track["ratingKey"], track) for track in tracks)
    return result


def tracks_by_artist(connection, server_id, artist, *, section_ids=None):
    """Return a small exact-name sample before ranked artist results arrive."""
    if not artist.strip() or (section_ids is not None and not section_ids):
        return []
    parameters = [server_id, artist.strip()]
    scope = ""
    if section_ids is not None:
        scope = f"AND section_id IN ({', '.join('?' for _ in section_ids)}) "
        parameters.extend(str(value) for value in section_ids)
    # Match the displayed credit, including tracks with only an album artist.
    # As for title lookup, SQLite can otherwise scan the whole server in
    # rating-key order. Leave space for ranked and requestable results.
    rows = connection.execute(
        "SELECT rating_key FROM track_search_plex_tracks INDEXED BY idx_track_search_plex_artist "
        "WHERE server_id = ? AND COALESCE(NULLIF(track_artist, ''), album_artist) = ? COLLATE NOCASE "
        f"AND plex_key != '' {scope}ORDER BY rating_key LIMIT 8",
        parameters,
    )
    return list(tracks_by_rating_key(
        connection, server_id, [row["rating_key"] for row in rows], section_ids=section_ids,
    ).values())


def tracks_by_title(connection, server_id, titles_and_artists, *, section_ids=None):
    """Find playable Plex tracks for exact title and optional artist queries."""
    if not titles_and_artists or (section_ids is not None and not section_ids):
        return []
    titles = list(dict.fromkeys(title for title, _ in titles_and_artists))
    title_filter = f"title COLLATE NOCASE IN ({', '.join('?' for _ in titles)})"
    conditions = []
    parameters = [server_id, *titles]
    for title, artist in titles_and_artists:
        conditions.append(
            "(title = ? COLLATE NOCASE AND (track_artist = ? COLLATE NOCASE "
            "OR (track_artist = '' AND album_artist = ? COLLATE NOCASE)))"
            if artist else "title = ? COLLATE NOCASE"
        )
        parameters.extend((title, artist, artist) if artist else (title,))
    scope = ""
    if section_ids is not None:
        scope = f"AND section_id IN ({', '.join('?' for _ in section_ids)}) "
        parameters.extend(str(value) for value in section_ids)
    rows = connection.execute(
        "SELECT rating_key FROM track_search_plex_tracks INDEXED BY idx_track_search_plex_title "
        f"WHERE server_id = ? AND {title_filter} AND plex_key != '' "
        f"AND ({' OR '.join(conditions)}) {scope}ORDER BY rating_key LIMIT 100",
        parameters,
    ).fetchall()
    return list(tracks_by_rating_key(
        connection,
        server_id, [row["rating_key"] for row in rows], section_ids=section_ids,
    ).values())


def recording_copy_counts(connection, server_id, recording_mbids, *, section_ids=None):
    """Count playable exact recording copies without loading tracks or ISRCs."""
    identities = list(dict.fromkeys(recording_mbids))
    if not identities or (section_ids is not None and not section_ids):
        return {}
    counts = {}
    for offset in range(0, len(identities), 500):
        batch = identities[offset:offset + 500]
        predicate = f"recording_mbid IN ({', '.join('?' for _ in batch)})"
        parameters = [server_id, *batch]
        if section_ids is not None:
            predicate += f" AND section_id IN ({', '.join('?' for _ in section_ids)})"
            parameters.extend(str(value) for value in section_ids)
        rows = connection.execute(
            "SELECT recording_mbid, COUNT(*) AS copies "
            "FROM track_search_plex_tracks INDEXED BY idx_track_search_plex_recording "
            f"WHERE server_id = ? AND {predicate} AND plex_key != '' "
            "GROUP BY recording_mbid", parameters,
        ).fetchall()
        counts.update((row["recording_mbid"], row["copies"]) for row in rows)
    return counts


def recording_tracks_batch(connection, server_id, recording_mbids, *, section_ids=None):
    """Load full copies in bounded batches for callers that need playback data."""
    identities = list(dict.fromkeys(recording_mbids))
    result = {}
    for offset in range(0, len(identities), 500):
        batch = identities[offset:offset + 500]
        tracks = _plex_track_lookup(
            connection,
            server_id, f"t.recording_mbid IN ({', '.join('?' for _ in batch)})",
            batch, section_ids, recording_index=True,
        )
        for track in tracks:
            result.setdefault(track["musicbrainzRecordingId"], []).append(track)
    return result


def isrc_tracks(connection, server_id, isrc, *, section_ids=None):
    return _plex_track_lookup(
        connection,
        server_id,
        "t.recording_mbid IN (SELECT source.recording_mbid FROM track_search_plex_isrcs i "
        "INDEXED BY idx_track_search_plex_isrc JOIN track_search_plex_tracks source "
        "ON source.server_id = i.server_id AND source.rating_key = i.rating_key "
        "WHERE i.server_id = ? AND i.isrc = ? AND source.recording_mbid != '')",
        [server_id, str(isrc).strip().upper()], section_ids, recording_index=True,
    )


def _plex_track_lookup(connection, server_id, predicate, identities, section_ids, *, recording_index=False):
    parameters = [server_id, *identities]
    if section_ids is not None:
        if not section_ids:
            return []
        predicate += f" AND t.section_id IN ({', '.join('?' for _ in section_ids)})"
        parameters.extend(str(value) for value in section_ids)
    index = " INDEXED BY idx_track_search_plex_recording" if recording_index else ""
    rows = connection.execute(
        f"SELECT t.*, i.isrc FROM track_search_plex_tracks t{index} "
        "LEFT JOIN track_search_plex_isrcs i "
        "ON i.server_id = t.server_id AND i.rating_key = t.rating_key "
        f"WHERE t.server_id = ? AND {predicate} "
        "AND t.plex_key != '' ORDER BY t.rating_key, i.isrc", parameters,
    ).fetchall()
    result = {}
    for row in rows:
        if row["rating_key"] not in result:
            result[row["rating_key"]] = {
                **{field: row[column] for field, column in PLEX_TRACK_COLUMNS.items()},
                "isrcs": [],
            }
        if row["isrc"]:
            result[row["rating_key"]]["isrcs"].append(row["isrc"])
    return list(result.values())
