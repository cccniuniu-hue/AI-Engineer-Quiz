"""Filter regression tests for ``GET /api/assets`` (defects D1, D2, D5).

Every test here is marked ``xfail(strict=True)``: it reproduces a defect in the
current search code and must flip to a normal pass in the commit that fixes it
(the fix commit removes the marker). Expected values never come from the code
under test; ``_expected_total`` queries the scenario database directly.

No ``keepstack`` import at module level (see ``conftest.py``).
"""
from __future__ import annotations

import sqlite3

import pytest

HARBOR_FTS = '"harbor"*'


def _expected_total(*, q: str = "", tag: str | None = None, collection_id: int | None = None) -> int:
    """Count active assets matching the filters with hand-written SQL.

    Keyword matching asks the ``asset_fts`` table directly (``"harbor"*``, the
    same prefix semantics the API documents), tag and collection use
    ``EXISTS`` subqueries.
    """
    from keepstack.config import config

    clauses = ["a.status = 'active'"]
    params: list = []
    if q:
        clauses.append("a.id IN (SELECT rowid FROM asset_fts WHERE asset_fts MATCH ?)")
        params.append('"%s"*' % q)
    if tag is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
            "WHERE at.asset_id = a.id AND t.name = ?)"
        )
        params.append(tag)
    if collection_id is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM collection_assets ca "
            "WHERE ca.asset_id = a.id AND ca.collection_id = ?)"
        )
        params.append(collection_id)
    conn = sqlite3.connect(str(config.db_path))
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM assets a WHERE " + " AND ".join(clauses), params
        ).fetchone()[0]
    finally:
        conn.close()


_D1_REASON = (
    "D1: tag / collection_id filters return total 0. In search.search the JOIN "
    "placeholders ('t.name = ?', 'ca.collection_id = ?') come before WHERE in "
    "the SQL text, but the parameter list puts the WHERE parameters first, so "
    "the values are misaligned (t.name='active', status='approved')."
)


@pytest.mark.xfail(strict=True, reason=_D1_REASON)
@pytest.mark.parametrize(
    "case",
    ["tag", "collection", "keyword+tag", "keyword+collection", "keyword+tag+collection"],
)
def test_d1_tag_and_collection_filters_match(case, scenario, client, auth):
    tag = "approved" if "tag" in case else None
    collection_id = scenario.campaign_id if "collection" in case else None
    q = "harbor" if case.startswith("keyword") else ""

    expected = _expected_total(q=q, tag=tag, collection_id=collection_id)
    assert expected > 0  # guard: the scenario really has matches for this combination

    params = {"limit": 200}
    if q:
        params["q"] = q
    if tag:
        params["tag"] = tag
    if collection_id is not None:
        params["collection_id"] = collection_id
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == expected
    assert len(body["items"]) == expected


@pytest.mark.xfail(
    strict=True,
    reason=(
        "D2: q consisting only of punctuation returns HTTP 500 (fts5: syntax "
        "error near \"\"). _fts_query strips the punctuation, leaves an empty "
        "string and search() still passes it to asset_fts MATCH."
    ),
)
@pytest.mark.parametrize("q", ["!!!", '"'])
def test_d2_query_without_searchable_terms_is_empty_not_500(q, scenario, client, auth):
    r = client.get("/api/assets", params={"q": q}, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0
    assert body["items"] == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "D5: status is a public query parameter of GET /api/assets, so "
        "status=deleted returns the soft-deleted assets; the list endpoint "
        "must always be restricted to status='active'."
    ),
)
@pytest.mark.parametrize("q", ["", "harbor"], ids=["no-keyword", "keyword"])
def test_d5_status_deleted_does_not_expose_deleted_assets(q, scenario, client, auth):
    assert scenario.deleted_uuids  # guard: the scenario has deleted assets
    params = {"status": "deleted", "limit": 200}
    if q:
        params["q"] = q
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 200
    returned = {item["uuid"] for item in r.json()["items"]}
    assert returned.isdisjoint(scenario.deleted_uuids)
