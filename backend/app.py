"""Melodarr development executable and production WSGI entry point."""

import os
import sys
from pathlib import Path

from werkzeug.serving import is_running_from_reloader

# Keep the file entry point working without importing a second copy of the
# backend modules (including their in-memory work queues).
if __name__ == "__main__" and __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.application import create_app
from backend.worker import start_background_thread

app = create_app()


if __name__ == "__main__":
    debug = os.getenv("FLASK_DEBUG") == "1"
    # The reloader's parent monitors files but never serves a request.
    if not debug or is_running_from_reloader():
        start_background_thread()
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "5056")),
        debug=debug,
    )
