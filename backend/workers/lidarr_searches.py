"""Durable metadata-refresh-then-search processing for Lidarr albums."""

import logging
import time
from collections import defaultdict
from threading import Event

import requests

from ..health import job_result
from ..services import lidarr
from ..storage import (
    complete_lidarr_search,
    defer_lidarr_search,
    due_lidarr_searches,
    schedule_lidarr_search_poll,
    set_lidarr_refresh_command,
    set_lidarr_search_command,
)
from . import lidarr_downloads

logger = logging.getLogger(__name__)
work_requested = Event()
running = Event()
last_completed_at = None
next_execution_at = None
last_pass_failed = False


def request_work():
    work_requested.set()


def status():
    return {
        "running": running.is_set(),
        "passFailed": last_pass_failed,
        "lastCompletedAt": last_completed_at,
        "nextExecutionAt": next_execution_at,
    }


def _defer_jobs(jobs, error, *, reset_refresh=False):
    job_result("lidarr-followups", failed=True)
    # Provider exceptions can contain the request URL or returned data.
    if isinstance(error, requests.HTTPError) and error.response is not None:
        error = f"Lidarr HTTP {error.response.status_code}"
    elif isinstance(error, requests.RequestException):
        error = type(error).__name__
    for job in jobs:
        logger.warning("Lidarr follow-up for %s will retry: %s", job["name"], error)
        defer_lidarr_search(job["id"], error, reset_refresh=reset_refresh)


def _command_response(response):
    response.raise_for_status()
    try:
        payload = response.json()
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid Lidarr command JSON.") from exc
    if isinstance(payload, dict):
        return payload
    raise ValueError("Invalid Lidarr command response.")


def _start_command(values):
    """Only persist a positive command ID that fits a SQLite integer."""
    command_id = _command_response(lidarr.start_command(values)).get("id")
    if type(command_id) is not int or not 0 < command_id < 2**63:
        raise ValueError("Invalid Lidarr command ID.")
    return command_id


def _start_album_refresh(job):
    """Refresh one release group's metadata before searching it."""
    try:
        command_id = _start_command({
            "name": "RefreshAlbum",
            "albumId": job["album_id"],
        })
        set_lidarr_refresh_command([job["id"]], command_id)
        logger.info(
            "Started Lidarr album refresh for %s",
            job["name"],
        )
    except (KeyError, ValueError, requests.RequestException) as exc:
        _defer_jobs([job], exc)


def _start_album_search(job):
    try:
        monitor = lidarr.monitor_albums([job["album_id"]])
        if monitor.status_code in {404, 500}:
            # Some Lidarr versions report missing rows as HTTP 500 on monitor.
            # Confirm with a read; an unrelated transient 500 remains retryable.
            try:
                missing = lidarr.album_by_id(job["album_id"]).status_code == 404
            except (ValueError, requests.RequestException):
                missing = False
            if missing:
                _defer_jobs([job], "missing_album")
                return
        monitor.raise_for_status()
        command_id = _start_command({
            "name": "AlbumSearch",
            "albumIds": [job["album_id"]],
        })
        set_lidarr_search_command(job["id"], command_id)
        job_result("lidarr-followups")
        lidarr_downloads.request_poll()
        logger.info(
            "Monitored and queued Lidarr album search for %s after metadata "
            "refresh completed",
            job["name"],
        )
    except (KeyError, ValueError, requests.RequestException) as exc:
        _defer_jobs([job], exc)


def _poll_album_refresh(jobs):
    """Poll one album refresh, then advance every dependent album search."""
    command_id = jobs[0]["refresh_command_id"]
    try:
        status = _command_response(lidarr.command(command_id)).get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("Invalid Lidarr command status.")
        status = status.strip().lower()
    except requests.HTTPError as exc:
        reset_refresh = exc.response is not None and exc.response.status_code == 404
        _defer_jobs(jobs, exc, reset_refresh=reset_refresh)
        return
    except (KeyError, ValueError, requests.RequestException) as exc:
        _defer_jobs(jobs, exc)
        return

    if status == "completed":
        for job in jobs:
            _start_album_search(job)
    elif status in {"failed", "aborted", "cancelled"}:
        _defer_jobs(
            jobs,
            f"RefreshAlbum command {status}",
            reset_refresh=True,
        )
    else:
        for job in jobs:
            schedule_lidarr_search_poll(job["id"])


def process_jobs(jobs):
    """Advance every release-group job through RefreshAlbum then AlbumSearch."""
    new_jobs = []
    active_by_command = defaultdict(list)

    for job in jobs:
        if job["search_command_id"]:
            complete_lidarr_search(job["id"])
            job_result("lidarr-followups")
        elif job["refresh_command_id"]:
            active_by_command[job["refresh_command_id"]].append(job)
        else:
            new_jobs.append(job)

    for job in new_jobs:
        _start_album_refresh(job)
    for refresh_jobs in active_by_command.values():
        _poll_album_refresh(refresh_jobs)


def process_job(job):
    """Advance one job; retained as a focused entry point for unit tests."""
    process_jobs([job])


def run():
    global last_completed_at, last_pass_failed, next_execution_at
    while True:
        running.set()
        try:
            process_jobs(due_lidarr_searches())
            last_pass_failed = False
        except Exception:
            last_pass_failed = True
            job_result("lidarr-followups", failed=True)
            # Keep the durable queue alive if SQLite or an unexpected response
            # causes one polling pass to fail. The jobs remain persisted and
            # will be attempted again on the next pass or after a restart.
            logger.exception("Lidarr follow-up worker pass failed; queued work remains pending")
        finally:
            last_completed_at = time.time()
            next_execution_at = last_completed_at + 2
            running.clear()
        work_requested.wait(2)
        work_requested.clear()
