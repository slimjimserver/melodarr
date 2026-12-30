"""Per-installation outbound budgets. SQLite coordinates callers, not response bodies.

Rows are keyed by a fixed service label, never an endpoint, API key or username.
A short slot wait is allowed; a provider cooldown never sleeps a request thread.
"""
import logging
import math
import re
import sqlite3
from smtplib import SMTPResponseException, SMTPServerDisconnected
from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
from time import monotonic, sleep, time

import requests

# Seconds between starts; these are *our* ceilings, not promised upstream quotas.
INTERVAL = {
    "AnimeThemes": 2.0, "MusicBrainz": 1.1, "ListenBrainz": 1.1, "Last.fm": 1.0,
    "Deezer": 0.5, "Apple Music": 1.0, "Wikipedia": 1.0, "Lidarr Metadata": 1.0,
    "Plex Cloud": 0.5, "Cover Art Archive": 0.5, "Artist Artwork": 0.5,
    "Web Push": 0.5, "SMTP": 1.0,
}
logger = logging.getLogger(__name__)
LEASE_SECONDS = 60
MAX_SLOT_WAIT = 3.0
SCHEMA = """CREATE TABLE IF NOT EXISTS provider_budgets (
    provider TEXT PRIMARY KEY, next_at REAL NOT NULL DEFAULT 0,
    lease_until REAL NOT NULL DEFAULT 0, ticket INTEGER NOT NULL DEFAULT 0,
    blocked_until REAL NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0
)"""


class ProviderDeferred(requests.RequestException):
    """A local refusal or an upstream instruction to defer; never a cacheable miss."""

    def __init__(self, provider, delay, *, attempted=False):
        self.attempted = attempted
        self.provider = provider
        self.retry_after = max(1, math.ceil(delay))
        super().__init__(f"{provider} temporarily deferred; retry in {self.retry_after}s.")


class ProviderTimeout(ProviderDeferred, requests.Timeout):
    """Preserve timeout-specific error handling on an actual wire timeout."""


class ProviderConnectionError(ProviderDeferred, requests.ConnectionError):
    """Preserve transport-specific handling for an actual connection failure."""


def retry_after(value, now=None):
    """Translate Retry-After seconds or an HTTP date; invalid values use local backoff."""
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return 0.0
    try:
        delay = float(value)
        # A deadline beyond datetime's range is malformed, not an infinite pause.
        return delay if math.isfinite(delay) and 0 <= delay < 253402300799 else 0.0
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0.0, date.timestamp() - (time() if now is None else now))
    except (ValueError, TypeError, OSError, OverflowError):
        return 0.0


@contextmanager
def _state(provider, *, write=True):
    # Same mounted cache DB in CLI, web and worker. No durable library migration.
    from .api_cache import cache_db

    try:
        with cache_db() as db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            yield db
    except ProviderDeferred:
        raise
    except (sqlite3.Error, OSError) as exc:
        # Sending unbudgeted traffic during storage contention is not a fallback.
        raise ProviderDeferred(provider, 30) from exc


def cooldown(provider):
    with _state(provider, write=False) as db:
        row = db.execute("SELECT blocked_until FROM provider_budgets WHERE provider=?", (provider,)).fetchone()
        return max(0.0, row[0] - time()) if row else 0.0


def _acquire(provider):
    interval = INTERVAL[provider]
    deadline = monotonic() + MAX_SLOT_WAIT
    while True:
        with _state(provider) as db:
            db.execute("INSERT OR IGNORE INTO provider_budgets(provider) VALUES (?)", (provider,))
            row = db.execute("SELECT * FROM provider_budgets WHERE provider=?", (provider,)).fetchone()
            now = time()
            if row["blocked_until"] > now:
                raise ProviderDeferred(provider, row["blocked_until"] - now)
            wait = max(row["next_at"] - now, min(0.2, row["lease_until"] - now))
            if wait <= 0:
                db.execute("UPDATE provider_budgets SET next_at=?, lease_until=?, ticket=ticket+1 "
                           "WHERE provider=?", (now + interval, now + LEASE_SECONDS, provider))
                return row["ticket"] + 1
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ProviderDeferred(provider, max(interval, wait))
        sleep(min(remaining, wait))


def _finish(provider, ticket, *, backoff=0, server_delay=0, success=False):
    with _state(provider) as db:
        row = db.execute("SELECT * FROM provider_budgets WHERE provider=?", (provider,)).fetchone()
        if row is None:  # Cache reset while the request was in flight.
            db.execute("INSERT INTO provider_budgets(provider) VALUES (?)", (provider,))
            row = db.execute("SELECT * FROM provider_budgets WHERE provider=?", (provider,)).fetchone()
        now = time()
        failures = row["failures"]
        until = row["blocked_until"]
        if backoff:
            failures = min(failures + 1, 9)
            until = max(until, now + min(1800, backoff * 2 ** (failures - 1)))
        elif success and row["ticket"] == ticket and until <= now:
            failures = 0
        until = max(until, now + server_delay) if server_delay else until
        db.execute("UPDATE provider_budgets SET failures=?, blocked_until=?, "
                   "lease_until=CASE WHEN ticket=? THEN 0 ELSE lease_until END WHERE provider=?",
                   (failures, until, ticket, provider))
        return max(0, until - now)


def stream_chunks(provider, response, chunk_size):
    """A streamed timeout happens after header admission. Honor it for other callers."""
    try:
        yield from response.iter_content(chunk_size=chunk_size)
    except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
        delay = _finish(provider, None, backoff=15)
        logger.warning("%s interrupted stream; deferring live requests for %ds", provider, math.ceil(delay))
        raise ProviderDeferred(provider, delay, attempted=True) from None


# Public, static GraphQL schema vocabulary, not response data. Never log a
# provider message, resolver path, variables, slug, URL or raw extension.
_GRAPHQL_NAMES = frozenset("""
    Anime Artist ArtistName Song SongStaff Theme AnimeTheme Entry AnimeThemeEntry
    Search Series Image ExternalResource Query Performance id name slug title
    anime artist artists search song themes animethemes entries animethemeentries
    performances songStaff staff alias as type sequence facet facetLocalized
    resources images series nodes data pageInfo hasNextPage endCursor
    songPagination animethemePagination first after page sort filter
    formatLocalized seasonLocalized siteLocalized externalId link roles role
""".split())
_GRAPHQL_FIELD = re.compile(
    r"""(?:cannot query field|unknown (field|argument))\s+["'`]([A-Za-z_]\w{0,48})["'`]"""
    r"""(?:\s+on\s+(?:type|field)\s+["'`]([A-Za-z_]\w{0,48})["'`])?""", re.I,
)


def _validation_hints(response):
    """Return at most four static schema tokens from recognized validation syntax."""
    try:
        errors = response.json().get("errors")
    except (AttributeError, ValueError):
        return ""
    if not isinstance(errors, list):
        return ""
    hints = []
    for error in errors[:8]:
        message = error.get("message") if isinstance(error, dict) else None
        match = _GRAPHQL_FIELD.search(message[:512]) if isinstance(message, str) else None
        if not match or match[2] not in _GRAPHQL_NAMES:
            continue
        member = match[2]
        if match[3] in _GRAPHQL_NAMES:
            member = f"{match[3]}.{member}"
        kind = "arg" if (match[1] or "").lower() == "argument" else "field"
        hint = f"{kind}={member}"
        if hint not in hints:
            hints.append(hint)
        if len(hints) == 4:
            break
    return " [" + ", ".join(hints) + "]" if hints else ""


def _signal(provider, response, *, stream=False):
    """Interpret provider envelopes as well as HTTP. Error contents never enter storage."""
    status = getattr(response, "status_code", None)
    if type(status) is not int:
        return 0, 0
    headers = getattr(response, "headers", {}) or {}
    delay = retry_after(headers.get("Retry-After"))
    if provider == "ListenBrainz" and (status == 429 or headers.get("X-RateLimit-Remaining") == "0"):
        delay = max(delay, retry_after(headers.get("X-RateLimit-Reset-In")))
    if status == 429:
        return 60, delay
    if status in {408, 425} or 500 <= status < 600:
        return 15, delay
    if status != 200 or provider not in {"AnimeThemes", "Last.fm", "Deezer"}:
        return 0, delay
    # Deezer also fetches a streamed HTML editorial page. Never consume its body here.
    if stream:
        return 0, delay
    try:
        payload = response.json()
    except (ValueError, AttributeError):
        return (15 if provider == "AnimeThemes" else 0), delay
    if not isinstance(payload, dict):
        return (15 if provider == "AnimeThemes" else 0), delay
    error = payload.get("error")
    if provider == "Last.fm":
        return (60 if str(error) == "29" else 15 if str(error) in {"11", "16"} else 0), delay
    if provider == "Deezer" and isinstance(error, dict) and str(error.get("code")) == "4":
        return 60, delay
    if provider == "AnimeThemes" and isinstance(payload.get("errors"), list):
        for item in payload["errors"]:
            if not isinstance(item, dict):
                continue
            ext = item.get("extensions")
            code = str(ext.get("code", "") if isinstance(ext, dict) else "").upper()
            message = str(item.get("message", "")).lower()
            if (code in {"RATE_LIMITED", "RATE_LIMIT_EXCEEDED", "TOO_MANY_REQUESTS", "429"}
                    or "rate limit" in message or "too many requests" in message):
                return 60, delay
            if (code in {"GRAPHQL_VALIDATION_FAILED", "VALIDATION_ERROR"} or
                    any(word in message for word in ("cannot query field", "unknown field", "unknown argument"))):
                return 300, delay
            if code in {"INTERNAL_SERVER_ERROR", "SERVICE_UNAVAILABLE", "TIMEOUT"}:
                return 15, delay
        # Partial/error-only results must not cause a hot loop across many jobs.
        if payload["errors"]:
            return 15, delay
    return 0, delay


def limited_request(provider, send, *args, **kwargs):
    """Charge exactly one admitted wire attempt. Never retry a refused request here."""
    ticket = _acquire(provider)
    try:
        response = send(*args, **kwargs)
        backoff, delay = _signal(provider, response, stream=kwargs.get("stream", False))
    except SMTPResponseException as exc:
        if 400 <= exc.smtp_code < 500:
            delay = _finish(provider, ticket, backoff=15)
            raise ProviderDeferred(provider, delay, attempted=True) from exc
        _finish(provider, ticket)
        raise
    except (requests.Timeout, requests.ConnectionError, TimeoutError, ConnectionError, SMTPServerDisconnected) as exc:
        delay = _finish(provider, ticket, backoff=15)
        logger.warning("%s transport failure; deferring live requests for %ds", provider, math.ceil(delay))
        error = ProviderTimeout if isinstance(exc, (requests.Timeout, TimeoutError)) else ProviderConnectionError
        raise error(provider, delay, attempted=True) from None
    except Exception:
        _finish(provider, ticket)
        raise
    delay = _finish(provider, ticket, backoff=backoff, server_delay=delay,
                    success=getattr(response, "status_code", 200) in (200, 201, 204, 304))
    if backoff:
        category = "HTTP refusal" if getattr(response, "status_code", 0) != 200 else (
            "API rate limit" if backoff == 60 else "GraphQL validation" if backoff == 300 else "API error or partial data")
        hints = _validation_hints(response) if category == "GraphQL validation" else ""
        logger.warning("%s %s%s (HTTP %s); deferring live requests for %ds",
                       provider, category, hints, response.status_code, math.ceil(delay))
        close = getattr(response, "close", None)
        if callable(close):
            close()
        raise ProviderDeferred(provider, delay, attempted=True)
    return response
