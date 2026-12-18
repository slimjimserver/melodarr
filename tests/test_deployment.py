from tests._test_environment import TEST_ROOT  # noqa: F401

# isort: split

import os
import runpy
import unittest
from unittest.mock import Mock, patch


class DeploymentConfigTests(unittest.TestCase):
    def test_blank_path_environment_variables_fail_fast(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        config_path = os.path.join(project_root, "backend", "config.py")
        for variable in (
            "MELODARR_DATABASE",
            "MELODARR_CACHE_DATABASE",
            "MELODARR_SETTINGS",
            "MELODARR_SECRET_KEY_FILE",
            "MELODARR_ARTWORK_CACHE",
        ):
            with self.subTest(variable=variable):
                with patch.dict(os.environ, {variable: " \t "}):
                    with self.assertRaisesRegex(RuntimeError, variable):
                        runpy.run_path(config_path)

    def test_backup_guidance_requires_a_consistent_sqlite_snapshot(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(project_root, "README.md"), encoding="utf-8") as file:
            readme = file.read()

        self.assertIn("stop Melodarr cleanly", readme)
        self.assertIn("SQLite's online backup API", readme)
        self.assertIn("do not make a raw copy of a live database", readme)

    def test_production_image_copies_the_built_frontend(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(project_root, "Dockerfile"), encoding="utf-8") as file:
            dockerfile = file.read()

        self.assertNotIn(".js.map", dockerfile)
        self.assertNotIn("COPY . .", dockerfile)
        self.assertIn("COPY frontend/icons", dockerfile)
        self.assertIn(
            "COPY --from=frontend-build /app/frontend/static /app/frontend/static",
            dockerfile,
        )

    def test_compose_passes_secure_cookie_setting_to_the_container(self):
        compose = os.path.join(os.path.dirname(__file__), "..", "docker-compose.yml")
        with open(compose, encoding="utf-8") as file:
            self.assertIn("MELODARR_COOKIE_SECURE: ${MELODARR_COOKIE_SECURE:-false}", file.read())

    def test_gunicorn_runs_one_process_with_threaded_concurrency(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        config_path = os.path.join(project_root, "backend", "gunicorn.conf.py")
        config = runpy.run_path(config_path)
        self.assertEqual(config["workers"], 1)
        self.assertEqual(config["worker_class"], "gthread")
        self.assertEqual(config["threads"], 16)
        self.assertEqual(config["timeout"], 60)
        self.assertFalse(config["preload_app"])
        self.assertTrue(config["control_socket_disable"])

        with open(os.path.join(project_root, "Dockerfile"), encoding="utf-8") as file:
            dockerfile = file.read()
        self.assertIn('"gunicorn"', dockerfile)
        self.assertIn('"--chdir=/app"', dockerfile)
        self.assertIn('"--config=/app/backend/gunicorn.conf.py"', dockerfile)
        self.assertIn("USER melodarr:melodarr", dockerfile)
        self.assertNotIn("ENTRYPOINT", dockerfile)
        self.assertNotIn("gosu", dockerfile)
        self.assertNotIn("PUID", dockerfile)
        self.assertNotIn("PGID", dockerfile)

        with open(
            os.path.join(project_root, "docker-compose.yml"),
            encoding="utf-8",
        ) as file:
            compose = file.read()
        self.assertIn('user: "1000:1000"', compose)
        self.assertNotIn("PUID", compose)
        self.assertNotIn("PGID", compose)

        with open(
            os.path.join(project_root, "frontend", "static", "index.html"),
            encoding="utf-8",
        ) as file:
            frontend = file.read()
        self.assertNotIn("fonts.googleapis.com", frontend)

    @patch("backend.worker.start_background_thread")
    def test_gunicorn_hook_starts_recommendations_once(self, start_thread):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        config = runpy.run_path(os.path.join(
            project_root,
            "backend",
            "gunicorn.conf.py",
        ))
        gunicorn_worker = Mock()
        config["post_worker_init"](gunicorn_worker)
        start_thread.assert_called_once_with()
        gunicorn_worker.log.info.assert_called_once_with("Background workers started")
