"""Property tests for ``keepstack.search.build_where``.

No ``hypothesis`` (no new dependency): random filters come from
``random.Random(seed)``, parametrised over a fixed seed range. A failure
message always carries the seed and the ``AssetFilter`` so it can be replayed:

    AssetFilter-from-seed:  _random_filter(random.Random(<seed>))

``keepstack`` is imported inside functions only, so this module does not
touch ``KEEPSTACK_DATA_DIR`` ordering (see ``tests/test_core.py``).

Sections
--------
1. Shared generators
2. Property 12 - placeholder alignment            (Validates: Requirements 9.3)
3. Property 11 - parameter safety                 (reserved for task 4.5)
"""
from __future__ import annotations

import random
import re

import pytest

# ---------------------------------------------------------------------------
# 1. Shared generators
# ---------------------------------------------------------------------------

SEEDS = list(range(300))          # >= 200 random filter combinations

SORT_KEYS = ("newest", "oldest", "name", "largest")

# Keyword pool: empty, whitespace, single term, multi term, punctuation-only
# (no terms), special characters mixed with terms, CJK.
Q_POOL = (
    "", "   ", "\t\n",
    "harbor", "harbor campaign", "  approved   harbor  ", "港口 宣传片",
    "!!!", '"', "'", "*", "%", "\\", ":", "-", "NEAR(", "AND", "OR", "😀",
    "harbor*", 'say "hi"', "a/b", "x|y", "100%", "it's",
)

# A small pool so that include and exclude collide regularly.
TAG_POOL = ("taga", "tagb", "tagc", "tagd", "tage", "港口", "a/b", "x|y", "a,b")

COLLECTION_POOL = (None, 0, 7, 1, 42, 999_999)   # None / zero / positive / non-existent
MEDIA_POOL = (None, "image", "document")


def _random_filter(rng: random.Random):
    from keepstack.search import AssetFilter, normalize_tags

    inc = normalize_tags(rng.sample(TAG_POOL, rng.randint(0, 3)))
    exc = normalize_tags(rng.sample(TAG_POOL, rng.randint(0, 3)))
    return AssetFilter(
        q=rng.choice(Q_POOL),
        collection_id=rng.choice(COLLECTION_POOL),
        include_tags=inc,
        exclude_tags=exc,
        media_type=rng.choice(MEDIA_POOL),
        sort=rng.choice(SORT_KEYS),
    )


def _ctx(seed, f) -> str:
    return f"seed={seed} filter={f!r}"


# ---------------------------------------------------------------------------
# 2. Property 12: placeholder alignment
# ---------------------------------------------------------------------------
# For every clause ``build_where`` can emit, ``CLAUSE_STARTS`` holds a constant
# fragment that begins that clause in the SQL text. The where_sql is cut into
# segments at those fragments (ordered by *position in the SQL*), and the
# expected params are rebuilt from the filter independently, one segment at a
# time. So the check does not assume any particular clause order: it asserts
# that the k-th ``?`` in the text is bound to the k-th param.

_STATUS = "a.status = ?"
_FTS = "a.id IN (SELECT rowid FROM asset_fts"
_MEDIA = "a.media_type = ?"
_COLL = "EXISTS (SELECT 1 FROM collection_assets"
_INC = "a.id IN (SELECT at.asset_id FROM asset_tags"
_EXC = "NOT EXISTS (SELECT 1 FROM asset_tags"

CLAUSE_STARTS = {
    "status": _STATUS, "fts": _FTS, "media": _MEDIA,
    "collection": _COLL, "include": _INC, "exclude": _EXC,
}


def _expected_terms(q: str) -> list[str]:
    """Independent re-derivation of the FTS terms (alphanumeric runs)."""
    return re.findall(r"[^\W_]+", q)


def _expected_clauses(f) -> dict[str, list]:
    """clause name -> params that clause must bind, for filter ``f``."""
    exp: dict[str, list] = {"status": ["active"]}
    if f.q.strip():
        exp["fts"] = [" ".join(f'"{t}"*' for t in _expected_terms(f.q))]
    if f.media_type:
        exp["media"] = [f.media_type]
    if f.collection_id is not None:
        exp["collection"] = [f.collection_id]
    if f.include_tags:
        exp["include"] = [*f.include_tags, len(f.include_tags)]
    if f.exclude_tags:
        exp["exclude"] = [*f.exclude_tags]
    return exp


def _expects_none(f) -> bool:
    if set(f.include_tags) & set(f.exclude_tags):
        return True
    return bool(f.q.strip()) and not _expected_terms(f.q)


def _check_alignment(f, built) -> None:
    """Raise AssertionError unless ``built`` is a well-aligned (sql, params)."""
    where_sql, params = built

    # (a) global count
    assert where_sql.count("?") == len(params), (
        f"placeholder count {where_sql.count('?')} != len(params) {len(params)}\n"
        f"sql={where_sql!r}\nparams={params!r}")

    expected = _expected_clauses(f)

    # (b) each clause appears exactly when the filter asks for it, once
    pos: dict[str, int] = {}
    for name, frag in CLAUSE_STARTS.items():
        n = where_sql.count(frag)
        assert n == (1 if name in expected else 0), (
            f"clause {name!r} appears {n}x, expected {1 if name in expected else 0}x\n"
            f"sql={where_sql!r}")
        if n:
            pos[name] = where_sql.index(frag)

    # (c) cut the SQL into segments in textual order; segment k owns its `?`s
    order = sorted(pos, key=pos.__getitem__)
    bounds = [pos[n] for n in order] + [len(where_sql)]
    expected_seq: list = []
    for i, name in enumerate(order):
        segment = where_sql[bounds[i]:bounds[i + 1]]
        want = expected[name]
        assert segment.count("?") == len(want), (
            f"clause {name!r} has {segment.count('?')} placeholders, "
            f"expects {len(want)} params {want!r}\nsegment={segment!r}")
        expected_seq.extend(want)

    # (d) params, walked in placeholder order, equal the independent expectation
    assert list(params) == expected_seq, (
        f"params out of order / wrong\nclause order in sql: {order}\n"
        f"expected={expected_seq!r}\nactual  ={list(params)!r}\nsql={where_sql!r}")

    # (e) inline rendering: replacing each `?` by repr(param) in order must give
    #     the IN-lists / tail comparisons in the right place.
    it = iter(params)
    rendered = re.sub(r"\?", lambda _m: repr(next(it)), where_sql)
    assert "?" not in rendered
    if f.include_tags:
        want = "WHERE t.name IN (" + ",".join(repr(t) for t in f.include_tags) + ") "
        assert want in rendered, f"include IN-list misplaced\nrendered={rendered!r}"
        assert rendered.count(f"HAVING COUNT(DISTINCT t.name) = {len(f.include_tags)}") == 1, (
            f"include HAVING count misplaced\nrendered={rendered!r}")
    if f.exclude_tags:
        want = ("WHERE at.asset_id = a.id AND t.name IN ("
                + ",".join(repr(t) for t in f.exclude_tags) + ")")
        assert want in rendered, f"exclude IN-list misplaced\nrendered={rendered!r}"
    if f.collection_id is not None:
        assert f"ca.collection_id = {f.collection_id!r}" in rendered, rendered
    if f.media_type:
        assert f"a.media_type = {f.media_type!r}" in rendered, rendered


@pytest.mark.parametrize("seed", SEEDS)
def test_property12_random_filters_align_placeholders(seed):
    """Property 12 (random): ``?`` count == len(params), and params follow the
    textual order of the placeholders. ``None`` only for provably-empty filters.

    **Validates: Requirements 9.3**
    """
    from keepstack.search import build_where

    f = _random_filter(random.Random(seed))
    try:
        built = build_where(f)
    except Exception as e:  # noqa: BLE001 - Req 9.5: must never raise
        pytest.fail(f"build_where raised {e!r}; {_ctx(seed, f)}")

    if _expects_none(f):
        assert built is None, f"expected None; {_ctx(seed, f)}"
        return
    assert built is not None, f"unexpected None; {_ctx(seed, f)}"
    try:
        _check_alignment(f, built)
    except AssertionError as e:
        raise AssertionError(f"{e}\n--- {_ctx(seed, f)}") from None


def test_property12_generator_covers_the_input_space():
    """Guard: the 300 seeds really exercise every dimension in the task brief."""
    from keepstack.search import build_where

    filters = [_random_filter(random.Random(s)) for s in SEEDS]
    assert len(filters) >= 200
    assert any(f.q == "" for f in filters)
    assert any(f.q.strip() and len(_expected_terms(f.q)) == 1 for f in filters)
    assert any(len(_expected_terms(f.q)) >= 2 for f in filters)
    assert any(f.q.strip() and not _expected_terms(f.q) for f in filters)      # special chars
    assert {len(f.include_tags) for f in filters} == {0, 1, 2, 3}
    assert {len(f.exclude_tags) for f in filters} == {0, 1, 2, 3}
    assert {f.collection_id for f in filters} == set(COLLECTION_POOL)
    assert {f.media_type for f in filters} == set(MEDIA_POOL)
    assert {f.sort for f in filters} == set(SORT_KEYS)
    results = [build_where(f) for f in filters]
    assert any(r is None for r in results) and any(r is not None for r in results)


def test_property12_sentinel_values_follow_sql_order():
    """All clauses at once, with recognisable sentinels: each sentinel must sit
    at the same rank among the params as its placeholder does in the SQL.

    **Validates: Requirements 9.3**
    """
    from keepstack.search import AssetFilter, build_where

    f = AssetFilter(
        q="harbor", collection_id=7,
        include_tags=("taga", "tagb"), exclude_tags=("tagx", "tagy", "tagz"),
        media_type="image", sort="oldest",
    )
    where_sql, params = build_where(f)
    _check_alignment(f, (where_sql, params))

    # Rank of each clause's first placeholder in the text, and of the sentinel
    # in the params: both orderings must agree.
    sentinels = {
        _STATUS: "active", _FTS: '"harbor"*', _MEDIA: "image",
        _COLL: 7, _INC: "taga", _EXC: "tagx",
    }
    by_sql = sorted(sentinels, key=where_sql.index)
    by_param = sorted(sentinels, key=lambda frag: params.index(sentinels[frag]))
    assert by_sql == by_param, f"sql order {by_sql} != param order {by_param}\n{where_sql}\n{params}"
    assert len(params) == where_sql.count("?") == 1 + 1 + 1 + 1 + (2 + 1) + 3


def test_property12_checker_detects_misaligned_params():
    """The checker itself must catch D1-style drift (params swapped / dropped /
    appended to the wrong clause), otherwise Property 12 proves nothing."""
    from keepstack.search import AssetFilter, build_where

    f = AssetFilter(q="harbor", collection_id=7, include_tags=("taga",),
                    media_type="image")
    sql, params = build_where(f)
    _check_alignment(f, (sql, params))                     # baseline passes

    bad_variants = {
        "swapped": [*params[:2][::-1], *params[2:]],
        "dropped": params[:-1],
        "extra": [*params, "x"],
        "rotated": [*params[1:], params[0]],
    }
    for label, bad in bad_variants.items():
        with pytest.raises(AssertionError):
            _check_alignment(f, (sql, bad))
        # label is only for readable failures
        assert label in bad_variants

    # SQL-side drift: media clause moved to the end while params stay put.
    media_clause = "a.media_type = ?"
    reordered = sql.replace(" AND " + media_clause, "", 1) + " AND " + media_clause
    with pytest.raises(AssertionError):
        _check_alignment(f, (reordered, params))


@pytest.mark.parametrize("sort", SORT_KEYS)
def test_property12_sort_does_not_affect_where(sort):
    """``sort`` never changes the WHERE text or params (ORDER BY is separate)."""
    from keepstack.search import AssetFilter, build_where

    base = AssetFilter(q="harbor", include_tags=("taga",), exclude_tags=("tagb",),
                       collection_id=0, media_type="document", sort="newest")
    other = AssetFilter(q="harbor", include_tags=("taga",), exclude_tags=("tagb",),
                        collection_id=0, media_type="document", sort=sort)
    assert build_where(base) == build_where(other)


# --- None-returning scenarios ------------------------------------------------

@pytest.mark.parametrize("inc, exc", [
    (("taga",), ("taga",)),
    (("taga", "tagb"), ("tagb", "tagc")),
    (("taga", "tagb", "tagc"), ("tagc",)),
    (("港口",), ("港口", "x|y")),
])
def test_build_where_returns_none_when_include_intersects_exclude(inc, exc):
    from keepstack.search import AssetFilter, build_where

    for q in ("", "harbor"):
        f = AssetFilter(q=q, include_tags=inc, exclude_tags=exc, collection_id=3,
                        media_type="image")
        assert build_where(f) is None, _ctx("-", f)


@pytest.mark.parametrize("q", ["!!!", '"', "'", "*", "%", "\\", ":", "-", "(", "😀", " ! ? ", "_"])
def test_build_where_returns_none_when_keyword_has_no_terms(q):
    from keepstack.search import AssetFilter, build_where

    f = AssetFilter(q=q)
    assert q.strip(), "case must be non-blank"
    assert build_where(f) is None, _ctx("-", f)
    # still None when combined with other filters
    f2 = AssetFilter(q=q, include_tags=("taga",), media_type="image", collection_id=1)
    assert build_where(f2) is None, _ctx("-", f2)


@pytest.mark.parametrize("q", ["", " ", "\t\n  "])
def test_build_where_blank_keyword_is_not_a_keyword_filter(q):
    """Blank q = no keyword filter (not None, no FTS clause)."""
    from keepstack.search import AssetFilter, build_where

    built = build_where(AssetFilter(q=q))
    assert built is not None
    sql, params = built
    assert "asset_fts" not in sql
    assert params == ["active"] and sql.count("?") == 1


# ---------------------------------------------------------------------------
# 3. Property 11: parameter safety
# ---------------------------------------------------------------------------
# For any user text (keyword, tag names, media type) ``build_where`` must not
# raise (Req 9.5) and its ``where_sql`` may contain only constant SQL and ``?``
# (Req 2.4, 9.2). Two independent checks:
#   (a) *skeleton equality*: the SQL depends only on the filter's shape. Swapping
#       every user value for a harmless placeholder value of the same shape must
#       give byte-identical SQL;
#   (b) *no fragments*: no fragment (>= 3 chars) of any user input appears in
#       the SQL, unless that fragment is already part of the constant skeleton
#       (e.g. the keyword ``AND``), which (a) covers.
# Random text comes from ``random.Random(seed)``; failures print seed + input.

import string

SPECIAL_KEYWORDS = (
    "!!!", '"', "'", "*", "%", "\\", "NEAR(", "AND", "OR", ":", "-",
    "😀", "😀 港口 😀", "   ", " \t\r\n ",
    "x'; DROP TABLE assets; --", "harbor; DROP TABLE assets;",
    '"; DROP TABLE assets; --', "1 OR 1=1; DROP TABLE tags",
    "a\x00b DROP TABLE", "line1\nline2 DROP TABLE", "tab\tsep\tDROP TABLE",
    "NEAR(a b) AND OR NOT", "col:val -excl *pre",
    "Z" * 256, "DROP TABLE " * 23, "é" * 256,
)

_RANDOM_ALPHABET = string.ascii_letters + string.digits + " \t\n\r!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~\x00" + "😀港口é"
_PUNCT = string.punctuation + " \t\n\x00"
_P11_SEEDS = list(range(300))


def _random_text(rng: random.Random, lo: int = 3, hi: int = 256) -> str:
    return "".join(rng.choice(_RANDOM_ALPHABET) for _ in range(rng.randint(lo, hi)))


def _random_user_filter(rng: random.Random):
    """Filter whose q, tag names and media_type are all random text."""
    from keepstack.search import AssetFilter, normalize_tags

    def tags():
        return normalize_tags(_random_text(rng, 1, 24) for _ in range(rng.randint(0, 3)))

    inc, exc = tags(), tags()
    exc = tuple(t for t in exc if t not in inc)         # keep it non-trivially None-free
    return AssetFilter(
        q=_random_text(rng, 0, 256) if rng.random() < 0.85 else "",
        collection_id=rng.choice((None, 0, 1, 42, 2**40)),
        include_tags=inc,
        exclude_tags=exc,
        media_type=_random_text(rng, 1, 24) if rng.random() < 0.6 else None,
        sort=rng.choice(SORT_KEYS),
    )


def _shape_twin(f):
    """Same shape as ``f`` but with only harmless constant values."""
    from keepstack.search import AssetFilter

    return AssetFilter(
        q="x" if f.q.strip() else "",
        collection_id=None if f.collection_id is None else 1,
        include_tags=tuple(f"i{n}" for n in range(len(f.include_tags))),
        exclude_tags=tuple(f"e{n}" for n in range(len(f.exclude_tags))),
        media_type="m" if f.media_type else None,
        sort=f.sort,
    )


def _user_fragments(f) -> list[str]:
    """Every piece of user input that must not leak into the SQL (>= 3 chars)."""
    pieces = [f.q, f.q.strip(), *f.q.split(), *re.findall(r"[^\W_]+", f.q),
              *f.include_tags, *f.exclude_tags, f.media_type or ""]
    for t in (*f.include_tags, *f.exclude_tags, f.media_type or ""):
        pieces.extend(t.split())
    return [p for p in dict.fromkeys(pieces) if len(p) >= 3]


def _assert_parameter_safe(f, built) -> None:
    where_sql, params = built
    skeleton = build_where_for_twin(f)
    assert where_sql == skeleton, (
        f"where_sql depends on user input\nsql     ={where_sql!r}\nskeleton={skeleton!r}")
    for frag in _user_fragments(f):
        if frag in skeleton:        # constant text (e.g. 'AND'); covered by the equality above
            continue
        assert frag not in where_sql, f"user fragment {frag!r} leaked into where_sql={where_sql!r}"
    # the values travel as parameters instead
    assert where_sql.count("?") == len(params)
    if f.media_type:
        assert f.media_type in params
    for t in (*f.include_tags, *f.exclude_tags):
        assert t in params


def build_where_for_twin(f) -> str:
    from keepstack.search import build_where

    twin = build_where(_shape_twin(f))
    assert twin is not None, f"twin of {f!r} unexpectedly None"
    return twin[0]


def _check_p11(seed, f) -> None:
    from keepstack.search import build_where

    try:
        built = build_where(f)
    except Exception as e:  # noqa: BLE001 - Req 9.5
        pytest.fail(f"build_where raised {e!r}; {_ctx(seed, f)}")
    if built is None:               # provably empty (e.g. no FTS terms): no SQL at all
        assert not f.q.strip() or not _expected_terms(f.q) or (
            set(f.include_tags) & set(f.exclude_tags)), f"unexpected None; {_ctx(seed, f)}"
        return
    try:
        _assert_parameter_safe(f, built)
    except AssertionError as e:
        raise AssertionError(f"{e}\n--- {_ctx(seed, f)}") from None


@pytest.mark.parametrize("q", SPECIAL_KEYWORDS, ids=lambda q: repr(q)[:40])
def test_property11_special_keywords_stay_out_of_sql(q):
    """**Validates: Requirements 2.4, 9.2, 9.5**"""
    from keepstack.search import AssetFilter

    _check_p11("special", AssetFilter(q=q))
    _check_p11("special+filters", AssetFilter(
        q=q, include_tags=("taga",), exclude_tags=("tagb",), media_type="image",
        collection_id=3))


@pytest.mark.parametrize("seed", _P11_SEEDS)
def test_property11_random_text_stays_out_of_sql(seed):
    """Random keyword / tag / media_type text: no raise, no user text in SQL.

    **Validates: Requirements 2.4, 9.2, 9.5**
    """
    f = _random_user_filter(random.Random(seed))
    _check_p11(seed, f)


def test_property11_generator_covers_the_input_space():
    """Guard: random cases include non-None results with leaking-prone input."""
    from keepstack.search import build_where

    fs = [_random_user_filter(random.Random(s)) for s in _P11_SEEDS]
    built = [build_where(f) for f in fs]
    live = [(f, b) for f, b in zip(fs, built) if b is not None]
    assert len(live) >= 150
    assert any(f.q.strip() and len(f.q) > 100 for f, _ in live)
    assert any(f.media_type and any(c in _PUNCT for c in f.media_type) for f, _ in live)
    assert any(len(f.include_tags) >= 2 for f, _ in live)
    assert sum(1 for f, _ in live if _user_fragments(f)) >= 150


def test_property11_checker_detects_inlined_user_text():
    """The checker must fail if user text is concatenated into the SQL."""
    from keepstack.search import AssetFilter, build_where

    f = AssetFilter(q="harbor", media_type="image'; DROP TABLE assets; --")
    sql, params = build_where(f)
    _assert_parameter_safe(f, (sql, params))                        # baseline passes
    leaked = sql.replace("a.media_type = ?", f"a.media_type = '{f.media_type}'")
    with pytest.raises(AssertionError):
        _assert_parameter_safe(f, (leaked, params))


def test_property11_special_keywords_run_against_real_sqlite(scenario):
    """End to end: special / random input goes through ``find_page`` on a real
    database. No exception, ``total`` is a non-negative int, tables survive.

    **Validates: Requirements 2.4, 9.2, 9.5**
    """
    from keepstack.db import get_conn
    from keepstack.search import AssetFilter, find_page

    conn = get_conn()
    assets_before = conn.execute("SELECT COUNT(*) AS c FROM assets").fetchone()["c"]
    assert assets_before == 50
    tables_before = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"assets", "tags", "asset_tags", "collections", "collection_assets"} <= tables_before

    cases = [("special", AssetFilter(q=q)) for q in SPECIAL_KEYWORDS]
    cases += [("special+tag/media", AssetFilter(
        q=q, include_tags=(q.strip().lower(),) if q.strip() else (),
        media_type=q if q.strip() else None)) for q in SPECIAL_KEYWORDS]
    cases += [(seed, _random_user_filter(random.Random(seed))) for seed in range(60)]
    cases += [(seed, _random_filter(random.Random(seed))) for seed in range(60)]

    for seed, f in cases:
        try:
            total, items = find_page(f, 10, 0)
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"find_page raised {e!r}; {_ctx(seed, f)}")
        assert isinstance(total, int) and not isinstance(total, bool) and total >= 0, (
            f"bad total {total!r}; {_ctx(seed, f)}")
        assert len(items) <= 10, _ctx(seed, f)

    assert conn.execute("SELECT COUNT(*) AS c FROM assets").fetchone()["c"] == 50
    tables_after = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables_after == tables_before
