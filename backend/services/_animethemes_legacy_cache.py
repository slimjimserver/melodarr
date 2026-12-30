"""Decode fresh pre-Rust AnimeThemes caches. This module never makes HTTP requests.

The exact V1 operation texts are cache fingerprints, including whitespace. Legacy
cursor/offset continuations are read only when already present locally.
"""
import json

from ..api_cache import cache_key, cached_json_get

URL = "https://graphql.animethemes.moe/"
PAGE_SIZE = 100
_PAGE_INFO = "pageInfo { hasNextPage endCursor }"
_IMAGE_FIELDS = "facet: facetLocalized link"
_RESOURCE_FIELDS = "id site: siteLocalized link external_id: externalId"
_SERIES_FIELDS = "id name slug"
_SUMMARY_FIELDS = f"""
    id slug title {{ romaji english native }} year
    season: seasonLocalized media_format: formatLocalized synopsis
    images(first: {PAGE_SIZE}) {{ nodes {{ {_IMAGE_FIELDS} }} }}
"""
_PERFORMANCE_FIELDS = "alias as artist { id slug name { main native } }"
_ENTRY_FIELDS = "id episodes notes"
_SONG_FIELDS = f"""
    id title {{ romaji native }}
    performances(first: {PAGE_SIZE}) {{ {_PERFORMANCE_FIELDS} }}
"""
_THEME_FIELDS = f"""
    id type sequence slug song {{ {_SONG_FIELDS} }}
    animethemeentries(first: {PAGE_SIZE}, sort: [ID]) {{ {_ENTRY_FIELDS} }}
"""
_DETAIL_FIELDS = f"""
    {_SUMMARY_FIELDS}
    resources(first: {PAGE_SIZE}) {{ nodes {{ {_RESOURCE_FIELDS} }} {_PAGE_INFO} }}
    series(first: {PAGE_SIZE}) {{ nodes {{ {_SERIES_FIELDS} }} {_PAGE_INFO} }}
    animethemes(first: {PAGE_SIZE}, sort: [ID]) {{ {_THEME_FIELDS} }}
"""
_APPEARANCE_FIELDS = f"id type sequence anime {{ {_SUMMARY_FIELDS} }}"
_ARTIST_SONG_FIELDS = f"""
    id title {{ romaji native }}
    animethemes(first: {PAGE_SIZE}, sort: [ID]) {{ {_APPEARANCE_FIELDS} }}
"""
_ARTIST_PERFORMANCE_FIELDS = f"song {{ {_ARTIST_SONG_FIELDS} }}"
_ARTIST_FIELDS = f"""
    id slug name {{ main native }}
    performances(first: {PAGE_SIZE}) {{ {_ARTIST_PERFORMANCE_FIELDS} }}
"""
_SERIES_ANIME_FIELDS = f"""
    {_SUMMARY_FIELDS} animethemes(first: {PAGE_SIZE}, sort: [ID]) {{ id }}
"""
_SERIES_DETAIL_FIELDS = f"""
    {_SERIES_FIELDS}
    anime(first: {PAGE_SIZE}) {{ nodes {{ {_SERIES_ANIME_FIELDS} }} {_PAGE_INFO} }}
"""
_SEARCH_QUERY = f"""
query MelodarrAnimeSearch($query: String!, $limit: Int!) {{
    search(search: $query, first: $limit) {{ anime {{ {_SUMMARY_FIELDS} }} }}
}}
"""


def _params(query, variables):
    return {"query": query, "variables": json.dumps(variables, sort_keys=True)}


def _entity_query(kind, fields, extra_definitions=()):
    if kind in {"anime", "artist", "series"}:
        definition = "$slug: String!"
        selection = f"entity: {kind}(slug: $slug) {{ {fields} }}"
    else:
        definition = "$id: Int!"
        selection = f"entity: {kind}Pagination(id: $id, first: 1) {{ data {{ {fields} }} }}"
    definitions = ", ".join((definition, *extra_definitions))
    return f"query Melodarr{kind.title()}({definitions}) {{ {selection} }}"


class CacheMiss(Exception):
    pass


def _read(namespace, query, variables):
    doc = cached_json_get(URL, namespace=namespace, params=_params(query, variables),
                          ttl=0, cache_only=True)
    if not isinstance(doc, dict) or doc.get("errors") or not isinstance(doc.get("data"), dict):
        raise CacheMiss
    return doc["data"]


def _entity(kind, identifier, fields, *, namespace, definitions=(), variables=None):
    keyed_by_slug = kind in {"anime", "artist", "series"}
    arguments = {"slug" if keyed_by_slug else "id": identifier, **(variables or {})}
    result = _read(namespace, _entity_query(kind, fields, definitions), arguments)["entity"]
    return result if keyed_by_slug else next(iter(result["data"]), None)


def _collect(entity, kind, identifier, field, fields, *, namespace, connection=False):
    """Complete cursor connections and page-based lists without truncating them."""
    page = entity[field]
    items = []
    seen_pages = set()
    page_number = 1
    while True:
        batch = page["nodes"] if connection else page
        if not isinstance(batch, list):
            raise CacheMiss("Invalid AnimeThemes relationship.")
        marker = json.dumps(page, sort_keys=True)
        if marker in seen_pages:
            raise CacheMiss("AnimeThemes pagination did not advance.")
        seen_pages.add(marker)
        items.extend(batch)
        if connection:
            has_next = page["pageInfo"]["hasNextPage"]
            if has_next is False:
                return items
            cursor = page["pageInfo"]["endCursor"]
            if has_next is not True or not isinstance(cursor, str) or not cursor:
                raise CacheMiss("Invalid AnimeThemes pagination cursor.")
            selection = f"{field}(first: {PAGE_SIZE}, after: $after) {{ nodes {{ {fields} }} {_PAGE_INFO} }}"
            definitions, variables = ("$after: String!",), {"after": cursor}
        else:
            if len(batch) < PAGE_SIZE:
                return items
            page_number += 1
            # Performance pivots do not support a usable ID on all upstream rows.
            sort = "" if field == "performances" else ", sort: [ID]"
            selection = f"{field}(first: {PAGE_SIZE}, page: $page{sort}) {{ {fields} }}"
            definitions, variables = ("$page: Int!",), {"page": page_number}
        parent = _entity(
            kind, identifier, selection, namespace=namespace, definitions=definitions, variables=variables,
        )
        if parent is None:
            raise CacheMiss("AnimeThemes entity disappeared during pagination.")
        page = parent[field]


def anime_cache_key(slug):
    return cache_key("animethemes-detail", URL, _params(
        _entity_query("anime", _DETAIL_FIELDS), {"slug": slug},
    ))


def _connection(items):
    return {"nodes": items, "pageInfo": {"hasNextPage": False, "endCursor": None}}


def read(kind, variables, namespace, *, metadata=False):
    """Return current response shape, or None if *any* required page is absent."""
    try:
        if kind == "search":
            rows = _read(namespace, _SEARCH_QUERY, variables)["search"]["anime"]
            if not isinstance(rows, list):
                return None
            return {"search": {"anime": {"data": rows}}}
        fields = {"anime": _DETAIL_FIELDS, "series": _SERIES_DETAIL_FIELDS, "artist": _ARTIST_FIELDS}[kind]
        slug = variables["slug"]
        entity = _entity(kind, slug, fields, namespace=namespace)
        if entity is None:
            return {"entity": None}
        def items(parent, resource, key, field, select, conn=False):
            return _collect(parent, resource, key, field, select, namespace=namespace, connection=conn)
        if kind == "series":
            nodes = items(entity, kind, slug, "anime", _SERIES_ANIME_FIELDS, True)
            if not metadata:
                nodes = [{**a, "animethemes": items(a, "anime", a["slug"], "animethemes", "id")} for a in nodes]
            entity = {**entity, "title": {"romaji": entity["name"]}, "anime": _connection(nodes)}
        elif kind == "artist":
            staff = []
            for credit in items(entity, kind, slug, "performances", _ARTIST_PERFORMANCE_FIELDS):
                song = credit["song"]
                themes = items(song, "song", song["id"], "animethemes", _APPEARANCE_FIELDS)
                staff.append({**credit, "role": "Performance", "song": {**song, "animethemes": themes}})
            entity = {**entity, "performances": staff, "memberPerformances": []}
        elif not metadata:
            series = items(entity, kind, slug, "series", _SERIES_FIELDS, True)
            resources = items(entity, kind, slug, "resources", _RESOURCE_FIELDS, True)
            themes = []
            for theme in items(entity, kind, slug, "animethemes", _THEME_FIELDS):
                song = theme.get("song")
                if song:
                    credits = items(song, "song", song["id"], "performances", _PERFORMANCE_FIELDS)
                    song = {**song, "performances": [{**c, "role": "Performance"} for c in credits]}
                entries = items(theme, "animetheme", theme["id"], "animethemeentries", _ENTRY_FIELDS)
                themes.append({**theme, "song": song, "animethemeentries": entries})
            entity = {**entity, "resources": _connection(resources), "animethemes": themes,
                      "series": _connection([{**s, "title": {"romaji": s["name"]}} for s in series])}
        return {"entity": entity}
    except (CacheMiss, KeyError, TypeError, ValueError, AttributeError):
        return None
