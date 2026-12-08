"""Search and discovery.

Three complementary modes over one catalog:

  * keyword  - FTS5 full-text across title, description, tags, metadata
  * filter   - faceted structured filters (media type, tag, status, dates)
  * semantic - embedding cosine ranking ("natural language" / more-like-this)

Facet counts are returned alongside results so the UI can render a live,
drill-down sidebar.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from . import ai
from .db import get_conn

ACTIVE = "active"
MAX_TAGS = 20          # per tag-condition cap; bounds the number of SQL variables
MAX_Q_LEN = 256

# Every key ends with a.id (same direction) so that ordering is a total order
# and paging is stable across requests.
SORTS = {
    "newest": "a.created_at DESC, a.id DESC",
    "oldest": "a.created_at ASC, a.id ASC",
    "name": "a.title ASC, a.id ASC",
    "largest": "a.size DESC, a.id DESC",
}


def _fts_query(q: str) -> str:
    """Turn user text into a safe FTS5 prefix query."""
    terms = [t for t in "".join(c if c.isalnum() or c.isspace() else " " for c in q).split() if t]
    return " ".join(f'"{t}"*' for t in terms)


def normalize_tags(raw: Iterable[str]) -> tuple[str, ...]:
    """strip + lower, drop empties, de-duplicate, sort (deterministic).

    Matches the normalisation applied when tags are written (add_tag / ingest).
    """
    return tuple(sorted({n for n in ((t or "").strip().lower() for t in raw) if n}))


@dataclass(frozen=True)
class AssetFilter:
    q: str = ""
    collection_id: Optional[int] = None
    include_tags: tuple[str, ...] = ()
    exclude_tags: tuple[str, ...] = ()
    media_type: Optional[str] = None
    sort: str = "newest"


def build_where(f: AssetFilter) -> Optional[tuple[str, list]]:
    """Return ``(where_sql, params)`` for ``FROM assets a WHERE ...``.

    Returns ``None`` when the filter provably matches nothing. Uses no JOINs
    (sub-queries only) so each asset row matches at most once. Placeholders
    and params are appended together in each branch, so they cannot drift.
    """
    # Same tag both required and excluded -> always empty.
    if set(f.include_tags) & set(f.exclude_tags):
        return None

    clauses: list[str] = ["a.status = ?"]
    params: list = [ACTIVE]

    if f.q.strip():
        match = _fts_query(f.q)
        if not match:                       # e.g. "!!!": no terms to match
            return None
        clauses.append("a.id IN (SELECT rowid FROM asset_fts WHERE asset_fts MATCH ?)")
        params.append(match)

    if f.media_type:
        clauses.append("a.media_type = ?")
        params.append(f.media_type)

    if f.collection_id is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM collection_assets ca "
            "WHERE ca.asset_id = a.id AND ca.collection_id = ?)")
        params.append(f.collection_id)

    if f.include_tags:
        marks = ",".join("?" * len(f.include_tags))
        clauses.append(
            "a.id IN (SELECT at.asset_id FROM asset_tags at "
            "JOIN tags t ON t.id = at.tag_id "
            f"WHERE t.name IN ({marks}) "
            "GROUP BY at.asset_id HAVING COUNT(DISTINCT t.name) = ?)")
        params.extend(f.include_tags)
        params.append(len(f.include_tags))

    if f.exclude_tags:
        marks = ",".join("?" * len(f.exclude_tags))
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM asset_tags at "
            "JOIN tags t ON t.id = at.tag_id "
            f"WHERE at.asset_id = a.id AND t.name IN ({marks}))")
        params.extend(f.exclude_tags)

    return " AND ".join(clauses), params


def find_page(f: AssetFilter, limit: int, offset: int) -> tuple[int, list[dict]]:
    """Return ``(total, items)`` for one page of the filtered, sorted result.

    ``total`` is independent of ``limit`` / ``offset``. When ``offset >= total``
    the page query is skipped, so ``offset`` is never bound to SQLite: Python's
    ``sqlite3`` raises ``OverflowError`` for integers >= 2**63 (D12).
    """
    built = build_where(f)
    if built is None:
        return 0, []
    where, params = built
    conn = get_conn()
    total = conn.execute(
        f"SELECT COUNT(*) AS c FROM assets a WHERE {where}", params
    ).fetchone()["c"]
    if offset >= total:
        return total, []
    rows = conn.execute(
        f"SELECT a.* FROM assets a WHERE {where} ORDER BY {SORTS[f.sort]} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return total, [_card(dict(r)) for r in rows]


# Tags are fetched in the same statement (correlated sub-query) to avoid N+1.
# char(31) (unit separator) cannot appear in a normalised tag name.
_TAGS_SQL = (
    "(SELECT group_concat(t.name, char(31)) FROM asset_tags at "
    "JOIN tags t ON t.id = at.tag_id WHERE at.asset_id = a.id)"
)
_EXPORT_TEXT_COLS = ("uuid", "title", "description", "filename", "media_type", "created_at")


def export_rows(f: AssetFilter) -> list[dict]:
    """Return every row matching ``f`` (no paging) for CSV export.

    Uses the same ``build_where`` and ``ORDER BY`` as :func:`find_page`, so the
    ``uuid`` sequence equals walking all pages. NULL text columns become ``""``;
    ``tags`` is a sorted ``list[str]``.
    """
    built = build_where(f)
    if built is None:
        return []
    where, params = built
    cur = get_conn().execute(
        "SELECT a.uuid, a.title, a.description, a.filename, a.media_type, a.created_at, "
        f"{_TAGS_SQL} AS tag_names FROM assets a WHERE {where} ORDER BY {SORTS[f.sort]}",
        params,
    )
    out: list[dict] = []
    for r in cur:
        names = sorted(r["tag_names"].split("\x1f")) if r["tag_names"] else []
        row = {k: (r[k] or "") for k in _EXPORT_TEXT_COLS}
        row["tags"] = names
        out.append(row)
    return out


def search(
    *,
    q: str = "",
    media_type: Optional[str] = None,
    tag: Optional[str] = None,
    collection_id: Optional[int] = None,
    include_tags: Iterable[str] = (),
    exclude_tags: Iterable[str] = (),
    status: str = ACTIVE,
    sort: str = "newest",
    mode: str = "keyword",
    limit: int = 60,
    offset: int = 0,
) -> dict:
    # Semantic mode ranks the candidate pool by embedding similarity.
    if mode == "semantic" and q.strip():
        return _semantic_search(q, media_type, status, limit, offset)

    # Keyword / filter mode always returns active assets only (D5); ``status``
    # applies to the semantic branch alone.
    include = normalize_tags([*include_tags, tag] if tag else include_tags)
    f = AssetFilter(
        q=q,
        collection_id=collection_id,
        include_tags=include,
        exclude_tags=normalize_tags(exclude_tags),
        media_type=media_type,
        sort=sort if sort in SORTS else "newest",
    )
    total, items = find_page(f, limit, offset)
    return {
        "total": total,
        "items": items,
        "facets": _facets(ACTIVE),
        "mode": mode,
        "limit": limit,
        "offset": offset,
    }


def _semantic_search(q, media_type, status, limit, offset) -> dict:
    conn = get_conn()
    qvec = ai.embed(q)
    where = ["status = ?", "embedding IS NOT NULL"]
    params: list = [status]
    if media_type:
        where.append("media_type = ?")
        params.append(media_type)
    rows = conn.execute(
        f"SELECT * FROM assets WHERE {' AND '.join(where)}", params
    ).fetchall()
    scored = []
    for r in rows:
        score = ai.cosine(qvec, ai.unpack_embedding(r["embedding"]))
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    page = scored[offset:offset + limit]
    items = []
    for score, r in page:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        items.append(card)
    return {
        "total": len(scored),
        "items": items,
        "facets": _facets(status),
        "mode": "semantic",
        "limit": limit,
        "offset": offset,
    }


def more_like(asset_id: int, limit: int = 12) -> list[dict]:
    conn = get_conn()
    base = conn.execute("SELECT embedding FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if not base or not base["embedding"]:
        return []
    bvec = ai.unpack_embedding(base["embedding"])
    rows = conn.execute(
        "SELECT * FROM assets WHERE id != ? AND status = 'active' AND embedding IS NOT NULL",
        (asset_id,),
    ).fetchall()
    scored = [(ai.cosine(bvec, ai.unpack_embedding(r["embedding"])), r) for r in rows]
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for score, r in scored[:limit]:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        out.append(card)
    return out


def _facets(status: str) -> dict:
    conn = get_conn()
    media = conn.execute(
        "SELECT media_type, COUNT(*) c FROM assets WHERE status = ? GROUP BY media_type ORDER BY c DESC",
        (status,),
    ).fetchall()
    tags = conn.execute(
        """SELECT t.name, COUNT(*) c FROM tags t
           JOIN asset_tags at ON at.tag_id = t.id
           JOIN assets a ON a.id = at.asset_id AND a.status = ?
           GROUP BY t.name ORDER BY c DESC LIMIT 25""",
        (status,),
    ).fetchall()
    return {
        "media_types": [{"value": r["media_type"], "count": r["c"]} for r in media],
        "tags": [{"value": r["name"], "count": r["c"]} for r in tags],
    }


def _card(a: dict) -> dict:
    """Compact asset representation for grid/list views."""
    return {
        "id": a["id"],
        "uuid": a["uuid"],
        "title": a["title"],
        "filename": a["filename"],
        "media_type": a["media_type"],
        "mime_type": a["mime_type"],
        "ext": a["ext"],
        "size": a["size"],
        "width": a["width"],
        "height": a["height"],
        "alt_text": a["alt_text"],
        "status": a["status"],
        "created_at": a["created_at"],
    }
