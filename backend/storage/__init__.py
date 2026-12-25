"""SQLite and JSON-backed persistence for Melodarr."""

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from copy import deepcopy
from tempfile import NamedTemporaryFile
from threading import Lock

from ..config import DATABASE, SETTINGS_FILE
from . import migrations
from .lidarr import (
    complete_lidarr_search,
    defer_lidarr_search,
    due_lidarr_searches,
    pending_lidarr_search,
    pending_lidarr_search_mbids,
    pending_lidarr_search_stats,
    schedule_lidarr_search_poll,
    set_lidarr_refresh_command,
    set_lidarr_search_command,
)
from .plex import (
    get_plex_listens,
    insert_plex_listens,
    plex_listen_stats,
    prune_plex_listens,
)
from .recommendations import (
    clear_recommendation_cache,
    delete_recommendation_cache,
    get_recommendation_cache,
    recommendation_cache_stats,
    recommendation_users,
    save_recommendation_cache,
)
from .recordings import (
    add_recording_acquisition_requester,
    recording_acquisition,
    recording_acquisitions,
    save_recording_acquisition,
)
from .request_history import (
    count_request_history,
    count_request_history_groups,
    delete_request_history,
    enqueue_lidarr_search,
    get_request_history,
    latest_release_group_request_id,
    record_request,
    requested_album_ids,
)

__all__ = [
    "DATABASE",
    "DATABASE_BUSY_TIMEOUT_MS",
    "SETTINGS_FILE",
    "add_recording_acquisition_requester",
    "clear_recommendation_cache",
    "complete_lidarr_search",
    "count_request_history",
    "count_request_history_groups",
    "db",
    "defer_lidarr_search",
    "delete_recommendation_cache",
    "delete_request_history",
    "due_lidarr_searches",
    "enqueue_lidarr_search",
    "get_lastfm_api_key",
    "get_plex_listens",
    "get_recommendation_cache",
    "get_request_history",
    "get_service",
    "latest_release_group_request_id",
    "init_db",
    "insert_plex_listens",
    "load_settings_file",
    "pending_lidarr_search",
    "pending_lidarr_search_mbids",
    "pending_lidarr_search_stats",
    "plex_listen_stats",
    "prune_plex_listens",
    "recommendation_cache_stats",
    "recommendation_users",
    "record_request",
    "recording_acquisition",
    "recording_acquisitions",
    "requested_album_ids",
    "save_recommendation_cache",
    "save_recording_acquisition",
    "save_service",
    "schedule_lidarr_search_poll",
    "set_lidarr_refresh_command",
    "set_lidarr_search_command",
    "update_service",
    "write_settings_file",
]

DATABASE_BUSY_TIMEOUT_MS = 5000
_settings_lock = Lock()
_settings_cache_lock = Lock()
_settings_cache_signature = None
_settings_cache_value = None


def _settings_file_signature(path_or_fd=None):
    try:
        metadata = os.stat(SETTINGS_FILE if path_or_fd is None else path_or_fd)
    except FileNotFoundError:
        return None
    return (metadata.st_mtime_ns, metadata.st_size, metadata.st_ino)


@contextmanager
def db():
    """Yield a transactional SQLite connection and always close it."""
    os.makedirs(os.path.dirname(os.path.abspath(DATABASE)), exist_ok=True)
    connection = sqlite3.connect(
        DATABASE,
        timeout=DATABASE_BUSY_TIMEOUT_MS / 1000,
    )
    try:
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {DATABASE_BUSY_TIMEOUT_MS}")
        connection.execute("PRAGMA foreign_keys = ON")
        if not connection.execute("PRAGMA foreign_keys").fetchone()[0]:
            raise RuntimeError("SQLite foreign-key enforcement could not be enabled.")
        connection.execute("PRAGMA synchronous = NORMAL")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def load_settings_file():
    """Read service configuration from its dedicated persistent JSON file."""
    global _settings_cache_signature, _settings_cache_value
    signature = _settings_file_signature()
    with _settings_cache_lock:
        if signature == _settings_cache_signature:
            return deepcopy(_settings_cache_value)
        if signature is None:
            _settings_cache_signature = None
            _settings_cache_value = None
            return None
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as file:
                # Pair the cached values with the file we actually read. A
                # concurrent replacement can change what the path points to.
                signature = _settings_file_signature(file.fileno())
                settings = json.load(file)
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not read Melodarr settings file: {exc}") from exc
        if not isinstance(settings, dict):
            raise RuntimeError(  # noqa: TRY004 - preserve configuration error contract
                "Melodarr settings file must contain a JSON object."
            )
        _settings_cache_signature = signature
        _settings_cache_value = settings
        return deepcopy(settings)


def write_settings_file(settings):
    """Atomically replace settings.json so interrupted writes keep the old file."""
    directory = os.path.dirname(os.path.abspath(SETTINGS_FILE))
    os.makedirs(directory, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as file:
            temporary_path = file.name
            json.dump(settings, file, indent=2)
            file.write("\n")
        signature = _settings_file_signature(temporary_path)
        os.replace(temporary_path, SETTINGS_FILE)
        try:
            os.chmod(SETTINGS_FILE, 0o600)
        except OSError:
            pass  # Some host-mounted volumes do not support Unix file modes.
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)
    global _settings_cache_signature, _settings_cache_value
    with _settings_cache_lock:
        _settings_cache_signature = signature
        _settings_cache_value = deepcopy(settings)


def get_service(service):
    """Return a configured external service, if it has object-shaped settings."""
    settings = load_settings_file() or {}
    value = settings.get(service)
    return value if isinstance(value, dict) else None


def get_lastfm_api_key():
    """Return the shared administrator-managed Last.fm API key."""
    config = get_service("lastfm") or {}
    return str(config.get("apiKey") or "").strip()


def save_service(service, values):
    """Persist settings for one external service."""
    # The production server handles requests on multiple threads. Serialize
    # the read-modify-write sequence so two unrelated service updates cannot
    # each replace the file with a snapshot that omits the other update.
    with _settings_lock:
        settings = load_settings_file() or {}
        settings[service] = values
        write_settings_file(settings)


def update_service(service, updater):
    """Atomically transform one settings section and return its new value."""
    with _settings_lock:
        settings = load_settings_file() or {}
        current = settings.get(service)
        current = deepcopy(current) if isinstance(current, dict) else {}
        updated = updater(current)
        if not isinstance(updated, dict):
            raise TypeError("Service settings updates must return an object.")
        if settings.get(service) != updated:
            settings[service] = updated
            write_settings_file(settings)
        return deepcopy(updated)


def _wake_recommendations():
    # The worker imports storage during its own initialization.
    from ..workers.recommendations import request_refresh

    request_refresh()


def init_db():
    """Upgrade durable state and run routine startup maintenance."""
    with _settings_lock, db() as connection:
        migrations.migrate(connection)
        connection.execute("DELETE FROM plex_auth_flows WHERE expires_at <= ?", (time.time(),))
        if load_settings_file() is None:
            write_settings_file({})
