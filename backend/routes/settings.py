"""Administrator service configuration and maintenance routes."""

import re
from time import time

import requests
from flask import Blueprint, current_app, jsonify, request

from ..api_cache import cache_stats, clear_cache
from ..artwork_cache import artwork_cache_stats, clear_artwork_cache
from ..detail_cache import invalidate_all as invalidate_detail_payloads
from ..instance_settings import (
    public_instance_settings,
    rotate_api_key,
    save_instance_settings,
)
from ..maintenance import health_summary
from ..responses import api_error, request_json_object
from ..security import admin_required, login_required
from ..services import lastfm, lidarr, musicbrainz
from ..storage import (
    clear_recommendation_cache,
    get_service,
    pending_lidarr_search_stats,
    plex_listen_stats,
    recommendation_cache_stats,
    save_service,
)
from ..storage.lidarr import remove_retrying_lidarr_search, retrying_lidarr_searches
from ..workers import followed_releases
from ..workers import lidarr_library as lidarr_library_worker
from ..workers import lidarr_searches as lidarr_search_worker
from ..workers import plex as plex_worker
from ..workers import plex_history as plex_history_worker
from ..workers import plex_metadata as plex_metadata_worker
from ..workers import recommendations as recommendation_worker
from ._safe_errors import public_exception_message

blueprint = Blueprint("settings", __name__)

_INSTANCE_VALIDATION_MESSAGES = (
    "Request body must be a JSON object.",
    "Melodarr settings contain unsupported fields.",
    "Application title must be text.",
    "Application title must be between 1 and 80 characters.",
    "Application URL must be text.",
    "Application URL must be an absolute HTTP(S) URL.",
)
_MUSICBRAINZ_CONFIG_MESSAGES = (
    "MusicBrainz WS2 base URL must be text.",
    "Enter a MusicBrainz WS2 base URL.",
    "Enter a valid MusicBrainz WS2 base URL.",
    "MusicBrainz WS2 base URL must use HTTP or HTTPS.",
    "MusicBrainz WS2 base URL must not include credentials.",
    "MusicBrainz WS2 base URL must not include a query or fragment.",
    "MusicBrainz request interval must be a whole number from 0 to 60000.",
    "MusicBrainz settings must be a JSON object.",
    "MusicBrainz user agent must be text.",
    "Enter a MusicBrainz user agent.",
    "MusicBrainz user agent must be 512 characters or fewer.",
)
_MUSICBRAINZ_INCOMPATIBLE_MESSAGES = (
    "MusicBrainz redirected the WS2 test request. Use the final WS2 base URL.",
    "The server did not return valid MusicBrainz WS2 JSON.",
    "The server responded, but it did not return a compatible MusicBrainz WS2 recording.",
    "MusicBrainz redirected the WS2 search test request. Use the final WS2 base URL.",
    "Direct MusicBrainz lookups work, but search is unavailable. If this is a self-hosted server, check that its search/Solr service is running and reachable from the MusicBrainz web service.",
    "The server did not return valid MusicBrainz WS2 search JSON.",
    "The server responded, but it did not return a compatible MusicBrainz WS2 artist search.",
)

CACHE_NAMES = {
    "musicbrainz-search": "MusicBrainz Search",
    "musicbrainz-metadata": "MusicBrainz Metadata",
    "musicbrainz-artist-revalidation": "MusicBrainz Artist Revalidation",
    "listenbrainz-metadata": "ListenBrainz Metadata",
    "lastfm": "Last.fm",
    "lidarr-options": "Lidarr Options",
    "lidarr-library": "Lidarr Library Availability",
    "lidarr-artist-metadata": "Lidarr Artist Metadata",
    "plex-library": "Plex Library Inventory",
    "plex-guid": "Plex GUID Mappings",
}


@blueprint.get("/api/health")
@admin_required
def health():
    return jsonify({"lidarr": bool(get_service("lidarr")), "plex": bool(get_service("plex"))})


@blueprint.get("/api/settings")
@admin_required
def settings():
    lidarr_config = get_service("lidarr")
    plex_config = get_service("plex")
    lastfm_config = get_service("lastfm") or {}
    musicbrainz_config = musicbrainz.configuration()
    return jsonify({
        "melodarr": public_instance_settings(
            current_app.config.get("AUTOMATION_API_KEY", ""),
            managed_by_environment=current_app.config.get(
                "AUTOMATION_API_KEY_MANAGED_BY_ENVIRONMENT", False
            ),
        ),
        "lidarr": {
            "configured": bool(lidarr_config),
            "url": lidarr_config.get("url", "") if lidarr_config else "",
            "externalUrl": lidarr_config.get("externalUrl", "") if lidarr_config else "",
            "defaults": lidarr_config.get("defaults", {}) if lidarr_config else {},
        },
        "plex": {
            "configured": bool(plex_config),
            "url": plex_config.get("url", "") if plex_config else "",
            "serverName": plex_config.get("serverName", "") if plex_config else "",
            "libraries": plex_config.get("libraries", []) if plex_config else [],
            "librarySectionIds": plex_config.get("librarySectionIds", []) if plex_config else [],
        },
        "lastfm": {
            "configured": bool(
                str(lastfm_config.get("apiKey") or "").strip()
            ),
        },
        "musicbrainz": musicbrainz_config,
    })


@blueprint.post("/api/settings/melodarr")
@admin_required
def configure_melodarr():
    """Save instance identity while leaving its generated key untouched."""
    try:
        save_instance_settings(request_json_object())
    except ValueError as exc:
        return api_error(public_exception_message(
            exc, _INSTANCE_VALIDATION_MESSAGES, "Could not save Melodarr settings.",
            context="Melodarr settings",
        ))
    return jsonify({
        "message": "Melodarr settings saved.",
        "melodarr": public_instance_settings(
            current_app.config.get("AUTOMATION_API_KEY", ""),
            managed_by_environment=current_app.config.get(
                "AUTOMATION_API_KEY_MANAGED_BY_ENVIRONMENT", False
            ),
        ),
    })


@blueprint.post("/api/settings/melodarr/api-key/regenerate")
@admin_required
def regenerate_melodarr_api_key():
    """Rotate the machine credential unless an environment override owns it."""
    if current_app.config.get("AUTOMATION_API_KEY_MANAGED_BY_ENVIRONMENT"):
        return api_error(
            "The API key is managed by MELODARR_AUTOMATION_API_KEY and cannot "
            "be regenerated here.",
            409,
        )
    current_app.config["AUTOMATION_API_KEY"] = rotate_api_key()
    return jsonify({
        "message": "API key regenerated. Existing integrations must use the new key.",
        "melodarr": public_instance_settings(
            current_app.config["AUTOMATION_API_KEY"]
        ),
    })


_LIDARR_RETRY_ERRORS = {
    "missing_album": "Lidarr cannot find the album this job was queued for.",
    "Timeout": "Lidarr did not respond in time.",
    "ReadTimeout": "Lidarr did not respond in time.",
    "ConnectTimeout": "Could not connect to Lidarr in time.",
    "ConnectionError": "Could not connect to Lidarr.",
    "Invalid Lidarr command JSON.": "Lidarr returned an invalid command response.",
    "Invalid Lidarr command response.": "Lidarr returned an invalid command response.",
    "Invalid Lidarr command ID.": "Lidarr did not return a valid command ID.",
    "Invalid Lidarr command status.": "Lidarr did not return a valid command status.",
    "RefreshAlbum command failed": "Lidarr's album refresh failed.",
    "RefreshAlbum command aborted": "Lidarr's album refresh was aborted.",
    "RefreshAlbum command cancelled": "Lidarr's album refresh was cancelled.",
}


def _lidarr_retry_label(error):
    if re.fullmatch(r"Lidarr HTTP [45][0-9]{2}", error):
        return error
    return _LIDARR_RETRY_ERRORS.get(error, "The last Lidarr follow-up attempt failed.")


@blueprint.get("/api/settings/maintenance/lidarr-followups")
@admin_required
def lidarr_followup_retries():
    rows, total = retrying_lidarr_searches()
    now = time()
    return jsonify({
        "items": [{
            "id": row["id"],
            "name": row["name"],
            "stage": (
                "Monitor album" if row["last_error"] == "missing_album"
                else "Refresh album and queue search" if row["refresh_command_id"]
                else "Start album refresh"
            ),
            "lastError": _lidarr_retry_label(row["last_error"]),
            "attempts": row["attempts"],
            "nextAttemptAt": row["next_attempt_at"],
            "canRemove": row["search_command_id"] is None and row["next_attempt_at"] > now,
        } for row in rows],
        "total": total,
    })


@blueprint.delete("/api/settings/maintenance/lidarr-followups/<int:job_id>")
@admin_required
def remove_lidarr_followup_retry(job_id):
    if not 0 < job_id < 2**63:
        return api_error("Lidarr follow-up not found.", 404)
    result = remove_retrying_lidarr_search(job_id)
    if result == "gone":
        return api_error("Lidarr follow-up not found.", 404)
    if result == "busy":
        return api_error("This follow-up is not waiting to retry. Refresh and try again.", 409)
    return jsonify({"message": "Lidarr follow-up removed from the queue."})


@blueprint.get("/api/settings/maintenance")
@admin_required
def maintenance():
    """Describe runnable background work and disposable cache storage."""
    metadata = cache_stats()
    rows_by_namespace = {
        row["namespace"]: row for row in metadata["namespaces"]
    }
    api_caches = []
    for cache_id, name in CACHE_NAMES.items():
        stats = rows_by_namespace.pop(cache_id, {})
        api_caches.append({
            "id": cache_id,
            "name": name,
            "entries": stats.get("entries", 0),
            "expired": stats.get("expired", 0),
            "valueBytes": stats.get("value_bytes", 0),
            "earliestExpiry": stats.get("earliest_expiry"),
            "latestExpiry": stats.get("latest_expiry"),
        })
    for cache_id, stats in rows_by_namespace.items():
        api_caches.append({
            "id": cache_id,
            "name": cache_id.replace("-", " ").title(),
            "entries": stats["entries"],
            "expired": stats["expired"],
            "valueBytes": stats["value_bytes"],
            "earliestExpiry": stats["earliest_expiry"],
            "latestExpiry": stats["latest_expiry"],
        })

    recommendation_status = recommendation_worker.status()
    lidarr_status = lidarr_search_worker.status()
    lidarr_library_status = lidarr_library_worker.status()
    plex_recent_status = plex_worker.status("recent")
    plex_full_status = plex_worker.status("full")
    plex_history_status = plex_history_worker.status()
    plex_metadata_status = plex_metadata_worker.status()
    lidarr_queue = pending_lidarr_search_stats()
    recommendations = recommendation_cache_stats()
    artwork = artwork_cache_stats()
    payload = {
        "jobs": [
            {
                "id": "recommendations",
                "name": "Recommendation Refresh",
                "type": "process",
                "schedule": "Every 12 hours",
                **recommendation_status,
            },
            {
                "id": "followed-releases",
                "name": "Followed Artist Releases",
                "type": "process",
                "schedule": "On first follow and every 12 hours",
                **followed_releases.status(),
            },
            {
                "id": "lidarr-followups",
                "name": "Lidarr Search Follow-Ups",
                "type": "process",
                "schedule": "Every 2 seconds when queued",
                "queued": lidarr_queue["queued"],
                "retrying": lidarr_queue["retrying"],
                **lidarr_status,
            },
            {
                "id": "lidarr-library",
                "name": "Lidarr Library Scan",
                "type": "process",
                "schedule": "Every 2 minutes",
                **lidarr_library_status,
            },
            {
                "id": "plex-recent",
                "name": "Plex Recently Added Scan",
                "type": "process",
                "schedule": "Every 3 minutes",
                **plex_recent_status,
            },
            {
                "id": "plex-full",
                "name": "Plex Full Library Scan",
                "type": "process",
                "schedule": "Every 12 hours",
                **plex_full_status,
            },
            {
                "id": "plex-metadata",
                "name": "Plex MusicBrainz Enrichment",
                "type": "process",
                "schedule": "After Plex library changes",
                **plex_metadata_status,
            },
            {
                "id": "plex-history",
                "name": "Plex Listening History",
                "type": "process",
                "schedule": "Every 24 hours",
                **plex_listen_stats(),
                **plex_history_status,
            },
        ],
        "caches": [
            *api_caches,
            {
                "id": "recommendations",
                "name": "Assembled Recommendations",
                "entries": recommendations["entries"],
                "expired": 0,
                "valueBytes": recommendations["value_bytes"],
                "latestExpiry": None,
            },
            {
                "id": "artwork",
                "name": "Artwork Files",
                "entries": artwork["entries"],
                "expired": artwork["misses"],
                "valueBytes": artwork["valueBytes"],
                "latestExpiry": None,
            },
        ],
        "metadataDatabaseBytes": metadata["databaseBytes"],
    }
    payload["health"] = health_summary(payload["jobs"], artwork)
    response = jsonify(payload)
    response.cache_control.no_store = True
    return response


@blueprint.post("/api/settings/jobs/<job_id>/run")
@admin_required
def run_job(job_id):
    if job_id == "followed-releases":
        queued = followed_releases.request_refresh()
        message = f"Queued {queued} followed artist catalogs." if queued else "No followed artist catalogs are waiting for a refresh."
        return jsonify({"message": message, "queued": queued})
    if job_id == "recommendations":
        recommendation_worker.request_refresh()
        return jsonify({"message": "Recommendation refresh queued."})
    if job_id == "lidarr-followups":
        lidarr_search_worker.request_work()
        return jsonify({"message": "Lidarr follow-up check queued."})
    if job_id == "lidarr-library":
        lidarr_library_worker.request_scan()
        return jsonify({"message": "Lidarr library scan queued."})
    if job_id == "plex-recent":
        plex_worker.request_recent_scan()
        return jsonify({"message": "Plex recently added scan queued."})
    if job_id == "plex-full":
        plex_worker.request_full_scan()
        return jsonify({"message": "Plex full library scan queued."})
    if job_id == "plex-metadata":
        plex_metadata_worker.request_enrichment()
        return jsonify({"message": "Plex MusicBrainz enrichment queued."})
    if job_id == "plex-history":
        plex_history_worker.request_full_sync()
        return jsonify({"message": "Plex listening-history backfill queued."})
    return api_error("Unknown maintenance job.", 404)


@blueprint.post("/api/settings/cache/<cache_id>/flush")
@admin_required
def flush_cache(cache_id):
    available_namespaces = {
        row["namespace"] for row in cache_stats()["namespaces"]
    }
    if cache_id in {"plex-library", "plex-guid"}:
        clear_cache("plex-library")
        clear_cache("plex-guid")
        invalidate_detail_payloads()
        plex_worker.request_full_scan()
        return jsonify({"message": "Plex library and GUID caches flushed; full scan queued."})
    if cache_id == "lidarr-library":
        clear_cache("lidarr-library")
        invalidate_detail_payloads()
        lidarr_library_worker.request_scan()
        return jsonify({"message": "Lidarr library cache flushed; scan queued."})
    if cache_id in CACHE_NAMES or cache_id in available_namespaces:
        clear_cache(cache_id)
        invalidate_detail_payloads()
        name = CACHE_NAMES.get(cache_id, cache_id.replace("-", " ").title())
        return jsonify({"message": f"{name} cache flushed."})
    if cache_id == "recommendations":
        clear_recommendation_cache()
        recommendation_worker.request_refresh()
        return jsonify({"message": "Recommendation cache flushed; refresh queued."})
    if cache_id == "artwork":
        removed = clear_artwork_cache()
        return jsonify({"message": f"Artwork cache flushed ({removed} files removed)."})
    return api_error("Unknown cache.", 404)


@blueprint.post("/api/settings/lidarr")
@admin_required
def configure_lidarr():
    values = request_json_object()
    if values is None:
        return api_error("Request body must be a JSON object.")
    old = get_service("lidarr") or {}
    try:
        connection = lidarr.connection(values, old)
    except ValueError as exc:
        return api_error(public_exception_message(
            exc, ("Lidarr URL must not contain a username or password.",),
            "Invalid Lidarr connection settings.", context="Lidarr settings",
        ))
    config = {
        **connection,
        "externalUrl": str(values.get("externalUrl", "")).strip().rstrip("/"),
        "defaults": {
            "rootFolderPath": values.get("rootFolderPath"),
            "qualityProfileId": values.get("qualityProfileId"),
            "metadataProfileId": values.get("metadataProfileId"),
            "monitor": values.get("monitor", "all"),
            "monitorNewItems": values.get("monitorNewItems", "all"),
            "tags": values.get("tags", []),
            "searchForMissingAlbums": values.get("searchForMissingAlbums", True),
        },
    }
    if not config["url"] or not config["apiKey"]:
        return api_error("Enter both a Lidarr URL and API key.")
    try:
        status = lidarr.system_status(config)
        status.raise_for_status()
        options = lidarr.options(config)
        defaults = config["defaults"]
        if not defaults["rootFolderPath"] and options["rootFolders"]:
            defaults["rootFolderPath"] = options["rootFolders"][0]["path"]
        if not defaults["qualityProfileId"] and options["qualityProfiles"]:
            defaults["qualityProfileId"] = options["qualityProfiles"][0]["id"]
        if not defaults["metadataProfileId"] and options["metadataProfiles"]:
            defaults["metadataProfileId"] = options["metadataProfiles"][0]["id"]
        save_service("lidarr", config)
        clear_cache("lidarr-options")
        invalidate_detail_payloads()
        return jsonify({"message": f"Connected to Lidarr {status.json().get('version', '')}.", "options": options})
    except requests.RequestException:
        return api_error("Could not connect to Lidarr. Check the URL, port, and API key.", 502)


@blueprint.post("/api/settings/musicbrainz")
@admin_required
def configure_musicbrainz():
    """Validate and save the application-wide MusicBrainz client settings."""
    values = request_json_object()
    if values is None:
        return api_error("Request body must be a JSON object.")
    try:
        old_config = musicbrainz.configuration()
        config = musicbrainz.configuration(values)
    except musicbrainz.ConfigurationError as exc:
        return api_error(public_exception_message(
            exc, _MUSICBRAINZ_CONFIG_MESSAGES, "Invalid MusicBrainz settings.",
            context="MusicBrainz settings",
        ))

    save_service("musicbrainz", config)
    musicbrainz.reset_request_pacing()
    if config["baseUrl"] != old_config["baseUrl"]:
        for namespace in (
            "musicbrainz-search",
            "musicbrainz-metadata",
            "musicbrainz-artist-revalidation",
        ):
            clear_cache(namespace)
        invalidate_detail_payloads()
    return jsonify({
        "message": "MusicBrainz settings saved.",
        "musicbrainz": config,
    })


@blueprint.post("/api/settings/musicbrainz/test")
@admin_required
def test_musicbrainz():
    """Test a proposed MusicBrainz endpoint without saving it."""
    values = request_json_object()
    if values is None:
        return api_error("Request body must be a JSON object.")
    try:
        return jsonify(musicbrainz.test_connection(values))
    except musicbrainz.ConfigurationError as exc:
        return api_error(public_exception_message(
            exc, _MUSICBRAINZ_CONFIG_MESSAGES, "Invalid MusicBrainz settings.",
            context="MusicBrainz connection test settings",
        ))
    except musicbrainz.IncompatibleServerError as exc:
        return api_error(public_exception_message(
            exc, _MUSICBRAINZ_INCOMPATIBLE_MESSAGES,
            "MusicBrainz did not provide a compatible WS2 response.",
            context="MusicBrainz connection test",
        ), 502)
    except requests.RequestException:
        return api_error(
            "Could not connect to MusicBrainz. Check the WS2 URL and port.",
            502,
        )


@blueprint.post("/api/settings/lastfm")
@admin_required
def configure_lastfm():
    """Validate and save the application-wide Last.fm API key."""
    values = request.get_json(silent=True)
    if not isinstance(values, dict) or "apiKey" not in values:
        return api_error("Enter a Last.fm API key.")
    if not isinstance(values["apiKey"], str):
        return api_error("Last.fm API key must be text.")

    api_key = values["apiKey"].strip()
    if api_key:
        try:
            # chart.gettopartists does not depend on an end-user account; the
            # client signature still accepts a username for all API methods.
            lastfm.get(
                "chart.gettopartists",
                "melodarr",
                api_key,
                limit=1,
                force_refresh=True,
                cache_response=False,
            )
        except ValueError as exc:
            return api_error(public_exception_message(
                exc, (), "Unable to validate the Last.fm API key.",
                context="Last.fm API key validation",
            ))
        except requests.RequestException:
            return api_error(
                "Could not connect to Last.fm. Try again shortly.",
                502,
            )
        save_service("lastfm", {"apiKey": api_key})
        message = "Last.fm API key saved."
    else:
        save_service("lastfm", {})
        message = "Last.fm API key removed."

    clear_cache("lastfm")
    clear_recommendation_cache()
    invalidate_detail_payloads()
    recommendation_worker.request_refresh()
    return jsonify({"message": message})


@blueprint.post("/api/settings/lidarr/test")
@admin_required
def test_lidarr():
    values = request_json_object()
    if values is None:
        return api_error("Request body must be a JSON object.")
    try:
        config = lidarr.connection(values)
    except ValueError as exc:
        return api_error(public_exception_message(
            exc, ("Lidarr URL must not contain a username or password.",),
            "Invalid Lidarr connection settings.", context="Lidarr connection test",
        ))
    if not config["url"] or not config["apiKey"]:
        return api_error("Enter a hostname, port, and API key before testing.")
    try:
        response = lidarr.system_status(config)
        response.raise_for_status()
        return jsonify({
            "message": f"Connected to Lidarr {response.json().get('version', '')}.",
            "options": lidarr.options(config),
        })
    except requests.RequestException:
        return api_error("Could not connect to Lidarr. Check the hostname, port, and API key.", 502)


@blueprint.get("/api/lidarr/options")
@login_required
def get_lidarr_options():
    try:
        config = get_service("lidarr") or {}
        defaults = config.get("defaults", {})
        # Only the two addOptions values used by /api/request belong in the
        # listener's preview. Keep connection details and admin settings private.
        return jsonify({
            **lidarr.options(config),
            "artistDefaults": {
                "monitor": defaults.get("monitor", "all"),
                "searchForMissingAlbums": defaults.get("searchForMissingAlbums", True),
            },
        })
    except (ValueError, requests.RequestException):
        return api_error("Lidarr could not be reached. Recheck its connection in Settings.", 502)
