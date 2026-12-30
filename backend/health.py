"""Bounded, process-local diagnostics for the Jobs & Cache screen.

Record outcomes at the actual work and HTTP boundaries. Never retain request
arguments, user IDs, provider responses, exceptions or named queue items.
"""

from collections import deque
from threading import Lock
from time import perf_counter, time
from urllib.parse import urlsplit

from . import provider_limits

PROVIDERS = (
    "MusicBrainz", "Lidarr", "Plex", "ListenBrainz", "Last.fm", "Deezer",
    "Apple Music", "AnimeThemes", "Wikipedia", "Lidarr Metadata", "Plex Cloud",
)
_lock = Lock()
_jobs = {}
_requests = {name: deque(maxlen=20) for name in PROVIDERS}


def job_result(job, *, failed=False, retry_after=None):
    """Record an attempted job, preserving its previous successful run."""
    now = time()
    with _lock:
        state = _jobs.setdefault(job, {})
        if failed:
            state["lastFailedAt"] = now
        else:
            state["lastSuccessfulAt"] = now
        state["failed"] = failed
        state["retryAt"] = now + retry_after if failed and retry_after is not None else None


def timed_request(provider, send, *args, **kwargs):
    """Measure one upstream attempt, excluding local cache hits and pacing."""
    budget = provider
    if provider == "MusicBrainz" and (not args or urlsplit(args[0]).hostname not in
                                      {"musicbrainz.org", "www.musicbrainz.org"}):
        budget = None  # Private mirrors retain the administrator's chosen pacing.
    if budget in provider_limits.INTERVAL:
        return provider_limits.limited_request(budget, _measured, provider, send, *args, **kwargs)
    return _measured(provider, send, *args, **kwargs)


def _measured(provider, send, *args, **kwargs):
    started = perf_counter()
    status = None
    try:
        response = send(*args, **kwargs)
        status = getattr(response, "status_code", None)
        return response
    finally:
        if provider in _requests:
            elapsed = round((perf_counter() - started) * 1000)
            with _lock:
                _requests[provider].append((time(), elapsed, status if type(status) is int else None))


def snapshot():
    """Copy small windows under one lock, without holding it during any I/O."""
    with _lock:
        jobs = {key: state.copy() for key, state in _jobs.items()}
        requests = {key: list(samples) for key, samples in _requests.items()}
    providers = []
    for name, samples in requests.items():
        checked, elapsed, status = samples[-1] if samples else (None, None, None)
        providers.append({
            "name": name, "lastCheckedAt": checked, "lastMs": elapsed, "status": status,
            "samples": len(samples),
            "averageMs": round(sum(ms for _, ms, _ in samples) / len(samples)) if samples else None,
            "failures": sum(code is None or code >= 400 for _, _, code in samples),
        })
    return jobs, providers
