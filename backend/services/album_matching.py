"""Match external album metadata independently of provider ranking and availability."""

import re
import time
from collections import defaultdict
from dataclasses import dataclass, field

import requests

from .. import artist_follows, track_search_index
from ..search.identity import valid_mbid
from ..search.planning import lucene_phrase
from . import album_scoring as scoring
from .album_evidence import Evidence, chunks, linked_match


@dataclass(frozen=True)
class Album:
    title: str
    artist: str
    date: str = ""
    # Canonical provider resource, used only as a MusicBrainz lookup key.
    resource: str = ""


@dataclass
class Match:
    album: Album
    group: dict | None = None
    trace: dict = field(default_factory=dict)

    def accept(self, group, stage):
        self.group = group
        self.trace.update(resolution="matched", matchedMbid=group["id"], evidenceStage=stage,
                          matchMethod="fallback" if stage in {"release_title", "scored_fallback"} else "exact")

    def reject(self, reason):
        self.group = None
        self.trace.update(resolution=reason, evidenceStage=reason)


def _catalog_key(title, artist, day):
    return title.strip().casefold(), artist.strip().casefold(), day


def _catalog(pending):
    dates = {m.album.date for m in pending if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", m.album.date)}
    groups = defaultdict(dict)
    if not dates:
        return groups
    titles = {m.album.title for m in pending if m.album.date in dates}
    rows = artist_follows.catalog_releases_on(dates)
    rows.extend(track_search_index.discography_candidates(titles))
    for row in rows:
        if row["release_date"] not in dates:
            continue
        if row["release_type"] not in {"Album", "EP"} or not valid_mbid(row["release_mbid"]):
            continue
        key = _catalog_key(row["title"], row["artist_credit"], row["release_date"])
        mbid = row["release_mbid"].lower()
        groups[key][mbid] = {
            "id": mbid, "title": row["title"], "first-release-date": row["release_date"],
            "primary-type": row["release_type"], "artist-credit": [{"name": row["artist_credit"]}],
        }
    return groups


def _exact(match, groups, catalog):
    """Treat conflicting local and remote identities as ambiguous, even on the same day."""
    album = match.album
    local = catalog.get(_catalog_key(album.title, album.artist, album.date), {})
    candidates = dict(local)
    invalid_type = False
    hits = []
    for group in groups:
        if (not valid_mbid(group.get("id")) or not group.get("title")
                or scoring.identity(album.title) not in scoring.title_identities(group)
                or scoring.artist_identity(group, album.artist)[0] != 25):
            continue
        hits.append({"id": group["id"], "title": group["title"], "type": group.get("primary-type"),
                     "artistCredit": scoring.credited_name(group)})
        if group.get("primary-type") not in {"Album", "EP"}:
            invalid_type = True
            candidates.pop(group["id"].lower(), None)
            continue
        candidates[group["id"].lower()] = group

    match.trace.update(searchCandidates=hits, matchingMbids=sorted(candidates))
    if len(candidates) > 1:
        match.trace["exactResolution"] = "ambiguous"
        match.reject("ambiguous")
    elif candidates:
        mbid, group = next(iter(candidates.items()))
        match.trace["exactResolution"] = "matched"
        match.accept(group, "catalog" if local.get(mbid) is group else "exact_release_group")
    else:
        match.trace["exactResolution"] = "invalid_release_type" if invalid_type else "no_match"


def _exact_batches(batch, evidence, catalog):
    queries = [f"releasegroup:{lucene_phrase(m.album.title)} AND artist:{lucene_phrase(m.album.artist)}"
               for m in batch]
    query = queries[0] if len(queries) == 1 else " OR ".join(f"({q})" for q in queries)
    try:
        data = evidence.search("exactSearch", query, "album", limit=100)
    except requests.HTTPError as exc:
        response = exc.response
        if len(batch) <= 3 or response is None or response.status_code != 503:
            raise
        delay = response.headers.get("Retry-After", "1")
        if not re.fullmatch(r"[0-9]{1,2}", delay) or int(delay) > 10:
            raise
        time.sleep(int(delay))
    else:
        groups = data.get("release-groups") or []
        if data.get("count", len(groups)) <= len(groups):
            for match in batch:
                _exact(match, groups, catalog)
            return
        if len(batch) == 1:
            batch[0].trace["exactResolution"] = "truncated"
            batch[0].reject("ambiguous")
            return
    # One broad title must not hide the other albums in a compound query.
    middle = len(batch) // 2
    _exact_batches(batch[:middle], evidence, catalog)
    _exact_batches(batch[middle:], evidence, catalog)


def _linked(match, link):
    group, editions, trace = link
    trace = dict(trace)
    match.trace["url"] = trace
    if not group:
        match.reject("ambiguous" if trace["decision"] == "multiple_parent_groups" else "no_match")
    elif group.get("primary-type") not in {"Album", "EP"}:
        trace["decision"] = "type_rejected"
        match.reject("invalid_release_type")
    elif not linked_match(match.album, group, editions):
        trace["decision"] = "title_or_artist_conflict"
        match.reject("no_match")
    else:
        trace["decision"] = "auto_matched"
        match.accept(group, "url_release" if editions else "url_release_group")


def _fallback(match, evidence):
    group, edition = evidence.edition(match.album)
    match.trace["releaseTitle"] = edition
    if group:
        match.accept(group, "release_title")
    elif edition["decision"] in {"ambiguous", "truncated", "incomplete", "artist_conflict"}:
        match.reject("ambiguous")
    elif edition["decision"] == "type_rejected":
        match.reject("invalid_release_type")
    else:
        group, trace, resolution = scoring.resolve(match.album, evidence.search)
        trace["exactResolution"] = match.trace["exactResolution"]
        match.trace["fallback"] = trace
        if group:
            match.accept(group, "scored_fallback")
        else:
            if resolution == "no_match" and trace["exactResolution"] == "invalid_release_type":
                resolution = "invalid_release_type"
            match.reject(resolution)


def match_albums(albums, *, evidence=None, allow_partial=False):
    """Return one decision per input in source order. Never replace conflicting links with a guess."""
    evidence = evidence or Evidence()
    albums = list(albums)
    unique = {album: Match(album) for album in albums}
    valid = []
    for match in unique.values():
        if not match.album.title.strip() or not match.album.artist.strip():
            match.reject("missing_source_metadata")
            continue
        match.trace["matchAttempted"] = True
        valid.append(match)

    links = evidence.links(m.album.resource for m in valid if m.album.resource)
    pending = []
    for match in valid:
        if match.album.resource in links:
            _linked(match, links[match.album.resource])
        else:
            pending.append(match)

    catalog = _catalog(pending)
    failures = 0
    for batch in chunks(pending, 6):
        if failures >= 3:
            for match in batch:
                match.reject("not_attempted_after_outage")
            continue
        try:
            _exact_batches(batch, evidence, catalog)
            failures = 0
        except (ValueError, requests.RequestException) as exc:
            if not allow_partial:
                raise
            failures += 1
            for match in batch:
                if "exactResolution" in match.trace:
                    continue
                match.trace["errorType"] = type(exc).__name__
                match.reject("lookup_error")

    for match in pending:
        if "resolution" in match.trace:
            continue
        if failures >= 3:
            match.reject("not_attempted_after_outage")
            continue
        try:
            _fallback(match, evidence)
            failures = 0
        except (ValueError, requests.RequestException) as exc:
            if not allow_partial:
                raise
            failures += 1
            match.trace["errorType"] = type(exc).__name__
            match.reject("lookup_error")
    return [unique[album] for album in albums]
