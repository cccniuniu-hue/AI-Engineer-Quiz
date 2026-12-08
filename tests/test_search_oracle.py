"""Cross-check ``find_page`` against the pure-Python reference ``tests/oracle.py``.

``bulk_db`` (module-scoped, read-only) holds the 50-asset quiz scenario plus
``BULK_N`` noise rows in a temporary database. 400 random filter combinations,
drawn with ``random.Random(1234)``, are run with sorts ``newest`` and
``oldest``; the ``uuid`` sequence and ``total`` must equal the oracle's. On a
mismatch the failure message carries the random seed, the case index and the
``AssetFilter``.

Property 1 (intersection semantics) is checked by decomposition: for a random
filter ``f`` every single condition ``f_i`` is run on its own, and
``ids(f) == intersection of ids(f_i)`` must hold (sets and ``total``, all pages).
Collection membership is direct-only; ``bulk_db`` has no child collections, so
that rule has a separate test on a small ``isolated_db``.

The tests that use ``bulk_db`` only read. The vocabulary of the generated queries
avoids porter stemming changes, the only range in which the oracle equals FTS.
``keepstack`` is not imported at module level (see ``tests/conftest.py``).
"""
from __future__ import annotations

import random
from dataclasses import dataclass, replace

import pytest

from .oracle import load_model, oracle

SEED = 1234
CASES = 400
BULK_N = 1500
BULK_SEED = 42

# Words whose porter stems equal themselves (see keepstack/seed_quiz.py).
_WORDS = (
    "argon", "boron", "carbon", "cobalt", "helium", "iridium", "krypton", "lithium",
    "neon", "nickel", "osmium", "radon", "sodium", "tungsten", "xenon", "zircon",
    "harbor", "bulk", "jpg", "pdf",
)
_FIXED_QUERIES = (
    "", "", "", "   ", "harbor", "HARBOR", "  harbor  ", "harb", "bulk", "jpg", "pdf",
    "t05", "00012", "!!!", "argon!", "boron-carbon", "zzzz", "harbor zzzz", "harbor, jpg",
)


@dataclass
class BulkDb:
    scenario: object
    model: list
    tag_names: list
    collection_ids: list
    bulk_n: int


@pytest.fixture(scope="module")
def bulk_db(isolation, tmp_path_factory):
    """Scenario + ``BULK_N`` noise rows in a temporary database (read-only use).

    Built on the shared ``isolation`` factory, so config paths, OCR / AI flags
    and ``db._local`` are restored exactly as ``isolated_db`` restores them,
    even when setup fails part-way.
    """
    from keepstack.db import get_conn, init_db
    from keepstack.seed_quiz import build_bulk, build_scenario

    tmp_dir = tmp_path_factory.mktemp("bulk_db")
    with isolation(tmp_dir):
        init_db()
        conn = get_conn()
        scenario = build_scenario(conn, with_images=False)
        build_bulk(conn, BULK_N, BULK_SEED)
        model = load_model(conn)
        tag_names = [r["name"] for r in conn.execute("SELECT name FROM tags ORDER BY id")]
        collection_ids = [r["id"] for r in conn.execute("SELECT id FROM collections ORDER BY id")]
        yield BulkDb(scenario, model, tag_names, collection_ids, BULK_N)


def _random_filter(rng: random.Random, db: BulkDb, sort: str):
    from keepstack.search import AssetFilter

    roll = rng.random()
    if roll < 0.30:
        q = rng.choice(_FIXED_QUERIES)
    elif roll < 0.55:
        q = rng.choice(_WORDS)
    elif roll < 0.75:
        word = rng.choice(_WORDS)
        q = word[: rng.randint(2, len(word))]
    else:
        q = " ".join(rng.choice(_WORDS) for _ in range(rng.randint(2, 3)))

    collection_id = rng.choice([None, None, *db.collection_ids, 99999])
    media_type = rng.choice([None, None, "image", "document", "video"])
    tag_pool = [*db.tag_names, "no-such-tag"]
    include = tuple(sorted(set(rng.choices(tag_pool, k=rng.choice((0, 0, 1, 1, 2, 3))))))
    exclude = tuple(sorted(set(rng.choices(tag_pool, k=rng.choice((0, 0, 1, 1, 2))))))
    return AssetFilter(
        q=q, collection_id=collection_id, include_tags=include,
        exclude_tags=exclude, media_type=media_type, sort=sort,
    )


def _filters(db: BulkDb, sort: str) -> list:
    rng = random.Random(SEED)
    return [_random_filter(rng, db, sort) for _ in range(CASES)]


@pytest.mark.parametrize("sort", ["newest", "oldest"])
def test_find_page_matches_oracle(bulk_db, sort):
    from keepstack.search import find_page

    failures = []
    for i, f in enumerate(_filters(bulk_db, sort)):
        expected = oracle(bulk_db.model, f)
        total, items = find_page(f, len(bulk_db.model) + 1, 0)
        got = [it["uuid"] for it in items]
        if total != len(expected) or got != expected:
            first_diff = next(
                (k for k, (a, b) in enumerate(zip(got, expected)) if a != b),
                min(len(got), len(expected)),
            )
            failures.append(
                f"seed={SEED} case={i} filter={f!r}\n"
                f"  total: sql={total} oracle={len(expected)}; "
                f"returned={len(got)}; first differing position={first_diff}"
            )
            if len(failures) >= 3:
                break
    assert not failures, "find_page differs from the oracle:\n" + "\n".join(failures)


def test_random_cases_are_not_trivial(bulk_db):
    """Guard against a generator that mostly produces empty or unfiltered cases."""
    filters = _filters(bulk_db, "newest")
    assert len(filters) >= 300
    results = [oracle(bulk_db.model, f) for f in filters]
    nonempty = [(f, r) for f, r in zip(filters, results) if r]
    assert len(nonempty) >= 100
    assert sum(1 for f, _ in nonempty if f.q.strip()) >= 30
    assert sum(1 for f, _ in nonempty if f.include_tags) >= 30
    assert sum(1 for f, _ in nonempty if f.exclude_tags) >= 15
    assert sum(1 for f, _ in nonempty if f.collection_id is not None) >= 30
    assert sum(1 for f, _ in nonempty if f.media_type) >= 30
    assert any(not r for r in results)


def test_oracle_reproduces_business_scenario(bulk_db):
    """The oracle itself agrees with the by-construction scenario answers."""
    from keepstack.search import AssetFilter

    sc = bulk_db.scenario

    def business(sort):
        return AssetFilter(
            q="harbor", collection_id=sc.campaign_id,
            include_tags=("approved", "campaign"), exclude_tags=("internal",), sort=sort,
        )

    assert oracle(bulk_db.model, business("newest")) == list(sc.answer_newest_order)
    assert oracle(bulk_db.model, business("oldest")) == list(sc.answer_oldest_order)
    assert len(bulk_db.model) == 50 + bulk_db.bulk_n


# ---------------------------------------------------------------------------
# Property 1: intersection semantics (decomposition into single conditions)
# ---------------------------------------------------------------------------

P1_SEED = 20240501
P1_CASES = 250
_PAGE = 200
_SORT_NAMES = ("newest", "oldest", "name", "largest")


def _fetch_all(f):
    """``(total, uuid list)`` of ``f`` read page by page with limit 200."""
    from keepstack.search import find_page

    total, items = find_page(f, _PAGE, 0)
    uuids = [it["uuid"] for it in items]
    while len(uuids) < total:
        t, items = find_page(f, _PAGE, len(uuids))
        assert t == total, f"total changed between pages: {t} != {total} for {f!r}"
        assert items, f"empty page before reaching total={total} for {f!r}"
        uuids.extend(it["uuid"] for it in items)
    assert len(uuids) == total, f"{len(uuids)} rows, total={total} for {f!r}"
    return total, uuids


def _single_conditions(f):
    """One filter per non-empty condition of ``f`` (a tag is one condition each)."""
    from keepstack.search import AssetFilter

    parts = []
    if f.q.strip():
        parts.append(AssetFilter(q=f.q, sort=f.sort))
    if f.collection_id is not None:
        parts.append(AssetFilter(collection_id=f.collection_id, sort=f.sort))
    if f.media_type is not None:
        parts.append(AssetFilter(media_type=f.media_type, sort=f.sort))
    parts += [AssetFilter(include_tags=(t,), sort=f.sort) for t in f.include_tags]
    parts += [AssetFilter(exclude_tags=(t,), sort=f.sort) for t in f.exclude_tags]
    return parts


def _p1_filters(db: BulkDb) -> list:
    rng = random.Random(P1_SEED)
    out = []
    for _ in range(P1_CASES):
        f = _random_filter(rng, db, rng.choice(_SORT_NAMES))
        out.append(f)
    return out


def test_intersection_of_single_conditions(bulk_db):
    """ids(f) equals the intersection of ids(f_i) over the conditions of f."""
    from keepstack.search import AssetFilter

    cache: dict = {}

    def ids(g):
        if g not in cache:
            cache[g] = _fetch_all(g)
        return cache[g]

    all_active = set(oracle(bulk_db.model, AssetFilter()))
    assert len(all_active) >= 1000
    failures = []
    multi_nonempty = 0
    for i, f in enumerate(_p1_filters(bulk_db)):
        total, got = ids(f)
        expected = set(all_active)  # no conditions -> unrestricted
        for g in _single_conditions(f):
            g_total, g_ids = ids(g)
            assert g_total == len(g_ids) == len(set(g_ids))
            # each single condition filters exactly like the independent oracle
            if set(g_ids) != set(oracle(bulk_db.model, replace(g, sort="newest"))):  # oracle knows two sorts
                failures.append(f"seed={P1_SEED} case={i} single={g!r} differs from oracle (from {f!r})")
            expected &= set(g_ids)
        if total != len(got) or len(set(got)) != len(got) or set(got) != expected:
            failures.append(
                f"seed={P1_SEED} case={i} filter={f!r}\n"
                f"  total={total} returned={len(got)} unique={len(set(got))} "
                f"intersection={len(expected)} "
                f"extra={len(set(got) - expected)} missing={len(expected - set(got))}"
            )
        if len(_single_conditions(f)) >= 2 and got:
            multi_nonempty += 1
        if len(failures) >= 3:
            break
    assert not failures, "intersection semantics violated:\n" + "\n".join(failures)
    # the random combinations must exercise real intersections, not just empties
    assert multi_nonempty >= 15, multi_nonempty


def test_tag_conditions_decompose_per_tag(bulk_db):
    """include set = intersection of single includes; exclude set = complement of union."""
    from keepstack.search import AssetFilter

    rng = random.Random(P1_SEED + 1)
    all_active = set(oracle(bulk_db.model, AssetFilter()))
    checked = 0
    for i in range(60):
        n_inc, n_exc = rng.randint(1, 3), rng.randint(1, 2)
        inc = tuple(sorted(set(rng.sample(bulk_db.tag_names, n_inc))))
        exc = tuple(sorted(set(rng.sample(bulk_db.tag_names, n_exc)) - set(inc)))
        f = AssetFilter(include_tags=inc, exclude_tags=exc, sort=rng.choice(_SORT_NAMES))
        total, got = _fetch_all(f)
        expected = set(all_active)
        for t in inc:
            expected &= set(_fetch_all(AssetFilter(include_tags=(t,)))[1])
        for t in exc:
            expected -= set(_fetch_all(AssetFilter(include_tags=(t,)))[1])
        assert set(got) == expected and total == len(expected), f"seed={P1_SEED + 1} case={i} filter={f!r}"
        checked += bool(got)
    assert checked >= 10


def test_empty_conditions_mean_unrestricted(bulk_db):
    """Blank q, no collection, no media type, no tags: each is "no restriction"."""
    from keepstack.search import AssetFilter

    all_total, all_ids = _fetch_all(AssetFilter())
    assert set(all_ids) == {r.uuid for r in bulk_db.model if r.status == "active"}
    assert all_total == len(all_ids) < len(bulk_db.model)  # deleted rows are excluded
    for q in ("", " ", "   ", "\t\n"):
        blank_total, blank_ids = _fetch_all(AssetFilter(q=q))
        assert blank_total == all_total and set(blank_ids) == set(all_ids), repr(q)
    assert set(_fetch_all(AssetFilter(include_tags=(), exclude_tags=()))[1]) == set(all_ids)

    # adding an empty condition to a random filter does not change its result
    rng = random.Random(P1_SEED + 2)
    for i in range(60):
        f = _random_filter(rng, bulk_db, "newest")
        base = _fetch_all(f)
        for variant in (
            replace(f, q="") if not f.q.strip() else replace(f, q=f.q + "   "),
            replace(f, include_tags=f.include_tags) if f.include_tags else replace(f, include_tags=()),
        ):
            got = _fetch_all(variant)
            assert got[0] == base[0] and set(got[1]) == set(base[1]), (
                f"seed={P1_SEED + 2} case={i} filter={f!r} variant={variant!r}"
            )
        if not f.q.strip():
            assert set(_fetch_all(replace(f, q="   "))[1]) == set(base[1]), f"seed={P1_SEED + 2} case={i} filter={f!r}"


def test_collection_matches_direct_members_only(isolated_db, scenario):
    """parent / child / grandchild collections: a filter on one returns only its own members."""
    from keepstack.db import get_conn
    from keepstack.search import AssetFilter

    conn = get_conn()
    rows = conn.execute("SELECT id, uuid, status, media_type FROM assets ORDER BY id").fetchall()
    active = [r for r in rows if r["status"] == "active"]
    deleted = [r for r in rows if r["status"] != "active"]
    assert len(active) >= 8 and deleted

    def make(name, parent_id):
        cur = conn.execute(
            "INSERT INTO collections (uuid, name, parent_id, kind, created_at) "
            "VALUES (?, ?, ?, 'folder', '2024-01-01T00:00:00Z')",
            (f"uuid-{name}", name, parent_id),
        )
        return cur.lastrowid

    parent = make("parent", None)
    child = make("child", parent)
    grandchild = make("grandchild", child)
    members = {
        parent: [active[0], active[1], active[2], deleted[0]],
        child: [active[2], active[3], active[4]],
        grandchild: [active[5], active[6]],
    }
    for cid, assets in members.items():
        for a in assets:
            conn.execute(
                "INSERT INTO collection_assets (collection_id, asset_id, added_at) VALUES (?, ?, '2024-01-01')",
                (cid, a["id"]),
            )
    conn.commit()

    def expect(cid):
        return {a["uuid"] for a in members[cid] if a["status"] == "active"}

    for cid in (parent, child, grandchild):
        total, got = _fetch_all(AssetFilter(collection_id=cid))
        assert set(got) == expect(cid) and total == len(expect(cid)) == len(got), cid
    # no descendants leak into the ancestor, and the deleted direct member is hidden
    assert not set(_fetch_all(AssetFilter(collection_id=parent))[1]) & {active[3]["uuid"], active[5]["uuid"]}
    assert deleted[0]["uuid"] not in _fetch_all(AssetFilter(collection_id=parent))[1]
    # a shared member shows up in both collections it belongs to
    assert active[2]["uuid"] in _fetch_all(AssetFilter(collection_id=parent))[1]
    assert active[2]["uuid"] in _fetch_all(AssetFilter(collection_id=child))[1]
    # intersection with another condition: collection AND media type
    for cid in (parent, child):
        mt = active[2]["media_type"]
        want = {a["uuid"] for a in members[cid] if a["status"] == "active" and a["media_type"] == mt}
        assert set(_fetch_all(AssetFilter(collection_id=cid, media_type=mt))[1]) == want
