"""Tests for the paging / sorting defects D3, D4 and D12.

D3 and D12 are fixed and run as regression tests; the root cause of each is
recorded in the test's docstring. D4 (invalid limit / offset / sort values) is
not fixed yet: its test stays ``xfail(strict=True)`` and must be un-marked in
the commit that fixes it (a strict xfail that starts passing breaks the run,
which forces that).

``keepstack`` is never imported at module level (see ``tests/conftest.py``).
"""
from __future__ import annotations

import pytest

# Expected order keys follow the design: created_at then id, same direction.
_HARBOR_MATCHES_SQL = (
    "SELECT a.uuid, a.created_at FROM assets a "
    "JOIN asset_fts f ON f.rowid = a.id "
    "WHERE asset_fts MATCH '\"harbor\"*' AND a.status = 'active' "
    "ORDER BY a.created_at {d}, a.id {d}"
)


def _harbor_expected(direction: str) -> list[tuple[str, str]]:
    from keepstack.db import get_conn

    rows = get_conn().execute(_HARBOR_MATCHES_SQL.format(d=direction)).fetchall()
    return [(r["uuid"], r["created_at"]) for r in rows]


def _active_total() -> int:
    from keepstack.db import get_conn

    return get_conn().execute(
        "SELECT COUNT(*) FROM assets WHERE status = 'active'"
    ).fetchone()[0]


# --------------------------------------------------------------------------- D3

@pytest.mark.parametrize(
    "sort, direction", [("newest", "DESC"), ("oldest", "ASC")], ids=["newest", "oldest"]
)
def test_keyword_search_honours_sort(scenario, client, auth, sort, direction):
    """Regression for D3: a keyword search follows the requested ``sort``.

    Historical defect: with a keyword, search() ordered by bm25(asset_fts) and
    ignored `sort` (search.py: order = bm25(...) if q.strip() else SORTS[sort]),
    so sort=newest/oldest did not follow created_at. Expected: created_at then
    id, in the direction of the sort.
    """
    # One case per direction so that each is reported on its own.
    expected = _harbor_expected(direction)
    # Sanity: the matched set is the 23 active harbor assets from the design.
    assert len(expected) == 23

    r = client.get(
        "/api/assets", params={"q": "harbor", "sort": sort, "limit": 200}, headers=auth
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 23
    assert [item["uuid"] for item in body["items"]] == [u for u, _ in expected]


# --------------------------------------------------------------------------- D4

@pytest.mark.xfail(
    strict=True,
    reason="D4: list_assets has no lower bound on limit/offset and no enum for "
    "sort; limit=-1 / limit=0 / offset=-5 / sort=bogus are accepted (200) "
    "instead of 422",
)
@pytest.mark.parametrize(
    "params",
    [
        {"limit": -1},
        {"limit": 0},
        {"offset": -5},
        {"sort": "bogus"},
    ],
    ids=["limit=-1", "limit=0", "offset=-5", "sort=bogus"],
)
def test_invalid_paging_params_rejected(scenario, client, auth, params):
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 422


# -------------------------------------------------------------------------- D12

@pytest.mark.parametrize("offset", [2**63, 2**64, 10**30], ids=["2**63", "2**64", "10**30"])
def test_huge_offset_returns_empty_page(scenario, client, auth, offset):
    """Regression for D12: a huge offset returns an empty page, not HTTP 500.

    Historical defect: offset had no upper bound and was bound straight into
    SQLite; values >= 2**63 raised OverflowError (int too large to convert to
    SQLite INTEGER) -> HTTP 500. Expected: HTTP 200 with empty items and the
    real total.
    """
    expected_total = _active_total()
    assert expected_total == 48

    r = client.get("/api/assets", params={"offset": offset}, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == expected_total
