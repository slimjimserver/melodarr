"""Refresh shared album selections independently of personal feeds."""
import logging
from threading import Event

from ..health import job_result
from ..services import charts, weekly_albums

logger = logging.getLogger(__name__)


def run(country, initial_delay=0):
    # Periodic cache checks work in the dedicated worker process as well as the
    # development server; web-process Events are not needed to start chart work.
    sleeper = Event()
    sleeper.wait(initial_delay)
    while True:
        try:
            result = charts.popular_albums(country)
            failed = result.get("status") != "ok"
        except Exception:
            failed = True
            logger.exception("Country chart refresh failed for %s; retrying", country)
        job_result(f"chart-{country}", failed=failed, retry_after=charts.RETRY_TTL)
        sleeper.wait(charts.RETRY_TTL)


def run_weekly_albums():
    """Keep website and MusicBrainz I/O off the Discover and country chart paths."""
    sleeper = Event()
    while True:
        try:
            if weekly_albums.refresh():
                job_result("weekly-albums")
        except Exception as exc:
            logger.warning("Weekly album refresh failed (%s), retrying", type(exc).__name__)
            job_result("weekly-albums", failed=True, retry_after=charts.RETRY_TTL)
        sleeper.wait(charts.RETRY_TTL)
