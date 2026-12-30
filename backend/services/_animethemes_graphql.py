"""GraphQL transport and adapters for Melodarr's existing AnimeThemes models.

Queries use variables, and cache identity includes both the query and variables.
Only complete, successful GraphQL responses are allowed into the HTTP cache.
"""

import json

import requests

from ..api_cache import cache_key, cached_json_get
from ..config import USER_AGENT
from ..health import timed_request
from . import _animethemes_legacy_cache as legacy

URL = "https://graphql.animethemes.moe/"
_PAGE_INFO = "pageInfo { hasNextPage endCursor }"
_IMAGE_FIELDS = "facet: facetLocalized link"
_RESOURCE_FIELDS = "id site: siteLocalized link external_id: externalId"
_SERIES_FIELDS = "id slug title { romaji }"
_SUMMARY_FIELDS = f"""
    id slug title {{ romaji english native }} year
    season: seasonLocalized media_format: formatLocalized synopsis
    images {{ nodes {{ {_IMAGE_FIELDS} }} }}
"""
_PERSON_FIELDS = "id slug name { main native }"
_PERFORMANCE_FIELDS = f"role alias as memberAlias memberAs artist {{ {_PERSON_FIELDS} }} member {{ {_PERSON_FIELDS} }}"
_ENTRY_FIELDS = "id episodes notes"
_SONG_FIELDS = f"id title {{ romaji native }} performances: staff {{ {_PERFORMANCE_FIELDS} }}"
_THEME_FIELDS = f"""
    id type sequence slug song {{ {_SONG_FIELDS} }}
    animethemeentries: entries {{ {_ENTRY_FIELDS} }}
"""
_DETAIL_FIELDS = f"""
    {_SUMMARY_FIELDS}
    resources {{ nodes {{ {_RESOURCE_FIELDS} }} {_PAGE_INFO} }}
    series {{ nodes {{ {_SERIES_FIELDS} }} {_PAGE_INFO} }}
    animethemes: themes {{ {_THEME_FIELDS} }}
"""
_APPEARANCE_FIELDS = f"id type sequence anime {{ {_SUMMARY_FIELDS} }}"
_ARTIST_SONG_FIELDS = f"id title {{ romaji native }} animethemes: themes {{ {_APPEARANCE_FIELDS} }}"
_ARTIST_STAFF_FIELDS = f"role song {{ {_ARTIST_SONG_FIELDS} }}"
_ARTIST_FIELDS = f"""
    {_PERSON_FIELDS}
    performances: songStaff {{ {_ARTIST_STAFF_FIELDS} }}
    memberPerformances: memberSongStaff {{ {_ARTIST_STAFF_FIELDS} }}
"""
_SERIES_ANIME_FIELDS = f"{_SUMMARY_FIELDS} animethemes: themes {{ id }}"
_SERIES_DETAIL_FIELDS = f"{_SERIES_FIELDS} anime {{ nodes {{ {_SERIES_ANIME_FIELDS} }} {_PAGE_INFO} }}"
_SEARCH_QUERY = f"""
query MelodarrAnimeSearch($query: String!, $limit: Int!) {{
    search(search: $query, first: $limit) {{ anime {{ data {{ {_SUMMARY_FIELDS} }} }} }}
}}
"""


def _params(query, variables):
    return {"query": query, "variables": json.dumps(variables, sort_keys=True)}


def _post_query(url, *, params, headers, timeout):
    # Reuse the HTTP cache's locking, TTLs and refresh behavior for read-only POSTs.
    return timed_request(
        "AnimeThemes", requests.post,
        url, json={"query": params["query"], "variables": json.loads(params["variables"])},
        headers=headers, timeout=timeout, allow_redirects=False,
    )


def _validate_response(response):
    try:
        payload = response.json()
    except ValueError as exc:
        raise requests.RequestException("Invalid AnimeThemes GraphQL response.") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("errors")
        or not isinstance(payload.get("data"), dict)
    ):
        # Partial data is unsafe for song mappings and must not be cached.
        raise requests.RequestException("AnimeThemes GraphQL request failed.")
    return payload["data"]


def _check_connections(obj):
    # Rust's nested connections are complete, not paginated: they take no
    # first/after args. Never mistake a partial page for a complete relation.
    if isinstance(obj, dict):
        if "pageInfo" in obj and (not isinstance(obj["pageInfo"], dict)
                                  or obj["pageInfo"].get("hasNextPage") is not False):
            raise requests.RequestException("Incomplete AnimeThemes relationship.")
        for value in obj.values():
            _check_connections(value)
    elif isinstance(obj, list):
        for value in obj:
            _check_connections(value)


def _graphql(query, variables, *, namespace, ttl, force_refresh=False, cache_only=False,
             legacy_kind=None, metadata=False):
    params = _params(query, variables)
    if not force_refresh:
        doc = cached_json_get(URL, params=params, namespace=namespace, ttl=ttl, cache_only=True)
        if isinstance(doc, dict) and isinstance(doc.get("data"), dict) and not doc.get("errors"):
            return doc["data"]
        if legacy_kind:
            previous = legacy.read(legacy_kind, variables, namespace, metadata=metadata)
            if previous is not None:
                return previous
    if cache_only:
        return None

    def validate(response):
        data = _validate_response(response)
        _check_connections(data)
        if query == _SEARCH_QUERY:
            section = data.get("search")
            anime = section.get("anime") if isinstance(section, dict) else None
            if not isinstance(anime, dict) or not isinstance(anime.get("data"), list):
                raise requests.RequestException("Invalid AnimeThemes search response.")
        elif "entity" not in data or (data["entity"] is not None and not isinstance(data["entity"], dict)):
            raise requests.RequestException("Invalid AnimeThemes entity response.")
        elif data["entity"] is not None and not metadata:
            # Do not persist broken relations as confirmed empty performer lists.
            entity = data["entity"]
            try:
                if legacy_kind == "artist":
                    for credit in (*entity["performances"], *entity["memberPerformances"]):
                        if not isinstance(credit["role"], str) or not isinstance(credit["song"]["animethemes"], list):
                            raise ValueError
                elif legacy_kind == "anime":
                    for theme in entity["animethemes"]:
                        if not isinstance(theme["animethemeentries"], list):
                            raise ValueError
                        if theme["song"]:
                            for credit in theme["song"]["performances"]:
                                if not isinstance(credit["role"], str) or not isinstance(credit["artist"], dict):
                                    raise ValueError
                    if not all(isinstance(entity[k]["nodes"], list) for k in ("resources", "series")):
                        raise ValueError
                elif legacy_kind == "series" and not isinstance(entity["anime"]["nodes"], list):
                    raise ValueError
            except (KeyError, TypeError, ValueError) as exc:
                raise requests.RequestException("Invalid AnimeThemes relationship.") from exc

    payload = cached_json_get(
        URL, params=params, headers={"User-Agent": USER_AGENT}, namespace=namespace, ttl=ttl,
        force_refresh=force_refresh, request_get=_post_query,
        after_response=validate, cache_response=ttl > 0,
    )
    return payload["data"]


def _entity_query(kind, fields):
    return f"query Melodarr{kind.title()}($slug: String!) {{ entity: {kind}(slug: $slug) {{ {fields} }} }}"


def _entity(kind, slug, fields, **options):
    doc = _graphql(_entity_query(kind, fields), {"slug": slug}, **options)
    return doc["entity"] if doc else None


def _summary(anime):
    """Adapt titles and connections to the provider's established internal shape."""
    title = anime.get("title")
    title = title if isinstance(title, dict) else {}
    return {
        **anime,
        "name": title.get("romaji") or title.get("english") or title.get("native"),
        "synonyms": [value for value in title.values() if value],
        "images": (anime.get("images") or {}).get("nodes", []),
    }


def cached_anime(payload):
    """Read both pre-migration and GraphQL cache documents without doing HTTP."""
    if not isinstance(payload, dict):
        return None
    if isinstance(payload.get("anime"), dict):
        return payload["anime"]
    data = payload.get("data")
    anime = data.get("entity") if isinstance(data, dict) else None
    return _summary(anime) if isinstance(anime, dict) and anime.get("slug") else None


def anime_cache_key(slug):
    return cache_key("animethemes-detail", URL, _params(
        _entity_query("anime", _DETAIL_FIELDS), {"slug": slug},
    ))


def anime_cache_keys(slug):
    return anime_cache_key(slug), legacy.anime_cache_key(slug)


def search(query, limit, *, ttl):
    data = _graphql(_SEARCH_QUERY, {"query": query, "limit": limit}, namespace="animethemes-search",
                    ttl=ttl, legacy_kind="search")
    return {"search": {"anime": [_summary(a) for a in data["search"]["anime"]["data"]
                                if isinstance(a, dict) and a.get("slug")]}}


def _song_titles(song):
    title = song["title"]
    return {"title": title.get("romaji") or title.get("native"), "nativeTitle": title.get("native")}


def _artist_names(artist):
    return {"name": artist["name"]["main"], "nativeName": artist["name"].get("native")}


def _performer(row):
    # The upstream site's own Performances component uses these roles, not
    # composition, lyrics, or arrangement. Never guess a missing role.
    role = (row.get("role") or "").strip().casefold()
    return role == "performance" or "feat" in role


def _series(series):
    return {**series, "name": series["title"]["romaji"]}


def _artists(staff):
    artists, seen = [], set()
    for credit in staff:
        if not _performer(credit):
            continue
        for key, as_key, alias_key in (("artist", "as", "alias"), ("member", "memberAs", "memberAlias")):
            person = credit.get(key)
            if not person:
                continue
            alias, credited_as = credit.get(alias_key), credit.get(as_key)
            identity = (person["id"], credited_as, alias)
            if identity in seen:
                continue
            seen.add(identity)
            artists.append({**person, **_artist_names(person), "alias": alias,
                            "artistsong": {"as": credited_as or alias}})
    return artists


def detail(slug, *, ttl):
    anime = _entity("anime", slug, _DETAIL_FIELDS, namespace="animethemes-detail", ttl=ttl, legacy_kind="anime")
    if anime is None:
        return {"anime": None}
    themes = []
    for theme in anime["animethemes"]:
        song = theme.get("song")
        if song:
            song = {"id": song["id"], **_song_titles(song), "artists": _artists(song["performances"])}
        themes.append({**theme, "song": song})
    return {"anime": {**_summary(anime), "animethemes": themes, "resources": anime["resources"]["nodes"],
                      "series": [_series(row) for row in anime["series"]["nodes"]]}}


def series_detail(slug, *, ttl):
    series = _entity("series", slug, _SERIES_DETAIL_FIELDS, namespace="animethemes-series", ttl=ttl,
                     legacy_kind="series")
    if series is None:
        return {"series": None}
    return {"series": {**_series(series), "anime": [_summary(node) for node in series["anime"]["nodes"]]}}


def _read_resolver_metadata(kind, slug, entity_id, *, cache_only):
    """Read complete cached membership, or one equivalent compact live query."""
    if cache_only:
        namespace = "animethemes-series" if kind == "series" else "animethemes-detail"
        fields = _SERIES_DETAIL_FIELDS if kind == "series" else _DETAIL_FIELDS
    else:
        namespace = "animethemes-resolver-metadata"
        member_fields = f"title {{ romaji english }} images {{ nodes {{ {_IMAGE_FIELDS} }} }}"
        fields = (
            f"id anime {{ nodes {{ {member_fields} }} {_PAGE_INFO} }}"
            if kind == "series" else f"id {member_fields}"
        )
    # The caller caches the completed lookup by ID.
    entity = _entity(kind, slug, fields, namespace=namespace, ttl=0, cache_only=cache_only,
                     legacy_kind=kind if cache_only else None, metadata=True)
    # A missing or recycled slug must not supply a name for the wrong ID.
    if entity is None or (entity_id is not None and str(entity["id"]) != str(entity_id)):
        return None
    nodes = entity["anime"]["nodes"] if kind == "series" else [entity]
    result = []
    for node in nodes:
        title = node["title"]
        if title is not None and (
            not isinstance(title, dict)
            or any(key not in title or (title[key] is not None and not isinstance(title[key], str))
                   for key in ("romaji", "english"))
        ):
            raise requests.RequestException("Invalid AnimeThemes title.")
        connection = node.get("images")
        images = connection.get("nodes") if isinstance(connection, dict) else None
        if not isinstance(images, list) or any(
            not isinstance(image, dict)
            or any(key not in image or (image[key] is not None and not isinstance(image[key], str))
                   for key in ("facet", "link"))
            for image in images
        ):
            # A missing or malformed image field is not a confirmed absence.
            images = None
        result.append({"title": title, "images": images})
    return result


def resolver_metadata(kind, slug, entity_id):
    """Reuse fresh detail pages; otherwise fetch titles and covers together."""
    try:
        cached = _read_resolver_metadata(kind, slug, entity_id, cache_only=True)
    except (KeyError, TypeError, ValueError, requests.RequestException):
        # A malformed/incomplete detail page cannot establish a match.
        cached = None
    if cached is not None and all(node["images"] is not None for node in cached):
        return cached
    try:
        return _read_resolver_metadata(kind, slug, entity_id, cache_only=False)
    except (KeyError, TypeError, ValueError, requests.RequestException):
        if cached is not None:
            # Preserve complete cached titles if only artwork was missing and
            # the refresh failed. Do not treat unavailable artwork as a miss.
            return [{**node, "images": None} for node in cached]
        raise


def artist_detail(slug, *, ttl, force_refresh=False):
    artist = _entity("artist", slug, _ARTIST_FIELDS, namespace="animethemes-artist", ttl=ttl,
                     force_refresh=force_refresh, legacy_kind="artist")
    if artist is None:
        return {"artist": None}
    songs = {}
    for credit in (*artist["performances"], *artist["memberPerformances"]):
        if not _performer(credit):
            continue
        song = credit["song"]
        if song["id"] not in songs:
            songs[song["id"]] = {
                "id": song["id"], **_song_titles(song),
                "animethemes": [{**theme, "anime": _summary(theme["anime"])} for theme in song["animethemes"]],
            }
    return {"artist": {**artist, **_artist_names(artist), "songs": list(songs.values())}}
