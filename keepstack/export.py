"""CSV export rendering for the asset list.

Kept separate from ``search.py`` so the CSV rules (column order, tag
separator, optional formula guard) live in one place and are unit-testable.
"""
from __future__ import annotations

import csv
import io
from typing import Iterable, TypedDict


class ExportRow(TypedDict):
    uuid: str
    title: str           # NULL -> "" (normalised by search.export_rows)
    description: str     # NULL -> ""
    filename: str
    media_type: str      # NULL -> ""
    tags: list[str]      # lower-cased, sorted by name; joined with TAG_SEP in CSV
    created_at: str      # raw database value, e.g. 2026-01-01T00:00:00+00:00


COLUMNS = ("uuid", "title", "description", "filename", "media_type", "tags", "created_at")
TAG_SEP = "|"

# Off by default: exported fields are byte-for-byte what the database holds.
# Set to True to prefix cells starting with = + - @ \t \r with a single quote,
# which stops spreadsheet apps from evaluating them as formulas.
CSV_FORMULA_GUARD = False

_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def _cell(v) -> str:
    # CSV_FORMULA_GUARD is read on every call so tests can monkeypatch it.
    v = "" if v is None else str(v)
    if CSV_FORMULA_GUARD and v.startswith(_FORMULA_PREFIX):
        return "'" + v
    return v


def render_csv(rows: Iterable[dict], *, bom: bool = False) -> bytes:
    """Render ``rows`` as RFC 4180 CSV (CRLF line ends, UTF-8).

    Always writes the header row, so zero rows yields header only.
    With ``bom=True`` the output is prefixed with a UTF-8 BOM (for Excel).
    """
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(COLUMNS)
    for r in rows:
        w.writerow([
            _cell(r["uuid"]),
            _cell(r["title"]),
            _cell(r["description"]),
            _cell(r["filename"]),
            _cell(r["media_type"]),
            _cell(TAG_SEP.join(r["tags"])),
            _cell(r["created_at"]),
        ])
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if bom else data
