"""Sorting, paging and index tests for ``GET /api/assets`` (defects D3, D4, D12).

All three defects are fixed; each one runs as a regression test and records its
root cause in the docstring. Beyond the regressions the module covers the sort
keys (Requirement 6), pagination (Requirement 7) and the two new indexes
(Requirement 19.1, 19.2).

Expected values never come from the code under test. They are design
constants (the answer-set order, the business-scenario page counts) or are
computed here with direct SQL on the scenario database plus a plain Python
sort. The Python sort keys follow the design's ``SORTS`` table: the selected
key and then ``id`` in the same direction.

``keepstack`` is never imported at module level (see ``tests/conftest.py``).
"""
from __future__ import annotations

import pytest

# Business scenario (design: "业务场景"): harbor in Campaign 2026, tags approved
# and campaign included, internal excluded. 5 matches, 3 of them tied on
# created_at.
_ANSWER_NEWEST = ("ans_new", "ans_tie_3", "ans_tie_2", "ans_tie_1", "ans_old")
_TIE_LABELS = ("ans_tie_1", "ans_tie_2", "ans_tie_3")

_ACTIVE_TOTAL = 48          # design "计数核算": 50 rows - 2 deleted
_HARBOR_TOTAL = 23
_ANSWER_TOTAL = 5

_ALL_SORTS = ("newest", "oldest", "name", "largest")
_PAGE_SIZES = (1, 2, 3, 7, 200)
_HUGE_OFFSETS = (2**31, 2**63 - 1, 2**63, 2**64, 10**30)
_HUGE_IDS = ("2**31", "2**63-1", "2**63", "2**64", "10**30")

# Design order keys: (python sort key, reverse). Each key is followed by ``id``
# in the same direction. Python compares str by code point, which orders the
# same way as SQLite's default BINARY collation on UTF-8 text.
_ORDERS = {
    "newest": (lambda r: (r["created_at"], r["id"]), True),
    "oldest": (lambda r: (r["created_at"], r["id"]), False),
    "name": (lambda r: (r["title"], r["id"]), False),
    "largest": (lambda r: (r["size"], r["id"]), True),
}

_HARBOR_IDS_SQL = (
    "SELECT a.id FROM assets a WHERE a.status = 'active' AND a.id IN "
    "(SELECT rowid FROM asset_fts WHERE asset_fts MATCH '\"harbor\"*')"
)


# --------------------------------------------------------------------- helpers
def _active_rows() -> list[dict]:
    from keepstack.db import get_conn

    rows = get_conn().execute(
        "SELECT id, uuid, title, size, created_at FROM assets WHERE status = 'active'"
    ).fetchall()
    return [dict(r) for r in rows]


def _active_total() -> int:
    from keepstack.db import get_conn

    return get_conn().execute(
        "SELECT COUNT(*) FROM assets WHERE status = 'active'"
    ).fetchone()[0]


def _harbor_expected(direction: str) -> list[tuple[str, str]]:
    """Harbor matches ordered by created_at then id, straight from SQL."""
    from keepstack.db import get_conn

    rows = get_conn().execute(
        "SELECT a.uuid, a.created_at FROM assets a JOIN asset_fts f ON f.rowid = a.id "
        "WHERE asset_fts MATCH '\"harbor\"*' AND a.status = 'active' "
        f"ORDER BY a.created_at {direction}, a.id {direction}"
    ).fetchall()
    return [(r["uuid"], r["created_at"]) for r in rows]


def _expected_sequence(sort: str, members: set[str]) -> list[str]:
    """uuids of ``members`` ordered by the design's sort key (+ id)."""
    key, reverse = _ORDERS[sort]
    rows = [r for r in _active_rows() if r["uuid"] in members]
    return [r["uuid"] for r in sorted(rows, key=key, reverse=reverse)]


def _harbor_members() -> set[str]:
    from keepstack.db import get_conn

    conn = get_conn()
    ids = {r[0] for r in conn.execute(_HARBOR_IDS_SQL).fetchall()}
    return {r["uuid"] for r in _active_rows() if r["id"] in ids}


def _case(name: str, scenario) -> tuple[dict, set[str]]:
    """Filter params and the expected member uuids for a named filter case."""
    if name == "all":
        return {}, {r["uuid"] for r in _active_rows()}
    if name == "harbor":
        return {"q": "harbor"}, _harbor_members()
    if name == "business":
        return (
            {
                "q": "harbor",
                "collection_id": scenario.campaign_id,
                "tag": ["approved", "campaign"],
                "exclude_tag": "internal",
            },
            set(scenario.answer_uuids),
        )
    raise AssertionError(name)


def _uuids(client, auth, **params) -> tuple[int, list[str]]:
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    return body["total"], [item["uuid"] for item in body["items"]]


def _walk(client, auth, params: dict, page_size: int) -> tuple[list[list[str]], set[int]]:
    """Request sequential pages until an empty page; return pages and totals."""
    pages: list[list[str]] = []
    totals: set[int] = set()
    offset = 0
    while True:
        r = client.get(
            "/api/assets",
            params={**params, "limit": page_size, "offset": offset},
            headers=auth,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        totals.add(body["total"])
        page = [item["uuid"] for item in body["items"]]
        if not page:
            return pages, totals
        pages.append(page)
        offset += page_size
        assert len(pages) <= 1000, "paging did not terminate"


# ------------------------------------------------------------------------- D3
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
    assert len(expected) == _HARBOR_TOTAL
    r = client.get(
        "/api/assets", params={"q": "harbor", "sort": sort, "limit": 200}, headers=auth
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == _HARBOR_TOTAL
    assert [item["uuid"] for item in body["items"]] == [u for u, _ in expected]


# ------------------------------------------------------------------------- D4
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
    """Regression for D4: invalid limit / offset / sort values are rejected.

    Historical defect: list_assets had no lower bound on ``limit`` and
    ``offset`` and no enum for ``sort``, so limit=-1 (SQLite: no limit) returned
    every row, limit=0 and offset=-5 were accepted, and sort=bogus silently fell
    back to the default order. Expected: HTTP 422 for each of them.
    """
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 422


# ------------------------------------------------------------------------ D12
@pytest.mark.parametrize("offset", _HUGE_OFFSETS, ids=_HUGE_IDS)
def test_huge_offset_returns_empty_page(scenario, client, auth, offset):
    """Regression for D12: a huge offset returns an empty page, not HTTP 500.

    Historical defect: offset had no upper bound and was bound straight into
    SQLite; values >= 2**63 raised OverflowError (int too large to convert to
    SQLite INTEGER) -> HTTP 500. Expected: HTTP 200 with empty items and the
    real total.
    """
    expected_total = _active_total()
    assert expected_total == _ACTIVE_TOTAL
    r = client.get("/api/assets", params={"offset": offset}, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == expected_total


@pytest.mark.parametrize("offset", _HUGE_OFFSETS, ids=_HUGE_IDS)
def test_huge_offset_with_filters_keeps_real_total(scenario, client, auth, offset):
    params, members = _case("business", scenario)
    r = client.get("/api/assets", params={**params, "offset": offset, "limit": 200}, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == len(members) == _ANSWER_TOTAL
    assert body["offset"] == offset


# --------------------------------------------------------------------- sorting
def test_answer_set_newest_and_oldest_order(scenario, client, auth):
    """Requirements 6.5, 6.6: the design's answer-set order and its reverse."""
    by_label = {
        "ans_new": scenario.ans_new,
        "ans_tie_3": scenario.ans_tie_3,
        "ans_tie_2": scenario.ans_tie_2,
        "ans_tie_1": scenario.ans_tie_1,
        "ans_old": scenario.ans_old,
    }
    newest = [by_label[label] for label in _ANSWER_NEWEST]
    oldest = list(reversed(newest))
    # The scenario's own ordered handles agree with the design order.
    assert tuple(newest) == scenario.answer_newest_order
    assert tuple(oldest) == scenario.answer_oldest_order
    assert set(newest) == set(scenario.answer_uuids)

    params, _ = _case("business", scenario)
    total, got_newest = _uuids(client, auth, **params, sort="newest")
    assert total == _ANSWER_TOTAL
    assert got_newest == newest
    total, got_oldest = _uuids(client, auth, **params, sort="oldest")
    assert total == _ANSWER_TOTAL
    assert got_oldest == oldest


def test_default_sort_is_newest(scenario, client, auth):
    """Requirement 6.1: no ``sort`` parameter means ``newest``."""
    params, _ = _case("business", scenario)
    _, default = _uuids(client, auth, **params)
    _, newest = _uuids(client, auth, **params, sort="newest")
    assert default == newest == list(scenario.answer_newest_order)
    _, all_default = _uuids(client, auth, limit=200)
    _, all_newest = _uuids(client, auth, limit=200, sort="newest")
    assert all_default == all_newest


@pytest.mark.parametrize("case", ["all", "harbor"])
def test_oldest_is_exact_reverse_of_newest(scenario, client, auth, case):
    """Requirement 6.2: ``id`` follows the key's direction, so even tied
    created_at values reverse exactly."""
    params, members = _case(case, scenario)
    _, newest = _uuids(client, auth, **params, sort="newest", limit=200)
    _, oldest = _uuids(client, auth, **params, sort="oldest", limit=200)
    assert len(newest) == len(members)
    assert oldest == list(reversed(newest))


@pytest.mark.parametrize("case", ["all", "harbor", "business"])
@pytest.mark.parametrize("sort", _ALL_SORTS)
def test_every_sort_matches_independent_ordering(scenario, client, auth, case, sort):
    """Requirements 6.1-6.3: each key, with or without a keyword, orders by the
    key then ``id`` in the same direction (expected order computed from SQL rows
    and a plain Python sort)."""
    params, members = _case(case, scenario)
    expected = _expected_sequence(sort, members)
    assert expected  # guard: the case has matches
    total, got = _uuids(client, auth, **params, sort=sort, limit=200)
    assert total == len(members)
    assert got == expected


def test_name_sort_has_ties_resolved_by_id(scenario, client, auth):
    """Requirement 6.2 for ``name``: duplicate titles are ordered by id ASC."""
    rows = _active_rows()
    titles = [r["title"] for r in rows]
    assert len(set(titles)) < len(titles)  # guard: the scenario has duplicate titles
    _, got = _uuids(client, auth, sort="name", limit=200)
    by_uuid = {r["uuid"]: r for r in rows}
    keys = [(by_uuid[u]["title"], by_uuid[u]["id"]) for u in got]
    assert keys == sorted(keys)
    assert got == _expected_sequence("name", set(by_uuid))


def test_largest_sort_ties_resolved_by_id_descending(scenario, client, auth):
    """Requirement 6.2 for ``largest``: equal sizes are ordered by id DESC.

    The scenario gives every row a distinct size, so a few rows are made equal
    directly in the test database first.
    """
    from keepstack.db import get_conn

    conn = get_conn()
    conn.execute(
        "UPDATE assets SET size = 777 WHERE id IN "
        "(SELECT id FROM assets WHERE status = 'active' ORDER BY id LIMIT 6)"
    )
    conn.commit()
    rows = _active_rows()
    assert sum(1 for r in rows if r["size"] == 777) == 6  # guard: ties exist
    expected = _expected_sequence("largest", {r["uuid"] for r in rows})
    _, got = _uuids(client, auth, sort="largest", limit=200)
    assert got == expected
    by_uuid = {r["uuid"]: r for r in rows}
    tied = [by_uuid[u]["id"] for u in got if by_uuid[u]["size"] == 777]
    assert tied == sorted(tied, reverse=True)


@pytest.mark.parametrize("sort", ["bogus", "", "NEWEST", "created_at", "newest;DROP TABLE assets"])
def test_invalid_sort_is_rejected(scenario, client, auth, sort):
    """Requirement 6.4: a ``sort`` outside the four keys is HTTP 422."""
    r = client.get("/api/assets", params={"sort": sort}, headers=auth)
    assert r.status_code == 422
    r = client.get("/api/assets", params={"q": "harbor", "sort": sort}, headers=auth)
    assert r.status_code == 422


@pytest.mark.parametrize("sort", _ALL_SORTS)
def test_repeated_requests_return_same_order(scenario, client, auth, sort):
    """Requirement 6.7: unchanged data gives the same order every time."""
    params, _ = _case("harbor", scenario)
    first = _uuids(client, auth, **params, sort=sort, limit=200)
    for _ in range(3):
        assert _uuids(client, auth, **params, sort=sort, limit=200) == first


# ------------------------------------------------------------------ pagination
@pytest.mark.parametrize("page_size", _PAGE_SIZES)
@pytest.mark.parametrize("case", ["all", "harbor", "business"])
def test_paging_partitions_the_ordered_result(scenario, client, auth, case, page_size):
    """Requirements 7.6, 7.7: for every sort, the concatenated pages equal the
    one-shot ordered sequence, with no duplicate, no omission and the same
    ``total`` on every page."""
    params, members = _case(case, scenario)
    for sort in _ALL_SORTS:
        expected = _expected_sequence(sort, members)
        pages, totals = _walk(client, auth, {**params, "sort": sort}, page_size)
        flat = [u for page in pages for u in page]
        assert flat == expected, (case, sort, page_size)
        assert len(set(flat)) == len(flat), (case, sort, page_size)
        assert totals == {len(members)}, (case, sort, page_size)
        assert all(len(p) == page_size for p in pages[:-1]), (case, sort, page_size)
        assert 1 <= len(pages[-1]) <= page_size, (case, sort, page_size)
        # The same sequence from a single request taking everything.
        _, one_shot = _uuids(client, auth, **params, sort=sort, limit=200)
        assert one_shot == flat, (case, sort, page_size)


@pytest.mark.parametrize(
    "page_size, expected_sizes", [(2, [2, 2, 1]), (3, [3, 2])], ids=["size2", "size3"]
)
@pytest.mark.parametrize("sort", ["newest", "oldest"])
def test_business_scenario_page_counts(scenario, client, auth, sort, page_size, expected_sizes):
    """Design "计数核算": the 5 answers take 3 pages of 2 or 2 pages of 3."""
    params, _ = _case("business", scenario)
    pages, totals = _walk(client, auth, {**params, "sort": sort}, page_size)
    assert [len(p) for p in pages] == expected_sizes
    assert totals == {_ANSWER_TOTAL}
    expected = (
        scenario.answer_newest_order if sort == "newest" else scenario.answer_oldest_order
    )
    assert tuple(u for p in pages for u in p) == expected


@pytest.mark.parametrize("sort", ["newest", "oldest"])
@pytest.mark.parametrize("page_size", [1, 2, 3, 4])
def test_tie_group_across_page_boundary_appears_once(scenario, client, auth, sort, page_size):
    """Requirement 7.8: tied created_at members straddling a page boundary are
    each returned exactly once."""
    params, _ = _case("business", scenario)
    ties = set(scenario.tie_group_uuids)
    assert len(ties) == len(_TIE_LABELS) == 3
    pages, _ = _walk(client, auth, {**params, "sort": sort}, page_size)
    flat = [u for p in pages for u in p]
    assert sorted(u for u in flat if u in ties) == sorted(ties)  # each exactly once
    assert len(flat) == _ANSWER_TOTAL
    if page_size <= 3:  # sizes 1-3 split the group; size 4 keeps it on one page
        pages_with_ties = [i for i, p in enumerate(pages) if ties & set(p)]
        assert len(pages_with_ties) >= 2  # guard: the group does span a boundary


@pytest.mark.parametrize("sort", _ALL_SORTS)
def test_offset_total_minus_one_returns_last_item(scenario, client, auth, sort):
    """Requirement 7.9: offset == total - 1 yields exactly the last item."""
    params, members = _case("all", scenario)
    expected = _expected_sequence(sort, members)
    total = len(expected)
    assert total == _ACTIVE_TOTAL
    got_total, got = _uuids(client, auth, **params, sort=sort, offset=total - 1, limit=5)
    assert got_total == total
    assert got == [expected[-1]]


@pytest.mark.parametrize("case", ["all", "harbor", "business"])
def test_offset_at_or_past_total_is_empty_200(scenario, client, auth, case):
    """Requirement 7.10: offset >= total is 200 with no items and the real total."""
    params, members = _case(case, scenario)
    total = len(members)
    for offset in (total, total + 1, total + 1000):
        for limit in (1, 60, 200):
            got_total, got = _uuids(client, auth, **params, offset=offset, limit=limit)
            assert got_total == total
            assert got == []


@pytest.mark.parametrize(
    "params",
    [
        {"q": "zzzznomatch"},
        {"q": "!!!"},
        {"tag": ["approved"], "exclude_tag": ["approved"]},
    ],
    ids=["no-match", "no-terms", "include-and-exclude-same-tag"],
)
def test_total_zero_gives_empty_page_for_every_offset(scenario, client, auth, params):
    """Requirement 7.12: total == 0 returns an empty page for any offset."""
    for offset in (0, 1, 5, 47, 48, 2**31, 2**63, 10**30):
        r = client.get("/api/assets", params={**params, "offset": offset}, headers=auth)
        assert r.status_code == 200, (params, offset)
        body = r.json()
        assert body["total"] == 0
        assert body["items"] == []
        assert body["offset"] == offset


def test_total_is_independent_of_limit_and_offset(scenario, client, auth):
    """Requirement 7.6: ``total`` is the size of the matching set."""
    params, members = _case("harbor", scenario)
    for limit, offset in [(1, 0), (5, 3), (200, 0), (7, 22), (7, 23), (3, 10**30)]:
        total, _ = _uuids(client, auth, **params, limit=limit, offset=offset)
        assert total == len(members) == _HARBOR_TOTAL


def test_response_echoes_limit_and_offset(scenario, client, auth):
    """Requirements 7.1, 7.3, 7.5: documented fields, defaults and echo."""
    r = client.get("/api/assets", params={"q": "harbor", "limit": 7, "offset": 3}, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert {"total", "items", "facets", "mode", "limit", "offset"} <= set(body)
    assert body["limit"] == 7
    assert body["offset"] == 3
    assert body["mode"] == "keyword"
    assert len(body["items"]) == 7

    r = client.get("/api/assets", headers=auth)  # defaults: limit 60, offset 0
    body = r.json()
    assert r.status_code == 200
    assert (body["limit"], body["offset"]) == (60, 0)
    assert len(body["items"]) == _ACTIVE_TOTAL  # 48 < 60

    for limit in (1, 200):  # boundaries of the accepted range
        r = client.get("/api/assets", params={"limit": limit}, headers=auth)
        assert r.status_code == 200
        assert r.json()["limit"] == limit

    # Echo also on an empty page past the end.
    r = client.get("/api/assets", params={"limit": 9, "offset": 2**64}, headers=auth)
    assert r.status_code == 200
    assert (r.json()["limit"], r.json()["offset"]) == (9, 2**64)


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": -1},
        {"limit": 201},
        {"limit": "abc"},
        {"offset": -1},
        {"offset": "abc"},
        {"offset": "1.5"},
    ],
    ids=["limit=0", "limit=-1", "limit=201", "limit=abc", "offset=-1", "offset=abc", "offset=1.5"],
)
def test_invalid_limit_or_offset_is_422(scenario, client, auth, params):
    """Requirements 7.2, 7.4 (also with a keyword and a valid companion)."""
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 422
    r = client.get("/api/assets", params={"q": "harbor", **params}, headers=auth)
    assert r.status_code == 422


# ----------------------------------------------- offset is never bound (7.13)
@pytest.fixture
def traced(scenario):
    """Record every SQL statement run on this thread's connection.

    ``find_page`` calls ``get_conn()`` on the calling thread, so calling it
    directly from the test uses the connection traced here. The trace callback
    receives the statement text with bound values expanded.
    """
    from keepstack.db import get_conn

    conn = get_conn()
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        yield statements
    finally:
        conn.set_trace_callback(None)


def _selects(statements: list[str]) -> list[str]:
    return [s for s in statements if s.lstrip().upper().startswith("SELECT")]


@pytest.mark.parametrize("offset_delta", [0, 1, 1000], ids=["==total", "total+1", "total+1000"])
def test_offset_at_or_past_total_skips_page_query(traced, offset_delta):
    """Requirement 7.13: when offset >= total only the COUNT runs; the page
    query (``ORDER BY ... LIMIT ? OFFSET ?``) is never executed."""
    from keepstack.search import AssetFilter, find_page

    f = AssetFilter()
    total, _ = find_page(f, 10, 0)
    assert total == _ACTIVE_TOTAL
    traced.clear()

    got_total, items = find_page(f, 10, total + offset_delta)
    assert (got_total, items) == (total, [])
    selects = _selects(traced)
    assert len(selects) == 1
    assert "COUNT(*)" in selects[0]
    assert not any("LIMIT" in s or "OFFSET" in s or "ORDER BY" in s for s in traced)


@pytest.mark.parametrize("offset", _HUGE_OFFSETS, ids=_HUGE_IDS)
def test_huge_offset_is_never_bound_to_sqlite(traced, offset):
    """Requirement 7.13 with the D12 values: no OverflowError, only the COUNT."""
    from keepstack.db import get_conn
    from keepstack.search import AssetFilter, find_page

    if offset >= 2**63:  # guard: binding such an int really would fail
        with pytest.raises(OverflowError):
            get_conn().execute("SELECT ?", (offset,))
    traced.clear()

    total, items = find_page(AssetFilter(), 200, offset)
    assert (total, items) == (_ACTIVE_TOTAL, [])
    selects = _selects(traced)
    assert len(selects) == 1 and "COUNT(*)" in selects[0]
    assert not any("OFFSET" in s for s in traced)


def test_offset_below_total_runs_page_query(traced):
    """Counterpart that proves the trace sees the page query: offset == total - 1
    runs the COUNT and then one ordered ``LIMIT ... OFFSET ...`` page query."""
    from keepstack.search import AssetFilter, find_page

    total, items = find_page(AssetFilter(), 10, _ACTIVE_TOTAL - 1)
    assert total == _ACTIVE_TOTAL
    assert len(items) == 1
    selects = _selects(traced)
    assert len(selects) == 2
    assert "COUNT(*)" in selects[0]
    assert "ORDER BY" in selects[1] and "LIMIT" in selects[1] and "OFFSET" in selects[1]


def test_filter_matching_nothing_runs_no_query(traced):
    """A filter that provably matches nothing (A6) returns before any SQL."""
    from keepstack.search import AssetFilter, find_page

    f = AssetFilter(include_tags=("approved",), exclude_tags=("approved",))
    assert find_page(f, 10, 0) == (0, [])
    assert _selects(traced) == []


# ---------------------------------------------------------------------- indexes
_INDEXES = {
    "idx_asset_tags_tag": ("asset_tags", ["tag_id", "asset_id"]),
    "idx_assets_status_created": ("assets", ["status", "created_at", "id"]),
}


def _index_columns(conn, name: str) -> list[str]:
    rows = conn.execute(f"PRAGMA index_info({name})").fetchall()
    return [r["name"] for r in sorted(rows, key=lambda r: r["seqno"])]


def _table_sql(conn) -> dict[str, str]:
    rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
    return {r["name"]: r["sql"] for r in rows}


def test_init_db_creates_the_two_indexes(isolated_db):
    """Requirement 19.1: both indexes exist with the specified columns."""
    from keepstack.db import get_conn

    conn = get_conn()
    found = {
        r["name"]: r["tbl_name"]
        for r in conn.execute("SELECT name, tbl_name FROM sqlite_master WHERE type = 'index'")
    }
    for name, (table, columns) in _INDEXES.items():
        assert found.get(name) == table, name
        assert _index_columns(conn, name) == columns, name


def test_init_db_is_idempotent_and_keeps_table_definitions(scenario):
    """Requirement 19.2: repeated init_db() neither fails nor changes tables."""
    from keepstack.db import get_conn, init_db

    conn = get_conn()
    tables_before = _table_sql(conn)
    index_sql_before = {
        r["name"]: r["sql"]
        for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'index'")
    }
    assets_before = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]

    init_db()
    init_db()

    assert _table_sql(conn) == tables_before
    index_sql_after = {
        r["name"]: r["sql"]
        for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'index'")
    }
    assert index_sql_after == index_sql_before
    assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == assets_before


def test_init_db_adds_missing_indexes_to_an_existing_database(isolated_db):
    """Requirement 19.2: a database created without the indexes gains them
    without any change to the table definitions."""
    from keepstack.db import get_conn, init_db

    conn = get_conn()
    for name in _INDEXES:
        conn.execute(f"DROP INDEX {name}")
    conn.commit()
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert names.isdisjoint(_INDEXES)  # guard: they are gone
    tables_before = _table_sql(conn)

    init_db()

    assert _table_sql(conn) == tables_before
    for name, (table, columns) in _INDEXES.items():
        assert _index_columns(conn, name) == columns, name


# ============================================================================
# Property 5: 全序 (strict total order)
# Validates: Requirements 6.2, 6.7
#
# For random filter combinations and every sort, (a) repeating one
# (filter, limit, offset) request returns identical results, and (b) the full
# result, read back with its own ids, is strictly ordered by (sort key, id).
# The sort keys come from a direct SQL read of the assets table, not from the
# code under test's ORDER BY.
# ============================================================================
import random  # noqa: E402  (appended section; keeps the module header untouched)
from dataclasses import dataclass  # noqa: E402

_P5_BULK_N = 800
_P5_BULK_SEED = 42
_P5_SEEDS = (101, 202, 303, 404)
_P5_CASES_PER_SEED = 50          # 4 seeds x 50 = 200 random combinations
_P5_WORDS = (
    "argon", "boron", "carbon", "cobalt", "helium", "iridium", "krypton", "lithium",
    "neon", "nickel", "osmium", "radon", "sodium", "tungsten", "xenon", "zircon",
    "harbor", "bulk", "jpg", "pdf",
)
_P5_QUERIES = ("harbor", "HARBOR", "  harbor  ", "harb", "bulk", "jpg", "pdf", "!!!", "zzzz")

# Direction of each design key: True means the key and id both run descending.
_P5_DESCENDING = {"newest": True, "oldest": False, "name": False, "largest": True}
_P5_FIELD = {"newest": "created_at", "oldest": "created_at", "name": "title", "largest": "size"}


@dataclass
class _OrderDb:
    scenario: object
    rows: dict            # id -> {"id", "title", "size", "created_at"} straight from SQL
    tag_names: list
    collection_ids: list


@pytest.fixture(scope="module")
def order_db(isolation, tmp_path_factory):
    """Scenario + noise rows in a temporary database, used read-only.

    Built on the shared ``isolation`` factory and yielded inside the ``with``,
    so config paths, ``db._local`` and ``config.ocr_enabled`` are restored
    exactly as ``isolated_db`` restores them, even if setup fails part-way.
    """
    from keepstack.db import get_conn, init_db
    from keepstack.seed_quiz import build_bulk, build_scenario

    tmp_dir = tmp_path_factory.mktemp("order_db")
    with isolation(tmp_dir):
        init_db()
        conn = get_conn()
        scenario = build_scenario(conn, with_images=False)
        build_bulk(conn, _P5_BULK_N, _P5_BULK_SEED)
        # The seed data gives every row a distinct size; make sizes collide so
        # that the ``id`` tie-break of ``largest`` is exercised too.
        conn.execute("UPDATE assets SET size = 1000 + (id % 40) * 100")
        conn.commit()
        rows = {
            r["id"]: dict(r)
            for r in conn.execute("SELECT id, title, size, created_at FROM assets")
        }
        tag_names = [r["name"] for r in conn.execute("SELECT name FROM tags ORDER BY id")]
        collection_ids = [r["id"] for r in conn.execute("SELECT id FROM collections ORDER BY id")]
        yield _OrderDb(scenario, rows, tag_names, collection_ids)


def _p5_filter(rng: random.Random, db: _OrderDb, sort: str):
    from keepstack.search import AssetFilter

    roll = rng.random()
    if roll < 0.30:
        q = ""
    elif roll < 0.50:
        q = rng.choice(_P5_QUERIES)
    elif roll < 0.75:
        q = rng.choice(_P5_WORDS)
    elif roll < 0.90:
        word = rng.choice(_P5_WORDS)
        q = word[: rng.randint(2, len(word))]
    else:
        q = " ".join(rng.choice(_P5_WORDS) for _ in range(rng.randint(2, 3)))
    tag_pool = [*db.tag_names, "no-such-tag"]
    return AssetFilter(
        q=q,
        collection_id=rng.choice([None, None, *db.collection_ids]),
        include_tags=tuple(sorted(set(rng.choices(tag_pool, k=rng.choice((0, 0, 0, 0, 1, 1, 2)))))),
        exclude_tags=tuple(sorted(set(rng.choices(tag_pool, k=rng.choice((0, 0, 0, 1)))))),
        media_type=rng.choice([None, None, "image", "document", "video"]),
        sort=sort,
    )


def _p5_key(db: _OrderDb, sort: str, asset_id: int) -> tuple:
    """(design sort key, id) built from the SQL-read row, never from the item."""
    row = db.rows[asset_id]
    return (row[_P5_FIELD[sort]], row["id"])


def test_p5_data_has_ties_in_every_sort_key(order_db):
    """Guard: each primary key has equal values among the rows, so that the
    ``id`` tie-break is what makes the order strict (not vacuous)."""
    rows = list(order_db.rows.values())
    assert len(rows) == 50 + _P5_BULK_N
    for sort, field in _P5_FIELD.items():
        values = [r[field] for r in rows]
        assert len(set(values)) < len(values), f"no tied {field} values for sort={sort}"


@pytest.mark.parametrize("seed", _P5_SEEDS)
def test_p5_strict_total_order_and_repeatable_pages(order_db, seed):
    """Property 5: for random filters and each of the four sorts, the same
    (f, limit, offset) gives identical results, and adjacent items satisfy
    (sort_key, id) strictly increasing / decreasing with no ties."""
    from keepstack.search import find_page

    rng = random.Random(seed)
    everything = len(order_db.rows) + 1
    sorts_seen: dict[str, int] = dict.fromkeys(_P5_DESCENDING, 0)
    tied_pairs = 0
    multi = 0

    for case in range(_P5_CASES_PER_SEED):
        sort = rng.choice(tuple(_P5_DESCENDING))
        f = _p5_filter(rng, order_db, sort)
        where = f"seed={seed} case={case} {f!r}"
        sorts_seen[sort] += 1

        # (a) repeating the request returns the same total and the same items,
        # for the full read and for one random page.
        total, items = find_page(f, everything, 0)
        assert find_page(f, everything, 0) == (total, items), f"full read differs: {where}"
        limit = rng.choice((1, 2, 3, 7, 50, 200))
        offset = rng.randint(0, total + 2)
        page = find_page(f, limit, offset)
        assert find_page(f, limit, offset) == page, f"page differs: {where} limit={limit} offset={offset}"
        assert page[0] == total, where

        # (b) strict total order on (sort key, id) over the full result.
        assert len(items) == total, where
        ids = [it["id"] for it in items]
        assert len(set(ids)) == len(ids), f"duplicate id: {where}"
        keys = [_p5_key(order_db, sort, i) for i in ids]
        descending = _P5_DESCENDING[sort]
        for a, b in zip(keys, keys[1:]):
            ok = a > b if descending else a < b
            assert ok, f"not strictly {'decreasing' if descending else 'increasing'}: {a} then {b}; {where}"
            tied_pairs += a[0] == b[0]
        multi += total >= 2

    # The 50 random cases must exercise the property, not just empty results.
    assert multi >= 15, f"seed={seed}: only {multi} cases had >= 2 results"
    assert tied_pairs >= 1, f"seed={seed}: no adjacent pair shared a primary sort key"
    assert all(sorts_seen.values()), f"seed={seed}: sorts exercised {sorts_seen}"


# ============================================================================
# Property 6: 分页划分 (paging partitions the ordered result)
# Validates: Requirements 7.6, 7.7, 7.8, 7.9
#
# For random filters and random page sizes, walking the result with
# limit=n, offset=0, n, 2n, ... until an empty page yields exactly the full
# ordered sequence M(f) (no repeats, no gaps). Every page reports the same
# total, equal to |M(f)|; the number of non-empty pages is ceil(total / n);
# every page but the last holds n items and the last holds
# total - (pages - 1) * n.
#
# The expected members and order come from direct SQL reads of the raw tables
# (assets, tags, collection links, the FTS table) plus Python filtering and
# sorting; build_where / find_page / SORTS are not used to compute them.
# ============================================================================
from .oracle import fts_terms as _p6_fts_terms  # noqa: E402  (tests.oracle never imports keepstack)

_P6_SEEDS = (11, 22, 33, 44)
_P6_CASES_PER_SEED = 30          # 4 seeds x 30 = 120 random combinations
_P6_PREFERRED_SIZES = (1, 2, 3, 7, 200)
_P6_SORT_FIELD = {"newest": "created_at", "oldest": "created_at", "name": "title", "largest": "size"}


def _p6_members(conn, f) -> list[int]:
    """Ids matching ``f`` in the design order, computed without keepstack.search."""
    status = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM assets")}
    media = {r["id"]: r["media_type"] for r in conn.execute("SELECT id, media_type FROM assets")}
    tags: dict[int, set] = {}
    for r in conn.execute(
        "SELECT at.asset_id AS a, t.name AS n FROM asset_tags at JOIN tags t ON t.id = at.tag_id"
    ):
        tags.setdefault(r["a"], set()).add(r["n"])
    colls: dict[int, set] = {}
    for r in conn.execute("SELECT asset_id, collection_id FROM collection_assets"):
        colls.setdefault(r["asset_id"], set()).add(r["collection_id"])

    keyword_ids = None
    if f.q.strip():
        terms = _p6_fts_terms(f.q)
        keyword_ids = set()
        if terms:  # a non-blank q without terms (e.g. "!!!") matches nothing
            match = " ".join(f'"{t}"*' for t in terms)
            keyword_ids = {
                r[0] for r in conn.execute("SELECT rowid FROM asset_fts WHERE asset_fts MATCH ?", (match,))
            }

    inc, exc = set(f.include_tags), set(f.exclude_tags)
    ids = [
        i for i, st in status.items()
        if st == "active"
        and (keyword_ids is None or i in keyword_ids)
        and (f.media_type is None or media[i] == f.media_type)
        and (f.collection_id is None or f.collection_id in colls.get(i, ()))
        and inc <= tags.get(i, set())
        and not (exc & tags.get(i, set()))
    ]
    rows = {r["id"]: r for r in conn.execute("SELECT id, title, size, created_at FROM assets")}
    field = _P6_SORT_FIELD[f.sort]
    return sorted(ids, key=lambda i: (rows[i][field], i), reverse=_P5_DESCENDING[f.sort])


@pytest.mark.parametrize("seed", _P6_SEEDS)
def test_p6_paging_partitions_the_ordered_result(order_db, seed):
    """Property 6: concatenated pages == full ordered M(f); every page has the
    same total == |M(f)|; pages == ceil(total / n); last page size matches."""
    from keepstack.db import get_conn
    from keepstack.search import find_page

    conn = get_conn()
    rng = random.Random(seed)
    everything = len(order_db.rows) + 1
    multi_page = 0
    sizes_seen: set[int] = set()
    sorts_seen: dict[str, int] = dict.fromkeys(_P5_DESCENDING, 0)

    for case in range(_P6_CASES_PER_SEED):
        sort = rng.choice(tuple(_P5_DESCENDING))
        f = _p5_filter(rng, order_db, sort)
        n = rng.choice(_P6_PREFERRED_SIZES) if rng.random() < 0.5 else rng.randint(1, 200)
        where = f"seed={seed} case={case} limit={n} {f!r}"
        sorts_seen[sort] += 1
        sizes_seen.add(n)

        expected = _p6_members(conn, f)
        total_expected = len(expected)

        # Walk: limit=n, offset=0, n, 2n, ... until the first empty page.
        pages: list[list[int]] = []
        totals: list[int] = []
        offset = 0
        while True:
            total, items = find_page(f, n, offset)
            totals.append(total)
            if not items:
                break
            pages.append([it["id"] for it in items])
            offset += n
            assert len(pages) <= total_expected + 1, f"paging does not terminate: {where}"

        # Same total on every page (including the empty terminating page).
        assert set(totals) == {total_expected}, f"totals {sorted(set(totals))} != |M(f)|={total_expected}: {where}"

        # Pages are never empty before the end, and have the expected shape.
        assert len(pages) == -(-total_expected // n), (
            f"pages={len(pages)} != ceil({total_expected}/{n}): {where}"
        )
        for k, p in enumerate(pages[:-1]):
            assert len(p) == n, f"page {k} has {len(p)} items, expected {n}: {where}"
        if pages:
            assert len(pages[-1]) == total_expected - (len(pages) - 1) * n, f"last page size: {where}"

        # Concatenation equals the full ordered sequence: no repeat, no gap.
        flat = [i for p in pages for i in p]
        assert len(set(flat)) == len(flat), f"duplicate id across pages: {where}"
        assert flat == expected, f"concatenated pages differ from the ordered M(f): {where}"

        # ... and equals one big-page read of the code under test.
        big_total, big_items = find_page(f, everything, 0)
        assert big_total == total_expected, where
        assert flat == [it["id"] for it in big_items], f"differs from single full read: {where}"

        multi_page += len(pages) >= 2

    assert multi_page >= 5, f"seed={seed}: only {multi_page} cases spanned >= 2 pages"
    assert all(sorts_seen.values()), f"seed={seed}: sorts exercised {sorts_seen}"
    assert len(sizes_seen) >= 5, f"seed={seed}: only page sizes {sorted(sizes_seen)}"


# ============================================================================
# Property 7: 排序遵守 (the selected sort is honoured, also with a keyword)
# Validates: Requirements 6.2, 6.3
#
# For random filters, a large share of them with a non-empty keyword q (the
# core of defect D3: a keyword must not replace the sort key with relevance
# ranking), and each of the four sorts, adjacent items x, y of the result
# satisfy the selected key's order: created_at non-increasing (newest) or
# non-decreasing (oldest), title non-decreasing (name, SQLite BINARY collation
# = code point order), size non-increasing (largest). When the keys are equal
# the ids run in the key's direction (descending for newest / largest,
# ascending for oldest / name). Expected keys are read with SQL from the
# assets table, never taken from the response items.
#
# ``find_page`` is exercised over a module-scoped database (``order_db``); a
# small HTTP sample over ``GET /api/assets`` covers keyword + each sort with
# the function-scoped ``scenario`` / ``client`` fixtures.
# ============================================================================
_P7_SEEDS = (7, 17, 27, 37)
_P7_CASES_PER_SEED = 50          # 4 seeds x 50 = 200 random combinations
_P7_KEYWORD_SHARE = 0.85         # share of cases that ask for a non-empty keyword
_P7_QUERIES = ("harbor", "harb", "bulk", "jpg", "pdf", "HARBOR", "  bulk  ", "bulk harbor", "zzzz")
_P7_HTTP_SEEDS = (5, 6)
_P7_HTTP_CASES_PER_SEED = 12     # x 2 seeds = 24 requests, every sort keyword-covered


def _p7_filter(rng: random.Random, db: _OrderDb, sort: str):
    """A random filter; with probability ``_P7_KEYWORD_SHARE`` it has a keyword
    from a pool of words that really occur, and then the structured filters are
    thinned out so that the result usually holds >= 2 rows."""
    from dataclasses import replace

    f = _p5_filter(rng, db, sort)
    if rng.random() < _P7_KEYWORD_SHARE:
        q = rng.choice(_P7_QUERIES + _P5_WORDS)
        if rng.random() < 0.85:
            f = replace(f, include_tags=(), exclude_tags=())
        if rng.random() < 0.7:
            f = replace(f, collection_id=None, media_type=None)
        f = replace(f, q=q)
    return f


def _p7_adjacent_violation(sort: str, x: dict, y: dict):
    """None when ``x`` may precede ``y`` under ``sort``, else a description.

    ``x`` and ``y`` are SQL-read rows (id, title, size, created_at).
    """
    field = _P5_FIELD[sort]
    kx, ky = x[field], y[field]
    descending = _P5_DESCENDING[sort]
    if kx != ky:
        if (kx < ky) if descending else (kx > ky):
            return f"{field} {kx!r} before {ky!r} breaks {'non-increasing' if descending else 'non-decreasing'}"
        return None
    if (x["id"] < y["id"]) if descending else (x["id"] > y["id"]):
        return f"equal {field} {kx!r} but id {x['id']} before {y['id']} (expected {'DESC' if descending else 'ASC'})"
    return None


def test_p7_sort_keys_have_no_nulls(order_db):
    """Guard: the SQL-read keys are all non-NULL (so plain comparison is valid)."""
    for r in order_db.rows.values():
        for field in ("title", "size", "created_at"):
            assert r[field] is not None, f"NULL {field} on id {r['id']}"


@pytest.mark.parametrize("seed", _P7_SEEDS)
def test_p7_adjacent_items_follow_selected_sort(order_db, seed):
    """Property 7: for random filters (>= 50% with a non-empty keyword and at
    least two results) and the four sorts, every adjacent pair follows the
    selected key then the id tie-break; also within a page at a random offset."""
    from keepstack.search import find_page

    rng = random.Random(seed)
    everything = len(order_db.rows) + 1
    sorts_keyword: dict[str, int] = dict.fromkeys(_P5_DESCENDING, 0)
    keyword_multi = 0
    tied_pairs = 0

    for case in range(_P7_CASES_PER_SEED):
        sort = tuple(_P5_DESCENDING)[case % 4] if case < 8 else rng.choice(tuple(_P5_DESCENDING))
        f = _p7_filter(rng, order_db, sort)
        where = f"seed={seed} case={case} {f!r}"

        total, items = find_page(f, everything, 0)
        assert len(items) == total, where
        seq = [order_db.rows[it["id"]] for it in items]    # keys read from SQL
        for x, y in zip(seq, seq[1:]):
            problem = _p7_adjacent_violation(sort, x, y)
            assert problem is None, f"{problem}; {where}"
            tied_pairs += x[_P5_FIELD[sort]] == y[_P5_FIELD[sort]]

        # A page taken from the middle is a contiguous slice of the same order.
        if total >= 2:
            limit = rng.randint(1, total)
            offset = rng.randint(0, total - 1)
            _, page = find_page(f, limit, offset)
            assert [it["id"] for it in page] == [it["id"] for it in items[offset:offset + limit]], (
                f"page slice differs: limit={limit} offset={offset}; {where}"
            )

        if f.q.strip() and total >= 2:
            keyword_multi += 1
            sorts_keyword[sort] += 1

    assert keyword_multi >= _P7_CASES_PER_SEED // 2, (
        f"seed={seed}: only {keyword_multi}/{_P7_CASES_PER_SEED} cases had a keyword and >= 2 results"
    )
    assert all(sorts_keyword.values()), f"seed={seed}: keyword cases per sort {sorts_keyword}"
    assert tied_pairs >= 1, f"seed={seed}: no adjacent pair shared a primary sort key"


@pytest.mark.parametrize("seed", _P7_HTTP_SEEDS)
def test_p7_http_keyword_results_follow_selected_sort(scenario, client, auth, seed):
    """Property 7 through ``GET /api/assets``: keyword + each sort, with random
    structured filters, returns items in the selected key's order."""
    from keepstack.db import get_conn

    sql_rows = {
        r["uuid"]: dict(r)
        for r in get_conn().execute("SELECT id, uuid, title, size, created_at FROM assets")
    }
    rng = random.Random(seed)
    keyword_multi = 0
    sorts_seen: dict[str, int] = dict.fromkeys(_P5_DESCENDING, 0)

    for case in range(_P7_HTTP_CASES_PER_SEED):
        sort = tuple(_P5_DESCENDING)[case % 4]
        params: dict = {"q": rng.choice(("harbor", "harb", "Harbor", "harbor campaign")), "sort": sort, "limit": 200}
        if rng.random() < 0.4:
            params["tag"] = rng.choice(("approved", "campaign"))
        if rng.random() < 0.3:
            params["exclude_tag"] = "internal"
        if rng.random() < 0.3:
            params["collection_id"] = scenario.campaign_id
        where = f"seed={seed} case={case} params={params}"

        _, uuids = _uuids(client, auth, **params)
        seq = [sql_rows[u] for u in uuids]
        for x, y in zip(seq, seq[1:]):
            problem = _p7_adjacent_violation(sort, x, y)
            assert problem is None, f"{problem}; {where}"
        if len(seq) >= 2:
            keyword_multi += 1
            sorts_seen[sort] += 1

    assert keyword_multi >= _P7_HTTP_CASES_PER_SEED // 2, f"seed={seed}: only {keyword_multi} cases had >= 2 results"
    assert all(sorts_seen.values()), f"seed={seed}: sorts with >= 2 results {sorts_seen}"


# ============================================================================
# Property 14: 超大 offset 安全 (huge offsets are safe)
# Validates: Requirements 7.10, 7.11, 7.12, 7.13
#
# For any integer offset >= 0 (boundaries 0, 1, total-1, total, total+1,
# 2**31-1, 2**31, 2**63-1, 2**63, 2**64, 10**30, plus random big integers)
# and random filters:
#   * ``GET /api/assets?offset=...`` answers 200 (small scenario database);
#   * ``find_page`` never raises (in particular no OverflowError);
#   * offset >= total -> items == [] and total == |M(f)|;
#   * offset <  total -> items are exactly the matching slice of the full
#     ordered sequence.
# |M(f)| and the ordered sequence come from ``_p6_members`` (direct SQL reads
# of the raw tables plus Python filtering and sorting), never from
# build_where / find_page / SORTS.
# ============================================================================
_P14_SEEDS = (14, 28, 42, 56)
_P14_CASES_PER_SEED = 30         # 4 seeds x 30 = 120 find_page cases (>= 100)
_P14_HTTP_SEEDS = (3, 9, 15)
_P14_HTTP_CASES_PER_SEED = 12    # 3 seeds x 12 cases x 3 offsets = 108 HTTP requests
_P14_CONSTANT_OFFSETS = (
    2**31 - 1, 2**31, 2**63 - 1, 2**63, 2**64, 10**30,
)
# Offsets that depend on total, then the constants. Names are used in messages.
_P14_BOUNDARIES = (
    ("0", lambda t: 0),
    ("1", lambda t: 1),
    ("total-1", lambda t: max(t - 1, 0)),
    ("total", lambda t: t),
    ("total+1", lambda t: t + 1),
    *((f"const{c}", (lambda t, c=c: c)) for c in _P14_CONSTANT_OFFSETS),
)


def _p14_random_big(rng: random.Random) -> int:
    """A random non-negative integer of random magnitude (up to ~2**200)."""
    return rng.getrandbits(rng.randint(1, 200))


def _p14_offsets(rng: random.Random, case: int, total: int) -> list[tuple[str, int]]:
    """Offsets for one case: a rotating boundary, a random big int, a near one.

    ``case`` rotates through every boundary, so any run of
    ``len(_P14_BOUNDARIES)`` consecutive cases covers all of them.
    """
    name, fn = _P14_BOUNDARIES[case % len(_P14_BOUNDARIES)]
    return [
        (name, fn(total)),
        ("random-big", _p14_random_big(rng)),
        ("random-near", rng.randint(0, total + 3)),
    ]


@pytest.mark.parametrize("seed", _P14_SEEDS)
def test_p14_find_page_huge_offsets_are_safe(order_db, seed):
    """Property 14 at ``find_page``: no exception for any offset; offset >=
    total gives ([] , |M(f)|); offset < total gives the matching slice."""
    from keepstack.db import get_conn
    from keepstack.search import find_page

    conn = get_conn()
    rng = random.Random(seed)
    boundaries_seen: set[str] = set()
    past_end = 0          # offset >= total with total >= 1
    inside = 0            # offset < total
    huge = 0              # offset >= 2**63 (would overflow if bound)
    nonempty_total = 0

    for case in range(_P14_CASES_PER_SEED):
        sort = rng.choice(tuple(_P5_DESCENDING))
        f = _p7_filter(rng, order_db, sort)
        expected = _p6_members(conn, f)
        total_expected = len(expected)
        nonempty_total += total_expected >= 1
        limit = rng.choice((1, 2, 3, 7, 50, 200))

        for name, offset in _p14_offsets(rng, case, total_expected):
            where = (
                f"seed={seed} case={case} offset={offset} ({name}) limit={limit} "
                f"|M(f)|={total_expected} {f!r}"
            )
            boundaries_seen.add(name)
            try:
                total, items = find_page(f, limit, offset)
            except OverflowError as exc:
                raise AssertionError(f"OverflowError {exc}: {where}") from exc

            assert total == total_expected, f"total {total} != |M(f)|: {where}"
            if offset >= total_expected:
                assert items == [], f"expected an empty page: {where}"
                past_end += total_expected >= 1
                huge += offset >= 2**63
            else:
                got = [it["id"] for it in items]
                assert got == expected[offset:offset + limit], (
                    f"page differs from the slice of the ordered M(f): {where}"
                )
                inside += 1

    assert boundaries_seen >= {n for n, _ in _P14_BOUNDARIES}, (
        f"seed={seed}: boundaries not covered {({n for n, _ in _P14_BOUNDARIES} - boundaries_seen)}"
    )
    assert nonempty_total >= _P14_CASES_PER_SEED // 3, f"seed={seed}: only {nonempty_total} non-empty filters"
    assert past_end >= 10, f"seed={seed}: only {past_end} past-the-end cases with total >= 1"
    assert inside >= 10, f"seed={seed}: only {inside} cases with offset < total"
    assert huge >= 10, f"seed={seed}: only {huge} offsets >= 2**63"


@pytest.mark.parametrize("seed", _P14_HTTP_SEEDS)
def test_p14_http_huge_offsets_return_200(scenario, client, auth, seed):
    """Property 14 through ``GET /api/assets``: 200 for every offset >= 0; the
    echoed offset is the requested one; offset >= total gives no items and the
    real total; offset < total gives the matching slice of the ordered M(f)."""
    from keepstack.db import get_conn

    conn = get_conn()
    uuid_of = {r["id"]: r["uuid"] for r in conn.execute("SELECT id, uuid FROM assets")}
    db = _OrderDb(
        scenario,
        {},
        [r["name"] for r in conn.execute("SELECT name FROM tags ORDER BY id")],
        [r["id"] for r in conn.execute("SELECT id FROM collections ORDER BY id")],
    )
    rng = random.Random(seed)
    boundaries_seen: set[str] = set()
    past_end = 0
    inside = 0
    huge = 0

    for case in range(_P14_HTTP_CASES_PER_SEED):
        sort = rng.choice(tuple(_P5_DESCENDING))
        f = _p7_filter(rng, db, sort)
        expected = [uuid_of[i] for i in _p6_members(conn, f)]
        total_expected = len(expected)
        limit = rng.choice((1, 3, 7, 60, 200))
        params: dict = {"sort": sort, "limit": limit}
        if f.q:
            params["q"] = f.q
        if f.media_type:
            params["media_type"] = f.media_type
        if f.collection_id is not None:
            params["collection_id"] = f.collection_id
        if f.include_tags:
            params["tag"] = list(f.include_tags)
        if f.exclude_tags:
            params["exclude_tag"] = list(f.exclude_tags)

        # 12 cases per seed rotate through all 11 boundary kinds.
        for name, offset in _p14_offsets(rng, case, total_expected):
            where = (
                f"seed={seed} case={case} offset={offset} ({name}) |M(f)|={total_expected} "
                f"params={params}"
            )
            boundaries_seen.add(name)
            r = client.get("/api/assets", params={**params, "offset": offset}, headers=auth)
            assert r.status_code == 200, f"HTTP {r.status_code} {r.text[:200]}: {where}"
            body = r.json()
            assert body["total"] == total_expected, f"total {body['total']}: {where}"
            assert body["offset"] == offset, f"echoed offset {body['offset']}: {where}"
            got = [item["uuid"] for item in body["items"]]
            if offset >= total_expected:
                assert got == [], f"expected an empty page: {where}"
                past_end += total_expected >= 1
                huge += offset >= 2**63
            else:
                assert got == expected[offset:offset + limit], f"page differs from the ordered slice: {where}"
                inside += 1

    assert boundaries_seen >= {n for n, _ in _P14_BOUNDARIES}, (
        f"seed={seed}: boundaries not covered {({n for n, _ in _P14_BOUNDARIES} - boundaries_seen)}"
    )
    assert past_end >= 3, f"seed={seed}: only {past_end} past-the-end cases with total >= 1"
    assert inside >= 2, f"seed={seed}: only {inside} cases with offset < total"
    assert huge >= 3, f"seed={seed}: only {huge} offsets >= 2**63"
