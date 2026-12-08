"""Behaviour of the isolation fixtures defined in ``tests/conftest.py``.

``keepstack`` is imported inside the tests (never at module level) so that
collecting this module cannot create the ``config`` singleton before
``tests/test_core.py`` has set ``KEEPSTACK_DATA_DIR``.
"""
from __future__ import annotations

import pytest

PATH_ATTRS = ("data_dir", "db_path", "blob_dir", "thumb_dir", "cache_dir")


def _snapshot():
    from keepstack import db
    from keepstack.config import config

    paths = {name: getattr(config, name) for name in PATH_ATTRS}
    return {
        "paths": paths,
        "ocr_enabled": config.ocr_enabled,
        "ai_enabled": config.ai_enabled,
        "local_id": id(db._local),
    }


@pytest.fixture
def outer_state():
    """State captured before ``isolated_db`` is entered (requested first)."""
    return _snapshot()


def test_isolated_db_points_everything_at_tmp_path(outer_state, isolated_db, tmp_path):
    from keepstack import db
    from keepstack.config import config

    root = tmp_path.resolve()
    for name in PATH_ATTRS:
        path = getattr(config, name).resolve()
        assert path == root or root in path.parents, f"{name}={path} is outside tmp_path"
    assert config.ocr_enabled is False
    assert config.ai_enabled is False
    assert config.db_path.exists()  # schema was initialised in the temp dir
    assert id(db._local) != outer_state["local_id"]


def test_isolated_db_uses_fresh_local_object(isolation, tmp_path):
    from keepstack import db

    before = db._local
    with isolation(tmp_path):
        assert db._local is not before
        assert type(db._local) is type(before)
    assert db._local is before


def test_isolation_restores_original_values_not_defaults(isolation, tmp_path, monkeypatch):
    from keepstack import db
    from keepstack.config import config

    # Make the "original" state differ from any default so a reset-to-default
    # implementation would be caught.
    monkeypatch.setattr(config, "ocr_enabled", not config.ocr_enabled)
    monkeypatch.setattr(config, "ai_enabled", True)
    marker_dir = tmp_path / "outer"
    monkeypatch.setattr(config, "cache_dir", marker_dir / "cache")

    before = _snapshot()
    assert before["ai_enabled"] is True

    inner = tmp_path / "inner"
    inner.mkdir()
    with isolation(inner):
        assert config.ocr_enabled is False
        assert config.ai_enabled is False
        assert config.data_dir == inner.resolve()
        assert id(db._local) != before["local_id"]

    after = _snapshot()
    assert after["paths"] == before["paths"]
    assert after["ocr_enabled"] == before["ocr_enabled"]
    assert after["ai_enabled"] is True
    assert after["local_id"] == before["local_id"]


def test_isolation_restores_after_exception(isolation, tmp_path):
    before = _snapshot()
    try:
        with isolation(tmp_path):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert _snapshot() == before


def test_nested_isolation_restores_layer_by_layer(isolation, tmp_path):
    from keepstack import db
    from keepstack.config import config

    outer_dir = tmp_path / "outer"
    inner_dir = tmp_path / "inner"
    outer_dir.mkdir()
    inner_dir.mkdir()

    base = _snapshot()
    with isolation(outer_dir):
        outer = _snapshot()
        assert config.data_dir == outer_dir.resolve()
        assert outer["local_id"] != base["local_id"]

        with isolation(inner_dir):
            inner = _snapshot()
            assert config.data_dir == inner_dir.resolve()
            assert config.db_path == inner_dir.resolve() / "keepstack.db"
            assert inner["local_id"] not in (base["local_id"], outer["local_id"])

        # Back in the outer layer, exactly as it was before the inner entry.
        assert _snapshot() == outer
        assert config.data_dir == outer_dir.resolve()

    assert _snapshot() == base
    assert id(db._local) == base["local_id"]
