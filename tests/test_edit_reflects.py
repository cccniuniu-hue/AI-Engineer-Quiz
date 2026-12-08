"""Edits made through existing entry points are reflected (Requirement 13).

This module starts with the remove-tag cases for D6 (Req 13.5, 13.6):

* a tag containing ``/`` must be removable through the percent-encoded path
  the frontend sends (``encodeURIComponent("a/b") == "a%2Fb"``);
* the tag name in the path is normalised like ``add_tag`` does
  (``strip().lower()``), so ``%20Approved%20`` and ``APPROVED`` remove the
  stored ``approved``.

httpx keeps an already percent-encoded path as written, so the literal
``%2F`` / ``%20`` below reaches the router as the frontend would send it.

No ``keepstack`` import at module level (see ``conftest.py``).
"""
from __future__ import annotations

import csv
import io
import random

import pytest

APPROVED = "approved"


def _tag_names(client, auth, uuid: str) -> list[str]:
    r = client.get(f"/api/assets/{uuid}", headers=auth)
    assert r.status_code == 200, r.text
    return sorted(t["name"] for t in r.json()["tags"])


def _approved_asset(scenario) -> str:
    """A scenario asset (group H/N) tagged ``approved`` plus at least one other tag."""
    cells = {**scenario.h_cells, **scenario.n_cells}
    for (_coll, tags), uuids in sorted(cells.items(), key=lambda kv: (kv[0][0], sorted(kv[0][1]))):
        if APPROVED in tags and len(tags) >= 2 and uuids:
            return uuids[0]
    raise AssertionError("scenario has no approved asset with another tag")


def test_remove_tag_containing_slash(scenario, client, auth):
    """Req 13.5: ``DELETE .../tags/a%2Fb`` removes ``a/b`` and nothing else."""
    uuid = scenario.group_t[0]
    before = _tag_names(client, auth, uuid)
    assert "a/b" in before

    r = client.delete(f"/api/assets/{uuid}/tags/a%2Fb", headers=auth)

    assert r.status_code == 200, (r.status_code, r.text)
    assert _tag_names(client, auth, uuid) == [t for t in before if t != "a/b"]


@pytest.mark.parametrize(
    "encoded_name",
    ["%20Approved%20", "APPROVED", "Approved", "%20approved"],
    ids=["padded-mixed-case", "upper-case", "capitalised", "leading-space"],
)
def test_remove_tag_ignores_case_and_surrounding_whitespace(encoded_name, scenario, client, auth):
    """Req 13.6: the stored ``approved`` is removed; other tags stay."""
    uuid = _approved_asset(scenario)
    before = _tag_names(client, auth, uuid)
    assert APPROVED in before and len(before) >= 2

    r = client.delete(f"/api/assets/{uuid}/tags/{encoded_name}", headers=auth)

    assert r.status_code == 200, (r.status_code, r.text)
    assert _tag_names(client, auth, uuid) == [t for t in before if t != APPROVED]


def test_remove_tag_with_slash_and_padding_together(scenario, client, auth):
    """Req 13.5 + 13.6 combined: ``%20A%2FB%20`` removes ``a/b``."""
    uuid = scenario.group_t[0]
    before = _tag_names(client, auth, uuid)

    r = client.delete(f"/api/assets/{uuid}/tags/%20A%2FB%20", headers=auth)

    assert r.status_code == 200, (r.status_code, r.text)
    assert _tag_names(client, auth, uuid) == [t for t in before if t != "a/b"]


# ===================================================================== edits are
# visible in both the list and the export (Req 13.1 - 13.4, 13.7, 13.8, 21.3)
#
# Every case below changes data through an existing route and then checks the
# *same* filter against ``GET /api/assets`` and ``GET /api/assets/export.csv``
# (parsed with ``csv.reader``). Expected values come from plain SQL on the
# isolated database (``_sql_uuids``) or from the ``ScenarioIndex``, never from
# the code under test.

HEADER = ["uuid", "title", "description", "filename", "media_type", "tags", "created_at"]
_COL = {name: i for i, name in enumerate(HEADER)}

# Business scenario from the design ("业务场景"), collection resolved at run time.
_BUSINESS = {"q": "harbor", "tag": ["approved", "campaign"], "exclude_tag": ["internal"]}


def _list(client, auth, params: dict) -> tuple[int, list[str]]:
    """``(total, uuids)`` from one ``GET /api/assets`` page (limit 200 covers all 50 rows)."""
    r = client.get("/api/assets", params={**params, "limit": 200}, headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    return body["total"], [i["uuid"] for i in body["items"]]


def _export(client, auth, params: dict) -> list[list[str]]:
    """Data rows of ``GET /api/assets/export.csv`` (header checked and removed)."""
    r = client.get("/api/assets/export.csv", params=params, headers=auth)
    assert r.status_code == 200, r.text
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8"), newline="")))
    assert rows and rows[0] == HEADER
    return rows[1:]


def _check(client, auth, params: dict, expected: list[str]) -> list[list[str]]:
    """Assert list and export both return exactly ``expected`` (in order); return the CSV rows."""
    total, listed = _list(client, auth, params)
    assert listed == expected, ("list", params)
    assert total == len(expected), ("list total", params)
    rows = _export(client, auth, params)
    assert [r[_COL["uuid"]] for r in rows] == expected, ("export", params)
    return rows


def _sql_uuids(where: str = "1=1", args: tuple = ()) -> list[str]:
    """Active asset uuids matching ``where``, newest first (the default sort), read with SQL."""
    from keepstack.db import get_conn

    rows = get_conn().execute(
        f"SELECT a.uuid FROM assets a WHERE a.status = 'active' AND ({where}) "
        "ORDER BY a.created_at DESC, a.id DESC",
        args,
    ).fetchall()
    return [r["uuid"] for r in rows]


def _sql_text(term: str) -> list[str]:
    """Active assets whose title or description contains ``term`` (case-insensitive)."""
    like = f"%{term.lower()}%"
    return _sql_uuids("lower(a.title) LIKE ? OR lower(COALESCE(a.description, '')) LIKE ?", (like, like))


def _sql_tag(name: str) -> list[str]:
    return _sql_uuids(
        "a.id IN (SELECT at.asset_id FROM asset_tags at JOIN tags t ON t.id = at.tag_id WHERE t.name = ?)",
        (name,),
    )


def _sql_tag_names(uuid: str) -> list[str]:
    from keepstack.db import get_conn

    rows = get_conn().execute(
        "SELECT t.name FROM tags t JOIN asset_tags at ON at.tag_id = t.id "
        "JOIN assets a ON a.id = at.asset_id WHERE a.uuid = ? ORDER BY t.name",
        (uuid,),
    ).fetchall()
    return [r["name"] for r in rows]


def _sql_collection(cid: int) -> list[str]:
    return _sql_uuids(
        "EXISTS (SELECT 1 FROM collection_assets ca WHERE ca.asset_id = a.id AND ca.collection_id = ?)",
        (cid,),
    )


def _cell_tags(row: list[str]) -> list[str]:
    cell = row[_COL["tags"]]
    return cell.split("|") if cell else []


def _row_for(rows: list[list[str]], uuid: str) -> list[str]:
    (row,) = [r for r in rows if r[_COL["uuid"]] == uuid]
    return row


def _total(client, auth, params: dict) -> int:
    return _list(client, auth, params)[0]


def _post_tag(client, auth, uuid: str, name: str) -> None:
    r = client.post(f"/api/assets/{uuid}/tags", json={"name": name}, headers=auth)
    assert r.status_code == 200, (r.status_code, r.text)


# ----------------------------------------------------------------- PATCH title
def test_patch_title_new_term_found_and_old_term_gone(scenario, client, auth):
    """Req 13.1, 21.3: list and export match the new title word and drop the old one."""
    target = scenario.group_n[0]  # title "Tidewater view"
    old_term, new_term = "tidewater", "lighthouse"
    before = _sql_text(old_term)
    assert target in before and len(before) > 1  # other Tidewater rows must stay
    _check(client, auth, {"q": old_term}, before)
    _check(client, auth, {"q": new_term}, [])

    r = client.patch(f"/api/assets/{target}", json={"title": "Lighthouse beacon"}, headers=auth)
    assert r.status_code == 200, r.text

    expected_old = [u for u in before if u != target]
    assert _sql_text(old_term) == expected_old
    _check(client, auth, {"q": old_term}, expected_old)
    rows = _check(client, auth, {"q": new_term}, [target])
    assert rows[0][_COL["title"]] == "Lighthouse beacon"
    _check(client, auth, {"q": "beacon"}, [target])  # second word of the new title
    # The description was not part of the edit, so it still matches.
    assert target in _sql_text("estuary")
    _check(client, auth, {"q": "estuary"}, _sql_text("estuary"))
    assert _row_for(_export(client, auth, {}), target)[_COL["title"]] == "Lighthouse beacon"


# ------------------------------------------------------------ PATCH description
def test_patch_description_new_term_found_and_old_term_gone(scenario, client, auth):
    """Req 13.2, 21.3: same, for the description."""
    target = scenario.group_n[0]  # description "Estuary scene"
    old_term, new_term = "estuary", "lagoon"
    before = _sql_text(old_term)
    assert target in before and len(before) > 1
    _check(client, auth, {"q": old_term}, before)
    _check(client, auth, {"q": new_term}, [])

    r = client.patch(f"/api/assets/{target}", json={"description": "Lagoon panorama"}, headers=auth)
    assert r.status_code == 200, r.text

    expected_old = [u for u in before if u != target]
    assert _sql_text(old_term) == expected_old
    _check(client, auth, {"q": old_term}, expected_old)
    rows = _check(client, auth, {"q": new_term}, [target])
    assert rows[0][_COL["description"]] == "Lagoon panorama"
    _check(client, auth, {"q": "panorama"}, [target])
    # The title was not part of the edit, so it still matches.
    assert target in _sql_text("tidewater")
    _check(client, auth, {"q": "tidewater"}, _sql_text("tidewater"))


# ------------------------------------------------------------------- add_tag
def test_add_new_tag_matches_include_filter_and_shows_in_export(scenario, client, auth):
    """Req 13.3, 21.3: the new tag filters the asset in at once and is in the ``tags`` column."""
    target = scenario.group_c[0]  # no tags
    tag = "launch-2026"
    assert _sql_tag_names(target) == []
    _check(client, auth, {"tag": [tag]}, [])

    _post_tag(client, auth, target, tag)

    rows = _check(client, auth, {"tag": [tag]}, [target])
    assert _cell_tags(rows[0]) == [tag]
    assert _cell_tags(_row_for(_export(client, auth, {}), target)) == [tag]
    _check(client, auth, {"q": "launch"}, [target])  # the tag is also keyword-searchable
    _check(client, auth, {"exclude_tag": [tag]}, [u for u in _sql_uuids() if u != target])


def test_add_tag_changes_totals_of_old_and_new_tag_filters(scenario, client, auth):
    """Req 13.3: totals move for the tag that was added and stay for unrelated tags."""
    target = scenario.group_c[0]  # carries no tag at all
    assert _sql_tag_names(target) == []
    internal_before = _total(client, auth, {"tag": ["internal"]})
    approved_before = _total(client, auth, {"tag": ["approved"]})
    both_before = _total(client, auth, {"tag": ["internal", "approved"]})
    not_internal_before = _total(client, auth, {"exclude_tag": ["internal"]})
    assert internal_before == len(_sql_tag("internal")) > 0
    assert _total(client, auth, {"tag": ["fresh-tag"]}) == 0

    _post_tag(client, auth, target, "Internal")  # existing tag, different case
    _post_tag(client, auth, target, "fresh-tag")  # brand-new tag

    assert _total(client, auth, {"tag": ["internal"]}) == internal_before + 1
    assert _total(client, auth, {"tag": ["approved"]}) == approved_before
    assert _total(client, auth, {"tag": ["internal", "approved"]}) == both_before
    assert _total(client, auth, {"exclude_tag": ["internal"]}) == not_internal_before - 1
    assert _total(client, auth, {"tag": ["fresh-tag"]}) == 1
    _check(client, auth, {"tag": ["internal"]}, _sql_tag("internal"))
    rows = _check(client, auth, {"tag": ["fresh-tag"]}, [target])
    assert _cell_tags(rows[0]) == ["fresh-tag", "internal"]

    _post_tag(client, auth, target, "approved")  # now it also satisfies the two-tag filter
    assert _total(client, auth, {"tag": ["internal", "approved"]}) == both_before + 1
    assert _total(client, auth, {"tag": ["approved"]}) == approved_before + 1
    both = _check(client, auth, {"tag": ["internal", "approved"]},
                  _sql_uuids("a.id IN (SELECT at.asset_id FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
                             "WHERE t.name IN ('internal','approved') GROUP BY at.asset_id "
                             "HAVING COUNT(DISTINCT t.name) = 2)"))
    assert _cell_tags(_row_for(both, target)) == ["approved", "fresh-tag", "internal"]


# ---------------------------------------------------------------- remove_tag
def test_remove_tag_drops_asset_from_include_filter_and_export_tags(scenario, client, auth):
    """Req 13.4, 21.3: after removal the asset leaves the filter and the export ``tags`` cell."""
    target = _approved_asset(scenario)
    others = [t for t in _sql_tag_names(target) if t != APPROVED]
    assert others
    before = _sql_tag(APPROVED)
    assert target in before
    rows = _check(client, auth, {"tag": [APPROVED]}, before)
    assert APPROVED in _cell_tags(_row_for(rows, target))
    not_approved_before = _total(client, auth, {"exclude_tag": [APPROVED]})

    r = client.delete(f"/api/assets/{target}/tags/{APPROVED}", headers=auth)
    assert r.status_code == 200, r.text

    expected = [u for u in before if u != target]
    assert _sql_tag(APPROVED) == expected
    _check(client, auth, {"tag": [APPROVED]}, expected)
    assert _cell_tags(_row_for(_export(client, auth, {}), target)) == others
    # The tag exclusion filter now lets the asset through.
    assert _total(client, auth, {"exclude_tag": [APPROVED]}) == not_approved_before + 1
    not_approved = _sql_uuids(
        "a.id NOT IN (SELECT at.asset_id FROM asset_tags at "
        "JOIN tags t ON t.id = at.tag_id WHERE t.name = 'approved')")
    assert target in not_approved
    _check(client, auth, {"exclude_tag": [APPROVED]}, not_approved)


def test_remove_tag_that_was_just_added(scenario, client, auth):
    """Req 13.3 + 13.4: add then remove returns list and export to the original state."""
    target = scenario.group_c[0]
    original = _check(client, auth, {}, _sql_uuids())
    _post_tag(client, auth, target, "temp-tag")
    _check(client, auth, {"tag": ["temp-tag"]}, [target])

    r = client.delete(f"/api/assets/{target}/tags/temp-tag", headers=auth)
    assert r.status_code == 200, r.text

    _check(client, auth, {"tag": ["temp-tag"]}, [])
    assert _export(client, auth, {}) == original
    assert _cell_tags(_row_for(original, target)) == []


# --------------------------------------------------------------------- delete
def test_delete_asset_disappears_from_list_and_export(scenario, client, auth):
    """Req 13.7, 21.3: unfiltered and filtered views both drop the deleted asset."""
    victim = scenario.ans_tie_2  # in the business answer set
    params = {**_BUSINESS, "collection_id": scenario.campaign_id}
    _check(client, auth, params, list(scenario.answer_newest_order))
    total_before = _total(client, auth, {})
    assert victim in _sql_uuids()

    r = client.delete(f"/api/assets/{victim}", headers=auth)
    assert r.status_code == 200, r.text

    expected_all = _sql_uuids()
    assert victim not in expected_all and len(expected_all) == total_before - 1
    _check(client, auth, {}, expected_all)
    _check(client, auth, params, [u for u in scenario.answer_newest_order if u != victim])
    for filt in ({"q": "harbor"}, {"collection_id": scenario.campaign_id}, {"tag": ["approved"]}):
        total, listed = _list(client, auth, filt)
        assert victim not in listed
        assert victim not in {r[0] for r in _export(client, auth, filt)}


# ---------------------------------------------------------------- collections
def test_add_to_collection_updates_collection_filter(scenario, client, auth):
    """Req 13.8, 21.3: a new member shows in list and export for that collection only."""
    target = scenario.group_c[0]  # in no collection
    cid, other = scenario.campaign_id, scenario.archive_id
    before = _sql_collection(cid)
    other_before = _sql_collection(other)
    assert target not in before and len(before) == 20
    _check(client, auth, {"collection_id": cid}, before)

    r = client.post(f"/api/collections/{cid}/assets", json={"uuids": [target]}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["added"] == 1

    after = _sql_collection(cid)
    assert target in after and len(after) == len(before) + 1
    _check(client, auth, {"collection_id": cid}, after)
    _check(client, auth, {"collection_id": other}, other_before)

    # Adding the same member again changes nothing.
    r = client.post(f"/api/collections/{cid}/assets", json={"uuids": [target]}, headers=auth)
    assert r.status_code == 200, r.text
    _check(client, auth, {"collection_id": cid}, after)


def test_remove_from_collection_updates_collection_filter(scenario, client, auth):
    """Req 13.8, 21.3: a removed member leaves the collection filter but stays in the catalog."""
    victim = scenario.ans_old  # member of Campaign 2026
    cid = scenario.campaign_id
    business = {**_BUSINESS, "collection_id": cid}
    before = _sql_collection(cid)
    assert victim in before
    _check(client, auth, {"collection_id": cid}, before)
    _check(client, auth, business, list(scenario.answer_newest_order))
    harbor_before = _list(client, auth, {"q": "harbor"})

    r = client.delete(f"/api/collections/{cid}/assets/{victim}", headers=auth)
    assert r.status_code == 200, r.text

    after = _sql_collection(cid)
    assert after == [u for u in before if u != victim]
    _check(client, auth, {"collection_id": cid}, after)
    _check(client, auth, business, [u for u in scenario.answer_newest_order if u != victim])
    # Still active, so still found without the collection filter.
    assert victim in _sql_uuids()
    assert _list(client, auth, {"q": "harbor"}) == harbor_before
    assert victim in harbor_before[1]
    _check(client, auth, {}, _sql_uuids())


# ---------------------------------------------------------- tag de-duplication
@pytest.mark.parametrize(
    "second",
    ["launch", "LAUNCH", " Launch ", "\tLAUNCH\n"],
    ids=["same", "upper-case", "padded-mixed-case", "tab-newline-padded"],
)
def test_add_tag_twice_creates_one_tag(second, scenario, client, auth):
    """Req 13.3: re-adding the same tag (any case / padding) does not duplicate it."""
    from keepstack.db import get_conn

    target = scenario.group_c[0]
    _post_tag(client, auth, target, "launch")
    _post_tag(client, auth, target, second)

    conn = get_conn()
    assert conn.execute("SELECT COUNT(*) AS c FROM tags WHERE name = 'launch'").fetchone()["c"] == 1
    assert conn.execute(
        "SELECT COUNT(*) AS c FROM tags WHERE name != lower(trim(name))").fetchone()["c"] == 0
    assert conn.execute(
        "SELECT COUNT(*) AS c FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
        "JOIN assets a ON a.id = at.asset_id WHERE a.uuid = ? AND t.name = 'launch'", (target,)
    ).fetchone()["c"] == 1
    detail = client.get(f"/api/assets/{target}", headers=auth).json()
    assert [t["name"] for t in detail["tags"]] == ["launch"]
    for spelling in ("launch", " LAUNCH "):
        rows = _check(client, auth, {"tag": [spelling]}, [target])
        assert _cell_tags(rows[0]) == ["launch"]
    assert _total(client, auth, {"tag": ["launch"]}) == 1


def test_add_existing_tag_variant_keeps_one_row(scenario, client, auth):
    """Req 13.3: `` Approved `` on an asset that already has ``approved`` adds nothing."""
    from keepstack.db import get_conn

    target = _approved_asset(scenario)
    before_tags = _sql_tag_names(target)
    before_filter = _sql_tag(APPROVED)
    before_export = _export(client, auth, {})

    _post_tag(client, auth, target, " Approved ")
    _post_tag(client, auth, target, "APPROVED")

    assert _sql_tag_names(target) == before_tags
    conn = get_conn()
    assert conn.execute("SELECT COUNT(*) AS c FROM tags WHERE lower(trim(name)) = 'approved'").fetchone()["c"] == 1
    assert _total(client, auth, {"tag": [APPROVED]}) == len(before_filter)
    _check(client, auth, {"tag": [APPROVED]}, before_filter)
    assert _export(client, auth, {}) == before_export
    assert _cell_tags(_row_for(before_export, target)) == before_tags


# ============================================================ Property 10
# Property 10 (修改可见): after any edit made through an existing entry point,
# the next ``find_page`` and ``export_rows`` reflect it.
#
# Randomised edit sequences, one ``random.Random(seed)`` per seed. Every
# sequence starts with one edit of each of the 7 kinds below (shuffled), which
# covers the six edit categories of Req 13.1 - 13.4, 13.7, 13.8 (collection
# changes count as add + remove), then continues with random kinds up to
# 8 - 15 edits. After every edit:
#
# * the catalog is re-read with ``tests.oracle.load_model`` (before *and*
#   after the edit) and a random batch of filters is compared with
#   ``oracle(model, f)``: ``find_page`` (uuid order, ``total``, a second page)
#   and ``export_rows`` (uuid order, title / description / tags per row);
# * one random filter and the filters aimed at the edit go through the HTTP
#   routes as well (``GET /api/assets``, ``GET /api/assets/export.csv``);
# * the edit itself is asserted independently of the oracle: the new title /
#   tag / membership is visible (or the removed one is gone) in the model and
#   in the targeted filters.
#
# The query vocabulary only holds words that the porter stemmer leaves alone
# (see ``tests/oracle.py``), so oracle and FTS agree. On failure the message
# carries the seed and the whole edit sequence (entry point and body).

P10_SEEDS = tuple(range(101, 115))  # 14 seeds
P10_MIN_STEPS, P10_MAX_STEPS = 8, 15  # 14 * 8 = 112 >= 100 edits in total
_P10_KINDS = ("title", "description", "add_tag", "remove_tag", "delete",
              "collection_add", "collection_remove")
# Fixed points of the porter stemmer (same words as ``keepstack.seed_quiz`` bulk
# vocabulary), unused by the scenario, so new text never changes old results.
_P10_NEW_WORDS = ("argon", "boron", "carbon", "cobalt", "helium", "iridium", "krypton", "lithium",
                  "neon", "nickel", "osmium", "radon", "sodium", "tungsten", "xenon", "zircon")
# Words of the scenario that are also safe to query as whole words.
_P10_SCENARIO_WORDS = ("harbor", "tidewater", "quay", "approved", "campaign", "internal")
_P10_QUERY_WORDS = frozenset(_P10_NEW_WORDS + _P10_SCENARIO_WORDS)
_P10_TAG_POOL = ("approved", "campaign", "internal", "launch") + tuple("e-" + w for w in _P10_NEW_WORDS[:6])


def _p10_simple_tag(name: str) -> bool:
    import re

    return re.fullmatch(r"[a-z0-9-]+", name) is not None


def _p10_params(f) -> dict:
    """Query parameters of the HTTP routes for filter ``f``."""
    p: dict = {"sort": f.sort}
    if f.q:
        p["q"] = f.q
    if f.media_type:
        p["media_type"] = f.media_type
    if f.collection_id is not None:
        p["collection_id"] = f.collection_id
    if f.include_tags:
        p["tag"] = list(f.include_tags)
    if f.exclude_tags:
        p["exclude_tag"] = list(f.exclude_tags)
    return p


def _p10_random_filter(rng, model, history_words: set, history_tags: set, cids: tuple):
    from keepstack.search import AssetFilter
    from .oracle import tokens

    present = set()
    for r in model:
        if r.status == "active":
            present.update(tokens(r.title, r.description, r.alt_text, r.filename, " ".join(sorted(r.tags))))
    pool = sorted((present | history_words) & _P10_QUERY_WORDS)
    q = ""
    if rng.random() < 0.55:
        words = [rng.choice(pool) for _ in range(rng.choice((1, 1, 2)))]
        if rng.random() < 0.1:
            words = [rng.choice(_P10_NEW_WORDS)]  # usually absent: empty result
        q = " ".join(words)
        q = rng.choice((q, q.upper(), "  " + q + " "))
    tag_pool = sorted({t for r in model for t in r.tags if _p10_simple_tag(t)} | history_tags)
    inc = tuple(sorted(set(rng.sample(tag_pool, rng.choice((0, 0, 1, 1, 2))))))
    exc = tuple(sorted(set(rng.sample(tag_pool, rng.choice((0, 0, 0, 1))))))
    return AssetFilter(
        q=q,
        collection_id=rng.choice((None, None) + cids),
        include_tags=inc,
        exclude_tags=exc,
        media_type=rng.choice((None, None, None, None, "image", "document")),
        sort=rng.choice(("newest", "oldest")),
    )


def _p10_check(client, auth, model, f, label: str, http: bool) -> list[str]:
    """Compare ``find_page`` / ``export_rows`` (and optionally HTTP) with ``oracle(model, f)``."""
    from keepstack.export import TAG_SEP
    from keepstack.search import export_rows, find_page
    from .oracle import oracle

    expected = oracle(model, f)
    by_uuid = {r.uuid: r for r in model}
    where = f"[{label}] filter={f!r}"

    total, items = find_page(f, 1000, 0)
    assert [i["uuid"] for i in items] == expected, f"{where}: find_page uuids differ"
    assert total == len(expected), f"{where}: find_page total {total} != {len(expected)}"
    total2, items2 = find_page(f, 7, 7)
    assert total2 == len(expected), f"{where}: second page total {total2} != {len(expected)}"
    assert [i["uuid"] for i in items2] == expected[7:14], f"{where}: second page differs"

    rows = export_rows(f)
    assert [r["uuid"] for r in rows] == expected, f"{where}: export_rows uuids differ"
    for r in rows:
        m = by_uuid[r["uuid"]]
        assert (r["title"], r["description"], r["tags"]) == (m.title, m.description, sorted(m.tags)), \
            f"{where}: export_rows content of {r['uuid']} differs from the database"

    if http:
        r = client.get("/api/assets", params={**_p10_params(f), "limit": 200}, headers=auth)
        assert r.status_code == 200, f"{where}: GET /api/assets -> {r.status_code} {r.text}"
        body = r.json()
        assert [i["uuid"] for i in body["items"]] == expected and body["total"] == len(expected), \
            f"{where}: HTTP list differs"
        csv_rows = _export(client, auth, _p10_params(f))
        want = [[m.uuid, m.title, m.description, m.filename, m.media_type or "",
                 TAG_SEP.join(sorted(m.tags)), m.created_at]
                for m in (by_uuid[u] for u in expected)]
        assert csv_rows == want, f"{where}: HTTP CSV differs"
    return expected


def _p10_edit(rng, kind, client, auth, model, scenario, history_words, history_tags, log):
    """Perform one edit through its real route.

    Returns ``(model_checks, visibility)``: ``model_checks`` are facts the
    re-read database must show, ``visibility`` is ``[(filter, uuid, present)]``
    that ``find_page`` / ``export_rows`` / HTTP must show.
    """
    from urllib.parse import quote

    from keepstack.search import AssetFilter

    active = [r for r in model if r.status == "active"]
    cids = (scenario.campaign_id, scenario.archive_id)

    def send(method, path, **kw):
        log.append(f"  {method} {path} {kw.get('json', '')}")
        resp = client.request(method, path, headers=auth, **kw)
        assert resp.status_code == 200, f"{method} {path} -> {resp.status_code} {resp.text}"
        return resp

    if kind == "remove_tag" and not [r for r in active if r.tags]:
        kind = "add_tag"
    if kind == "collection_remove" and not [r for r in active if r.collections & set(cids)]:
        kind = "collection_add"
    log.append(f"  kind={kind}")

    if kind in ("title", "description"):
        t = rng.choice(active)
        words = rng.sample(_P10_NEW_WORDS, rng.randint(1, 3))
        text = rng.choice((" ", ", ", " - ")).join(w.capitalize() for w in words)
        history_words.update(words)
        send("PATCH", f"/api/assets/{t.uuid}", json={kind: text})
        checks = [(kind, t.uuid, text)]
        vis = [(AssetFilter(q=" ".join(words)), t.uuid, True), (AssetFilter(q=words[0].upper()), t.uuid, True)]
    elif kind == "add_tag":
        t = rng.choice(active)
        base = rng.choice(_P10_TAG_POOL)
        history_tags.add(base)
        sent = rng.choice((base, base.upper(), "  " + base.title() + " "))
        send("POST", f"/api/assets/{t.uuid}/tags", json={"name": sent})
        checks = [("tag_in", t.uuid, base)]
        vis = [(AssetFilter(include_tags=(base,)), t.uuid, True),
               (AssetFilter(exclude_tags=(base,)), t.uuid, False)]
    elif kind == "remove_tag":
        t = rng.choice([r for r in active if r.tags])
        name = rng.choice(sorted(t.tags))
        sent = rng.choice((name, name.upper(), " " + name + " "))
        send("DELETE", f"/api/assets/{t.uuid}/tags/{quote(sent, safe='')}")
        checks = [("tag_out", t.uuid, name)]
        vis = [(AssetFilter(include_tags=(name,)), t.uuid, False),
               (AssetFilter(exclude_tags=(name,)), t.uuid, True)]
    elif kind == "delete":
        t = rng.choice(active)
        send("DELETE", f"/api/assets/{t.uuid}")
        checks = [("status", t.uuid, "deleted")]
        vis = [(AssetFilter(), t.uuid, False)]
        vis += [(AssetFilter(collection_id=c), t.uuid, False) for c in sorted(t.collections)]
        vis += [(AssetFilter(include_tags=(g,)), t.uuid, False) for g in sorted(t.tags) if _p10_simple_tag(g)]
    elif kind == "collection_add":
        cid = rng.choice(cids)
        pool = [r for r in active if cid not in r.collections] or active
        picked = rng.sample(pool, min(len(pool), rng.randint(1, 3)))
        send("POST", f"/api/collections/{cid}/assets", json={"uuids": [r.uuid for r in picked]})
        checks = [("coll_in", r.uuid, cid) for r in picked]
        vis = [(AssetFilter(collection_id=cid), r.uuid, True) for r in picked]
    else:  # collection_remove
        cid = rng.choice([c for c in cids if any(c in r.collections for r in active)])
        t = rng.choice([r for r in active if cid in r.collections])
        send("DELETE", f"/api/collections/{cid}/assets/{t.uuid}")
        checks = [("coll_out", t.uuid, cid)]
        vis = [(AssetFilter(collection_id=cid), t.uuid, False), (AssetFilter(), t.uuid, True)]
    return checks, vis


def _p10_apply_model_checks(checks, after):
    by_uuid = {r.uuid: r for r in after}
    for what, uuid, value in checks:
        row = by_uuid[uuid]
        if what == "title":
            assert row.title == value, f"title of {uuid} is {row.title!r}, expected {value!r}"
        elif what == "description":
            assert row.description == value, f"description of {uuid} is {row.description!r}, expected {value!r}"
        elif what == "tag_in":
            assert value in row.tags, f"tag {value!r} missing on {uuid}: {sorted(row.tags)}"
        elif what == "tag_out":
            assert value not in row.tags, f"tag {value!r} still on {uuid}: {sorted(row.tags)}"
        elif what == "status":
            assert row.status == value, f"status of {uuid} is {row.status!r}"
        elif what == "coll_in":
            assert value in row.collections, f"{uuid} not in collection {value}"
        elif what == "coll_out":
            assert value not in row.collections, f"{uuid} still in collection {value}"
        else:  # pragma: no cover
            raise AssertionError(what)


def _p10_run(seed: int, scenario, client, auth) -> int:
    """Run one seeded edit sequence; return the number of edits."""
    from keepstack.db import get_conn
    from keepstack.search import AssetFilter
    from .oracle import load_model

    rng = random.Random(seed)
    n_steps = rng.randint(P10_MIN_STEPS, P10_MAX_STEPS)
    kinds = list(_P10_KINDS)
    rng.shuffle(kinds)  # every kind once, then random ones
    kinds += [rng.choice(_P10_KINDS) for _ in range(n_steps - len(kinds))]
    cids = (scenario.campaign_id, scenario.archive_id)
    history_words: set = set()
    history_tags: set = set()
    log: list[str] = [f"seed={seed} steps={n_steps}"]
    try:
        for i, kind in enumerate(kinds, start=1):
            log.append(f"step {i}/{n_steps}: {kind}")
            before = load_model(get_conn())
            for j in range(3):  # before the edit
                f = _p10_random_filter(rng, before, history_words, history_tags, cids)
                _p10_check(client, auth, before, f, f"before step {i}.{j}", http=False)

            checks, vis = _p10_edit(rng, kind, client, auth, before, scenario,
                                    history_words, history_tags, log)

            after = load_model(get_conn())
            _p10_apply_model_checks(checks, after)
            for f, uuid, present in vis:  # the edit itself, all four read paths
                got = _p10_check(client, auth, after, f, f"step {i} targeted", http=True)
                assert (uuid in got) is present, f"step {i}: {uuid} present={uuid in got}, expected {present} for {f!r}"
            for j in range(6):
                f = _p10_random_filter(rng, after, history_words, history_tags, cids)
                _p10_check(client, auth, after, f, f"after step {i}.{j}", http=(j == 0))
            _p10_check(client, auth, after, AssetFilter(), f"after step {i} unfiltered", http=True)
    except Exception as exc:
        raise AssertionError(
            f"Property 10 failed for seed={seed}\nedit sequence:\n" + "\n".join(log)
            + f"\n{type(exc).__name__}: {exc}"
        ) from exc
    return n_steps


def test_property_10_budget():
    """The seed list alone guarantees at least 100 edits."""
    assert len(P10_SEEDS) >= 10
    assert len(P10_SEEDS) * P10_MIN_STEPS >= 100
    assert P10_MIN_STEPS >= len(_P10_KINDS)


@pytest.mark.parametrize("seed", P10_SEEDS)
def test_property_10_edits_are_visible(seed, scenario, client, auth):
    """**Property 10: 修改可见** (Validates: Requirements 13.1, 13.2, 13.3, 13.4, 13.7, 13.8)."""
    steps = _p10_run(seed, scenario, client, auth)
    assert P10_MIN_STEPS <= steps <= P10_MAX_STEPS
