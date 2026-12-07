"""Run Keepstack: ``python -m keepstack`` (optionally ``... seed`` first).

Environment:
  KEEPSTACK_HOST (default 0.0.0.0)   KEEPSTACK_PORT (default 8000)
"""
from __future__ import annotations

import json
import os
import sys

import uvicorn


_SEED_QUIZ_USAGE = "usage: python -m keepstack seed-quiz [--bulk N] [--seed S] [--reset]"
# Asset / tag / collection tables, children first. Users, schema_meta, audit_log,
# custom_fields and saved_searches are left alone.
_SEED_QUIZ_RESET_TABLES = ("asset_fts", "asset_tags", "collection_assets", "asset_metadata",
                           "asset_custom_values", "asset_versions", "assets", "tags", "collections")


def _seed_quiz(args: list[str]) -> int:
    bulk, seed, reset = 0, 42, False
    try:
        i = 0
        while i < len(args):
            if args[i] == "--reset":
                reset = True
            elif args[i] in ("--bulk", "--seed") and i + 1 < len(args):
                value = int(args[i + 1])
                if args[i] == "--bulk":
                    bulk = value
                else:
                    seed = value
                i += 1
            else:
                raise ValueError(args[i])
            i += 1
        if bulk < 0:
            raise ValueError("--bulk")
    except ValueError as exc:
        print(f"seed-quiz: invalid argument: {exc}\n{_SEED_QUIZ_USAGE}", file=sys.stderr)
        return 2
    from .config import config
    from .db import get_conn, init_db, transaction
    from .seed_quiz import build_bulk, build_scenario
    init_db()
    conn = get_conn()
    existing = conn.execute("SELECT COUNT(*) c FROM assets").fetchone()["c"]
    if existing and not reset:
        print(f"seed-quiz: {config.db_path} already has {existing} assets; "
              "re-run with --reset to clear assets, tags and collections and rebuild.", file=sys.stderr)
        return 1
    if reset:
        with transaction() as c:
            for table in _SEED_QUIZ_RESET_TABLES:
                c.execute(f"DELETE FROM {table}")
            # Share links point at asset / collection ids, which are reused after a reset.
            c.execute("DELETE FROM share_links WHERE target_type IN ('asset', 'collection')")
    build_scenario(conn, seed=seed)
    build_bulk(conn, bulk, seed, with_images=True)
    total = conn.execute("SELECT COUNT(*) c FROM assets").fetchone()["c"]
    print(f"Seeded {total} assets (scenario 50 + bulk {bulk}, seed {seed}) into {config.db_path}")
    print("""
Business scenario (Library page, log in as the admin user):
  1. Search "harbor".
  2. Collection: Campaign 2026.
  3. Include tags: approved, campaign. Exclude tag: internal.
  4. Sort by creation time (newest / oldest), page through the results, export CSV.

Expected matches:
  all three steps combined ........ 5   (3 image + 2 document)
  ... plus media type image ....... 3
  ... plus media type document .... 2
  page size 2 / 3 ................. 3 pages (2, 2, 1) / 2 pages (3, 2)
  CSV export ...................... 5 rows
Bulk rows use their own words, tags and collections, so these counts do not change.""")
    return 0


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "seed-quiz":
        sys.exit(_seed_quiz(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "seed":
        from .seed import run_seed
        run_seed()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "reindex":
        from . import vision
        from .db import get_conn, init_db
        from .ingest import reindex_embedding, reindex_fts

        init_db()
        if vision.runtime_available() and not vision.model_present():
            vision.ensure_model()
        conn = get_conn()
        ids = [r["id"] for r in conn.execute("SELECT id FROM assets WHERE status != 'deleted'")]
        for i, asset_id in enumerate(ids, 1):
            reindex_embedding(asset_id)
            reindex_fts(asset_id)
            print(f"\rreindexing {i}/{len(ids)}", end="")
        print(f"\nReindexed {len(ids)} assets (local vision model: {'on' if vision.ready() else 'off'}).")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "gc":
        from .db import init_db
        from .storage import collect_orphan_blobs

        init_db()
        result = collect_orphan_blobs(dry_run="--dry-run" in sys.argv[2:])
        print(json.dumps(result, indent=2))
        return
    host = os.environ.get("KEEPSTACK_HOST", "0.0.0.0")
    port = int(os.environ.get("KEEPSTACK_PORT", "8000"))
    uvicorn.run("keepstack.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
