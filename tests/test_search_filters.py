"""Filter tests for ``GET /api/assets``.

Covers the business scenario, the design's count reconciliation table, combined
filters, keyword positions, special characters, parameter limits and semantic-mode
restrictions, plus the regression tests for defects D1, D2 and D5.

Each regression test pins the fixed behaviour of a defect that used to exist in the search
code (the defect numbers refer to the spec's defect list; the root cause is
recorded next to each test). Expected values never come from the code under
test; ``_expected_total`` queries the scenario database directly.

No ``keepstack`` import at module level (see ``conftest.py``).
"""
from __future__ import annotations

import json
import random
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


@pytest.mark.parametrize(
    "case",
    ["tag", "collection", "keyword+tag", "keyword+collection", "keyword+tag+collection"],
)
def test_d1_tag_and_collection_filters_match(case, scenario, client, auth):
    """Regression for D1: the tag / collection_id filters must match assets.

    Historical defect: the filters returned total 0. In search.search the JOIN
    placeholders ('t.name = ?', 'ca.collection_id = ?') come before WHERE in the
    SQL text, but the parameter list put the WHERE parameters first, so the
    values were misaligned (t.name='active', status='approved'). Expected: the
    total and items equal the hand-counted matches.
    """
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


@pytest.mark.parametrize("q", ["!!!", '"'])
def test_d2_query_without_searchable_terms_is_empty_not_500(q, scenario, client, auth):
    """Regression for D2: a q without searchable terms yields an empty result.

    Historical defect: q consisting only of punctuation returned HTTP 500
    (fts5: syntax error near ""). _fts_query strips the punctuation, leaves an
    empty string and search() still passed it to asset_fts MATCH. Expected:
    HTTP 200 with total 0 and no items.
    """
    r = client.get("/api/assets", params={"q": q}, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0
    assert body["items"] == []


@pytest.mark.parametrize("q", ["", "harbor"], ids=["no-keyword", "keyword"])
def test_d5_status_deleted_does_not_expose_deleted_assets(q, scenario, client, auth):
    """Regression for D5: the list endpoint never exposes deleted assets.

    Historical defect: status was a public query parameter of GET /api/assets,
    so status=deleted returned the soft-deleted assets. Expected: the list
    endpoint is always restricted to status='active'.
    """
    assert scenario.deleted_uuids  # guard: the scenario has deleted assets
    params = {"status": "deleted", "limit": 200}
    if q:
        params["q"] = q
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 200
    returned = {item["uuid"] for item in r.json()["items"]}
    assert returned.isdisjoint(scenario.deleted_uuids)


# ---------------------------------------------------------------------------
# Business scenario, count reconciliation, combined filters, keyword positions,
# special characters, parameter limits and semantic-mode restrictions.
#
# Expected values come from the "计数核算" table of the design (constants below),
# from the ``ScenarioIndex`` named sets, or from ``_sql_uuids`` which queries the
# scenario database with hand-written SQL. Nothing is derived from ``build_where``.
# ---------------------------------------------------------------------------
APPROVED, CAMPAIGN, INTERNAL = "approved", "campaign", "internal"
BUSINESS_TAGS = [APPROVED, CAMPAIGN]


def _db_one(sql: str, params: tuple = ()) -> int:
    from keepstack.config import config

    conn = sqlite3.connect(str(config.db_path))
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def _sql_uuids(
    *,
    q: str = "",
    include: tuple = (),
    exclude: tuple = (),
    collection_id: int | None = None,
    media_type: str | None = None,
) -> list[str]:
    """Matching active uuids, newest first (created_at DESC, id DESC), by plain SQL.

    ``q`` must be a single alphanumeric word (prefix match through ``asset_fts``).
    Tags are compared by exact stored name, so pass them already normalised.
    """
    from keepstack.config import config

    clauses = ["a.status = 'active'"]
    params: list = []
    if q:
        clauses.append("a.id IN (SELECT rowid FROM asset_fts WHERE asset_fts MATCH ?)")
        params.append('"%s"*' % q)
    if media_type:
        clauses.append("a.media_type = ?")
        params.append(media_type)
    if collection_id is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM collection_assets ca "
            "WHERE ca.asset_id = a.id AND ca.collection_id = ?)"
        )
        params.append(collection_id)
    for name in include:
        clauses.append(
            "EXISTS (SELECT 1 FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
            "WHERE at.asset_id = a.id AND t.name = ?)"
        )
        params.append(name)
    for name in exclude:
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
            "WHERE at.asset_id = a.id AND t.name = ?)"
        )
        params.append(name)
    conn = sqlite3.connect(str(config.db_path))
    try:
        rows = conn.execute(
            "SELECT a.uuid FROM assets a WHERE " + " AND ".join(clauses)
            + " ORDER BY a.created_at DESC, a.id DESC",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def _list(client, auth, params: dict | None = None, *, limit: int = 200) -> dict:
    """GET /api/assets (HTTP 200 expected) and return the JSON body."""
    merged = {"limit": limit, **(params or {})}
    r = client.get("/api/assets", params=merged, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def _uuids(body: dict) -> list[str]:
    return [item["uuid"] for item in body["items"]]


def _business_params(scenario, **extra) -> dict:
    """The README business scenario: harbor, Campaign 2026, +approved +campaign, -internal."""
    return {
        "q": "harbor",
        "collection_id": scenario.campaign_id,
        "tag": list(BUSINESS_TAGS),
        "exclude_tag": INTERNAL,
        **extra,
    }


def _assert_empty(body: dict) -> None:
    assert body["total"] == 0
    assert body["items"] == []


# --- business scenario (Requirements 1.3, 1.4, 1.5, 3.4, 5.3) --------------------

def test_business_scenario_returns_exactly_the_answer_set_in_newest_order(scenario, client, auth):
    body = _list(client, auth, _business_params(scenario))
    assert body["total"] == 5
    assert set(_uuids(body)) == scenario.answer_uuids
    assert tuple(_uuids(body)) == scenario.answer_newest_order
    # Cross-check the named set against plain SQL on the scenario database.
    assert _sql_uuids(
        q="harbor", include=(APPROVED, CAMPAIGN), exclude=(INTERNAL,),
        collection_id=scenario.campaign_id,
    ) == list(scenario.answer_newest_order)


def test_business_scenario_default_sort_is_newest_and_oldest_reverses_it(scenario, client, auth):
    body = _list(client, auth, _business_params(scenario, sort="oldest"))
    assert tuple(_uuids(body)) == scenario.answer_oldest_order


@pytest.mark.parametrize(
    "media_type, expected_total",
    [("image", 3), ("document", 2)],
)
def test_business_scenario_media_type_split(media_type, expected_total, scenario, client, auth):
    body = _list(client, auth, _business_params(scenario, media_type=media_type))
    assert body["total"] == expected_total
    assert len(body["items"]) == expected_total
    assert {item["media_type"] for item in body["items"]} == {media_type}
    assert set(_uuids(body)) <= scenario.answer_uuids
    if media_type == "image":
        assert set(_uuids(body)) == {scenario.ans_new, scenario.ans_tie_1, scenario.ans_tie_2}
    else:
        assert set(_uuids(body)) == {scenario.ans_tie_3, scenario.ans_old}


@pytest.mark.parametrize(
    "tags, excludes",
    [
        (["Approved", " CAMPAIGN "], ["internal"]),
        (["APPROVED", "campaign"], [" Internal "]),
        (["approved", "approved", "campaign"], ["internal", "INTERNAL", "internal"]),
        (["approved", "Approved", " approved ", "campaign", "CAMPAIGN"], ["internal"]),
        (["approved", "", "campaign", "   "], ["internal", ""]),
    ],
    ids=["mixed-case-and-space", "upper-and-space-exclude", "duplicates", "case-duplicates", "blank-values"],
)
def test_tag_variants_give_the_same_result_as_the_normalised_tags(tags, excludes, scenario, client, auth):
    params = {
        "q": "harbor", "collection_id": scenario.campaign_id,
        "tag": tags, "exclude_tag": excludes,
    }
    body = _list(client, auth, params)
    assert body["total"] == 5
    assert tuple(_uuids(body)) == scenario.answer_newest_order


def test_tag_variant_in_raw_query_string(scenario, client, auth):
    """``tag=%20CAMPAIGN%20`` on the wire (percent-encoded spaces, upper case)."""
    url = (
        f"/api/assets?q=harbor&collection_id={scenario.campaign_id}"
        "&tag=Approved&tag=%20CAMPAIGN%20&exclude_tag=%20internal&limit=200"
    )
    r = client.get(url, headers=auth)
    assert r.status_code == 200
    assert tuple(_uuids(r.json())) == scenario.answer_newest_order


def test_business_scenario_omits_deleted_assets(scenario, client, auth):
    assert len(scenario.group_x) == 2
    body = _list(client, auth, _business_params(scenario))
    assert set(_uuids(body)).isdisjoint(scenario.deleted_uuids)
    # The deleted rows really match on every other condition (checked on the raw table).
    for u in scenario.deleted_uuids:
        assert _db_one("SELECT COUNT(*) FROM assets WHERE uuid = ? AND status = 'deleted'", (u,)) == 1


# --- count reconciliation (Requirement 1.6) ---------------------------------------

def test_scenario_row_counts_match_the_design(scenario):
    assert _db_one("SELECT COUNT(*) FROM assets") == 50
    assert _db_one("SELECT COUNT(*) FROM assets WHERE status = 'active'") == 48
    assert _db_one("SELECT COUNT(*) FROM asset_fts") == 50


def test_collection_membership_counts_match_the_design(scenario):
    """C1 20 / C2 19 / no collection 9 (active assets only; 20 + 19 + 9 = 48)."""
    active_in = (
        "SELECT COUNT(*) FROM assets a WHERE a.status = 'active' AND EXISTS "
        "(SELECT 1 FROM collection_assets ca WHERE ca.asset_id = a.id AND ca.collection_id = ?)"
    )
    assert _db_one(active_in, (scenario.campaign_id,)) == 20
    assert _db_one(active_in, (scenario.archive_id,)) == 19
    assert _db_one(
        "SELECT COUNT(*) FROM assets a WHERE a.status = 'active' AND NOT EXISTS "
        "(SELECT 1 FROM collection_assets ca WHERE ca.asset_id = a.id)"
    ) == 9


# (id, request-builder arguments, expected total). ``coll`` is "C1" / "C2" / None.
_COUNT_TABLE = [
    ("all-active", dict(), 48),
    ("C1", dict(coll="C1"), 20),
    ("C2", dict(coll="C2"), 19),
    ("harbor", dict(q="harbor"), 23),
    ("harbor+C1", dict(q="harbor", coll="C1"), 12),
    ("harbor+C1+A+P", dict(q="harbor", coll="C1", tag=["approved", "campaign"]), 6),
    ("business", dict(q="harbor", coll="C1", tag=["approved", "campaign"], exclude_tag=["internal"]), 5),
    ("business+image", dict(q="harbor", coll="C1", tag=["approved", "campaign"],
                            exclude_tag=["internal"], media_type="image"), 3),
    ("business+document", dict(q="harbor", coll="C1", tag=["approved", "campaign"],
                               exclude_tag=["internal"], media_type="document"), 2),
    ("no-keyword:C1+A+P-I", dict(coll="C1", tag=["approved", "campaign"], exclude_tag=["internal"]), 6),
    ("harbor+C2+A+P-I", dict(q="harbor", coll="C2", tag=["approved", "campaign"],
                             exclude_tag=["internal"]), 4),
    ("harbor+A+P-I:any-collection", dict(q="harbor", tag=["approved", "campaign"],
                                         exclude_tag=["internal"]), 9),
    ("include-I-exclude-I", dict(tag=["internal"], exclude_tag=["internal"]), 0),
    ("harbor+include-I-exclude-I", dict(q="harbor", coll="C1", tag=["approved", "internal"],
                                        exclude_tag=["internal"]), 0),
]


@pytest.mark.parametrize(
    "spec, expected", [(s, n) for _, s, n in _COUNT_TABLE], ids=[i for i, _, _ in _COUNT_TABLE],
)
def test_count_reconciliation_table(spec, expected, scenario, client, auth):
    spec = dict(spec)
    coll = spec.pop("coll", None)
    params = dict(spec)
    collection_id = None
    if coll:
        collection_id = scenario.campaign_id if coll == "C1" else scenario.archive_id
        params["collection_id"] = collection_id
    body = _list(client, auth, params)
    assert body["total"] == expected
    assert len(body["items"]) == expected
    # The same number from plain SQL (guards the design table against the fixture).
    assert len(_sql_uuids(
        q=params.get("q", ""),
        include=tuple(params.get("tag", ())),
        exclude=tuple(params.get("exclude_tag", ())),
        collection_id=collection_id,
        media_type=params.get("media_type"),
    )) == expected


def test_six_match_of_c1_plus_ap_without_keyword_is_answer_set_plus_one_tidewater(scenario, client, auth):
    body = _list(client, auth, {
        "collection_id": scenario.campaign_id, "tag": BUSINESS_TAGS, "exclude_tag": INTERNAL,
    })
    extra = set(_uuids(body)) - scenario.answer_uuids
    assert body["total"] == 6
    assert scenario.answer_uuids <= set(_uuids(body))
    assert extra <= set(scenario.group_n) and len(extra) == 1


# --- combined filters (Requirements 1.1, 1.2, 2.2, 3.1-3.7, 4.x, 5.2) ---------------

@pytest.mark.parametrize("blank", ["", " ", "   ", "\t", " \t \n "], ids=["empty", "1sp", "3sp", "tab", "mixed"])
def test_blank_keyword_equals_no_keyword(blank, scenario, client, auth):
    omitted = _list(client, auth, {"collection_id": scenario.campaign_id})
    blank_q = _list(client, auth, {"q": blank, "collection_id": scenario.campaign_id})
    assert blank_q["total"] == omitted["total"] == 20
    assert _uuids(blank_q) == _uuids(omitted)
    assert _list(client, auth, {"q": blank})["total"] == 48


def test_collection_and_no_collection(scenario, client, auth):
    everything = _list(client, auth, {"tag": APPROVED})
    in_c1 = _list(client, auth, {"tag": APPROVED, "collection_id": scenario.campaign_id})
    in_c2 = _list(client, auth, {"tag": APPROVED, "collection_id": scenario.archive_id})
    assert set(_uuids(in_c1)).isdisjoint(_uuids(in_c2))
    assert set(_uuids(in_c1)) | set(_uuids(in_c2)) == set(_uuids(everything))
    assert everything["total"] == len(_sql_uuids(include=(APPROVED,)))
    assert in_c1["total"] == len(_sql_uuids(include=(APPROVED,), collection_id=scenario.campaign_id))


def test_all_include_tags_are_required(scenario, client, auth):
    one = _list(client, auth, {"q": "harbor", "tag": APPROVED})
    two = _list(client, auth, {"q": "harbor", "tag": [APPROVED, CAMPAIGN]})
    three = _list(client, auth, {"q": "harbor", "tag": [APPROVED, CAMPAIGN, INTERNAL]})
    assert set(_uuids(three)) < set(_uuids(two)) < set(_uuids(one))
    assert three["total"] == len(_sql_uuids(q="harbor", include=(APPROVED, CAMPAIGN, INTERNAL)))
    # In C1, only the ({approved, campaign, internal}, C1) cell survives the third tag.
    in_c1 = _list(client, auth, {
        "q": "harbor", "collection_id": scenario.campaign_id, "tag": [APPROVED, CAMPAIGN, INTERNAL],
    })
    cell = scenario.h_cells[("C1", frozenset({APPROVED, CAMPAIGN, INTERNAL}))]
    assert in_c1["total"] == 1
    assert _uuids(in_c1) == list(cell)


def test_a_tag_nobody_carries_makes_the_result_empty(scenario, client, auth):
    _assert_empty(_list(client, auth, {"tag": [APPROVED, "no-such-tag"]}))
    _assert_empty(_list(client, auth, {"q": "harbor", "tag": "no-such-tag"}))


def test_include_tags_match_the_full_tag_name_not_a_prefix(scenario, client, auth):
    _assert_empty(_list(client, auth, {"tag": "appro"}))
    _assert_empty(_list(client, auth, {"tag": "approved-x"}))


def test_any_exclude_tag_removes_an_asset(scenario, client, auth):
    base = _list(client, auth, {"q": "harbor"})
    no_internal = _list(client, auth, {"q": "harbor", "exclude_tag": INTERNAL})
    no_approved = _list(client, auth, {"q": "harbor", "exclude_tag": APPROVED})
    neither = _list(client, auth, {"q": "harbor", "exclude_tag": [INTERNAL, APPROVED]})
    assert base["total"] == 23
    # Hand count from the grid: H cells (tag subset x collection) plus the 3 K rows.
    assert no_internal["total"] == 15 == len(_sql_uuids(q="harbor", exclude=(INTERNAL,)))
    assert neither["total"] == 4 == len(_sql_uuids(q="harbor", exclude=(INTERNAL, APPROVED)))
    assert set(_uuids(neither)) == set(_uuids(no_internal)) & set(_uuids(no_approved))
    assert set(_uuids(neither)) < set(_uuids(no_approved)) and set(_uuids(neither)) < set(_uuids(no_internal))
    # Every returned row really lacks every excluded tag.
    expected = {
        u for cell, uuids in scenario.h_cells.items() for u in uuids
        if not (cell[1] & {INTERNAL, APPROVED})
    }
    assert set(_uuids(neither)) == expected


def test_excluding_an_unused_tag_changes_nothing(scenario, client, auth):
    base = _list(client, auth, {"q": "harbor"})
    same = _list(client, auth, {"q": "harbor", "exclude_tag": ["no-such-tag", ""]})
    assert _uuids(same) == _uuids(base)


@pytest.mark.parametrize(
    "tag, exclude_tag",
    [
        ("internal", "internal"),
        ("Internal", " INTERNAL "),
        (["approved", "internal"], ["internal"]),
        (["approved"], ["campaign", "approved"]),
    ],
    ids=["same", "case-and-space", "one-of-two", "other-order"],
)
def test_include_and_exclude_the_same_tag_is_empty(tag, exclude_tag, scenario, client, auth):
    for extra in ({}, {"q": "harbor"}, {"collection_id": scenario.campaign_id}):
        _assert_empty(_list(client, auth, {"tag": tag, "exclude_tag": exclude_tag, **extra}))


@pytest.mark.parametrize("q", ["", "harbor"], ids=["no-keyword", "keyword"])
def test_status_parameter_cannot_reveal_deleted_assets(q, scenario, client, auth):
    params = {"status": "deleted"}
    if q:
        params["q"] = q
    body = _list(client, auth, params)
    assert body["total"] == (23 if q else 48)
    assert set(_uuids(body)).isdisjoint(scenario.deleted_uuids)
    # The same business request with status=deleted still returns only the answer set.
    business = _list(client, auth, _business_params(scenario, status="deleted"))
    assert tuple(_uuids(business)) == scenario.answer_newest_order


@pytest.mark.parametrize("collection_id", [99999, 0, -1, -9999], ids=["missing", "zero", "negative", "very-negative"])
def test_unknown_zero_or_negative_collection_id_is_an_empty_200(collection_id, scenario, client, auth):
    assert collection_id not in (scenario.campaign_id, scenario.archive_id)
    _assert_empty(_list(client, auth, {"collection_id": collection_id}))
    _assert_empty(_list(client, auth, {"collection_id": collection_id, "q": "harbor"}))
    _assert_empty(_list(client, auth, {"collection_id": collection_id, "tag": APPROVED}))


def test_collection_id_zero_is_a_restriction_not_unset(scenario, client, auth):
    """``collection_id=0`` must not be dropped as falsy (that would return all 48)."""
    assert _list(client, auth, {"collection_id": 0})["total"] == 0
    assert _list(client, auth)["total"] == 48


def test_collection_matches_direct_members_only(scenario, client, auth):
    from keepstack.db import get_conn

    conn = get_conn()
    asset_id = conn.execute(
        "SELECT id FROM assets WHERE uuid = ?", (scenario.group_t[0],)
    ).fetchone()["id"]
    child_id = conn.execute(
        "INSERT INTO collections (uuid, name, parent_id, kind, created_at) VALUES (?, ?, ?, 'folder', ?)",
        ("00000000-0000-4000-8000-0000000000c1", "Campaign child", scenario.campaign_id, scenario.base_ts),
    ).lastrowid
    smart_id = conn.execute(
        "INSERT INTO collections (uuid, name, kind, query_json, created_at) VALUES (?, ?, 'smart', ?, ?)",
        ("00000000-0000-4000-8000-0000000000c2", "Smart harbor", json.dumps({"q": "harbor"}), scenario.base_ts),
    ).lastrowid
    conn.execute(
        "INSERT INTO collection_assets (collection_id, asset_id, added_at) VALUES (?, ?, ?)",
        (child_id, asset_id, scenario.base_ts),
    )
    conn.commit()

    child = _list(client, auth, {"collection_id": child_id})
    assert _uuids(child) == [scenario.group_t[0]]
    # The parent does not expand to the child's members.
    parent = _list(client, auth, {"collection_id": scenario.campaign_id})
    assert parent["total"] == 20
    assert scenario.group_t[0] not in _uuids(parent)
    # A smart collection is not evaluated: no members, so no results.
    _assert_empty(_list(client, auth, {"collection_id": smart_id}))


def test_single_tag_parameter_is_an_include_condition(scenario, client, auth):
    body = _list(client, auth, {"tag": APPROVED})
    assert set(_uuids(body)) == set(_sql_uuids(include=(APPROVED,)))
    assert 0 < body["total"] < 48
    # A tag value containing a comma, slash or pipe is one tag, never a list.
    assert _uuids(_list(client, auth, {"tag": "a,b"})) == [scenario.group_t[0]]
    assert _uuids(_list(client, auth, {"tag": "a/b"})) == [scenario.group_t[0]]
    assert _uuids(_list(client, auth, {"tag": "x|y"})) == [scenario.group_t[0]]
    _assert_empty(_list(client, auth, {"tag": "a"}))
    # A single exclude_tag value is one exclude condition.
    assert _list(client, auth, {"exclude_tag": APPROVED})["total"] == len(_sql_uuids(exclude=(APPROVED,)))


# --- media_type normalisation (Requirements 4.4, 4.5) ------------------------------

def test_media_type_with_surrounding_spaces_equals_trimmed(scenario, client, auth):
    plain = client.get("/api/assets?media_type=image&limit=200", headers=auth)
    padded = client.get("/api/assets?media_type=%20image%20&limit=200", headers=auth)
    assert plain.status_code == padded.status_code == 200
    assert padded.json()["total"] == plain.json()["total"] > 0
    assert _uuids(padded.json()) == _uuids(plain.json())
    assert plain.json()["total"] == len(_sql_uuids(media_type="image"))
    doc = client.get(
        f"/api/assets?q=harbor&collection_id={scenario.campaign_id}&tag=approved&tag=campaign"
        "&exclude_tag=internal&media_type=%20document%20&limit=200",
        headers=auth,
    )
    assert doc.status_code == 200 and doc.json()["total"] == 2


@pytest.mark.parametrize("raw", ["%20", "%20%20%20", "%09"], ids=["1sp", "3sp", "tab"])
def test_whitespace_only_media_type_equals_unset(raw, scenario, client, auth):
    unset = client.get("/api/assets?limit=200", headers=auth)
    blank = client.get(f"/api/assets?media_type={raw}&limit=200", headers=auth)
    assert unset.status_code == blank.status_code == 200
    assert blank.json()["total"] == unset.json()["total"] == 48
    assert _uuids(blank.json()) == _uuids(unset.json())


# --- keyword positions (Requirement 2.7) -------------------------------------------

def _row_columns_with_harbor(uuid: str) -> set[str]:
    """Which searchable columns of an asset contain the word 'harbor' (SQL, case-insensitive)."""
    from keepstack.config import config

    conn = sqlite3.connect(str(config.db_path))
    try:
        row = conn.execute(
            "SELECT id, title, description, filename FROM assets WHERE uuid = ?", (uuid,)
        ).fetchone()
        tags = [r[0] for r in conn.execute(
            "SELECT t.name FROM tags t JOIN asset_tags at ON at.tag_id = t.id WHERE at.asset_id = ?",
            (row[0],),
        )]
    finally:
        conn.close()
    found = {
        name for name, value in zip(("title", "description", "filename"), row[1:])
        if "harbor" in (value or "").lower()
    }
    if any(t == "harbor" for t in tags):
        found.add("tag")
    return found


@pytest.mark.parametrize(
    "index, position", [(0, "description"), (1, "filename"), (2, "tag")], ids=["K1", "K2", "K3"],
)
def test_keyword_found_when_it_occurs_in_one_place_only(index, position, scenario, client, auth):
    k_uuid = scenario.group_k[index]
    assert _row_columns_with_harbor(k_uuid) == {position}  # guard: the word really is only there
    body = _list(client, auth, {"q": "harbor"})
    assert k_uuid in _uuids(body)
    narrowed = _list(client, auth, {"q": "harbor", "collection_id": scenario.archive_id,
                                    "tag": BUSINESS_TAGS, "exclude_tag": INTERNAL})
    assert k_uuid in _uuids(narrowed)
    # K1-K3 are not in Campaign 2026, so they never leak into the business answer set.
    assert k_uuid not in scenario.answer_uuids
    assert k_uuid not in _uuids(_list(client, auth, _business_params(scenario)))


def test_keyword_in_all_places_counts_h_and_k_groups(scenario, client, auth):
    body = _list(client, auth, {"q": "harbor"})
    assert set(_uuids(body)) == set(scenario.group_h) | set(scenario.group_k)
    assert set(_uuids(body)).isdisjoint(scenario.group_n)
    assert set(_uuids(body)).isdisjoint(scenario.deleted_uuids)


# --- special characters (Requirements 2.3, 2.4, 2.5, 2.6) --------------------------

_NO_TERMS = ["!!!", '"', "'", "*", "%", "\\", ":", "-", "\U0001F600", "\U0001F600\U0001F680", "()", "<>"]
_WITH_TERMS = ["NEAR(", "AND", "OR", "NOT", "a:b", "-harbor", '"harbor', "harbor*", "harbor%", "x'y", "a\\b"]
_BLANK_QS = ["   ", "\t", " \n "]


@pytest.mark.parametrize("q", _NO_TERMS + _WITH_TERMS + _BLANK_QS)
def test_special_character_keywords_never_fail(q, scenario, client, auth):
    for extra in ({}, {"collection_id": 1, "tag": APPROVED}, {"exclude_tag": INTERNAL, "sort": "oldest"}):
        r = client.get("/api/assets", params={"q": q, "limit": 200, **extra}, headers=auth)
        assert r.status_code == 200, (q, extra, r.text)
        body = r.json()
        assert body["total"] == len(body["items"])


@pytest.mark.parametrize("q", _NO_TERMS)
def test_keyword_without_searchable_terms_is_empty(q, scenario, client, auth):
    _assert_empty(_list(client, auth, {"q": q}))
    _assert_empty(_list(client, auth, _business_params(scenario, q=q)))


@pytest.mark.parametrize("q", _BLANK_QS)
def test_whitespace_only_keyword_is_not_a_restriction(q, scenario, client, auth):
    assert _list(client, auth, {"q": q})["total"] == 48


def test_punctuation_around_a_term_does_not_change_the_match(scenario, client, auth):
    plain = _list(client, auth, {"q": "harbor"})
    for q in ['"harbor"', "harbor!!!", "  harbor  ", "(harbor)", "HARBOR", "Harbor,"]:
        assert _uuids(_list(client, auth, {"q": q})) == _uuids(plain), q


def test_keyword_of_256_characters_is_accepted_and_257_is_rejected(scenario, client, auth):
    ok = client.get("/api/assets", params={"q": "a" * 256}, headers=auth)
    assert ok.status_code == 200
    assert ok.json()["items"] == []
    too_long = client.get("/api/assets", params={"q": "a" * 257}, headers=auth)
    assert too_long.status_code == 422
    # Spaces and punctuation count toward the limit too.
    assert client.get("/api/assets", params={"q": "!" * 256}, headers=auth).status_code == 200
    assert client.get("/api/assets", params={"q": " " * 257}, headers=auth).status_code == 422


# --- tag count limit (Requirement 3.8) ---------------------------------------------

@pytest.mark.parametrize("name", ["tag", "exclude_tag"])
def test_twenty_tags_are_accepted_and_twenty_one_rejected(name, scenario, client, auth):
    twenty = [f"t{i}" for i in range(20)]
    ok = client.get("/api/assets", params={name: twenty}, headers=auth)
    assert ok.status_code == 200
    over = client.get("/api/assets", params={name: twenty + ["t20"]}, headers=auth)
    assert over.status_code == 422
    # Repeated parameters are counted as sent, so duplicates do not make 21 values pass.
    dup = client.get("/api/assets", params={name: ["same"] * 21}, headers=auth)
    assert dup.status_code == 422


def test_twenty_one_include_and_exclude_tags_together_are_rejected(scenario, client, auth):
    params = {"tag": [f"i{i}" for i in range(21)], "exclude_tag": [f"e{i}" for i in range(21)]}
    assert client.get("/api/assets", params=params, headers=auth).status_code == 422


# --- semantic mode (Requirement 8) -------------------------------------------------

@pytest.mark.parametrize(
    "extra",
    [
        {"tag": APPROVED},
        {"exclude_tag": INTERNAL},
        {"collection_id": 1},
        {"collection_id": 0},
        {"tag": APPROVED, "exclude_tag": INTERNAL, "collection_id": 1},
    ],
    ids=["tag", "exclude_tag", "collection_id", "collection_id-0", "all-three"],
)
def test_semantic_mode_with_new_filters_is_400(extra, scenario, client, auth):
    for q in ("harbor", ""):
        r = client.get("/api/assets", params={"mode": "semantic", "q": q, **extra}, headers=auth)
        assert r.status_code == 400, (q, extra, r.text)


def test_semantic_mode_with_keyword_echoes_limit_and_offset(scenario, client, auth):
    r = client.get(
        "/api/assets?mode=semantic&q=harbor&limit=5&offset=3", headers=auth,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["limit"] == 5
    assert body["offset"] == 3
    assert body["mode"] == "semantic"
    assert len(body["items"]) <= 5


def test_keyword_mode_echoes_paging_parameters(scenario, client, auth):
    body = _list(client, auth, {"q": "harbor"}, limit=7)
    assert (body["limit"], body["offset"], body["mode"]) == (7, 0, "keyword")
    body = _list(client, auth, {"q": "harbor", "offset": 4}, limit=7)
    assert body["offset"] == 4
    assert body["total"] == 23
    assert len(body["items"]) == 7


# ===========================================================================
# Property 2: 空集规则 (empty-set rule)
#
# If include ∩ exclude ≠ ∅ then the result is empty; if q is non-blank but has no
# searchable term then the result is empty. In both cases the request returns
# HTTP 200 (never 500) with ``total == 0`` and ``items == []``, whatever the other
# filters, sort, limit and offset are.
#
# **Validates: Requirements 2.3, 3.7**
#
# Cases are generated with ``random.Random(seed)``; every test is parametrised by
# seed, so a failure reproduces by re-running that seed. Failure messages carry the
# seed, the case index and the request parameters.
# ===========================================================================
from .oracle import fts_terms  # noqa: E402  (tests.oracle never imports keepstack)

_P2_SEEDS = list(range(20260, 20270))  # 10 seeds
_P2_CASES_PER_SEED = 15                # 150 cases per property

# Real scenario tags, assorted unknown tags, and edge-case spellings.
_P2_UNKNOWN_TAGS = ["no-such-tag", "zzz", "x1", "港口", "tag with space", "ünï", "a/b", "a,b"]
_P2_MEDIA_TYPES = [None, "image", "document", "video", "nope", " image "]
_P2_SORTS = ["newest", "oldest", "name", "largest"]

# Characters with no letter or digit: punctuation, symbols, whitespace, emoji.
_P2_NO_TERM_CHARS = (
    list("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
    + list("¡¿§©®°±×÷«»“”‘’—–…•€£¥")
    + list("\U0001F600\U0001F680\U0001F4A5\u2764\u2605\u2728\U0001F1E8\U0001F44D")
    + list("。，、！？；：（）【】《》「」")
    + [" ", "\t", "\n", "\u3000"]
)


def _p2_scenario_tags() -> list[str]:
    """Every tag name stored in the scenario database (read with plain SQL)."""
    from keepstack.config import config

    conn = sqlite3.connect(str(config.db_path))
    try:
        return [r[0] for r in conn.execute("SELECT name FROM tags ORDER BY name")]
    finally:
        conn.close()


def _p2_surface(rng: random.Random, name: str) -> str:
    """A random spelling of ``name`` that normalises back to it (case and padding)."""
    form = rng.choice([name, name.upper(), name.title()])
    return " " * rng.randint(0, 2) + form + " " * rng.randint(0, 2)


def _p2_other_filters(rng: random.Random, scenario, params: dict) -> None:
    """Randomly add collection / media type / sort / paging to ``params``."""
    if rng.random() < 0.5:
        params["collection_id"] = rng.choice(
            [scenario.campaign_id, scenario.archive_id, 0, 99999]
        )
    media_type = rng.choice(_P2_MEDIA_TYPES)
    if media_type is not None:
        params["media_type"] = media_type
    params["sort"] = rng.choice(_P2_SORTS)
    params["limit"] = rng.randint(1, 200)
    params["offset"] = rng.choice([0, 0, 1, 5, 100])


def _p2_no_term_keyword(rng: random.Random) -> str:
    """A non-blank string without letters, digits or any search term."""
    from keepstack.search import _fts_query

    while True:
        q = "".join(rng.choice(_P2_NO_TERM_CHARS) for _ in range(rng.randint(1, 40)))
        if rng.random() < 0.1:  # occasionally a long one (limit is 256)
            q = (q * 8)[:256]
        # Guarantee the generated string really has no term, by two independent
        # splitters, and that it is non-blank.
        if (
            q.strip()
            and not any(c.isalnum() for c in q)
            and fts_terms(q) == []
            and _fts_query(q) == ""
        ):
            return q


def _p2_get_empty(client, auth, params: dict, context: str) -> None:
    r = client.get("/api/assets", params=params, headers=auth)
    assert r.status_code == 200, f"{context} params={params!r} -> {r.status_code} {r.text[:200]}"
    body = r.json()
    assert body["total"] == 0, f"{context} params={params!r} total={body['total']}"
    assert body["items"] == [], f"{context} params={params!r} items={body['items']!r}"


@pytest.mark.parametrize("seed", _P2_SEEDS)
def test_property2_include_exclude_intersection_is_empty(seed, scenario, client, auth):
    from keepstack.search import normalize_tags

    rng = random.Random(seed)
    pool = sorted(set(_p2_scenario_tags()) | set(_P2_UNKNOWN_TAGS))
    assert {APPROVED, CAMPAIGN, INTERNAL} <= set(pool)  # guard: real tags are in the mix
    for i in range(_P2_CASES_PER_SEED):
        shared = rng.sample(pool, rng.randint(1, 3))
        include = shared + rng.sample(pool, rng.randint(0, 4))
        exclude = shared + rng.sample(pool, rng.randint(0, 4))
        include = [_p2_surface(rng, t) for t in include]
        exclude = [_p2_surface(rng, t) for t in exclude]
        rng.shuffle(include)
        rng.shuffle(exclude)
        assert set(normalize_tags(include)) & set(normalize_tags(exclude))  # generator guard
        params: dict = {"tag": include, "exclude_tag": exclude}
        if rng.random() < 0.5:
            params["q"] = rng.choice(["harbor", "Harbor!", "tidewater", "no-match-word", "", "  "])
        _p2_other_filters(rng, scenario, params)
        _p2_get_empty(client, auth, params, f"seed={seed} case={i}")


@pytest.mark.parametrize("seed", _P2_SEEDS)
def test_property2_keyword_without_terms_is_empty(seed, scenario, client, auth):
    rng = random.Random(seed)
    pool = sorted(set(_p2_scenario_tags()) | set(_P2_UNKNOWN_TAGS))
    for i in range(_P2_CASES_PER_SEED):
        params: dict = {"q": _p2_no_term_keyword(rng)}
        # Half of the cases combine the keyword with other filters. The tag lists
        # here do not intersect (include and exclude come from disjoint halves).
        if rng.random() < 0.5:
            names = rng.sample(pool, min(len(pool), rng.randint(0, 6)))
            half = len(names) // 2
            if names[:half]:
                params["tag"] = [_p2_surface(rng, t) for t in names[:half]]
            if names[half:]:
                params["exclude_tag"] = [_p2_surface(rng, t) for t in names[half:]]
        _p2_other_filters(rng, scenario, params)
        _p2_get_empty(client, auth, params, f"seed={seed} case={i}")


# ===========================================================================
# Property 3: 标签规范化 (tag normalisation)
#
# For any tag list L and any variant L' of it (random letter case, repeated
# entries, leading/trailing whitespace, shuffled order) the two requests
# ``GET /api/assets?tag=...&exclude_tag=...`` return the same total and the same
# uuid sequence (sort=newest), i.e. M(f_L) == M(f_L'). In addition
# ``normalize_tags(L) == normalize_tags(L')``.
#
# **Validates: Requirements 3.3, 3.4**
#
# Cases are generated with ``random.Random(seed)``; every test is parametrised by
# seed, so a failure reproduces by re-running that seed. Failure messages carry the
# seed, the case index and both request parameter sets. Tags are passed as lists
# in ``params`` so that the client URL-encodes ``a/b``, ``a,b``, ``x|y`` and the
# Chinese tags.
# ===========================================================================

_P3_SEEDS = list(range(30310, 30320))  # 10 seeds
_P3_CASES_PER_SEED = 12                # 120 cases per property
_P3_UNKNOWN_TAGS = ["no-such-tag", "zzz", "a/b", "a,b", "x|y", "港口", "品牌 海报", "ünï"]
_P3_PADDING = ["", "", " ", "  ", "\t", " \t "]
_P3_MAX_LIST = 20  # HTTP cap per tag condition (Requirement 3.8)


def _p3_case_variant(rng: random.Random, name: str) -> str:
    """Random per-character upper/lower casing of ``name`` (still equal after lower())."""
    mode = rng.randrange(4)
    if mode == 0:
        return name.upper()
    if mode == 1:
        return name.title()
    if mode == 2:
        return name
    return "".join(c.upper() if rng.random() < 0.5 else c.lower() for c in name)


def _p3_spelling(rng: random.Random, name: str) -> str:
    return rng.choice(_P3_PADDING) + _p3_case_variant(rng, name) + rng.choice(_P3_PADDING)


def _p3_variant(rng: random.Random, tags: list[str]) -> list[str]:
    """A list that must normalise like ``tags``: re-cased, padded, duplicated, shuffled."""
    out = [_p3_spelling(rng, t) for t in tags]
    if tags:
        extra = rng.randint(0, min(6, _P3_MAX_LIST - len(out)))
        out += [_p3_spelling(rng, rng.choice(tags)) for _ in range(extra)]
    if rng.random() < 0.2 and len(out) < _P3_MAX_LIST:
        out.append(rng.choice(["", " ", "\t"]))  # blank entries are dropped
    rng.shuffle(out)
    return out


def _p3_case(rng: random.Random, scenario, pool: list[str]) -> tuple[dict, dict, list[str], list[str]]:
    """Return ``(params_L, params_L', include_L, exclude_L)``."""
    # Mostly disjoint include/exclude so that many cases have a non-empty result;
    # the occasional overlap (empty result) must also be preserved by the variant.
    names = rng.sample(pool, rng.randint(0, 6))
    cut = rng.randint(0, len(names))
    include, exclude = names[:cut], names[cut:]
    if names and rng.random() < 0.15:
        exclude.append(rng.choice(include or names))
    # Favour the business tags so that matches are common.
    if rng.random() < 0.5:
        include = list(dict.fromkeys(include + [rng.choice([APPROVED, CAMPAIGN])]))
        exclude = [t for t in exclude if t not in (APPROVED, CAMPAIGN)] if rng.random() < 0.85 else exclude
    if rng.random() < 0.4:
        exclude = list(dict.fromkeys(exclude + [INTERNAL]))
        include = [t for t in include if t != INTERNAL] if rng.random() < 0.85 else include

    base: dict = {"sort": "newest", "limit": 200}
    if rng.random() < 0.4:
        base["q"] = rng.choice(["harbor", "tidewater", "no-match-word"])
    if rng.random() < 0.3:
        base["collection_id"] = rng.choice([scenario.campaign_id, scenario.archive_id])
    if rng.random() < 0.2:
        base["media_type"] = rng.choice(["image", "document"])

    def build(inc: list[str], exc: list[str]) -> dict:
        params = dict(base)
        if inc:
            params["tag"] = inc
        if exc:
            params["exclude_tag"] = exc
        return params

    # L as written: tidy spellings; L' = re-cased / padded / duplicated / shuffled.
    return (
        build(list(include), list(exclude)),
        build(_p3_variant(rng, include), _p3_variant(rng, exclude)),
        include,
        exclude,
    )


@pytest.mark.parametrize("seed", _P3_SEEDS)
def test_property3_tag_variants_have_equal_normal_form_and_result(seed, scenario, client, auth):
    from keepstack.search import normalize_tags

    rng = random.Random(seed)
    pool = sorted(set(_p2_scenario_tags()) | set(_P3_UNKNOWN_TAGS))
    assert {APPROVED, CAMPAIGN, INTERNAL} <= set(pool)  # guard: real tags are in the mix
    assert {"a/b", "a,b", "x|y", "港口"} <= set(pool)   # guard: special tags are in the mix
    non_empty = 0
    for i in range(_P3_CASES_PER_SEED):
        params_l, params_v, include, exclude = _p3_case(rng, scenario, pool)
        ctx = f"seed={seed} case={i}\n  L ={params_l!r}\n  L'={params_v!r}"

        for key in ("tag", "exclude_tag"):
            assert normalize_tags(params_l.get(key, [])) == normalize_tags(params_v.get(key, [])), ctx

        r1 = client.get("/api/assets", params=params_l, headers=auth)
        r2 = client.get("/api/assets", params=params_v, headers=auth)
        assert r1.status_code == 200, f"{ctx}\n  L status={r1.status_code} {r1.text[:200]}"
        assert r2.status_code == 200, f"{ctx}\n  L' status={r2.status_code} {r2.text[:200]}"
        b1, b2 = r1.json(), r2.json()
        assert b1["total"] == b2["total"], f"{ctx}\n  totals {b1['total']} != {b2['total']}"
        assert _uuids(b1) == _uuids(b2), f"{ctx}\n  uuid sequences differ"
        non_empty += b1["total"] > 0
    # The generator must not degenerate into only-empty results.
    assert non_empty >= 1, f"seed={seed}: every generated case was empty"


def test_property3_generator_produces_nonempty_results_overall(scenario, client, auth):
    """Across all seeds a healthy share of cases returns assets (the property is not vacuous)."""
    pool = sorted(set(_p2_scenario_tags()) | set(_P3_UNKNOWN_TAGS))
    hits = total_cases = 0
    for seed in _P3_SEEDS:
        rng = random.Random(seed)
        for _ in range(_P3_CASES_PER_SEED):
            params_l, _, _, _ = _p3_case(rng, scenario, pool)
            body = _list(client, auth, params_l)
            hits += body["total"] > 0
            total_cases += 1
    assert hits >= total_cases // 4, f"only {hits}/{total_cases} generated cases returned assets"


# ===========================================================================
# Property 4: 仅 active (active only)
#
# For every request to ``GET /api/assets`` every returned asset has
# ``status == 'active'`` (looked up again by uuid with plain SQL) and none of
# ``scenario.deleted_uuids`` is ever returned, whatever the other filters are and
# whatever ``status`` / ``include_deleted`` style parameters are appended (the API
# offers no parameter that changes this). The exported ``total`` also equals the
# number of *active* matches counted with plain SQL.
#
# The property would be vacuous if the random filters never touched deleted rows.
# So the generator is biased towards the tags, collections, media types and words of
# the deleted assets, and ``test_property4_generator_hits_deleted_assets`` proves
# with direct SQL (status = 'deleted', same filters) that a large share of the
# generated filters would match a deleted asset if status were not enforced.
#
# **Validates: Requirements 5.1, 5.2**
#
# Cases are generated with ``random.Random(seed)``; every test is parametrised by
# seed, so a failure reproduces by re-running that seed. Failure messages carry the
# seed, the case index and the request parameters. The export endpoint belongs to
# task 6 and is not tested here.
# ===========================================================================

_P4_SEEDS = list(range(40410, 40420))  # 10 seeds
_P4_CASES_PER_SEED = 15                # 150 cases per property
_P4_STATUS_VALUES = [None, None, "deleted", "deleted", "all", "active", "DELETED", "", "any", "%"]
_P4_EXTRA_FLAGS = ["include_deleted", "deleted", "with_deleted", "show_deleted", "all"]
_P4_SORTS = ["newest", "oldest", "name", "largest"]


def _p4_profile() -> dict:
    """What the deleted assets look like: their tags, collections, media types, words.

    Read with plain SQL. ``assets`` is a list of per-asset dicts so the generator can
    build a filter that is consistent with one deleted asset (and so would match it).
    """
    from keepstack.config import config

    conn = sqlite3.connect(str(config.db_path))
    try:
        assets = []
        for aid, title, description, alt_text, filename, media_type in conn.execute(
            "SELECT id, title, description, alt_text, filename, media_type "
            "FROM assets WHERE status = 'deleted' ORDER BY id"
        ).fetchall():
            tags = [r[0] for r in conn.execute(
                "SELECT t.name FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
                "WHERE at.asset_id = ? ORDER BY t.name", (aid,))]
            colls = [r[0] for r in conn.execute(
                "SELECT collection_id FROM collection_assets WHERE asset_id = ? "
                "ORDER BY collection_id", (aid,))]
            words: list[str] = []
            for text in (title, description, alt_text, filename, " ".join(tags)):
                for w in fts_terms(text or ""):
                    if w not in words:
                        words.append(w)
            assets.append({
                "tags": tags, "collections": colls, "media_type": media_type, "words": words,
            })
        all_tags = [r[0] for r in conn.execute("SELECT name FROM tags ORDER BY name")]
        all_colls = [r[0] for r in conn.execute("SELECT id FROM collections ORDER BY id")]
    finally:
        conn.close()
    return {"assets": assets, "all_tags": all_tags, "all_collections": all_colls}


def _p4_sql_uuids(
    status: str,
    *,
    terms: list[str],
    include: list[str],
    exclude: list[str],
    collection_id: int | None,
    media_type: str | None,
) -> list[str]:
    """uuids with the given ``status`` that match the filters (hand-written SQL).

    ``terms`` are lower-cased search terms (prefix match, AND); tags are normalised
    here (strip + lower). No ordering or paging: this is the full match set.
    """
    from keepstack.config import config

    clauses = ["a.status = ?"]
    params: list = [status]
    if terms:
        clauses.append("a.id IN (SELECT rowid FROM asset_fts WHERE asset_fts MATCH ?)")
        params.append(" ".join('"%s"*' % t for t in terms))
    if media_type:
        clauses.append("a.media_type = ?")
        params.append(media_type)
    if collection_id is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM collection_assets ca "
            "WHERE ca.asset_id = a.id AND ca.collection_id = ?)"
        )
        params.append(collection_id)
    for name in sorted({t.strip().lower() for t in include if t.strip()}):
        clauses.append(
            "EXISTS (SELECT 1 FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
            "WHERE at.asset_id = a.id AND t.name = ?)"
        )
        params.append(name)
    for name in sorted({t.strip().lower() for t in exclude if t.strip()}):
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
            "WHERE at.asset_id = a.id AND t.name = ?)"
        )
        params.append(name)
    conn = sqlite3.connect(str(config.db_path))
    try:
        rows = conn.execute(
            "SELECT a.uuid FROM assets a WHERE " + " AND ".join(clauses), params
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def _p4_statuses(uuids: list[str]) -> dict[str, str]:
    """``{uuid: status}`` for the given uuids, read back with plain SQL."""
    from keepstack.config import config

    if not uuids:
        return {}
    conn = sqlite3.connect(str(config.db_path))
    try:
        marks = ",".join("?" * len(uuids))
        return dict(conn.execute(
            f"SELECT uuid, status FROM assets WHERE uuid IN ({marks})", uuids
        ).fetchall())
    finally:
        conn.close()


def _p4_word_variant(rng: random.Random, word: str) -> str:
    """The word, possibly truncated to a prefix (>= 2 chars), re-cased or wrapped in punctuation."""
    if len(word) > 3 and rng.random() < 0.3:
        word = word[: rng.randint(2, len(word) - 1)]
    word = rng.choice([word, word.upper(), word.title()])
    return rng.choice(["%s", "%s", " %s ", '"%s"', "%s!", "(%s)"]) % word


def _p4_case(rng: random.Random, scenario, profile: dict) -> tuple[dict, dict]:
    """Return ``(request params, SQL spec)``; both describe the same filter.

    The spec carries the already-normalised pieces for ``_p4_sql_uuids``.
    """
    target = rng.choice(profile["assets"])  # a deleted asset the filter is aimed at
    params: dict = {}
    terms: list[str] = []
    include: list[str] = []
    exclude: list[str] = []
    collection_id: int | None = None
    media_type: str | None = None

    # Keyword: words of the deleted asset (title / description / filename / tags).
    if rng.random() < 0.45:
        words = rng.sample(target["words"], min(len(target["words"]), rng.randint(1, 2)))
        raw = [_p4_word_variant(rng, w) for w in words]
        params["q"] = " ".join(raw)
        terms = fts_terms(params["q"])
    elif rng.random() < 0.15:
        params["q"] = rng.choice(["harbor", "Harbor", "removed", "waterfront", "tidewater"])
        terms = fts_terms(params["q"])

    # Include tags: tags of the deleted asset (spelling variants), sometimes plus a random one.
    if target["tags"] and rng.random() < 0.55:
        include = rng.sample(target["tags"], rng.randint(1, len(target["tags"])))
        if rng.random() < 0.2:
            include.append(rng.choice(profile["all_tags"]))
    elif rng.random() < 0.15:
        include = [rng.choice(profile["all_tags"])]
    include_raw = [_p2_surface(rng, t) for t in include]
    if include_raw:
        params["tag"] = include_raw

    # Exclude tags: random scenario tags (often "internal", which is common on active rows).
    if rng.random() < 0.3:
        exclude = rng.sample(profile["all_tags"], rng.randint(1, 3))
        if rng.random() < 0.3:
            exclude = [INTERNAL] + exclude
    exclude_raw = [_p2_surface(rng, t) for t in exclude]
    if exclude_raw:
        params["exclude_tag"] = exclude_raw

    # Collection: a collection of the deleted asset, any collection, or an unknown id.
    pick = rng.random()
    if target["collections"] and pick < 0.45:
        collection_id = rng.choice(target["collections"])
    elif pick < 0.6:
        collection_id = rng.choice(profile["all_collections"] + [0, 99999])
    if collection_id is not None:
        params["collection_id"] = collection_id

    # Media type: that of the deleted asset, or another value; padding is stripped by the API.
    pick = rng.random()
    if target["media_type"] and pick < 0.3:
        media_type = target["media_type"]
        params["media_type"] = rng.choice([media_type, " %s " % media_type])
    elif pick < 0.4:
        media_type = rng.choice(["image", "document", "video"])
        params["media_type"] = media_type

    params["sort"] = rng.choice(_P4_SORTS)
    params["limit"] = rng.choice([200, 200, 200, rng.randint(1, 200)])
    params["offset"] = rng.choice([0, 0, 0, 1, 3, 100])

    # Parameters that must not matter: status=deleted / all / active / ..., and look-alike flags.
    status = rng.choice(_P4_STATUS_VALUES)
    if status is not None:
        params["status"] = status
    if rng.random() < 0.1:
        params["status"] = [rng.choice(["deleted", "all"]), rng.choice(["active", "deleted"])]
    if rng.random() < 0.25:
        params[rng.choice(_P4_EXTRA_FLAGS)] = rng.choice(["true", "1", "yes"])

    spec = {
        "terms": terms, "include": include, "exclude": exclude,
        "collection_id": collection_id, "media_type": media_type,
    }
    return params, spec


@pytest.mark.parametrize("seed", _P4_SEEDS)
def test_property4_only_active_assets_are_returned(seed, scenario, client, auth):
    assert scenario.deleted_uuids  # guard: the scenario has deleted assets
    profile = _p4_profile()
    assert profile["assets"]  # guard: the profile is built from real deleted rows
    rng = random.Random(seed)
    for i in range(_P4_CASES_PER_SEED):
        params, spec = _p4_case(rng, scenario, profile)
        ctx = f"seed={seed} case={i} params={params!r}"
        r = client.get("/api/assets", params=params, headers=auth)
        assert r.status_code == 200, f"{ctx} -> {r.status_code} {r.text[:200]}"
        body = r.json()
        returned = _uuids(body)

        leaked = set(returned) & set(scenario.deleted_uuids)
        assert not leaked, f"{ctx}\n  deleted assets returned: {sorted(leaked)}"

        statuses = _p4_statuses(returned)
        assert set(statuses) == set(returned), f"{ctx}\n  unknown uuids returned"
        not_active = {u: s for u, s in statuses.items() if s != "active"}
        assert not not_active, f"{ctx}\n  non-active assets returned: {not_active}"

        # The reported total counts active matches only (never deleted ones).
        active_total = len(_p4_sql_uuids("active", **spec))
        assert body["total"] == active_total, (
            f"{ctx}\n  total={body['total']} but {active_total} active assets match"
        )
        assert len(returned) == len(set(returned)) <= params["limit"], ctx


def test_property4_generator_hits_deleted_assets(scenario, client, auth):
    """The property is not vacuous: without a status filter the cases would hit deleted rows.

    Counts, with direct SQL (``status = 'deleted'`` plus the same filters), how many
    generated filters match at least one deleted asset, and how many of those still
    return active assets through the API (so the response is non-empty and the
    status check has something to look at).
    """
    profile = _p4_profile()
    total = would_hit_deleted = hit_and_returned_active = 0
    for seed in _P4_SEEDS:
        rng = random.Random(seed)
        for i in range(_P4_CASES_PER_SEED):
            params, spec = _p4_case(rng, scenario, profile)
            deleted_hits = _p4_sql_uuids("deleted", **spec)
            total += 1
            if not deleted_hits:
                continue
            would_hit_deleted += 1
            r = client.get("/api/assets", params=params, headers=auth)
            assert r.status_code == 200, f"seed={seed} case={i} params={params!r}"
            hit_and_returned_active += bool(r.json()["items"])
            assert set(deleted_hits).isdisjoint(_uuids(r.json())), (
                f"seed={seed} case={i} params={params!r}: deleted asset returned"
            )
    assert total == len(_P4_SEEDS) * _P4_CASES_PER_SEED
    assert would_hit_deleted >= total // 2, (
        f"only {would_hit_deleted}/{total} generated filters match a deleted asset"
    )
    assert hit_and_returned_active >= total // 10, (
        f"only {hit_and_returned_active}/{total} filters match both deleted and returned active assets"
    )
