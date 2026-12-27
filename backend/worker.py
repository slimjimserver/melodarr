"""Background loops shared by the local server and the Gunicorn web worker."""

import sys
from pathlib import Path
from threading import Thread

# Support legacy standalone invocations of python backend/worker.py.
if __name__ == "__main__" and __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.application import initialize_storage
from backend.workers import anime_artist_enrichment, followed_releases
from backend.workers import anime_metadata as anime_metadata_worker
from backend.workers import artist_metadata as artist_metadata_worker
from backend.workers import charts as chart_worker
from backend.workers import lidarr_downloads as lidarr_download_worker
from backend.workers import lidarr_library as lidarr_library_worker
from backend.workers import lidarr_searches as lidarr_search_worker
from backend.workers import notifications as notification_worker
from backend.workers import plex as plex_worker
from backend.workers import plex_history as plex_history_worker
from backend.workers import plex_metadata as plex_metadata_worker
from backend.workers import recommendations as recommendation_worker
from backend.workers import rooms as rooms_worker
from backend.workers import similar_artists as similar_artist_worker

LIDARR_LIBRARY_STARTUP_DELAY = 10
PLEX_LIBRARY_STARTUP_DELAY = 30
PLEX_HISTORY_STARTUP_DELAY = 60
RECOMMENDATION_STARTUP_DEADLINE = 120


def run_workers():
    """Start jobs after storage is ready and run recommendations on this thread."""
    def start(name, target, *args):
        Thread(name=name, target=target, args=args, daemon=True).start()

    start("room-reconciliation", rooms_worker.run)
    start("anime-musicbrainz-resolution", anime_metadata_worker.run)
    start("anime-artist-enrichment", anime_artist_enrichment.run)
    start("musicbrainz-artist-revalidation", artist_metadata_worker.run)
    start("lastfm-similar-artist-resolution", similar_artist_worker.run)
    start("lidarr-search-followups", lidarr_search_worker.run)
    start("lidarr-download-status", lidarr_download_worker.run)
    start("lidarr-library-scan", lidarr_library_worker.run, LIDARR_LIBRARY_STARTUP_DELAY)
    start("plex-library-scans", plex_worker.run, PLEX_LIBRARY_STARTUP_DELAY)
    start("plex-musicbrainz-enrichment", plex_metadata_worker.run)
    start("plex-listening-history", plex_history_worker.run, PLEX_HISTORY_STARTUP_DELAY)
    start("notification-deliveries", notification_worker.run)
    start("followed-artist-releases", followed_releases.run)
    start("weekly-albums", chart_worker.run_weekly_albums)
    for country in chart_worker.charts.CHART_COUNTRIES:
        start(f"album-chart-{country}", chart_worker.run, country)
    recommendation_worker.run(RECOMMENDATION_STARTUP_DEADLINE)


def start_background_thread():
    """Share the initialized web process and its queues without migrating twice."""
    thread = Thread(target=run_workers, name="recommendation-refresh", daemon=True)
    thread.start()
    return thread


def main():
    """Standalone entry point for running background tasks without a web server."""
    initialize_storage()
    run_workers()


if __name__ == "__main__":
    main()
