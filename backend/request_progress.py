"""Page-bounded request progress from local snapshots and durable search work."""

from .services import lidarr
from .storage import db


def _snapshot(read):
    try:
        return read()
    except Exception:  # noqa: BLE001 - a broken cache must not hide a listener's request history
        return {}


def release_group_snapshots():
    """Use the same library data for filters and card status."""
    return _snapshot(lidarr.cached_library_availability), _snapshot(lidarr.cached_download_availability)


def request_plex_item(plex_index, kind, mbid):
    """Use the same Plex match for filtering, progress and playback links."""
    if kind == "artist":
        artists = plex_index.get("artistsByMbid", {})
        return artists.get(mbid) or artists.get(mbid.casefold())
    groups = plex_index.get("releaseGroupsByMbid", {})
    fallback = None
    for copy in groups.get(mbid) or groups.get(mbid.casefold()) or ():
        if copy and copy.get("url"):
            return copy
        fallback = fallback or copy
    return fallback


def _album_available(album, in_plex, plex_configured):
    return in_plex or (not plex_configured and bool(album and album.get("fullyAvailable")))


def request_status_filter(status, plex_index):
    """Return the SQL availability predicate and any snapshots needed again for the cards."""
    if status == "all":
        return None, None
    plex_configured = plex_index.get("configured", False)
    snapshots = None if plex_configured else release_group_snapshots()
    albums = snapshots[0] if snapshots else {}

    def available(kind, mbid):
        in_plex = bool(request_plex_item(plex_index, kind, mbid))
        if kind == "artist":
            return in_plex
        return _album_available(albums.get(mbid.casefold()), in_plex, plex_configured)

    return available, snapshots


def _pending_jobs(mbids):
    """Never load provider errors, command IDs, or other requesters' identities."""
    ids = {str(mbid).casefold() for mbid in mbids}
    if not ids:
        return {}
    placeholders = ", ".join("?" for _ in ids)
    with db() as connection:
        rows = connection.execute(
            "SELECT lower(mbid) AS mbid, attempts, next_attempt_at, last_error IS NOT NULL AS retrying, "
            "refresh_command_id IS NOT NULL AS refreshing, search_command_id IS NOT NULL AS searching "
            f"FROM pending_lidarr_searches WHERE lower(mbid) IN ({placeholders})",
            tuple(ids),
        )
        return {row["mbid"]: dict(row) for row in rows}


def _download_detail(download):
    if str(download.get("trackedDownloadStatus", "")).casefold() in {"warning", "error"}:
        return "Lidarr reported a problem with the download. An administrator can check the download queue."
    if download.get("progress") == 100:
        return "The download has reached 100%. Lidarr still needs to confirm the import."
    if str(download.get("status", "")).casefold() == "paused":
        return "The download is paused. It will continue when the download client resumes it."
    if download.get("timeLeft"):
        return f"Lidarr estimates {download['timeLeft']} remaining."
    return "Lidarr is tracking the download. It will import the files when they are ready."


def _album_stage(item, album, job, in_plex, plex_configured):
    if _album_available(album, in_plex, plex_configured):
        if not in_plex:
            return "available", "Lidarr has imported all the tracks."
        if item["requestStatus"] != "available":
            return "available", "Plex has a playable copy. Lidarr has not confirmed a complete import."
        return "available", "This release is available in Plex."
    if item["requestStatus"] == "available":
        return "plex", "Lidarr has all the tracks. Plex still needs to scan and match this release."
    if item["requestStatus"] == "downloading":
        return "downloading", _download_detail(item["downloadStatus"])
    if job:
        if job["retrying"]:
            return "lidarr", "Lidarr could not complete the last step. Melodarr will retry automatically."
        if job["searching"]:
            return "searching", "Lidarr has started looking for a matching release."
        if job["refreshing"]:
            return "lidarr", "Lidarr is refreshing the album details before searching."
        return "lidarr", "The album is queued for a metadata refresh and search."
    if album:
        if album.get("monitored") is False:
            return "lidarr", "Lidarr is not monitoring this release. An administrator can check its settings."
        if album.get("trackFileCount"):
            return "lidarr", "Lidarr has some tracks. The rest have not been imported yet."
        return "lidarr", "Lidarr has the release, but no matching download is in the queue yet."
    return "requested", "Your request is saved. The latest library and queue data do not show this release yet."


def _artist_stage(artist, in_plex, plex_configured):
    if in_plex:
        return "available", "Music by this artist is available in Plex."
    if not artist:
        return "requested", "Your request is saved. The artist has not appeared in the latest library data yet."
    if artist.get("monitored") is False:
        return "lidarr", "Lidarr is not monitoring this artist. An administrator can check their settings."
    if plex_configured:
        return "lidarr", "Lidarr tracks this artist. Albums are acquired separately and will appear in Plex after import."
    return "lidarr", "Lidarr tracks this artist. Albums are acquired separately."


def _diagnostics(entry, job, in_plex, plex_configured):
    details = {
        "plex": "Matched" if in_plex else "No match" if plex_configured else "Not configured",
        "library": "No cached match",
    }
    if entry:
        details["library"] = "Monitored" if entry.get("monitored") else "In library"
        if entry.get("monitored") is False:
            details["library"] = "Unmonitored"
        if entry.get("totalTrackCount"):
            details["tracks"] = f"{entry.get('trackFileCount', 0)} of {entry['totalTrackCount']} imported"
    if job:
        details["command"] = "Album search" if job["searching"] else "Album refresh" if job["refreshing"] else "Queued"
        if job["retrying"]:
            details["attempts"] = job["attempts"]
            details["retryAt"] = job["next_attempt_at"]
    return details


def apply_request_progress(items, plex_index, *, snapshots=None, admin=False):
    """Describe the current stage without inventing history for skipped steps."""
    if not items:
        return
    release_ids = [row["mbid"] for row in items if row["kind"] == "release-group"]
    jobs = _pending_jobs(release_ids)
    if release_ids:
        albums, downloads = snapshots if snapshots is not None else release_group_snapshots()
    artists = _snapshot(lidarr.cached_artist_availability) if len(release_ids) != len(items) else {}
    plex_configured = plex_index.get("configured", False)
    for item in items:
        mbid = item["mbid"]
        in_plex = bool(request_plex_item(plex_index, item["kind"], mbid))
        possible = ["requested", "lidarr"]
        job = None
        if item["kind"] == "artist":
            entry = artists.get(mbid)
            stage, detail = _artist_stage(entry, in_plex, plex_configured)
            if plex_configured or in_plex:
                possible.append("available")
        else:
            key = mbid.casefold()
            entry, job = albums.get(key), jobs.get(key)
            item["requestStatus"], item["downloadStatus"] = lidarr.release_group_lifecycle(
                entry, downloads.get(key), bool(job),
            )
            stage, detail = _album_stage(item, entry, job, in_plex, plex_configured)
            possible.extend(["searching", "downloading"])
            if plex_configured and not in_plex:
                possible.append("plex")
            possible.append("available")

        # A request can refer to music already in the library. The current
        # snapshot proves neither a prior search nor a previous download.
        steps = ["requested"] if stage != "requested" else []
        if (entry or job) and stage not in {"requested", "lidarr"}:
            steps.append("lidarr")
        steps.extend(possible[possible.index(stage):])
        progress = {"stage": stage, "steps": steps, "detail": detail}
        if admin:
            progress["diagnostics"] = _diagnostics(entry, job, in_plex, plex_configured)
        item["progress"] = progress
