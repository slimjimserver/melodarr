"""Bridge existing acquisition snapshots and PMS playback into Room updates."""

import logging
import time
from threading import Event

from .. import storage
from ..health import job_result
from ..services import rooms

logger = logging.getLogger(__name__)
MAINTENANCE_INTERVAL_SECONDS = 60 * 60
POLL_INTERVAL_SECONDS = 5
MAX_RETRY_SECONDS = 60
_next_cleanup_at = 0


def tick():
    global _next_cleanup_at
    failed = False
    if time.monotonic() >= _next_cleanup_at:
        try:
            rooms.cleanup()
            _next_cleanup_at = time.monotonic() + MAINTENANCE_INTERVAL_SECONDS
        except Exception as exc:  # noqa: BLE001 - maintenance failure must not stop active Rooms.
            failed = True
            logger.warning("Room cleanup failed (%s)", type(exc).__name__)
    with storage.db() as connection:
        codes = [
            row[0]
            for row in connection.execute(
                "SELECT code FROM rooms WHERE status='active' ORDER BY created_at"
            )
        ]
    for code in codes:
        try:
            rooms.reconcile(code, initiate=True)
        except (rooms.RoomError, TimeoutError):
            failed = True  # The reconciler persisted the safe error for browsers.
        except Exception as exc:  # noqa: BLE001 - isolate daemon jobs and redact provider exception text.
            # Never log raw provider exceptions: they may include credentials.
            failed = True
            logger.warning("Room reconciliation failed (%s)", type(exc).__name__)
    job_result("rooms", failed=failed, retry_after=POLL_INTERVAL_SECONDS)


def run():
    sleeper = Event()
    retry_delay = POLL_INTERVAL_SECONDS
    while True:
        try:
            tick()
        except Exception as exc:  # noqa: BLE001 - keep the sole sync loop alive on a failed pass.
            job_result("rooms", failed=True, retry_after=retry_delay)
            logger.warning(
                "Room synchronization pass failed (%s), retrying in %s seconds",
                type(exc).__name__, retry_delay,
            )
            sleeper.wait(retry_delay)
            retry_delay = min(retry_delay * 2, MAX_RETRY_SECONDS)
            continue
        retry_delay = POLL_INTERVAL_SECONDS
        sleeper.wait(POLL_INTERVAL_SECONDS)
