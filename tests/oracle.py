"""Pure-Python reference implementation of the asset filter (not a test module).

``oracle(model, f)`` filters and sorts an in-memory copy of the catalog and
returns the matching uuids. It shares no code with ``keepstack.search``: it
does not call ``build_where`` / ``find_page`` and runs no SQL filter. The only
SQL here is ``load_model``, which copies the raw rows out of the database.

Equivalence with the SQL implementation holds for a vocabulary whose words are
fixed points of the porter stemmer ("ASCII words without stem changes"). The
FTS table uses ``porter unicode61``; stemming is existing behaviour, this
change does not touch it, and the oracle does not model it.

Keyword semantics mirrored from ``keepstack.search._fts_query`` and
``ingest.reindex_fts``:

* terms: every character that is not alphanumeric (``str.isalnum``) or
  whitespace becomes a space, then split on whitespace, then lower-cased
  (FTS5 case-folds both sides);
* every term is a prefix query, and all terms must match (AND);
* a term matches if it is a prefix of any token of the title, description,
  alt_text, filename or the space-joined tag names (the tokens come from the
  same alphanumeric split). ``metadata_text`` / ``custom_text`` are also FTS
  columns but are empty for generated data, so they are not modelled;
* a non-blank ``q`` without any term (e.g. ``"!!!"``) matches nothing.

This module must not import ``keepstack`` at module level (see conftest.py);
filters are duck-typed (any object with the ``AssetFilter`` attributes).
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable


@dataclass(frozen=True)
class Row:
    id: int
    uuid: str
    title: str
    description: str
    alt_text: str
    filename: str
    media_type: str | None
    status: str
    created_at: str
    size: int
    tags: frozenset
    collections: frozenset


def fts_terms(q: str) -> list[str]:
    """Search terms of ``q``: same splitting as ``_fts_query``, lower-cased."""
    cleaned = "".join(c if c.isalnum() or c.isspace() else " " for c in (q or ""))
    return [t.lower() for t in cleaned.split() if t]


def tokens(*texts: str | None) -> list[str]:
    """Lower-cased alphanumeric tokens of the given texts (None counts as empty)."""
    out: list[str] = []
    for text in texts:
        out.extend(fts_terms(text or ""))
    return out


@lru_cache(maxsize=None)
def _row_tokens(r: Row) -> tuple[str, ...]:
    """Tokens of the FTS-indexed fields of ``r`` (cached; rows are immutable)."""
    return tuple(tokens(r.title, r.description, r.alt_text, r.filename, " ".join(sorted(r.tags))))


def load_model(conn) -> list[Row]:
    """Read every asset (any status) with its tags and collection ids."""
    tags: dict[int, set] = {}
    for r in conn.execute(
        "SELECT at.asset_id AS asset_id, t.name AS name "
        "FROM asset_tags at JOIN tags t ON t.id = at.tag_id"
    ):
        tags.setdefault(r["asset_id"], set()).add(r["name"])
    colls: dict[int, set] = {}
    for r in conn.execute("SELECT asset_id, collection_id FROM collection_assets"):
        colls.setdefault(r["asset_id"], set()).add(r["collection_id"])
    return [
        Row(
            id=r["id"], uuid=r["uuid"], title=r["title"] or "",
            description=r["description"] or "", alt_text=r["alt_text"] or "",
            filename=r["filename"] or "", media_type=r["media_type"],
            status=r["status"], created_at=r["created_at"], size=r["size"],
            tags=frozenset(tags.get(r["id"], ())),
            collections=frozenset(colls.get(r["id"], ())),
        )
        for r in conn.execute(
            "SELECT id, uuid, title, description, alt_text, filename, media_type, "
            "status, created_at, size FROM assets ORDER BY id"
        )
    ]


def oracle(model: Iterable[Row], f) -> list[str]:
    """Uuids of the active rows matching ``f``, in ``f.sort`` order.

    Both supported sorts order by ``(created_at, id)``, same direction.
    """
    inc, exc = set(f.include_tags), set(f.exclude_tags)
    terms = fts_terms(f.q)  # same splitting as _fts_query

    def kw(r: Row) -> bool:  # prefix match, AND across terms, any indexed field
        toks = _row_tokens(r)
        return all(any(tok.startswith(t) for tok in toks) for t in terms)

    rows = [
        r for r in model
        if r.status == "active"
        and (not f.q.strip() or (terms and kw(r)))
        and (f.media_type is None or r.media_type == f.media_type)
        and (f.collection_id is None or f.collection_id in r.collections)
        and inc <= r.tags and not (exc & r.tags)
    ]
    keys = {
        "newest": (lambda r: (r.created_at, r.id), True),
        "oldest": (lambda r: (r.created_at, r.id), False),
    }
    key, reverse = keys[f.sort]
    return [r.uuid for r in sorted(rows, key=key, reverse=reverse)]
