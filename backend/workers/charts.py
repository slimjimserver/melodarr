"""Independent country chart loops; never assemble or wait for personal feeds."""
import logging
from threading import Event

from ..health import job_result
from ..services import charts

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
