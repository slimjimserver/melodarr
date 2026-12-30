"""Disk-backed artwork caching, resizing, and eviction."""

import logging
import os
import time
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urljoin, urlsplit

import requests
from flask import current_app, has_app_context, redirect, send_file
from PIL import Image, UnidentifiedImageError

from .config import (
    ARTWORK_BROWSER_CACHE_TTL,
    ARTWORK_CACHE_DIRECTORY,
    ARTWORK_CACHE_HIGH_WATER_BYTES,
    ARTWORK_CACHE_LIMIT_BYTES,
    ARTWORK_CACHE_TRIM_INTERVAL,
    ARTWORK_MAX_DOWNLOAD_BYTES,
    ARTWORK_MISS_CACHE_MAX_ENTRIES,
    ARTWORK_MISS_TTL,
    ARTWORK_SIZES,
    ARTWORK_WEBP_QUALITY,
)
from .http_security import request_without_redirects
from .provider_limits import ProviderDeferred, limited_request, stream_chunks

_trim_lock = Lock()
_size_lock = Lock()
_miss_lock = Lock()
_key_locks_lock = Lock()
_key_locks = {}
_last_trim_at = None
_cached_size_bytes = None


def _logger():
    return current_app.logger if has_app_context() else logging.getLogger(__name__)


@contextmanager
def _artwork_key_lock(cache_key):
    """Serialize cache misses for one image without retaining locks forever."""
    with _key_locks_lock:
        entry = _key_locks.get(cache_key)
        if entry is None:
            entry = {"lock": Lock(), "users": 0}
            _key_locks[cache_key] = entry
        entry["users"] += 1
        lock = entry["lock"]

    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _key_locks_lock:
            entry["users"] -= 1
            if entry["users"] == 0 and _key_locks.get(cache_key) is entry:
                del _key_locks[cache_key]


def _evictable_filename(filename):
    """Return whether a file counts toward the bounded provider-art cache."""
    lowered = filename.lower()
    return (
        not lowered.endswith(".miss")
        and not filename.startswith("plex-artist-")
        and lowered.endswith((".jpg", ".png", ".webp", ".gif"))
    )


def _scan_evictable_entries():
    entries = []
    try:
        with os.scandir(ARTWORK_CACHE_DIRECTORY) as directory:
            for entry in directory:
                if not entry.is_file(follow_symlinks=False) or not _evictable_filename(
                    entry.name
                ):
                    continue
                stat = entry.stat(follow_symlinks=False)
                entries.append((stat.st_mtime, stat.st_size, entry.path))
    except FileNotFoundError:
        pass
    return entries


def _estimated_artwork_cache_size():
    """Return a process-local size estimate, scanning only on first use."""
    global _cached_size_bytes
    with _size_lock:
        if _cached_size_bytes is None:
            _cached_size_bytes = sum(size for _, size, _ in _scan_evictable_entries())
        return _cached_size_bytes


def _replace_cache_file(temporary_path, final_path):
    """Atomically publish a cache file and update the size estimate."""
    global _cached_size_bytes
    with _size_lock:
        evictable = _evictable_filename(os.path.basename(final_path))
        previous_size = 0
        if evictable:
            try:
                previous_size = os.path.getsize(final_path)
            except FileNotFoundError:
                pass
        replacement_size = os.path.getsize(temporary_path)
        os.replace(temporary_path, final_path)
        if evictable and _cached_size_bytes is not None:
            _cached_size_bytes = max(
                0, _cached_size_bytes - previous_size + replacement_size
            )


def _trim_artwork_misses_locked(now):
    """Remove expired markers, then evict the oldest markers above the cap."""
    entries = []
    removed = 0
    try:
        with os.scandir(ARTWORK_CACHE_DIRECTORY) as directory:
            for entry in directory:
                if not entry.name.endswith(".miss") or not entry.is_file(
                    follow_symlinks=False
                ):
                    continue
                try:
                    modified_at = entry.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if now - modified_at >= ARTWORK_MISS_TTL:
                    try:
                        os.unlink(entry.path)
                        removed += 1
                    except OSError:
                        pass
                    continue
                entries.append((modified_at, entry.path))
    except OSError:
        return removed

    excess = max(0, len(entries) - ARTWORK_MISS_CACHE_MAX_ENTRIES)
    for _, path in sorted(entries)[:excess]:
        try:
            os.unlink(path)
            removed += 1
        except OSError:
            pass
    return removed


def trim_artwork_miss_cache(*, now=None):
    """Bound negative-cache inode use and discard markers past their TTL."""
    checked_at = time.time() if now is None else now
    with _miss_lock:
        return _trim_artwork_misses_locked(checked_at)


def _fresh_artwork_miss(miss_file, *, now=None):
    """Return whether a marker is live, deleting it once it expires."""
    checked_at = time.time() if now is None else now
    with _miss_lock:
        try:
            modified_at = os.path.getmtime(miss_file)
        except OSError:
            return False
        if checked_at - modified_at < ARTWORK_MISS_TTL:
            return True
        try:
            os.unlink(miss_file)
        except OSError:
            pass
        return False


def _record_artwork_miss(miss_file, *, now=None):
    """Create or renew one marker and enforce the global marker count cap."""
    recorded_at = time.time() if now is None else now
    with _miss_lock:
        os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
        with open(miss_file, "a", encoding="utf-8"):
            pass
        # Opening an existing file without writing does not refresh its mtime.
        os.utime(miss_file, (recorded_at, recorded_at))
        _trim_artwork_misses_locked(recorded_at)


def _remove_artwork_miss(miss_file):
    """Discard a negative record after the provider starts serving artwork."""
    with _miss_lock:
        try:
            os.unlink(miss_file)
        except FileNotFoundError:
            return False
        except OSError:
            return False
    return True


def normalized_size(size):
    """Return a supported variant name, or None for the original image."""
    if size == "thumb":
        return "thumb"
    if size == "card":
        return "card"
    if size == "large":
        return "large"
    return None


def base_cache_key(filename):
    """Return the owning cache key for an original or resized cache file."""
    return filename.rsplit(".", 1)[0].split("@", 1)[0]


def variant_cache_file(cache_key, size):
    return os.path.join(ARTWORK_CACHE_DIRECTORY, f"{cache_key}@{size}.webp")


def artwork_cache_file(cache_key, size=None):
    """Return the cached file for a variant, or for the original image."""
    if size:
        path = variant_cache_file(cache_key, size)
        return path if os.path.isfile(path) else None
    for extension in ("jpg", "png", "webp", "gif"):
        path = os.path.join(ARTWORK_CACHE_DIRECTORY, f"{cache_key}.{extension}")
        if os.path.isfile(path):
            return path
    return None


def build_artwork_variant(original_path, cache_key, size):
    """Downscale a cached original into a WebP variant, returning its path.

    Returns None when the original cannot be decoded, so the caller can serve
    the untouched original rather than failing the request.
    """
    edge = ARTWORK_SIZES[size]
    try:
        with Image.open(original_path) as image:
            image = image.convert("RGB")
            # `thumbnail` never upscales, so an already-small source is only
            # re-encoded to WebP rather than stretched.
            image.thumbnail((edge, edge), Image.LANCZOS)
            buffer = BytesIO()
            image.save(buffer, format="WEBP", quality=ARTWORK_WEBP_QUALITY, method=4)
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        _logger().warning("Could not resize artwork %s to %s: %s", cache_key, size, exc)
        return None

    final_path = variant_cache_file(cache_key, size)
    temporary_path = None
    try:
        os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
        with NamedTemporaryFile(
            "wb", dir=ARTWORK_CACHE_DIRECTORY, delete=False
        ) as file:
            temporary_path = file.name
            file.write(buffer.getvalue())
        _replace_cache_file(temporary_path, final_path)
        temporary_path = None
        return final_path
    except OSError as exc:
        _logger().warning("Could not store artwork variant %s: %s", cache_key, exc)
        return None
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def plex_artist_artwork_key(server_id, rating_key, thumb=""):
    """Return a versioned, filesystem-safe key for a Plex artist thumbnail."""
    identity = f"{server_id}:{rating_key}:{thumb}".encode()
    return f"plex-artist-{sha256(identity).hexdigest()}"


def plex_album_artwork_key(server_id, rating_key, thumb):
    """Album revisions share the existing bounded disk cache and variants."""
    identity = f"{server_id}:{rating_key}:{thumb}".encode()
    return f"plex-album-{sha256(identity).hexdigest()}"


def remove_stale_plex_artist_artwork(valid_keys):
    """Remove thumbnails for absent artists and superseded artwork revisions."""
    valid_keys = set(valid_keys)
    removed = 0
    try:
        with os.scandir(ARTWORK_CACHE_DIRECTORY) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                # Resized variants share the owning artist's cache key, so the
                # `@size` suffix has to be removed before the retention check.
                cache_key = base_cache_key(entry.name)
                if cache_key.startswith("plex-artist-") and cache_key not in valid_keys:
                    os.unlink(entry.path)
                    removed += 1
    except FileNotFoundError:
        pass
    return removed


def trim_artwork_cache():
    """Evict least-recently-served covers until the cache is within its cap."""
    global _cached_size_bytes
    try:
        with _size_lock:
            entries = _scan_evictable_entries()
            total = sum(size for _, size, _ in entries)
            for _, size, path in sorted(entries):
                if total <= ARTWORK_CACHE_LIMIT_BYTES:
                    break
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    continue
                total -= size
            _cached_size_bytes = max(0, total)
    except OSError:
        with _size_lock:
            _cached_size_bytes = None
        _logger().warning("Could not trim artwork cache in %s", ARTWORK_CACHE_DIRECTORY)


def maybe_trim_artwork_cache():
    """Trim above the high-water mark, at most once per interval."""
    global _last_trim_at
    if _estimated_artwork_cache_size() <= ARTWORK_CACHE_HIGH_WATER_BYTES:
        return False
    checked_at = time.monotonic()
    if (
        _last_trim_at is not None
        and checked_at - _last_trim_at < ARTWORK_CACHE_TRIM_INTERVAL
    ):
        return False
    if not _trim_lock.acquire(blocking=False):
        return False
    try:
        if _estimated_artwork_cache_size() <= ARTWORK_CACHE_HIGH_WATER_BYTES:
            return False
        checked_at = time.monotonic()
        if (
            _last_trim_at is not None
            and checked_at - _last_trim_at < ARTWORK_CACHE_TRIM_INTERVAL
        ):
            return False
        trim_artwork_cache()
        _last_trim_at = checked_at
        return True
    finally:
        _trim_lock.release()


def artwork_cache_stats():
    """Return counts and sizes for cached covers and negative-cache markers."""
    images = misses = size = 0
    try:
        with os.scandir(ARTWORK_CACHE_DIRECTORY) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if entry.name.endswith(".miss"):
                    misses += 1
                else:
                    images += 1
                size += entry.stat(follow_symlinks=False).st_size
    except FileNotFoundError:
        pass
    return {"entries": images, "misses": misses, "valueBytes": size}


def clear_artwork_cache():
    """Remove only files owned by the artwork cache."""
    global _cached_size_bytes
    removed = 0
    try:
        with _size_lock:
            with os.scandir(ARTWORK_CACHE_DIRECTORY) as entries:
                for entry in entries:
                    if entry.is_file(follow_symlinks=False):
                        os.unlink(entry.path)
                        removed += 1
            _cached_size_bytes = 0
    except FileNotFoundError:
        with _size_lock:
            _cached_size_bytes = 0
    except OSError:
        with _size_lock:
            _cached_size_bytes = None
        raise
    return removed


def _serve(path, *, etag=True):
    try:
        os.utime(path, None)
    except OSError:
        pass
    mime = {
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }.get(os.path.splitext(path)[1].lower())
    response = send_file(
        path, mimetype=mime, etag=etag, max_age=ARTWORK_BROWSER_CACHE_TTL
    )
    if response.status_code == 304:
        # Conditional responses have no body; release the original file handle
        # immediately (also permits cache eviction on Windows).
        response.close()
    return response


def _serve_at_size(original_path, cache_key, size, *, etag=True):
    """Serve the requested variant, falling back to the original image."""
    if not size:
        return _serve(original_path, etag=etag)
    variant = artwork_cache_file(cache_key, size)
    if not variant:
        variant = build_artwork_variant(original_path, cache_key, size)
    return _serve(variant or original_path, etag=etag)


def serve_cached_artwork(cache_key, *, size=None):
    """Cache-only serving: a browser render must never contact PMS."""
    size = normalized_size(size)
    # These opaque Plex keys include the artwork revision. Access-time updates
    # used by eviction must not change a browser's conditional cache identity.
    etag = f"{cache_key}:{size or 'original'}"
    variant = artwork_cache_file(cache_key, size) if size else None
    if variant:
        return _serve(variant, etag=etag)
    original = artwork_cache_file(cache_key)
    return (
        _serve_at_size(original, cache_key, size, etag=etag) if original else ("", 404)
    )


def warm_artwork(cache_key, source_url, *, headers=None):
    """Populate the shared cache from a worker, without a Flask request."""
    return _cached_artwork(cache_key, source_url, headers=headers, warm=True)


def cached_artwork(cache_key, source_url, *, headers=None, size=None):
    return _cached_artwork(cache_key, source_url, headers=headers, size=size)


def _artwork_provider(url):
    return "Cover Art Archive" if urlsplit(url).hostname == "coverartarchive.org" else "Artist Artwork"


def _public_artwork_get(url, **kwargs):
    # CAA legitimately redirects to archive.org. Charge each hop to the same
    # budget and never forward cookies or credentials between hosts.
    provider = _artwork_provider(url)
    for _ in range(8):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            break
        response = limited_request(provider, requests.get, url, allow_redirects=False, **kwargs)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location")
        response.close()
        if not location:
            break
        url = urljoin(url, location)
    raise requests.TooManyRedirects("Invalid artwork redirect chain")


def _cached_artwork(cache_key, source_url, *, headers=None, size=None, warm=False):
    """Serve a cached image, downloading a safe provider URL on a miss.

    The full-size download is always retained as the regeneration source, so
    adding or changing a variant size never re-requests the upstream provider.
    """
    size = normalized_size(size)

    def serve(path):
        return path if warm else _serve_at_size(path, cache_key, size)

    variant_file = artwork_cache_file(cache_key, size) if size else None
    if variant_file:
        return serve(variant_file)

    cached_file = artwork_cache_file(cache_key)
    if cached_file and not size:
        return serve(cached_file)

    with _artwork_key_lock(cache_key):
        # A request ahead of this one may have populated the original, the
        # requested variant, or the negative-cache marker while we waited.
        variant_file = artwork_cache_file(cache_key, size) if size else None
        if variant_file:
            return serve(variant_file)

        cached_file = artwork_cache_file(cache_key)
        if cached_file:
            return serve(cached_file)

        miss_file = os.path.join(ARTWORK_CACHE_DIRECTORY, f"{cache_key}.miss")
        if _fresh_artwork_miss(miss_file):
            return None if warm else ("", 404)

        resolved_source_url = source_url() if callable(source_url) else source_url
        if not resolved_source_url:
            return None if warm else ("", 404)

        temporary_path = None
        provider_response = None
        try:
            request_kwargs = {
                "headers": headers,
                "stream": True,
                "timeout": 20,
            }
            provider_response = (
                request_without_redirects(
                    requests.get,
                    resolved_source_url,
                    **request_kwargs,
                )
                if headers
                else _public_artwork_get(resolved_source_url, **request_kwargs)
            )
            if provider_response.status_code == 404:
                _record_artwork_miss(miss_file)
                return None if warm else ("", 404)
            provider_response.raise_for_status()
            content_type = (
                provider_response.headers.get("Content-Type", "")
                .split(";", 1)[0]
                .lower()
            )
            extension = {
                "image/jpeg": "jpg",
                "image/png": "png",
                "image/webp": "webp",
                "image/gif": "gif",
            }.get(content_type)
            if not extension:
                raise ValueError(
                    f"Artwork provider returned unsupported content type {content_type!r}"
                )

            os.makedirs(ARTWORK_CACHE_DIRECTORY, exist_ok=True)
            final_path = os.path.join(
                ARTWORK_CACHE_DIRECTORY, f"{cache_key}.{extension}"
            )
            with NamedTemporaryFile(
                "wb", dir=ARTWORK_CACHE_DIRECTORY, delete=False
            ) as file:
                temporary_path = file.name
                downloaded = 0
                chunks = (provider_response.iter_content(chunk_size=64 * 1024) if headers else
                          stream_chunks(_artwork_provider(resolved_source_url), provider_response, 64 * 1024))
                for chunk in chunks:
                    downloaded += len(chunk)
                    if downloaded > ARTWORK_MAX_DOWNLOAD_BYTES:
                        raise ValueError("Artwork image is too large to cache")
                    file.write(chunk)
            _replace_cache_file(temporary_path, final_path)
            temporary_path = None
            _remove_artwork_miss(miss_file)
            served_response = serve(final_path)
            maybe_trim_artwork_cache()
            return served_response
        except requests.TooManyRedirects:
            return None if warm else ("", 502, {"Cache-Control": "no-store"})
        except ProviderDeferred as exc:
            # Do not redirect every browser to a provider that asked us to stop.
            return None if warm else ("", 503, {"Retry-After": str(exc.retry_after), "Cache-Control": "no-store"})
        except (OSError, ValueError, requests.RequestException) as exc:
            _logger().warning("Could not cache artwork %s: %s", cache_key, exc)
            if warm:
                return None
            if headers:
                # A browser redirect cannot carry upstream authentication.
                # Keep private providers behind the proxy and allow a retry.
                return "", 502, {"Cache-Control": "no-store"}
            return redirect(resolved_source_url, code=302)
        finally:
            close_response = getattr(provider_response, "close", None)
            if close_response is not None:
                try:
                    close_response()
                except OSError:
                    _logger().debug(
                        "Could not close artwork response for %s",
                        cache_key,
                        exc_info=True,
                    )
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)
