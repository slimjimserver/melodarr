"""Paced MusicBrainz lookups for external album links and individual editions."""

from collections import defaultdict

import requests

from ..search.identity import valid_mbid
from ..search.planning import lucene_phrase
from . import album_scoring as scoring
from . import musicbrainz


def chunks(values, size=40):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _credit_ids(entity):
    return tuple((credit.get("artist") or {}).get("id") for credit in entity.get("artist-credit") or [])


def _corroborates(album, entity):
    titles = {scoring.identity(album.title), scoring.identity(scoring.base_title(album.title))}
    return bool(titles & scoring.title_identities(entity)) and scoring.artist_identity(entity, album.artist)[0] == 25


def linked_match(album, group, releases):
    """A linked edition can have a different title from its parent group."""
    parent_ids = _credit_ids(group)
    group_matches = _corroborates(album, group)
    if not releases:
        return group_matches
    for release in releases:
        ids = _credit_ids(release)
        if ids and all(ids) and parent_ids and all(parent_ids) and ids != parent_ids:
            continue
        if group_matches or _corroborates(album, release):
            return True
    return False


class Evidence:
    def __init__(self):
        self.stats = {stage: {"logical": 0, "live": 0} for stage in (
            "urlLookup", "releaseMapping", "releaseLookup", "groupHydration", "groupLookup",
            "exactSearch", "releaseTitleSearch", "scoredFallbackSearch")}

    def _request(self, stage, method, *args, **kwargs):
        result = method(*args, priority="background", include_cache_status=True, **kwargs)
        data, cached = result if isinstance(result, tuple) else (result, False)
        self.stats[stage]["logical"] += 1
        self.stats[stage]["live"] += not cached
        return data

    def search(self, stage, query, resource, **kwargs):
        return self._request(stage, musicbrainz.search, query, resource, **kwargs)

    def _by_id(self, kind, mbid):
        # A relationship may be visible before the corresponding search document.
        stage, inc = (("releaseLookup", "release-groups+artist-credits") if kind == "release"
                      else ("groupLookup", "artist-credits+aliases"))
        try:
            entity = self._request(stage, musicbrainz.get, f"/{kind}/{mbid}", inc)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return {}
            raise
        if entity.get("id") != mbid:
            return {}
        if kind == "release-group" and not (entity.get("title") and entity.get("artist-credit")):
            return {}
        return entity

    def _entities(self, ids, kind):
        """Only form queries and lookup paths from validated MusicBrainz IDs."""
        releases = kind == "release"
        field, stage = ("reid", "releaseMapping") if releases else ("rgid", "groupHydration")
        result = {}
        for batch in chunks(sorted(ids)):
            query = f"{field}:(" + " OR ".join(batch) + ")"
            data = self.search(stage, query, "release" if releases else "album", limit=100)
            for entity in data.get(kind + "s") or []:
                if entity.get("id") not in batch:
                    continue
                if releases and not valid_mbid((entity.get("release-group") or {}).get("id")):
                    continue
                if not releases and not (entity.get("title") and entity.get("artist-credit")):
                    continue
                result[entity["id"]] = entity
            for mbid in batch:
                if mbid not in result:
                    result[mbid] = self._by_id(kind, mbid)
        return result

    def links(self, resources):
        """Return only linked resources. An unresolved link blocks weaker text matches."""
        targets = defaultdict(set)
        for batch in chunks(sorted(set(resources))):
            try:
                data = self._request("urlLookup", musicbrainz.lookup_urls, batch)
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    continue
                raise
            for entity in data.get("urls") or [data]:
                url = entity.get("resource")
                if url not in batch:
                    continue
                for relation in entity.get("relations") or []:
                    kind = relation.get("target-type")
                    if kind in ("release", "release-group"):
                        mbid = (relation.get(kind) or {}).get("id")
                        targets[url].add((kind, mbid.lower() if valid_mbid(mbid) else None))

        releases = self._entities({key for links in targets.values() for kind, key in links
                                   if kind == "release" and key}, "release")
        evidence = {}
        for url, links in targets.items():
            group_ids = {key for kind, key in links if kind == "release-group"}
            edition_ids = sorted(key for kind, key in links if kind == "release" and key)
            editions = [releases[key] for key in edition_ids]
            for edition in editions:
                parent = (edition.get("release-group") or {}).get("id")
                group_ids.add(parent.lower() if valid_mbid(parent) else None)
            incomplete = None in group_ids or any(key is None for _, key in links)
            group_ids.discard(None)
            converged = len(group_ids) == 1 and not incomplete
            trace = {"resource": url, "relatedReleaseMbids": edition_ids,
                     "parentReleaseGroupMbids": sorted(group_ids), "converged": converged,
                     "decision": "multiple_parent_groups" if len(group_ids) > 1 else "release_mapping_missing"}
            evidence[url] = (next(iter(group_ids)) if converged else None, editions, trace)

        groups = self._entities({key for key, _, _ in evidence.values() if key}, "release-group")
        return {url: (groups.get(key), editions, trace) for url, (key, editions, trace) in evidence.items()}

    def edition(self, album):
        """Check the actual release title and full credit before following its parent."""
        query = f"release:{lucene_phrase(album.title)} AND artist:{lucene_phrase(album.artist)}"
        data = self.search("releaseTitleSearch", query, "release", limit=100)
        releases = data.get("releases") or []
        trace = {"query": query, "decision": "no_acceptable_candidate"}
        if data.get("count", len(releases)) > len(releases):
            trace["decision"] = "truncated"
            return None, trace
        candidates = defaultdict(list)
        for release in releases:
            if (scoring.identity(album.title) not in scoring.title_identities(release)
                    or scoring.artist_identity(release, album.artist)[0] != 25):
                continue
            parent = (release.get("release-group") or {}).get("id")
            if not valid_mbid(parent):
                trace["decision"] = "incomplete"
                return None, trace
            candidates[parent.lower()].append(release)
        trace["candidateMbids"] = sorted(candidates)
        if len(candidates) > 1:
            trace["decision"] = "ambiguous"
        elif candidates:
            key, editions = next(iter(candidates.items()))
            group = self._entities([key], "release-group")[key]
            if not group:
                trace["decision"] = "incomplete"
            elif group.get("primary-type") not in {"Album", "EP"}:
                trace["decision"] = "type_rejected"
            elif linked_match(album, group, editions):
                trace.update(decision="auto_matched", selectedMbid=key)
                return group, trace
            else:
                trace["decision"] = "artist_conflict"
        return None, trace
