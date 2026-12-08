"""Deterministic test / demo data for the filter-sort-export work.

``build_scenario`` writes a small, fully specified catalog (50 assets, 48
active) whose filter results are known by construction. Nothing here calls
``now()``: every ``created_at`` is ``BASE_TS`` plus a fixed number of seconds,
and every uuid comes from ``random.Random(seed)``, so two runs with the same
seed produce identical rows.

Asset rows are inserted directly (not through ``ingest.ingest_stream``, which
would add an extra active asset) and then indexed with ``ingest.reindex_fts``.
"""
from __future__ import annotations

import io
import random
import uuid as uuidlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, Union

from PIL import Image

from . import ingest, storage, thumbnails

BASE_TS = "2026-01-01T00:00:00+00:00"
DEFAULT_SEED = 42

TAG_APPROVED = "approved"   # A
TAG_CAMPAIGN = "campaign"   # P
TAG_INTERNAL = "internal"   # I
_CELL_TAGS = (TAG_APPROVED, TAG_CAMPAIGN, TAG_INTERNAL)

COLLECTION_CAMPAIGN = "Campaign 2026"  # C1
COLLECTION_ARCHIVE = "Archive"         # C2

_OTHER_OFFSET = 10000  # seconds after BASE_TS for every non-answer asset
_OTHER_STEP = 7        # seconds per insertion index k
_SIZE_BASE, _SIZE_STEP = 1000, 37

_PLACEHOLDER_SHA = "0" * 64
_PLACEHOLDER_KEY = "placeholder"

_MIME = {"image": "image/jpeg", "document": "application/pdf"}
_EXT = {"image": "jpg", "document": "pdf"}

# Answer set: (label, media_type, seconds after BASE_TS), in insertion order.
_ANSWERS = (
    ("ans_old", "document", 1000),
    ("ans_tie_1", "image", 3000),
    ("ans_tie_2", "image", 3000),
    ("ans_tie_3", "document", 3000),
    ("ans_new", "image", 5000),
)

# CSV edge-case rows C1..C8: (title, description).
_CSV_CASES = (
    ("港口 宣传片，终稿", "csv edge case"),
    ("Pier, east side", "csv edge case"),
    ('He said "hi"', "csv edge case"),
    ("Dock log", "line1\nline2\r\nline3"),
    ("=SUM(1+1)", "csv edge case"),
    ("-1+2", "csv edge case"),
    ("+cmd", "csv edge case"),
    ("@sum", "csv edge case"),
)


# Bulk (noise) generator ------------------------------------------------------
#
# Isolation from the scenario counts: FTS uses ``porter unicode61`` with prefix
# queries (``"term"*``), so a bulk word must not stem into, or start with, any
# term the scenario queries use (harbor, tidewater, quay, approved, campaign,
# internal, archive, ...). The vocabulary below is chemical elements that are
# fixed points of the porter stemmer, share no prefix with each other, and
# share none with the scenario terms. Bulk tags carry the ``bulk-`` prefix and
# bulk rows live in their own ``Bulk Pool N`` collections, so the scenario
# tag / collection counts (C1 20, C2 19, none 9, q=harbor 23, ...) are
# unchanged when ``build_bulk`` runs on the same database.
_BULK_WORDS = (
    "argon", "boron", "carbon", "cobalt", "helium", "iridium", "krypton", "lithium",
    "neon", "nickel", "osmium", "radon", "sodium", "tungsten", "xenon", "zircon",
)
_BULK_TAGS = tuple("bulk-t%02d" % i for i in range(12))
_BULK_COLLECTIONS = tuple("Bulk Pool %d" % i for i in range(1, 5))
_BULK_TS_OFFSET = 20000   # seconds after BASE_TS; above every scenario timestamp
_BULK_TS_STEP = 600
_BULK_DELETED_PERCENT = 5


@dataclass(frozen=True)
class ScenarioIndex:
    """Named handles into the scenario so tests assert on them directly.

    Set-valued fields are ``frozenset``; ordered fields are tuples.
    ``h_cells`` / ``n_cells`` map ``("C1" | "C2", frozenset(tag names))`` to the
    uuids in that grid cell (the ``({approved, campaign}, "C1")`` H cell holds
    the five answer rows).
    """

    base_ts: str
    seed: int
    with_images: bool
    # Answer set (Business_Scenario matches)
    answer_uuids: frozenset
    answer_newest_order: tuple
    answer_oldest_order: tuple
    tie_group_uuids: frozenset
    ans_old: str
    ans_tie_1: str
    ans_tie_2: str
    ans_tie_3: str
    ans_new: str
    # Deleted rows (group X)
    deleted_uuids: frozenset
    # Groups, in insertion order
    group_h: tuple
    group_n: tuple
    group_k: tuple
    group_x: tuple
    group_t: tuple
    group_c: tuple
    h_cells: dict
    n_cells: dict
    all_uuids: tuple
    # Collections
    campaign_id: int
    archive_id: int
    campaign_uuid: str
    archive_uuid: str
    # Shared files (None / placeholders when with_images=False)
    sha256: str
    storage_key: str
    thumb_key: Optional[str]


def _parse_base(base_ts: Union[str, datetime]) -> datetime:
    return base_ts if isinstance(base_ts, datetime) else datetime.fromisoformat(base_ts)


def _placeholder_files() -> tuple[str, str, str, int]:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (90, 130, 240)).save(buf, format="JPEG")
    sha, key, size = storage.store_bytes(buf.getvalue(), "jpg")
    thumb_key = thumbnails.ensure_thumbnail(sha, key, "image", "jpg")
    return sha, key, thumb_key, size


def _specs() -> list[dict]:
    """Return the 50 row specs in insertion order (without uuid / k / times).

    Keys: group, label, title, description, media_type, tags, collection
    ("C1" / "C2" / None), status, filename, offset (answer rows only),
    cell (H / N grid cells only).
    """
    specs: list[dict] = []

    def cells():
        for coll in ("C1", "C2"):
            for mask in range(8):
                tags = tuple(t for bit, t in enumerate(_CELL_TAGS) if mask >> bit & 1)
                yield coll, tags

    # H: harbor x tag subset x collection; the ({A,P}, C1) cell holds the answers.
    for coll, tags in cells():
        if coll == "C1" and tags == (TAG_APPROVED, TAG_CAMPAIGN):
            for label, media_type, offset in _ANSWERS:
                specs.append(dict(
                    group="H", label=label, title="Harbor answer " + label[4:].replace("_", " "),
                    description="Waterfront scene", media_type=media_type, tags=tags,
                    collection=coll, offset=offset, cell=(coll, frozenset(tags)),
                ))
        else:
            specs.append(dict(
                group="H", label="h", title="Harbor view", description="Waterfront scene",
                media_type="image", tags=tags, collection=coll, cell=(coll, frozenset(tags)),
            ))

    # N: same grid, keyword replaced by "tidewater".
    for coll, tags in cells():
        specs.append(dict(
            group="N", label="n", title="Tidewater view", description="Estuary scene",
            media_type="image", tags=tags, collection=coll, cell=(coll, frozenset(tags)),
        ))

    # K: keyword only in description / filename / tag; in C2, never in C1.
    ap = (TAG_APPROVED, TAG_CAMPAIGN)
    specs.append(dict(
        group="K", label="k1", title="Quay note", description="Photographed from the harbor wall",
        media_type="image", tags=ap, collection="C2", filename="k1.jpg"))
    specs.append(dict(
        group="K", label="k2", title="Quay scan", description="Scanned print",
        media_type="image", tags=ap, collection="C2", filename="harbor_scan.jpg"))
    specs.append(dict(
        group="K", label="k3", title="Quay tagged", description="Tag only",
        media_type="image", tags=ap + ("harbor",), collection="C2", filename="k3.jpg"))

    # X: deleted, otherwise matching the answer set (harbor, {A,P}, C1).
    for media_type in ("image", "document"):
        specs.append(dict(
            group="X", label="x_" + media_type, title="Harbor removed " + media_type,
            description="Waterfront scene", media_type=media_type, tags=ap,
            collection="C1", status="deleted"))

    # T: tag edge cases, stored (already normalised) forms.
    specs.append(dict(
        group="T", label="t", title="tag edge cases", description="Odd tag characters",
        media_type="image", tags=("a/b", "x|y", "a,b", "港口"), collection=None,
        filename="t.jpg"))

    # C: CSV edge-case fields; no collection, no tags, no keyword.
    for i, (title, description) in enumerate(_CSV_CASES, start=1):
        specs.append(dict(
            group="C", label="c%d" % i, title=title, description=description,
            media_type="image", tags=(), collection=None, filename="c%d.jpg" % i))
    return specs


def build_scenario(
    conn,
    *,
    base_ts: Union[str, datetime] = BASE_TS,
    with_images: bool = True,
    seed: int = DEFAULT_SEED,
) -> ScenarioIndex:
    """Insert the deterministic 50-asset scenario and return its index.

    ``conn`` should be the connection returned by ``db.get_conn()``: FTS rows
    are written by ``ingest.reindex_fts`` which uses that connection. The
    schema must already exist (``db.init_db()``). ``seed`` is an optional
    extension of the documented signature; it only drives the uuids.
    """
    base = _parse_base(base_ts)
    base_iso = base.isoformat()
    rng = random.Random(seed)

    def new_uuid() -> str:
        return str(uuidlib.UUID(int=rng.getrandbits(128), version=4))

    def ts(seconds: int) -> str:
        return (base + timedelta(seconds=seconds)).isoformat()

    if with_images:
        sha, key, thumb_key, _ = _placeholder_files()
    else:
        sha, key, thumb_key = _PLACEHOLDER_SHA, _PLACEHOLDER_KEY, None

    # Collections (uuids drawn first, so they are stable regardless of row specs).
    coll_ids: dict[str, int] = {}
    coll_uuids: dict[str, str] = {}
    for short, name in (("C1", COLLECTION_CAMPAIGN), ("C2", COLLECTION_ARCHIVE)):
        coll_uuids[short] = new_uuid()
        cur = conn.execute(
            "INSERT INTO collections (uuid, name, description, kind, created_at) "
            "VALUES (?, ?, ?, 'folder', ?)",
            (coll_uuids[short], name, None, base_iso),
        )
        coll_ids[short] = cur.lastrowid
    conn.commit()

    tag_ids: dict[str, int] = {}

    def tag_id(name: str) -> int:
        if name not in tag_ids:
            conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
            tag_ids[name] = conn.execute(
                "SELECT id FROM tags WHERE name = ?", (name,)
            ).fetchone()["id"]
        return tag_ids[name]

    uuids_by_group: dict[str, list[str]] = {g: [] for g in "HNKXTC"}
    by_label: dict[str, str] = {}
    cells: dict[str, dict] = {"H": {}, "N": {}}
    all_uuids: list[str] = []
    deleted: list[str] = []

    for k, spec in enumerate(_specs()):
        asset_uuid = new_uuid()
        media_type = spec["media_type"]
        ext = _EXT[media_type]
        filename = spec.get("filename") or "%s%02d.%s" % (spec["group"].lower(), k, ext)
        created = ts(spec["offset"] if "offset" in spec else _OTHER_OFFSET + _OTHER_STEP * k)
        status = spec.get("status", "active")
        is_image = media_type == "image"
        cur = conn.execute(
            """INSERT INTO assets
               (uuid, sha256, filename, original_filename, mime_type, media_type, ext,
                size, width, height, title, description, status, storage_key, thumb_key,
                created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                asset_uuid, sha, filename, filename, _MIME[media_type], media_type, ext,
                _SIZE_BASE + _SIZE_STEP * k,
                16 if is_image and with_images else None,
                16 if is_image and with_images else None,
                spec["title"], spec["description"], status, key, thumb_key,
                created, created,
            ),
        )
        asset_id = cur.lastrowid
        for name in spec["tags"]:
            conn.execute(
                "INSERT OR IGNORE INTO asset_tags (asset_id, tag_id, source) VALUES (?, ?, 'manual')",
                (asset_id, tag_id(name)),
            )
        if spec["collection"]:
            conn.execute(
                "INSERT INTO collection_assets (collection_id, asset_id, added_at) VALUES (?, ?, ?)",
                (coll_ids[spec["collection"]], asset_id, created),
            )
        conn.commit()
        ingest.reindex_fts(asset_id)

        all_uuids.append(asset_uuid)
        uuids_by_group[spec["group"]].append(asset_uuid)
        if spec["group"] == "H" and spec["label"].startswith("ans_"):
            by_label[spec["label"]] = asset_uuid
        if status == "deleted":
            deleted.append(asset_uuid)
        if "cell" in spec:
            cells[spec["group"]].setdefault(spec["cell"], []).append(asset_uuid)

    old, t1, t2, t3, new = (by_label[label] for label, _, _ in _ANSWERS)
    return ScenarioIndex(
        base_ts=base_iso,
        seed=seed,
        with_images=with_images,
        answer_uuids=frozenset((old, t1, t2, t3, new)),
        answer_newest_order=(new, t3, t2, t1, old),
        answer_oldest_order=(old, t1, t2, t3, new),
        tie_group_uuids=frozenset((t1, t2, t3)),
        ans_old=old, ans_tie_1=t1, ans_tie_2=t2, ans_tie_3=t3, ans_new=new,
        deleted_uuids=frozenset(deleted),
        group_h=tuple(uuids_by_group["H"]),
        group_n=tuple(uuids_by_group["N"]),
        group_k=tuple(uuids_by_group["K"]),
        group_x=tuple(uuids_by_group["X"]),
        group_t=tuple(uuids_by_group["T"]),
        group_c=tuple(uuids_by_group["C"]),
        h_cells={c: tuple(v) for c, v in cells["H"].items()},
        n_cells={c: tuple(v) for c, v in cells["N"].items()},
        all_uuids=tuple(all_uuids),
        campaign_id=coll_ids["C1"],
        archive_id=coll_ids["C2"],
        campaign_uuid=coll_uuids["C1"],
        archive_uuid=coll_uuids["C2"],
        sha256=sha,
        storage_key=key,
        thumb_key=thumb_key,
    )


def build_bulk(
    conn,
    n: int = 0,
    seed: int = DEFAULT_SEED,
    *,
    base_ts: Union[str, datetime] = BASE_TS,
    with_images: bool = False,
) -> None:
    """Insert ``n`` deterministic noise assets (``n=0`` inserts nothing).

    Titles, descriptions and tags come from the private bulk vocabulary, so the
    scenario's filter counts are unaffected (see the comment above
    ``_BULK_WORDS``). Each row gets 0-4 random ``bulk-tNN`` tags and 0-2 random
    ``Bulk Pool N`` collections; about 5 percent are ``status='deleted'``.
    ``created_at`` is drawn from a pool of ``max(1, (n - 1) // 10)`` distinct
    values, so unique values stay below 10 percent of ``n`` (for ``n > 10``) and
    ties are common.

    Uuids come from ``Random("bulk:<seed>")``, a stream independent of the one
    ``build_scenario`` uses for the same seed, so the two never collide. Rows
    are inserted directly and indexed with ``ingest.reindex_fts``. All rows share
    one placeholder blob; files are written only when ``with_images=True``
    (the same single blob and thumbnail ``build_scenario`` writes).
    """
    if n <= 0:
        return
    base = _parse_base(base_ts)
    base_iso = base.isoformat()
    rng = random.Random("bulk:%d" % seed)

    def new_uuid() -> str:
        return str(uuidlib.UUID(int=rng.getrandbits(128), version=4))

    if with_images:
        sha, key, thumb_key, _ = _placeholder_files()
    else:
        sha, key, thumb_key = _PLACEHOLDER_SHA, _PLACEHOLDER_KEY, None

    coll_ids: list[int] = []
    for name in _BULK_COLLECTIONS:
        cur = conn.execute(
            "INSERT INTO collections (uuid, name, description, kind, created_at) "
            "VALUES (?, ?, ?, 'folder', ?)",
            (new_uuid(), name, None, base_iso),
        )
        coll_ids.append(cur.lastrowid)
    tag_ids: list[int] = []
    for name in _BULK_TAGS:
        conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
        tag_ids.append(conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()["id"])
    conn.commit()

    ts_pool = [
        (base + timedelta(seconds=_BULK_TS_OFFSET + _BULK_TS_STEP * j)).isoformat()
        for j in range(max(1, (n - 1) // 10))
    ]

    for i in range(n):
        media_type = rng.choice(("image", "document"))
        ext = _EXT[media_type]
        is_image = media_type == "image"
        filename = "bulk_%05d.%s" % (i, ext)
        title = " ".join(rng.choice(_BULK_WORDS) for _ in range(rng.randint(2, 3)))
        description = " ".join(rng.choice(_BULK_WORDS) for _ in range(rng.randint(3, 6)))
        status = "deleted" if rng.randrange(100) < _BULK_DELETED_PERCENT else "active"
        created = rng.choice(ts_pool)
        tags = rng.sample(tag_ids, rng.randint(0, 4))
        colls = rng.sample(coll_ids, rng.randint(0, 2))
        cur = conn.execute(
            """INSERT INTO assets
               (uuid, sha256, filename, original_filename, mime_type, media_type, ext,
                size, width, height, title, description, status, storage_key, thumb_key,
                created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                new_uuid(), sha, filename, filename, _MIME[media_type], media_type, ext,
                rng.randint(100, 5_000_000),
                16 if is_image and with_images else None,
                16 if is_image and with_images else None,
                title, description, status, key, thumb_key, created, created,
            ),
        )
        asset_id = cur.lastrowid
        for tid in tags:
            conn.execute(
                "INSERT INTO asset_tags (asset_id, tag_id, source) VALUES (?, ?, 'manual')",
                (asset_id, tid),
            )
        for cid in colls:
            conn.execute(
                "INSERT INTO collection_assets (collection_id, asset_id, added_at) VALUES (?, ?, ?)",
                (cid, asset_id, created),
            )
        conn.commit()
        ingest.reindex_fts(asset_id)
