"""Deterministic quiz scenario / bulk generator (``keepstack/seed_quiz.py``).

``keepstack`` is imported inside functions and fixtures, never at module level,
so collecting this module cannot create the ``config`` singleton before
``tests/test_core.py`` has set ``KEEPSTACK_DATA_DIR``. Every database lives in
a ``tmp_path`` directory (via ``isolated_db`` / ``isolation``); the seed-quiz
CLI runs in a subprocess whose ``KEEPSTACK_DATA_DIR`` points into ``tmp_path``,
so the current process's ``config`` is never touched.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE = datetime.fromisoformat("2026-01-01T00:00:00+00:00")


# --------------------------------------------------------------------------- helpers

def _count(conn, sql: str, params=()) -> int:
    return conn.execute(sql, params).fetchone()[0]


def _files(directory: Path) -> list[Path]:
    return [p for p in directory.rglob("*") if p.is_file()] if directory.exists() else []


def _offset(created_at: str, base: datetime = BASE) -> float:
    return (datetime.fromisoformat(created_at) - base).total_seconds()


def _snapshot(conn):
    """Everything the generator decides: uuid, created_at, tags, collection."""
    tags: dict[int, list[str]] = {}
    for r in conn.execute(
        "SELECT at.asset_id, t.name FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
        "ORDER BY at.asset_id, t.name"
    ):
        tags.setdefault(r["asset_id"], []).append(r["name"])
    colls: dict[int, list[str]] = {}
    for r in conn.execute(
        "SELECT ca.asset_id, c.uuid FROM collection_assets ca "
        "JOIN collections c ON c.id = ca.collection_id ORDER BY ca.asset_id, c.uuid"
    ):
        colls.setdefault(r["asset_id"], []).append(r["uuid"])
    assets = [
        (r["uuid"], r["created_at"], r["media_type"], r["status"],
         tuple(tags.get(r["id"], ())), tuple(colls.get(r["id"], ())))
        for r in conn.execute("SELECT id, uuid, created_at, media_type, status FROM assets ORDER BY id")
    ]
    collections = [
        (r["uuid"], r["name"], r["created_at"])
        for r in conn.execute("SELECT uuid, name, created_at FROM collections ORDER BY id")
    ]
    return assets, collections


def _generate(isolation, directory: Path, **kwargs):
    """Build the scenario in a fresh database at ``directory``; return (index, snapshot)."""
    from keepstack.db import get_conn, init_db
    from keepstack.seed_quiz import build_scenario

    directory.mkdir(parents=True, exist_ok=True)
    with isolation(directory):
        init_db()
        conn = get_conn()
        idx = build_scenario(conn, **kwargs)
        return idx, _snapshot(conn)


def _active_members(conn, collection_id: int) -> int:
    return _count(
        conn,
        "SELECT COUNT(*) FROM collection_assets ca JOIN assets a ON a.id = ca.asset_id "
        "WHERE ca.collection_id = ? AND a.status = 'active'",
        (collection_id,),
    )


def _run_cli(data_dir: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["KEEPSTACK_DATA_DIR"] = str(data_dir)
    env["KEEPSTACK_OCR_ENABLED"] = "0"
    env["KEEPSTACK_AI_ENABLED"] = "0"
    return subprocess.run(
        [sys.executable, "-m", "keepstack", "seed-quiz", *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )


def _raw(db_file: Path, sql: str, params=()):
    """Read a CLI-built database with plain sqlite3 (no keepstack config involved)."""
    con = sqlite3.connect(db_file)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


# --------------------------------------------------------------------------- determinism

def test_same_seed_twice_is_identical(isolation, tmp_path):
    idx_a, snap_a = _generate(isolation, tmp_path / "a", with_images=False)
    idx_b, snap_b = _generate(isolation, tmp_path / "b", with_images=False)
    assert snap_a == snap_b
    assert idx_a == idx_b
    assert len(snap_a[0]) == 50


def test_different_seed_changes_uuids_but_not_timestamps(isolation, tmp_path):
    _, snap_a = _generate(isolation, tmp_path / "a", with_images=False, seed=1)
    _, snap_b = _generate(isolation, tmp_path / "b", with_images=False, seed=2)
    assert [r[0] for r in snap_a[0]] != [r[0] for r in snap_b[0]]
    assert [r[1] for r in snap_a[0]] == [r[1] for r in snap_b[0]]
    assert [r[4] for r in snap_a[0]] == [r[4] for r in snap_b[0]]


# --------------------------------------------------------------------------- counts

def test_row_counts(isolated_db, scenario):
    from keepstack.db import get_conn

    conn = get_conn()
    assert _count(conn, "SELECT COUNT(*) FROM assets") == 50
    assert _count(conn, "SELECT COUNT(*) FROM assets WHERE status = 'active'") == 48
    assert _count(conn, "SELECT COUNT(*) FROM assets WHERE status = 'deleted'") == 2
    assert _count(conn, "SELECT COUNT(*) FROM asset_fts") == 50
    assert _count(conn, "SELECT COUNT(*) FROM collections") == 2
    assert len(scenario.all_uuids) == 50
    assert len(set(scenario.all_uuids)) == 50


def test_group_sizes(scenario):
    assert len(scenario.group_h) == 20
    assert len(scenario.group_n) == 16
    assert len(scenario.group_k) == 3
    assert len(scenario.group_x) == 2
    assert len(scenario.group_t) == 1
    assert len(scenario.group_c) == 8
    groups = [scenario.group_h, scenario.group_n, scenario.group_k,
              scenario.group_x, scenario.group_t, scenario.group_c]
    assert sum(len(g) for g in groups) == 50
    assert set().union(*groups) == set(scenario.all_uuids)
    assert scenario.deleted_uuids == frozenset(scenario.group_x)
    # 16 grid cells in H and N each; the answer cell holds the five answers.
    assert len(scenario.h_cells) == len(scenario.n_cells) == 16
    assert sum(len(v) for v in scenario.h_cells.values()) == 20
    assert sum(len(v) for v in scenario.n_cells.values()) == 16
    answer_cell = ("C1", frozenset({"approved", "campaign"}))
    assert frozenset(scenario.h_cells[answer_cell]) == scenario.answer_uuids


def test_active_collection_membership(isolated_db, scenario):
    from keepstack.db import get_conn

    conn = get_conn()
    c1 = _active_members(conn, scenario.campaign_id)
    c2 = _active_members(conn, scenario.archive_id)
    none = _count(
        conn,
        "SELECT COUNT(*) FROM assets a WHERE a.status = 'active' AND NOT EXISTS "
        "(SELECT 1 FROM collection_assets ca WHERE ca.asset_id = a.id)",
    )
    assert (c1, c2, none) == (20, 19, 9)
    assert c1 + c2 + none == 48
    # The two deleted rows still sit in C1 but are not counted above.
    assert _count(
        conn, "SELECT COUNT(*) FROM collection_assets WHERE collection_id = ?",
        (scenario.campaign_id,),
    ) == 22
    names = {r["uuid"]: r["name"] for r in conn.execute("SELECT uuid, name FROM collections")}
    assert names == {scenario.campaign_uuid: "Campaign 2026", scenario.archive_uuid: "Archive"}


def test_answer_set_media_types_and_ties(isolated_db, scenario):
    from keepstack.db import get_conn

    conn = get_conn()
    rows = {
        r["uuid"]: r
        for r in conn.execute("SELECT uuid, media_type, created_at, status FROM assets")
    }
    answers = [rows[u] for u in scenario.answer_uuids]
    assert len(answers) == 5
    assert sorted(r["media_type"] for r in answers) == ["document", "document", "image", "image", "image"]
    assert all(r["status"] == "active" for r in answers)
    assert rows[scenario.ans_old]["media_type"] == "document"
    assert rows[scenario.ans_tie_3]["media_type"] == "document"
    assert rows[scenario.ans_new]["media_type"] == "image"

    # Tie group: identical created_at, different from every other asset.
    tie_values = {rows[u]["created_at"] for u in scenario.tie_group_uuids}
    assert len(scenario.tie_group_uuids) == 3
    assert len(tie_values) == 1
    tie_value = tie_values.pop()
    others = [r["created_at"] for u, r in rows.items() if u not in scenario.tie_group_uuids]
    assert len(others) == 47
    assert tie_value not in others

    # Orders documented for the answer set.
    assert scenario.answer_newest_order == tuple(reversed(scenario.answer_oldest_order))
    ids = {r["uuid"]: r["id"] for r in conn.execute("SELECT id, uuid FROM assets")}
    assert [ids[u] for u in scenario.answer_oldest_order] == sorted(ids[u] for u in scenario.answer_uuids)


def test_created_at_is_derived_from_base_ts_only(isolation, tmp_path):
    from keepstack.seed_quiz import BASE_TS

    assert datetime.fromisoformat(BASE_TS) == BASE
    idx, snap = _generate(isolation, tmp_path / "a", with_images=False)
    assets = snap[0]
    stamps = [r[1] for r in assets]
    offsets = [_offset(s) for s in stamps]
    assert idx.base_ts == BASE_TS
    assert all(o >= 0 for o in offsets)
    assert all(o == int(o) for o in offsets)  # whole-second offsets from BASE_TS

    by_uuid = {r[0]: _offset(r[1]) for r in assets}
    assert by_uuid[idx.ans_old] == 1000
    assert by_uuid[idx.ans_tie_1] == by_uuid[idx.ans_tie_2] == by_uuid[idx.ans_tie_3] == 3000
    assert by_uuid[idx.ans_new] == 5000
    # Every other row: BASE_TS + 10000 s + 7 s * insertion index (all unique).
    expected = {
        r[0]: 10000 + 7 * k for k, r in enumerate(assets) if r[0] not in idx.answer_uuids
    }
    assert {u: by_uuid[u] for u in expected} == expected
    assert len({by_uuid[u] for u in expected}) == 45

    # Shifting base_ts shifts every created_at by exactly the same amount, so
    # nothing depends on the wall clock.
    shifted_base = "2030-06-15T12:30:00+00:00"
    _, snap2 = _generate(isolation, tmp_path / "b", with_images=False, base_ts=shifted_base)
    shifted = datetime.fromisoformat(shifted_base)
    assert [_offset(r[1], shifted) for r in snap2[0]] == offsets


# --------------------------------------------------------------------------- images

def test_with_images_writes_one_blob_and_one_thumbnail(isolation, tmp_path, monkeypatch):
    from keepstack import ingest
    from keepstack.config import config
    from keepstack.db import get_conn, init_db
    from keepstack.seed_quiz import build_bulk, build_scenario

    def _boom(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("ingest_stream must not be used by the generator")

    monkeypatch.setattr(ingest, "ingest_stream", _boom)

    with isolation(tmp_path / "img"):
        init_db()
        conn = get_conn()
        idx = build_scenario(conn, with_images=True)
        assert idx.with_images is True

        assert len(_files(config.blob_dir)) == 1
        assert len(_files(config.thumb_dir)) == 1

        thumb_keys = {r[0] for r in conn.execute("SELECT thumb_key FROM assets")}
        assert thumb_keys == {idx.thumb_key}
        assert idx.thumb_key is not None
        assert (config.thumb_dir / idx.thumb_key).is_file()
        shas = {r[0] for r in conn.execute("SELECT sha256 FROM assets")}
        keys = {r[0] for r in conn.execute("SELECT storage_key FROM assets")}
        assert shas == {idx.sha256}
        assert keys == {idx.storage_key}
        assert (config.blob_dir / idx.storage_key).is_file()

        # No row comes from ingest_stream: the totals are exactly the scenario's.
        assert _count(conn, "SELECT COUNT(*) FROM assets") == 50
        assert _count(conn, "SELECT COUNT(*) FROM assets WHERE status = 'active'") == 48
        assert _count(conn, "SELECT COUNT(*) FROM asset_fts") == 50
        assert _count(conn, "SELECT COUNT(*) FROM audit_log") == 0

        # Bulk rows with images reuse the same single blob and thumbnail.
        build_bulk(conn, 20, with_images=True)
        assert len(_files(config.blob_dir)) == 1
        assert len(_files(config.thumb_dir)) == 1
        assert {r[0] for r in conn.execute("SELECT thumb_key FROM assets")} == {idx.thumb_key}
        assert _count(conn, "SELECT COUNT(*) FROM assets") == 70


def test_without_images_writes_no_files(isolated_db, scenario):
    from keepstack.config import config
    from keepstack.db import get_conn

    assert scenario.with_images is False
    assert scenario.thumb_key is None
    assert _files(config.blob_dir) == []
    assert _files(config.thumb_dir) == []
    conn = get_conn()
    assert _count(conn, "SELECT COUNT(*) FROM assets WHERE thumb_key IS NOT NULL") == 0
    assert _count(conn, "SELECT COUNT(*) FROM assets WHERE thumb_key IS NULL") == 50


# --------------------------------------------------------------------------- bulk

def test_build_bulk_row_count_and_timestamp_collisions(isolated_db, scenario):
    from keepstack.db import get_conn
    from keepstack.seed_quiz import build_bulk

    conn = get_conn()
    n = 300
    build_bulk(conn, n, 42)
    assert _count(conn, "SELECT COUNT(*) FROM assets") == 50 + n
    assert _count(conn, "SELECT COUNT(*) FROM asset_fts") == 50 + n
    assert _count(conn, "SELECT COUNT(*) FROM assets WHERE filename LIKE 'bulk_%'") == n
    assert _count(conn, "SELECT COUNT(DISTINCT uuid) FROM assets") == 50 + n

    stamps = [r[0] for r in conn.execute("SELECT created_at FROM assets WHERE filename LIKE 'bulk_%'")]
    assert len(stamps) == n
    assert len(set(stamps)) / n < 0.10
    assert all(_offset(s) >= 0 for s in stamps)

    # Scenario counts are unchanged by the noise rows.
    assert _active_members(conn, scenario.campaign_id) == 20
    assert _active_members(conn, scenario.archive_id) == 19


def test_build_bulk_zero_inserts_nothing_and_is_deterministic(isolation, tmp_path):
    from keepstack.db import get_conn, init_db
    from keepstack.seed_quiz import build_bulk, build_scenario

    snaps = []
    for name in ("a", "b"):
        d = tmp_path / name
        d.mkdir()
        with isolation(d):
            init_db()
            conn = get_conn()
            build_scenario(conn, with_images=False)
            build_bulk(conn, 0, 42)
            assert _count(conn, "SELECT COUNT(*) FROM assets") == 50
            build_bulk(conn, 40, 42)
            assert _count(conn, "SELECT COUNT(*) FROM assets") == 90
            snaps.append(_snapshot(conn))
    assert snaps[0] == snaps[1]


def test_init_db_again_after_seeding_is_harmless(isolated_db, scenario):
    from keepstack.db import get_conn, init_db
    from keepstack.seed_quiz import build_bulk

    conn = get_conn()
    build_bulk(conn, 25)
    before = _snapshot(conn)
    init_db()
    init_db()
    conn = get_conn()
    assert _snapshot(conn) == before
    assert _count(conn, "SELECT COUNT(*) FROM assets") == 75
    assert _count(conn, "SELECT COUNT(*) FROM asset_fts") == 75


# --------------------------------------------------------------------------- CLI

def test_cli_seed_quiz_refuses_rerun_and_reset_only_touches_target(isolation, tmp_path):
    target = tmp_path / "target"
    other = tmp_path / "other"
    target_db = target / "keepstack.db"
    other_db = other / "keepstack.db"

    first = _run_cli(target, "--bulk", "20")
    assert first.returncode == 0, first.stderr
    assert "Seeded 70 assets" in first.stdout
    other_run = _run_cli(other)
    assert other_run.returncode == 0, other_run.stderr

    assert _raw(target_db, "SELECT COUNT(*) FROM assets") == [(70,)]
    assert _raw(target_db, "SELECT COUNT(*) FROM asset_fts") == [(70,)]
    assert len(_files(target / "blobs")) == 1
    assert len(_files(target / "thumbnails")) == 1
    old_uuids = {r[0] for r in _raw(target_db, "SELECT uuid FROM assets")}

    # A re-run without --reset is refused and leaves the data alone.
    again = _run_cli(target, "--bulk", "20")
    assert again.returncode != 0
    assert "--reset" in again.stderr
    assert _raw(target_db, "SELECT COUNT(*) FROM assets") == [(70,)]
    assert {r[0] for r in _raw(target_db, "SELECT uuid FROM assets")} == old_uuids

    # Rows that --reset must keep.
    con = sqlite3.connect(target_db)
    con.execute(
        "INSERT INTO users (username, password_hash, role, created_at) "
        "VALUES ('keeper', 'x', 'admin', '2026-01-01T00:00:00+00:00')"
    )
    con.execute("INSERT INTO schema_meta (key, value) VALUES ('keep', 'me')")
    con.commit()
    con.close()
    users_before = _raw(target_db, "SELECT * FROM users ORDER BY id")
    meta_before = _raw(target_db, "SELECT * FROM schema_meta ORDER BY key")
    other_before = _raw(other_db, "SELECT uuid, created_at FROM assets ORDER BY id")
    assert len(other_before) == 50

    reset = _run_cli(target, "--reset", "--bulk", "5", "--seed", "7")
    assert reset.returncode == 0, reset.stderr
    assert "Seeded 55 assets" in reset.stdout
    assert _raw(target_db, "SELECT COUNT(*) FROM assets") == [(55,)]
    assert _raw(target_db, "SELECT COUNT(*) FROM asset_fts") == [(55,)]
    assert _raw(target_db, "SELECT COUNT(*) FROM collections") == [(2 + 4,)]
    assert {r[0] for r in _raw(target_db, "SELECT uuid FROM assets")}.isdisjoint(old_uuids)
    assert _raw(target_db, "SELECT * FROM users ORDER BY id") == users_before
    assert _raw(target_db, "SELECT * FROM schema_meta ORDER BY key") == meta_before
    assert len(_files(target / "blobs")) == 1
    assert len(_files(target / "thumbnails")) == 1

    # The other database was never touched.
    assert _raw(other_db, "SELECT uuid, created_at FROM assets ORDER BY id") == other_before

    # A CLI-built (and reset) database can be opened by init_db() again.
    from keepstack.db import get_conn, init_db

    with isolation(target):
        init_db()
        assert _count(get_conn(), "SELECT COUNT(*) FROM assets") == 55


def test_cli_rejects_invalid_arguments(tmp_path):
    result = _run_cli(tmp_path / "bad", "--bulk", "-3")
    assert result.returncode == 2
    assert "usage" in result.stderr
    assert not (tmp_path / "bad" / "keepstack.db").exists()
    result = _run_cli(tmp_path / "bad", "--nope")
    assert result.returncode == 2


def test_cli_does_not_change_current_process_config(tmp_path):
    """The subprocess is the only thing pointed at tmp_path; this process keeps its own paths."""
    from keepstack.config import config

    before = (config.data_dir, config.db_path, config.blob_dir, config.thumb_dir)
    result = _run_cli(tmp_path / "cli")
    assert result.returncode == 0, result.stderr
    assert (config.data_dir, config.db_path, config.blob_dir, config.thumb_dir) == before
    assert tmp_path.resolve() not in config.data_dir.parents and config.data_dir != tmp_path.resolve() / "cli"
    assert not (REPO_ROOT / "data").exists()
