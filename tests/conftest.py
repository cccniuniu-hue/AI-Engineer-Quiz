"""Shared pytest fixtures (fixtures only).

This module deliberately sets no environment variables and does not import
``keepstack`` at module level. ``tests/test_core.py`` sets
``KEEPSTACK_DATA_DIR`` at its own module top and only then imports
``keepstack``; the ``config`` singleton reads the environment once, on first
import, so importing it earlier here would make it read a different directory.
OCR / AI are switched off only inside the isolation scope, so the existing OCR
test in ``test_core.py`` keeps running wherever Tesseract is installed.

All isolation fixtures (``isolated_db`` and any module-scoped ``bulk_db``) must
be built on the ``isolation`` factory so they restore state identically.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

_CONFIG_PATH_ATTRS = ("data_dir", "db_path", "blob_dir", "thumb_dir", "cache_dir")
_CONFIG_FLAG_ATTRS = ("ocr_enabled", "ai_enabled")


@pytest.fixture(scope="session")
def isolation():
    """Return a context-manager factory: ``with isolation(tmp_dir): ...``.

    On entry it records and replaces the ``config`` paths (pointing them at
    ``tmp_dir``), disables OCR and AI, and swaps ``keepstack.db._local`` for a
    fresh ``threading.local()``. On exit it closes the temporary database's
    connection held by the current thread and restores every recorded value,
    including the *same* ``db._local`` object that existed before entry.
    """

    @contextmanager
    def _isolation(tmp_dir):
        from keepstack import db
        from keepstack.config import config

        tmp_dir = Path(tmp_dir).resolve()
        saved_attrs = {
            name: getattr(config, name)
            for name in _CONFIG_PATH_ATTRS + _CONFIG_FLAG_ATTRS
        }
        saved_local = db._local

        try:
            config.data_dir = tmp_dir
            config.db_path = tmp_dir / "keepstack.db"
            config.blob_dir = tmp_dir / "blobs"
            config.thumb_dir = tmp_dir / "thumbnails"
            config.cache_dir = tmp_dir / "cache"
            config.ocr_enabled = False
            config.ai_enabled = False
            db._local = threading.local()
            yield tmp_dir
        finally:
            temp_conn = getattr(db._local, "conn", None)
            if temp_conn is not None:
                try:
                    temp_conn.close()
                except Exception:  # pragma: no cover - best effort cleanup
                    pass
            db._local = saved_local
            for name, value in saved_attrs.items():
                setattr(config, name, value)

    return _isolation


@pytest.fixture
def isolated_db(isolation, tmp_path):
    """A fresh, empty, schema-initialised database in ``tmp_path``."""
    from keepstack.db import init_db

    with isolation(tmp_path):
        init_db()
        yield tmp_path


@pytest.fixture
def scenario(isolated_db):
    """The deterministic 50-asset quiz scenario, loaded into ``isolated_db``.

    Function-scoped on purpose: no module/session cache, so state restoration
    is inherited entirely from ``isolated_db``. Images are not written
    (``with_images=False``); build one directly if a test needs them.
    Returns the ``ScenarioIndex``.
    """
    from keepstack.db import get_conn
    from keepstack.seed_quiz import build_scenario

    return build_scenario(get_conn(), with_images=False)


@pytest.fixture
def client(isolated_db):
    """TestClient started as a context manager (runs startup, creates admin).

    ``raise_server_exceptions=False`` turns server errors into 500 responses
    so tests can assert on status codes instead of catching exceptions.
    """
    from fastapi.testclient import TestClient

    from keepstack.app import app

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def auth(client):
    """``Authorization`` header for the bootstrap admin created at startup."""
    from keepstack.auth import make_token
    from keepstack.config import config
    from keepstack.db import get_conn

    row = get_conn().execute(
        "SELECT id, role FROM users WHERE username = ?", (config.admin_user,)
    ).fetchone()
    return {"Authorization": f"Bearer {make_token(row['id'], row['role'])}"}
