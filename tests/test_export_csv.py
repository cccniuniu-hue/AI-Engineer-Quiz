"""CSV export tests for ``GET /api/assets/export.csv``.

Covers three areas:

* consistency with the list endpoint (Requirements 10.1-10.4, 10.12);
* CSV format, round trip and the optional formula guard (Requirements 11, 12);
* endpoint behaviour: BOM switch, headers, auth, validation, routing and
  failure handling (Requirements 10.5-10.11).

Expected values never come from the code under test. They are design
constants, the ``ScenarioIndex`` handed out by the ``scenario`` fixture, or
direct SQL on the isolated database (``_expected_rows``). The CSV is always
read back with ``csv.reader(io.StringIO(text, newline=""))``.

Every successful export in this module is checked for the soft-deleted
scenario assets (``scenario.deleted_uuids``).

No ``keepstack`` import at module level (see ``conftest.py``).
"""
from __future__ import annotations

import csv
import io
import json
import random
import re
import time
import uuid as uuidlib
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

HEADER = ["uuid", "title", "description", "filename", "media_type", "tags", "created_at"]
BOM = b"\xef\xbb\xbf"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

# Business scenario (design: "业务场景").
BUSINESS = {
    "q": "harbor",
    "collection": "C1",
    "tag": ["approved", "campaign"],
    "exclude_tag": ["internal"],
}

# Filter combinations for the list-vs-export consistency check (>= 20).
# "collection" is resolved to the scenario's collection id at run time.
COMBOS = [
    ("all-newest", {}),
    ("all-oldest", {"sort": "oldest"}),
    ("all-name", {"sort": "name"}),
    ("all-largest", {"sort": "largest"}),
    ("q-harbor", {"q": "harbor"}),
    ("q-harbor-oldest", {"q": "harbor", "sort": "oldest"}),
    ("q-harbor-name", {"q": "harbor", "sort": "name"}),
    ("q-harbor-tag-approved", {"q": "harbor", "tag": ["approved"]}),
    ("q-harbor-two-tags", {"q": "harbor", "tag": ["approved", "campaign"]}),
    ("q-harbor-c1", {"q": "harbor", "collection": "C1"}),
    ("q-harbor-c2", {"q": "harbor", "collection": "C2"}),
    ("business-newest", dict(BUSINESS)),
    ("business-oldest", {**BUSINESS, "sort": "oldest"}),
    ("business-name", {**BUSINESS, "sort": "name"}),
    ("business-largest", {**BUSINESS, "sort": "largest"}),
    ("business-image", {**BUSINESS, "media_type": "image"}),
    ("business-document", {**BUSINESS, "media_type": "document"}),
    ("tag-approved-exclude-internal", {"tag": ["approved"], "exclude_tag": ["internal"]}),
    ("exclude-internal", {"exclude_tag": ["internal"]}),
    ("media-image", {"media_type": "image"}),
    ("media-document-harbor", {"media_type": "document", "q": "harbor"}),
    ("collection-c2", {"collection": "C2"}),
    ("tidewater-c2-no-internal", {"q": "tidewater", "collection": "C2", "exclude_tag": ["internal"]}),
    ("include-and-exclude-same-tag", {"tag": ["approved"], "exclude_tag": ["approved"]}),
    ("no-searchable-terms", {"q": "!!!"}),
    ("tag-case-and-duplicates", {"tag": ["Approved", " approved ", "APPROVED"], "q": "harbor"}),
    ("keyword-only-in-tag", {"q": "harbor", "tag": ["harbor"]}),
    ("q-quay", {"q": "quay", "sort": "oldest"}),
    ("tag-chinese", {"tag": ["港口"]}),
    ("unknown-collection", {"collection_id": 999999}),
    ("no-match-keyword", {"q": "zzzznomatch"}),
]


# --------------------------------------------------------------------- helpers
def _resolve(scenario, spec: dict) -> dict:
    params = dict(spec)
    short = params.pop("collection", None)
    if short is not None:
        params["collection_id"] = {"C1": scenario.campaign_id, "C2": scenario.archive_id}[short]
    return params


def _parse(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline="")))


def _assert_no_deleted(scenario, content: bytes) -> None:
    text = content.decode("utf-8", errors="replace")
    for u in scenario.deleted_uuids:
        assert u not in text, "soft-deleted asset %s leaked into the export" % u
    assert "Harbor removed" not in text


def _export(client, auth, scenario, params=None, *, bom: bool = False):
    """GET the export, assert 200 / no deleted assets, return ``(response, data_rows)``."""
    p = dict(params or {})
    if bom:
        p["bom"] = "1"
    r = client.get("/api/assets/export.csv", params=p, headers=auth)
    assert r.status_code == 200, r.text[:200]
    content = r.content
    if bom:
        assert content.startswith(BOM)
        content = content[len(BOM):]
    else:
        assert not content.startswith(BOM)
    _assert_no_deleted(scenario, content)
    rows = _parse(content.decode("utf-8"))
    assert rows[0] == HEADER
    return r, rows[1:]


def _traverse(client, auth, params: dict, page: int = 3) -> tuple[int, list[str]]:
    """Walk ``GET /api/assets`` page by page; return ``(total, uuid sequence)``."""
    uuids: list[str] = []
    offset = 0
    while True:
        r = client.get("/api/assets", params={**params, "limit": page, "offset": offset}, headers=auth)
        assert r.status_code == 200
        body = r.json()
        total, items = body["total"], body["items"]
        uuids.extend(i["uuid"] for i in items)
        offset += page
        if not items or offset >= total:
            return total, uuids


def _expected_rows(order: str = "created_at DESC, id DESC") -> list[list[str]]:
    """Every active asset as the CSV should show it, read with plain SQL."""
    from keepstack.db import get_conn

    conn = get_conn()
    out = []
    rows = conn.execute(
        "SELECT id, uuid, title, description, filename, media_type, created_at "
        f"FROM assets WHERE status = 'active' ORDER BY {order}"
    ).fetchall()
    for r in rows:
        names = [t["name"] for t in conn.execute(
            "SELECT t.name FROM asset_tags at JOIN tags t ON t.id = at.tag_id "
            "WHERE at.asset_id = ? ORDER BY t.name", (r["id"],))]
        out.append([
            r["uuid"],
            r["title"] if r["title"] is not None else "",
            r["description"] if r["description"] is not None else "",
            r["filename"],
            r["media_type"] if r["media_type"] is not None else "",
            "|".join(names),
            r["created_at"],
        ])
    return out


def _insert_asset(*, title, description, media_type, filename, created_at, tags=(), status="active") -> str:
    """Insert one asset straight into the isolated database and index it."""
    from keepstack import ingest
    from keepstack.db import get_conn

    conn = get_conn()
    asset_uuid = str(uuidlib.uuid4())
    cur = conn.execute(
        "INSERT INTO assets (uuid, sha256, filename, storage_key, title, description, "
        "media_type, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (asset_uuid, "0" * 64, filename, "placeholder", title, description,
         media_type, status, created_at, created_at),
    )
    asset_id = cur.lastrowid
    for name in tags:
        conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
        tag_id = conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()["id"]
        conn.execute("INSERT INTO asset_tags (asset_id, tag_id, source) VALUES (?, ?, 'manual')",
                     (asset_id, tag_id))
    conn.commit()
    ingest.reindex_fts(asset_id)
    return asset_uuid


def _guarded(value: str) -> str:
    """Expected cell text with the formula guard on (rule written out here)."""
    return "'" + value if value.startswith(_FORMULA_PREFIXES) else value


@pytest.fixture
def special(scenario):
    """Extra rows with awkward text, inserted on top of the scenario.

    All ``created_at`` values are in 2027, so they sort before the scenario
    rows under ``newest``. Returns a name -> uuid map.
    """
    ids = {}
    ids["mixed"] = _insert_asset(
        title="中文标题, 带逗号", description='He said "引号"\n第二行\r\n第三行 and lone\rCR',
        media_type="image", filename="mixed.jpg", created_at="2027-01-01T00:00:01+00:00",
        tags=("zeta", "alpha", "-neg", "中文", "mid"))
    ids["tab"] = _insert_asset(
        title="\tleading tab", description="\rleading CR", media_type="document",
        filename="tab.pdf", created_at="2027-01-01T00:00:02+00:00")
    ids["eq"] = _insert_asset(
        title="=1+1", description="=cmd|' /C calc'!A0", media_type="image",
        filename="eq.jpg", created_at="2027-01-01T00:00:03+00:00")
    ids["plus"] = _insert_asset(
        title="+1", description="+2", media_type="image",
        filename="plus.jpg", created_at="2027-01-01T00:00:04+00:00")
    ids["minus"] = _insert_asset(
        title="-1", description="-2", media_type="image",
        filename="minus.jpg", created_at="2027-01-01T00:00:05+00:00")
    ids["at"] = _insert_asset(
        title="@x", description="@y", media_type="image",
        filename="at.jpg", created_at="2027-01-01T00:00:06+00:00")
    ids["micro"] = _insert_asset(
        title="micro", description="microsecond stamp", media_type="image",
        filename="micro.jpg", created_at="2027-02-03T04:05:06.123456+00:00")
    ids["null"] = _insert_asset(
        title=None, description=None, media_type=None, filename="null-row.bin",
        created_at="2027-03-03T00:00:00+00:00")
    return ids


# ==================================================================== consistency
def test_combo_list_has_at_least_20_entries():
    assert len(COMBOS) >= 20
    assert len({name for name, _ in COMBOS}) == len(COMBOS)


@pytest.mark.parametrize("name,spec", COMBOS, ids=[c[0] for c in COMBOS])
def test_export_uuid_sequence_equals_list_traversal(name, spec, scenario, client, auth):
    """Req 10.1, 10.3, 10.4, 10.12, 5.3: export == page-by-page list traversal."""
    params = _resolve(scenario, spec)
    total, listed = _traverse(client, auth, params, page=3)
    assert len(listed) == total
    assert len(set(listed)) == len(listed)

    _, rows = _export(client, auth, scenario, params)
    assert [r[0] for r in rows] == listed
    assert len(rows) == total
    assert not (set(listed) & scenario.deleted_uuids)


@pytest.mark.parametrize(
    "extra",
    [
        {"limit": 1, "offset": 3},
        {"limit": 0, "offset": -5},
        {"limit": "abc", "offset": "x"},
        {"limit": 1000, "offset": 10**30},
    ],
    ids=["small-page", "invalid-ints", "non-numeric", "huge"],
)
@pytest.mark.parametrize("which", ["all", "business"])
def test_export_ignores_limit_and_offset(which, extra, scenario, client, auth):
    """Req 10.2: limit / offset are ignored without an error."""
    params = {} if which == "all" else _resolve(scenario, BUSINESS)
    base, base_rows = _export(client, auth, scenario, params)
    r, rows = _export(client, auth, scenario, {**params, **extra})
    assert r.content == base.content
    assert rows == base_rows
    assert len(rows) == (48 if which == "all" else 5)


def test_status_deleted_parameter_is_ignored(scenario, client, auth):
    """Req 5.2, 5.3: ``status=deleted`` cannot bring deleted assets back."""
    _, rows = _export(client, auth, scenario, {"status": "deleted"})
    assert len(rows) == 48
    assert not ({r[0] for r in rows} & scenario.deleted_uuids)


@pytest.mark.parametrize("sort,expected", [
    ("newest", "answer_newest_order"),
    ("oldest", "answer_oldest_order"),
])
def test_business_scenario_exports_exactly_the_answer_set(sort, expected, scenario, client, auth):
    """Req 5.3, 10.1: five rows, in the documented order, deleted twins absent."""
    params = {**_resolve(scenario, BUSINESS), "sort": sort}
    _, rows = _export(client, auth, scenario, params)
    assert len(rows) == 5
    assert tuple(r[0] for r in rows) == getattr(scenario, expected)
    assert {r[0] for r in rows} == scenario.answer_uuids
    assert all(r[5] == "approved|campaign" for r in rows)
    # Three of the five share one created_at (the tie group).
    stamps = [r[6] for r in rows]
    assert len(set(stamps)) == 3


# ==================================================================== format
def test_header_row_order_and_default_constants():
    from keepstack import export as export_module

    assert list(export_module.COLUMNS) == HEADER
    assert export_module.TAG_SEP == "|"
    assert export_module.CSV_FORMULA_GUARD is False  # Req 12.1


def test_header_is_first_line_on_the_wire(scenario, client, auth):
    r, _ = _export(client, auth, scenario)
    assert r.content.startswith(b"uuid,title,description,filename,media_type,tags,created_at\r\n")


def test_zero_matches_yields_header_only(scenario, client, auth):
    """Req 11.2."""
    r, rows = _export(client, auth, scenario, {"q": "zzzznomatch"})
    assert rows == []
    assert r.content == b"uuid,title,description,filename,media_type,tags,created_at\r\n"


@pytest.mark.parametrize("params", [{"q": "!!!"}, {"tag": ["approved"], "exclude_tag": ["approved"]}],
                         ids=["no-terms", "tag-conflict"])
def test_provably_empty_filters_yield_header_only(params, scenario, client, auth):
    r, rows = _export(client, auth, scenario, params)
    assert rows == []
    assert r.content == ",".join(HEADER).encode() + b"\r\n"


def test_crlf_line_ends_and_minimal_quoting(scenario, client, auth):
    """Req 11.3: rows end in CRLF; only fields that need it are quoted."""
    r, _ = _export(client, auth, scenario, _resolve(scenario, BUSINESS))
    text = r.content.decode("utf-8")
    assert text.endswith("\r\n")
    assert text.count("\r\n") == 6  # header + 5 rows
    assert '"' not in text  # no answer-set field needs quoting

    r, _ = _export(client, auth, scenario)
    text = r.content.decode("utf-8")
    # Comma -> quoted, double quote -> quoted and doubled, newline -> quoted.
    assert '"Pier, east side"' in text
    assert '"He said ""hi"""' in text
    assert '"line1\nline2\r\nline3"' in text
    # Full-width comma and CJK need no quoting.
    assert ",港口 宣传片，终稿," in text


def test_scenario_c1_to_c4_round_trip(scenario, client, auth):
    """Req 11.9: Chinese, comma, double quote, LF and CRLF come back unchanged."""
    _, rows = _export(client, auth, scenario)
    by_uuid = {r[0]: r for r in rows}
    c = [by_uuid[u] for u in scenario.group_c]
    assert [r[1] for r in c[:4]] == ["港口 宣传片，终稿", "Pier, east side", 'He said "hi"', "Dock log"]
    assert c[3][2] == "line1\nline2\r\nline3"
    assert all(r[2] == "csv edge case" for r in c[:3] + c[4:])


def test_whole_export_round_trips_the_database(scenario, special, client, auth):
    """Req 11.9, 11.6, 11.7, 11.8, 12.2: every cell equals what SQL reads."""
    _, rows = _export(client, auth, scenario)
    assert rows == _expected_rows("created_at DESC, id DESC")
    assert len(rows) == 48 + len(special)


def test_special_characters_survive_round_trip(scenario, special, client, auth):
    _, rows = _export(client, auth, scenario)
    by_uuid = {r[0]: r for r in rows}
    mixed = by_uuid[special["mixed"]]
    assert mixed[1] == "中文标题, 带逗号"
    assert mixed[2] == 'He said "引号"\n第二行\r\n第三行 and lone\rCR'
    assert by_uuid[special["tab"]][1] == "\tleading tab"
    assert by_uuid[special["tab"]][2] == "\rleading CR"


def test_tags_column_joined_with_pipe_and_sorted(scenario, special, client, auth):
    """Req 11.6: names sorted, joined with ``|`` (inserted unsorted)."""
    _, rows = _export(client, auth, scenario)
    by_uuid = {r[0]: r for r in rows}
    assert by_uuid[special["mixed"]][5] == "-neg|alpha|mid|zeta|中文"
    # Scenario T row: stored forms a/b, x|y, a,b, 港口 -> code point order.
    assert by_uuid[scenario.group_t[0]][5] == "a,b|a/b|x|y|港口"
    # Untagged assets have an empty cell.
    assert by_uuid[special["tab"]][5] == ""
    assert all(by_uuid[u][5] == "" for u in scenario.group_c)


def test_default_guard_leaves_formula_like_text_verbatim(scenario, special, client, auth):
    """Req 12.2, 12.6: C5-C8, tab and CR leads are written exactly as stored."""
    _, rows = _export(client, auth, scenario)
    by_uuid = {r[0]: r for r in rows}
    assert [by_uuid[u][1] for u in scenario.group_c[4:]] == ["=SUM(1+1)", "-1+2", "+cmd", "@sum"]
    assert by_uuid[special["tab"]][1] == "\tleading tab"
    assert by_uuid[special["tab"]][2] == "\rleading CR"
    for key, title in (("eq", "=1+1"), ("plus", "+1"), ("minus", "-1"), ("at", "@x")):
        assert by_uuid[special[key]][1] == title
    assert by_uuid[special["mixed"]][5].startswith("-neg")  # tags cell too
    assert not any(c.startswith("'") for r in rows for c in r)


def test_null_fields_become_empty_cells(scenario, special, client, auth):
    """Req 11.7: NULL title / description / media_type -> "" in rows and CSV."""
    from keepstack.db import get_conn
    from keepstack.search import AssetFilter, export_rows

    raw = get_conn().execute(
        "SELECT title, description, media_type FROM assets WHERE uuid = ?", (special["null"],)
    ).fetchone()
    assert (raw["title"], raw["description"], raw["media_type"]) == (None, None, None)

    row = next(r for r in export_rows(AssetFilter()) if r["uuid"] == special["null"])
    assert row["title"] == "" and row["description"] == "" and row["media_type"] == ""
    assert row["tags"] == []

    r, rows = _export(client, auth, scenario)
    cells = next(x for x in rows if x[0] == special["null"])
    assert cells == [special["null"], "", "", "null-row.bin", "", "", "2027-03-03T00:00:00+00:00"]
    assert ("%s,,,null-row.bin,,,2027-03-03T00:00:00+00:00\r\n" % special["null"]) in r.content.decode()


def test_created_at_is_written_exactly_as_stored(scenario, special, client, auth):
    """Req 11.8: microseconds and offset are untouched."""
    _, rows = _export(client, auth, scenario)
    by_uuid = {r[0]: r for r in rows}
    assert by_uuid[special["micro"]][6] == "2027-02-03T04:05:06.123456+00:00"
    assert by_uuid[scenario.ans_old][6] == "2026-01-01T00:16:40+00:00"
    assert by_uuid[scenario.ans_new][6] == "2026-01-01T01:23:20+00:00"


def test_formula_guard_on_prefixes_only_formula_cells(scenario, special, client, auth, monkeypatch):
    """Req 12.3, 12.4, 12.5: with the switch on, only the six lead characters get ``'``."""
    from keepstack import export as export_module

    monkeypatch.setattr(export_module, "CSV_FORMULA_GUARD", True)
    _, rows = _export(client, auth, scenario)

    expected = [[_guarded(c) for c in row] for row in _expected_rows("created_at DESC, id DESC")]
    assert rows == expected

    # The data really exercises every lead character, plus untouched cells.
    plain = _expected_rows("created_at DESC, id DESC")
    leads = {c[0] for row in plain for c in row if c.startswith(_FORMULA_PREFIXES)}
    assert leads == {"=", "+", "-", "@", "\t", "\r"}
    by_uuid = {r[0]: r for r in rows}
    assert [by_uuid[u][1] for u in scenario.group_c[4:]] == ["'=SUM(1+1)", "'-1+2", "'+cmd", "'@sum"]
    assert by_uuid[special["tab"]][1] == "'\tleading tab"
    assert by_uuid[special["tab"]][2] == "'\rleading CR"
    assert by_uuid[special["mixed"]][5] == "'-neg|alpha|mid|zeta|中文"
    assert by_uuid[special["mixed"]][1] == "中文标题, 带逗号"          # untouched
    assert by_uuid[special["null"]][1:3] == ["", ""]                    # empty stays empty
    assert by_uuid[scenario.group_c[0]][1] == "港口 宣传片，终稿"          # untouched


def test_render_csv_reads_guard_on_every_call(monkeypatch):
    """Req 12.5: the constant is read at call time, not captured at import."""
    from keepstack import export as export_module

    rows = [{"uuid": "u", "title": "=A1", "description": "ok", "filename": "f",
             "media_type": "image", "tags": ["-t"], "created_at": "2026-01-01T00:00:00+00:00"}]
    before = _parse(export_module.render_csv(rows).decode("utf-8"))[1]
    monkeypatch.setattr(export_module, "CSV_FORMULA_GUARD", True)
    during = _parse(export_module.render_csv(rows).decode("utf-8"))[1]
    monkeypatch.setattr(export_module, "CSV_FORMULA_GUARD", False)
    after = _parse(export_module.render_csv(rows).decode("utf-8"))[1]
    assert before == after == ["u", "=A1", "ok", "f", "image", "-t", "2026-01-01T00:00:00+00:00"]
    assert during == ["u", "'=A1", "ok", "f", "image", "'-t", "2026-01-01T00:00:00+00:00"]


def test_render_csv_none_becomes_empty_cell():
    from keepstack import export as export_module

    rows = [{"uuid": "u", "title": None, "description": None, "filename": "f",
             "media_type": None, "tags": [], "created_at": "t"}]
    assert _parse(export_module.render_csv(rows).decode("utf-8"))[1] == ["u", "", "", "f", "", "", "t"]


def test_render_csv_random_round_trip():
    """Req 11.9: random strings built from the awkward characters survive csv.reader."""
    from keepstack import export as export_module

    rng = random.Random(4242)
    pieces = ["中", "文", "港口", ",", "，", '"', "\n", "\r\n", "\r", "a", "Z", " ", "\t",
              "=", "+", "-", "@", "'", "|", "x1", ""]

    def text() -> str:
        return "".join(rng.choice(pieces) for _ in range(rng.randint(0, 8)))

    rows = []
    for _ in range(300):
        tags = sorted({rng.choice(["alpha", "中文", "a,b", 'q"t', "z z", "a\nb"]) for _ in range(rng.randint(0, 3))})
        rows.append({"uuid": str(uuidlib.UUID(int=rng.getrandbits(128), version=4)),
                     "title": text(), "description": text(), "filename": text(),
                     "media_type": rng.choice(["image", "document", ""]), "tags": tags,
                     "created_at": "2026-01-01T00:00:%02d+00:00" % rng.randint(0, 59)})
    for bom in (False, True):
        data = export_module.render_csv(rows, bom=bom)
        assert data.startswith(BOM) == bom
        parsed = _parse((data[3:] if bom else data).decode("utf-8"))
        assert parsed[0] == HEADER
        assert parsed[1:] == [
            [r["uuid"], r["title"], r["description"], r["filename"], r["media_type"],
             "|".join(r["tags"]), r["created_at"]] for r in rows
        ]


# ==================================================================== endpoint
def test_bom_default_is_absent(scenario, client, auth):
    """Req 11.4."""
    r, _ = _export(client, auth, scenario)
    assert r.content[:3] != BOM
    assert r.content.decode("utf-8")[0] == "u"


@pytest.mark.parametrize("value", ["0", "false"])
def test_bom_false_values_add_no_bom(value, scenario, client, auth):
    r = client.get("/api/assets/export.csv", params={"bom": value}, headers=auth)
    assert r.status_code == 200
    assert r.content[:3] != BOM
    _assert_no_deleted(scenario, r.content)


@pytest.mark.parametrize("value", ["1", "true"])
def test_bom_adds_utf8_bom_and_remainder_parses(value, scenario, client, auth):
    """Req 11.5: EF BB BF prefix; the rest equals the BOM-less export."""
    params = _resolve(scenario, BUSINESS)
    plain = client.get("/api/assets/export.csv", params=params, headers=auth)
    r = client.get("/api/assets/export.csv", params={**params, "bom": value}, headers=auth)
    assert r.status_code == 200
    assert r.content[:3] == bytes([0xEF, 0xBB, 0xBF])
    assert r.content[3:] == plain.content
    _assert_no_deleted(scenario, r.content)
    rows = _parse(r.content[3:].decode("utf-8"))
    assert rows[0] == HEADER
    assert [x[0] for x in rows[1:]] == list(scenario.answer_newest_order)


def test_response_headers(scenario, client, auth):
    """Req 10.5."""
    before = datetime.now(timezone.utc).replace(microsecond=0)
    r = client.get("/api/assets/export.csv", headers=auth)
    after = datetime.now(timezone.utc)
    assert r.status_code == 200
    _assert_no_deleted(scenario, r.content)
    assert r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["cache-control"] == "no-store"
    m = re.fullmatch(r'attachment; filename="(assets-\d{8}-\d{6}\.csv)"', r.headers["content-disposition"])
    assert m, r.headers["content-disposition"]
    assert re.fullmatch(r"assets-\d{8}-\d{6}\.csv", m.group(1))
    stamp = datetime.strptime(m.group(1), "assets-%Y%m%d-%H%M%S.csv").replace(tzinfo=timezone.utc)
    assert before <= stamp <= after


def test_no_token_is_401(scenario, client):
    """Req 10.6."""
    for headers in ({}, {"Authorization": "Bearer not-a-token"}, {"Authorization": "Basic abc"}):
        r = client.get("/api/assets/export.csv", headers=headers)
        assert r.status_code == 401
        assert b"uuid,title" not in r.content
        _assert_no_deleted(scenario, r.content)


@pytest.mark.parametrize("role", ["editor", "contributor", "viewer"])
def test_any_existing_role_may_export(role, scenario, client):
    """Req 10.7: no role beyond a valid login is required."""
    from keepstack.auth import ROLES, make_token
    from keepstack.db import get_conn

    assert role in ROLES
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO users (username, password_hash, role, is_active, created_at) "
        "VALUES (?, 'x', ?, 1, '2026-01-01T00:00:00+00:00')", ("u_" + role, role))
    conn.commit()
    headers = {"Authorization": "Bearer " + make_token(cur.lastrowid, role)}
    _, rows = _export(client, headers, scenario, _resolve(scenario, BUSINESS))
    assert [r[0] for r in rows] == list(scenario.answer_newest_order)


def test_semantic_mode_is_400(scenario, client, auth):
    """Req 10.8."""
    r = client.get("/api/assets/export.csv", params={"mode": "semantic"}, headers=auth)
    assert r.status_code == 400
    assert b"uuid,title" not in r.content
    r = client.get("/api/assets/export.csv", params={"mode": "semantic", "q": "harbor"}, headers=auth)
    assert r.status_code == 400
    _, rows = _export(client, auth, scenario, {"mode": "keyword"})
    assert len(rows) == 48


@pytest.mark.parametrize(
    "params",
    [
        {"sort": "bogus"},
        {"q": "x" * 257},
        {"tag": ["t%02d" % i for i in range(21)]},
        {"exclude_tag": ["t%02d" % i for i in range(21)]},
        {"collection_id": "abc"},
        {"mode": "bogus"},
    ],
    ids=["sort", "q-257", "21-tags", "21-exclude-tags", "collection-id", "mode"],
)
def test_invalid_parameters_are_422_like_the_list(params, scenario, client, auth):
    """Req 10.9: same validation as ``GET /api/assets``."""
    r = client.get("/api/assets/export.csv", params=params, headers=auth)
    assert r.status_code == 422
    assert b"uuid,title" not in r.content
    assert client.get("/api/assets", params=params, headers=auth).status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"q": "x" * 256},
        {"tag": ["t%02d" % i for i in range(20)]},
        {"exclude_tag": ["t%02d" % i for i in range(20)]},
        {"sort": "name"},
        {"sort": "largest"},
    ],
    ids=["q-256", "20-tags", "20-exclude-tags", "sort-name", "sort-largest"],
)
def test_boundary_parameters_are_accepted_like_the_list(params, scenario, client, auth):
    _export(client, auth, scenario, params)
    assert client.get("/api/assets", params=params, headers=auth).status_code == 200


def test_export_route_is_not_swallowed_by_uuid_route(scenario, client, auth):
    """Req 10.10, 21.7: ``export.csv`` reaches the export handler."""
    r = client.get("/api/assets/export.csv", headers=auth)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "application/json" not in r.headers["content-type"]
    assert r.content.startswith(b"uuid,title,")
    _assert_no_deleted(scenario, r.content)
    # The {uuid} route still works for a real uuid and still 404s for junk.
    detail = client.get("/api/assets/" + scenario.ans_new, headers=auth)
    assert detail.status_code == 200
    assert detail.json()["asset"]["uuid"] == scenario.ans_new
    assert client.get("/api/assets/export.csv.bak", headers=auth).status_code == 404


@pytest.mark.parametrize("target", ["render_csv", "export_rows"])
def test_error_while_generating_body_is_an_error_status(target, scenario, client, auth, monkeypatch):
    """Req 10.11: a failure surfaces as an error status with no partial 200 body."""
    from keepstack import export as export_module
    from keepstack import search as search_module

    def boom(*args, **kwargs):
        raise RuntimeError("simulated failure while generating the export")

    module = export_module if target == "render_csv" else search_module
    monkeypatch.setattr(module, target, boom)

    r = client.get("/api/assets/export.csv", params=_resolve(scenario, BUSINESS), headers=auth)
    assert r.status_code == 500
    assert r.status_code != 200
    assert b"uuid,title" not in r.content
    assert "content-disposition" not in r.headers
    assert not r.headers.get("content-type", "").startswith("text/csv")
    _assert_no_deleted(scenario, r.content)


# ----------------------------------------------- 5000-row scale (Req 19.3, 19.4)
#
# ``bulk_db`` is module-scoped and read-only: the 50-asset scenario plus 5000
# noise rows in one temporary database. It is built on the shared ``isolation``
# factory (like ``isolated_db``), so config paths, OCR / AI flags and
# ``db._local`` are restored exactly on teardown. Tests that use it call
# ``keepstack.db.get_conn()`` themselves and never write.
#
# Timings are printed (``pytest -s``) and never asserted: they depend on the
# machine. Only correctness and the number of SQL statements are asserted.
BULK_N = 5000
BULK_SEED = 42

# keyword + collection + include tag + exclude tag. With ``BULK_SEED`` 42 this
# matches 61 active rows (probed with ``find_page``); the tests assert >= 50.
PERF_QUERY = "neon"
PERF_COLLECTION = "Bulk Pool 1"
PERF_INCLUDE = ("bulk-t05",)
PERF_EXCLUDE = ("bulk-t01",)
PERF_MIN_TOTAL = 50


@dataclass
class BulkDb:
    """What ``bulk_db`` hands to tests."""

    scenario: object        # ScenarioIndex of the 50-asset quiz scenario
    collection_ids: dict    # collection name -> id (scenario and bulk pools)
    bulk_n: int             # number of noise rows added (some are soft-deleted)


@pytest.fixture(scope="module")
def bulk_db(isolation, tmp_path_factory):
    """Scenario + ``BULK_N`` noise rows in a temporary database (read-only use)."""
    from keepstack.db import get_conn, init_db
    from keepstack.seed_quiz import build_bulk, build_scenario

    tmp_dir = tmp_path_factory.mktemp("bulk_db")
    with isolation(tmp_dir):
        init_db()
        conn = get_conn()
        scenario = build_scenario(conn, with_images=False)
        build_bulk(conn, BULK_N, BULK_SEED)
        collection_ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM collections")}
        yield BulkDb(scenario, collection_ids, BULK_N)


def _perf_filter(db: BulkDb):
    from keepstack.search import AssetFilter

    return AssetFilter(
        q=PERF_QUERY,
        collection_id=db.collection_ids[PERF_COLLECTION],
        include_tags=PERF_INCLUDE,
        exclude_tags=PERF_EXCLUDE,
    )


def _business_filter(db: BulkDb):
    from keepstack.search import AssetFilter

    return AssetFilter(
        q=BUSINESS["q"],
        collection_id=db.scenario.campaign_id,
        include_tags=tuple(BUSINESS["tag"]),
        exclude_tags=tuple(BUSINESS["exclude_tag"]),
    )


def _walk_pages(f, page: int) -> tuple[int, list[str]]:
    """Walk ``find_page`` page by page; return ``(total, uuid sequence)``."""
    from keepstack.search import find_page

    uuids: list[str] = []
    offset = 0
    while True:
        total, items = find_page(f, page, offset)
        uuids.extend(i["uuid"] for i in items)
        offset += page
        if not items or offset >= total:
            return total, uuids


def test_bulk_filtered_list_and_export_agree_with_timing(bulk_db):
    """Req 19.4: keyword + collection + tags list query and full export at 5000 rows.

    Prints the measured durations and sizes; asserts that the export has as many
    rows as the list's ``total`` and the same ``uuid`` sequence as the pages.
    """
    from keepstack.export import render_csv
    from keepstack.search import export_rows, find_page

    f = _perf_filter(bulk_db)

    t0 = time.perf_counter()
    total, first_page = find_page(f, 60, 0)
    list_seconds = time.perf_counter() - t0
    list_bytes = len(json.dumps({"total": total, "items": first_page}).encode("utf-8"))
    assert total >= PERF_MIN_TOTAL

    walked_total, paged_uuids = _walk_pages(f, 20)
    assert walked_total == total
    assert len(paged_uuids) == total
    assert len(set(paged_uuids)) == total
    assert paged_uuids[: len(first_page)] == [i["uuid"] for i in first_page]

    t0 = time.perf_counter()
    rows = export_rows(f)
    data = render_csv(rows)
    export_seconds = time.perf_counter() - t0

    print(
        "\n[perf] filtered (q=%r, collection=%r, tag=%s, exclude_tag=%s) over %d assets: "
        "list page of %d rows (total %d) %.1f ms, %d bytes; "
        "export %d rows %.1f ms, %d bytes"
        % (PERF_QUERY, PERF_COLLECTION, list(PERF_INCLUDE), list(PERF_EXCLUDE),
           BULK_N + 50, len(first_page), total, list_seconds * 1000, list_bytes,
           len(rows), export_seconds * 1000, len(data))
    )

    parsed = _parse(data.decode("utf-8"))
    assert parsed[0] == HEADER
    data_rows = parsed[1:]
    assert len(data_rows) == total
    assert [r[0] for r in data_rows] == paged_uuids
    for r in data_rows:
        tags = r[5].split("|") if r[5] else []
        assert PERF_INCLUDE[0] in tags
        assert PERF_EXCLUDE[0] not in tags


def test_bulk_unfiltered_export_is_every_active_row_with_timing(bulk_db):
    """Req 19.4: a full export without filters returns every active asset once."""
    from keepstack.db import get_conn
    from keepstack.export import render_csv
    from keepstack.search import AssetFilter, export_rows

    conn = get_conn()
    expected = [r["uuid"] for r in conn.execute(
        "SELECT uuid FROM assets WHERE status = 'active' ORDER BY created_at DESC, id DESC")]
    inactive = {r["uuid"] for r in conn.execute("SELECT uuid FROM assets WHERE status != 'active'")}
    assert len(expected) > BULK_N * 0.9      # roughly 5 percent of the noise is soft-deleted
    assert inactive and inactive >= set(bulk_db.scenario.deleted_uuids)

    t0 = time.perf_counter()
    rows = export_rows(AssetFilter())
    data = render_csv(rows)
    seconds = time.perf_counter() - t0

    print(
        "\n[perf] unfiltered export over %d assets: %d rows %.1f ms, %d bytes"
        % (BULK_N + 50, len(rows), seconds * 1000, len(data))
    )

    parsed = _parse(data.decode("utf-8"))
    assert parsed[0] == HEADER
    uuids = [r[0] for r in parsed[1:]]
    assert uuids == expected
    assert not inactive & set(uuids)


def _statements_for(fn):
    """Run ``fn()``; return ``(top-level SQL statements, nested statements, result)``.

    SQLite's trace hook also reports statements that a virtual table (the FTS5
    index behind ``asset_fts MATCH``) prepares and runs *inside* the outer
    statement. Those are reported with a ``-- `` prefix and are not issued by
    the application, so they are counted separately and not against the export.
    """
    from keepstack.db import get_conn

    conn = get_conn()
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    try:
        result = fn()
    finally:
        conn.set_trace_callback(None)
    top = [s for s in seen if not s.lstrip().startswith("--")]
    nested = [s for s in seen if s.lstrip().startswith("--")]
    return top, nested, result


def test_export_runs_one_query_whatever_the_row_count(bulk_db):
    """Req 19.3, 21.2, 22.4: tags are read in the export query, not per row.

    The same single statement serves a 5-row result, a 61-row result and the
    full ~4800-row result, so the statement count does not grow with the rows.
    """
    from keepstack.search import AssetFilter, export_rows

    cases = [
        ("business", _business_filter(bulk_db)),
        ("filtered", _perf_filter(bulk_db)),
        ("unfiltered", AssetFilter()),
    ]
    counts = []
    sizes = []
    for name, f in cases:
        top, nested, rows = _statements_for(lambda f=f: export_rows(f))
        print("\n[perf] export_rows %-10s %5d rows: %d statement(s), %d nested FTS statement(s)"
              % (name, len(rows), len(top), len(nested)))
        counts.append(len(top))
        sizes.append(len(rows))
        assert len(top) == 1, "%s: %d statements: %r" % (name, len(top), top[:3])

    assert sizes[0] == len(bulk_db.scenario.answer_uuids)
    assert sizes[0] < sizes[1] < sizes[2]
    assert len(set(counts)) == 1


# ==================================================================== Property 8
#
# Property 8 (export consistency): for any filter ``f`` and any page size ``n``,
# ``uuids(export_rows(f))`` equals the uuids of ``P_0 ++ ... ++ P_K`` (the
# ``find_page`` pages of size ``n``), and ``render_csv`` has ``|M(f)|`` data rows.
#
# **Validates: Requirements 10.1, 10.3, 10.4, 10.12**
#
# ``|M(f)|`` is taken from ``find_page`` and cross-checked against
# ``tests/oracle.py`` (in-memory model, shares no code with ``keepstack.search``).
# The oracle orders by (created_at, id) only, so its *sequence* is compared for
# ``newest`` / ``oldest``; for ``name`` / ``largest`` the *set* and the count are
# compared (the member set does not depend on ``sort``).
#
# 4 seeds x 30 cases = 120 random combinations, each with its own page size in
# 1..200. A failure message carries the seed, the case index, the page size and
# the ``AssetFilter``. Words are fixed points of the porter stemmer (see
# ``tests/oracle.py``).
P8_SEEDS = (8101, 8102, 8103, 8104)
P8_CASES_PER_SEED = 30
_P8_SORTS = ("newest", "oldest", "name", "largest")
_P8_WORDS = (
    "argon", "boron", "carbon", "cobalt", "helium", "iridium", "krypton", "lithium",
    "neon", "nickel", "osmium", "radon", "sodium", "tungsten", "xenon", "zircon",
    "harbor", "bulk", "jpg", "pdf",
)
_P8_FIXED_QUERIES = (
    "", "", "", "   ", "harbor", "HARBOR", "  harbor  ", "harb", "bulk", "jpg", "pdf",
    "t05", "!!!", "argon!", "boron-carbon", "zzzz", "harbor zzzz", "harbor, jpg",
)


def _p8_random_filter(rng: random.Random, tag_names: list, collection_ids: list, sort: str):
    """One random ``AssetFilter``: keyword, collection, tags, media type, sort."""
    from keepstack.search import AssetFilter

    roll = rng.random()
    if roll < 0.40:
        q = rng.choice(_P8_FIXED_QUERIES)
    elif roll < 0.60:
        q = rng.choice(_P8_WORDS)
    elif roll < 0.90:
        word = rng.choice(_P8_WORDS)
        q = word[: rng.randint(2, len(word))]
    else:
        q = " ".join(rng.choice(_P8_WORDS) for _ in range(rng.randint(2, 3)))

    collection_id = rng.choice([None, None, None, None, *collection_ids, 999999])
    media_type = rng.choice([None, None, None, None, "image", "document", "video"])
    # bulk tags are common; scenario tags and an unknown tag are rare / empty
    bulk_tags = [t for t in tag_names if t.startswith("bulk-")]
    tag_pool = [*bulk_tags, *bulk_tags, *bulk_tags, *tag_names, "no-such-tag"]
    include = tuple(sorted(set(rng.choices(tag_pool, k=rng.choice((0, 0, 0, 0, 1, 1, 2))))))
    exclude = tuple(sorted(set(rng.choices(tag_pool, k=rng.choice((0, 0, 0, 0, 0, 1, 1))))))
    return AssetFilter(
        q=q, collection_id=collection_id, include_tags=include,
        exclude_tags=exclude, media_type=media_type, sort=sort,
    )


def _p8_cases(seed: int, tag_names: list, collection_ids: list) -> list:
    """``(filter, page_size)`` pairs for ``seed``; sorts rotate so all four recur."""
    rng = random.Random(seed)
    return [
        (_p8_random_filter(rng, tag_names, collection_ids, _P8_SORTS[i % len(_P8_SORTS)]),
         rng.randint(1, 200))
        for i in range(P8_CASES_PER_SEED)
    ]


def _p8_context(db: BulkDb):
    """Oracle model, tag names and collection ids of the read-only ``bulk_db``."""
    from keepstack.db import get_conn

    from .oracle import load_model

    conn = get_conn()
    model = load_model(conn)
    tag_names = [r["name"] for r in conn.execute("SELECT name FROM tags ORDER BY id")]
    collection_ids = sorted(db.collection_ids.values())
    return model, tag_names, collection_ids


@pytest.mark.parametrize("seed", P8_SEEDS)
def test_property_8_export_equals_paged_list_and_csv_row_count(bulk_db, seed):
    """Property 8: export uuids == concatenated pages; CSV data rows == |M(f)|.

    **Validates: Requirements 10.1, 10.3, 10.4, 10.12**
    """
    from dataclasses import replace

    from keepstack.export import render_csv
    from keepstack.search import export_rows

    from .oracle import oracle

    model, tag_names, collection_ids = _p8_context(bulk_db)
    cases = _p8_cases(seed, tag_names, collection_ids)
    assert len(cases) == P8_CASES_PER_SEED

    failures = []
    for i, (f, page_size) in enumerate(cases):
        where = "seed=%d case=%d page_size=%d filter=%r" % (seed, i, page_size, f)

        total, paged = _walk_pages(f, page_size)

        rows = export_rows(f)
        exported = [r["uuid"] for r in rows]
        data = render_csv(rows)
        parsed = _parse(data.decode("utf-8"))
        csv_uuids = [r[0] for r in parsed[1:]]

        # |M(f)| from the independent oracle (set + count; sequence for newest/oldest)
        expected_set = oracle(model, replace(f, sort="newest"))
        problems = []
        if exported != paged:
            problems.append("export uuids != concatenated pages (export %d, pages %d)"
                            % (len(exported), len(paged)))
        if len(paged) != total or len(set(paged)) != len(paged):
            problems.append("pages hold %d uuids (%d distinct) for total %d"
                            % (len(paged), len(set(paged)), total))
        if parsed[0] != HEADER:
            problems.append("header row is %r" % (parsed[0],))
        if len(parsed) - 1 != total or csv_uuids != paged:
            problems.append("CSV has %d data rows / uuids differ; |M(f)| = %d"
                            % (len(parsed) - 1, total))
        if total != len(expected_set) or set(paged) != set(expected_set):
            problems.append("oracle |M(f)| = %d, set equal = %s"
                            % (len(expected_set), set(paged) == set(expected_set)))
        if f.sort in ("newest", "oldest") and paged != oracle(model, f):
            problems.append("sequence differs from the oracle's %s order" % f.sort)
        if problems:
            failures.append(where + "\n  " + "\n  ".join(problems))
            if len(failures) >= 3:
                break
    assert not failures, "export is not consistent with the list:\n" + "\n".join(failures)


def test_property_8_generator_is_not_trivial(bulk_db):
    """The 120 random combinations really exercise paging and every sort."""
    from keepstack.search import find_page

    model, tag_names, collection_ids = _p8_context(bulk_db)
    cases = [c for seed in P8_SEEDS for c in _p8_cases(seed, tag_names, collection_ids)]
    assert len(cases) >= 100

    assert {f.sort for f, _ in cases} == set(_P8_SORTS)
    assert min(n for _, n in cases) < 20 and max(n for _, n in cases) > 150

    multi_page = non_empty = empty = 0
    for f, n in cases:
        total, _ = find_page(f, 1, 0)
        non_empty += total > 0
        empty += total == 0
        multi_page += total > n
    print("\n[p8] cases=%d non_empty=%d empty=%d multi_page=%d" % (len(cases), non_empty, empty, multi_page))
    assert non_empty >= 50, non_empty
    assert empty >= 5, empty
    assert multi_page >= 20, multi_page


# ============================================== Property 9: CSV round trip
# Feature: quiz-filter-sort-export, Property 9: CSV 往返
# **Validates: Requirements 11.9, 12.2, 12.3, 12.4**
#
# For random field strings (commas, quotes, \n / \r\n / \r, Chinese, emoji,
# leading = + - @ TAB CR, empty, whitespace-only, very long) rendered by
# ``render_csv`` and read back with ``csv.reader``:
#   (a) default config: every cell is byte-for-byte what was written, and the
#       tags cell splits back to the original list (tags without "|");
#   (b) CSV_FORMULA_GUARD=True: cells starting with = + - @ TAB CR read back as
#       "'" + value, all other cells are unchanged;
#   (c) zero rows: exactly one line, the header;
#   (d) bom=True and bom=False parse to the same table.
# Tags that themselves contain "|" are a documented limitation: the joined
# cell is ambiguous, so only that ambiguity is asserted for them.
# Every case is seeded (random.Random(seed)); failures print seed and row.
P9_SEEDS = list(range(9000, 9160))     # 160 cases per property (>= 150)

_P9_COLUMNS = ("uuid", "title", "description", "filename", "media_type", "tags", "created_at")
_P9_LEADS = ("=", "+", "-", "@", "\t", "\r")
_P9_EDGE = [
    "", " ", "   ", "\t", "\r", "\n", "\r\n", "\t\t \n", "\u00a0", "\u3000",
    ",", '"', '""', '","', "a,b", 'say "hi"', "line1\nline2", "line1\r\nline2",
    "line1\rline2", "trailing\n", "trailing\r\n", "trailing\r", "\n\n",
    "中文", "港口，终稿", "中文,带逗号", "😀", "👨\u200d👩\u200d👧\u200d👦", "🇨🇳 flag", "\ufeff", "\ufeffabc",
    "=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1", "\r\n=1", "=", "+", "-", "@",
    "'=1", "'", " =1", "\n=1", "x=1", "=cmd|' /C calc'!A0", '="x"', "-neg,x", "a|b",
    "=" * 1000, "a" * 50000, "中文,\"\r\n=" * 5000, "😀\n" * 20000,
]
_P9_PIECES = [
    "中", "文", "港口", "，", ",", ",", '"', '"', "\n", "\r\n", "\r", "\t", " ", " ",
    "a", "Z", "9", "x1", "😀", "🎬", "é", "ß", "'", "|", "=", "+", "-", "@", "",
]


def _p9_clip(value, limit: int = 120) -> str:
    text = repr(value)
    return text if len(text) <= limit else "%s...(+%d chars)" % (text[:limit], len(text) - limit)


def _p9_field(rng: random.Random) -> str:
    kind = rng.random()
    if kind < 0.25:
        return rng.choice(_P9_EDGE)
    if kind < 0.45:
        return rng.choice(_P9_LEADS) + "".join(rng.choice(_P9_PIECES) for _ in range(rng.randint(0, 6)))
    if kind < 0.50:
        return rng.choice(["a", "中", ',"\n', "😀", "=+"]) * rng.randint(2000, 30000)
    if kind < 0.58:
        return "".join(rng.choice([" ", "\t", "\n", "\r", "\r\n", "\u00a0"]) for _ in range(rng.randint(1, 5)))
    return "".join(rng.choice(_P9_PIECES) for _ in range(rng.randint(0, 10)))


def _p9_tag(rng: random.Random, *, allow_pipe: bool = False) -> str:
    tag = _p9_field(rng)
    if len(tag) > 300:
        tag = tag[:300]
    if not allow_pipe:
        tag = tag.replace("|", "")
    return tag or rng.choice(["t", "中文", "-neg", "=x"])


def _p9_rows(seed: int, *, allow_pipe_tags: bool = False) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    for i in range(rng.randint(1, 6)):
        row = {col: _p9_field(rng) for col in _P9_COLUMNS if col != "tags"}
        # Deterministic coverage: seed N always carries edge string N somewhere.
        if i == 0:
            row[rng.choice([c for c in _P9_COLUMNS if c != "tags"])] = _P9_EDGE[seed % len(_P9_EDGE)]
        row["tags"] = [_p9_tag(rng, allow_pipe=allow_pipe_tags) for _ in range(rng.randint(0, 4))]
        rows.append(row)
    return rows


def _p9_expected(row: dict) -> list[str]:
    return [row["uuid"], row["title"], row["description"], row["filename"],
            row["media_type"], "|".join(row["tags"]), row["created_at"]]


def _p9_check_table(seed: int, label: str, rows: list[dict], parsed: list[list[str]], expected: list[list[str]]) -> None:
    """Compare cell by cell; the message carries the seed and the offending row."""
    if parsed[:1] != [HEADER]:
        raise AssertionError("seed=%d %s: header row is %s" % (seed, label, _p9_clip(parsed[:1])))
    body = parsed[1:]
    if len(body) != len(expected):
        raise AssertionError("seed=%d %s: %d data rows read back, %d written; rows=%s" % (
            seed, label, len(body), len(expected), _p9_clip(rows, 600)))
    for i, (got_row, want_row) in enumerate(zip(body, expected)):
        if len(got_row) != len(_P9_COLUMNS):
            raise AssertionError("seed=%d %s row=%d: %d cells read back; row=%s" % (
                seed, label, i, len(got_row), _p9_clip(rows[i], 600)))
        for col, got, want in zip(_P9_COLUMNS, got_row, want_row):
            if got != want:
                raise AssertionError("seed=%d %s row=%d column=%s: wrote %s, expected %s, read %s; row=%s" % (
                    seed, label, i, col, _p9_clip(rows[i][col] if col != "tags" else rows[i]["tags"]),
                    _p9_clip(want), _p9_clip(got), _p9_clip(rows[i], 600)))


@pytest.mark.parametrize("seed", P9_SEEDS)
def test_property_9_default_round_trip_is_verbatim(seed):
    """(a) Req 11.9, 12.2: with the guard off, every cell reads back unchanged."""
    from keepstack import export as export_module

    assert export_module.CSV_FORMULA_GUARD is False       # the default configuration
    rows = _p9_rows(seed)
    data = export_module.render_csv(rows)
    assert not data.startswith(BOM)
    parsed = _parse(data.decode("utf-8"))
    _p9_check_table(seed, "default", rows, parsed, [_p9_expected(r) for r in rows])
    for i, (r, cells) in enumerate(zip(rows, parsed[1:])):
        back = cells[5].split("|") if cells[5] else []
        assert back == r["tags"], "seed=%d row=%d: tags %s came back as %s" % (
            seed, i, _p9_clip(r["tags"]), _p9_clip(back))


@pytest.mark.parametrize("seed", P9_SEEDS)
def test_property_9_guard_on_prefixes_only_formula_cells(seed, monkeypatch):
    """(b) Req 12.3, 12.4: guard on -> "'" + value for = + - @ TAB CR leads, others verbatim."""
    from keepstack import export as export_module

    monkeypatch.setattr(export_module, "CSV_FORMULA_GUARD", True)
    rows = _p9_rows(seed)
    parsed = _parse(export_module.render_csv(rows).decode("utf-8"))
    expected = [[("'" + c) if c.startswith(_P9_LEADS) else c for c in _p9_expected(r)] for r in rows]
    _p9_check_table(seed, "guard-on", rows, parsed, expected)


def test_property_9_guard_covers_each_lead_character_and_leaves_lookalikes(monkeypatch):
    """(b) Fixed examples: all six leads are prefixed; near misses are not."""
    from keepstack import export as export_module

    monkeypatch.setattr(export_module, "CSV_FORMULA_GUARD", True)
    cases = {lead + "rest": "'" + lead + "rest" for lead in _P9_LEADS}
    cases.update({"": "", " =1": " =1", "\n=1": "\n=1", "x=1": "x=1", "'=1": "'=1", "'": "'", "中=1": "中=1"})
    rows = [{"uuid": "u", "title": s, "description": "", "filename": "f", "media_type": "image",
             "tags": [], "created_at": "t"} for s in cases]
    parsed = _parse(export_module.render_csv(rows).decode("utf-8"))
    assert [r[1] for r in parsed[1:]] == list(cases.values())


@pytest.mark.parametrize("zero_rows", [[], iter(()), (r for r in ())], ids=["list", "iterator", "generator"])
@pytest.mark.parametrize("guard", [False, True])
@pytest.mark.parametrize("bom", [False, True])
def test_property_9_zero_rows_yield_exactly_one_header_line(zero_rows, guard, bom, monkeypatch):
    """(c) Req 11.9: no rows -> exactly one line, the header (any switch combination)."""
    from keepstack import export as export_module

    monkeypatch.setattr(export_module, "CSV_FORMULA_GUARD", guard)
    data = export_module.render_csv(zero_rows, bom=bom)
    line = ",".join(HEADER).encode("ascii") + b"\r\n"
    assert data == (BOM + line if bom else line)
    assert data.count(b"\n") == 1 and data.count(b"\r") == 1
    assert _parse(data.decode("utf-8-sig")) == [HEADER]


@pytest.mark.parametrize("seed", P9_SEEDS)
def test_property_9_bom_and_plain_parse_identically(seed, monkeypatch):
    """(d) Req 11.9: bom=True only prepends the three BOM bytes; the parsed table is the same."""
    from keepstack import export as export_module

    rows = _p9_rows(seed)
    for guard in (False, True):
        monkeypatch.setattr(export_module, "CSV_FORMULA_GUARD", guard)
        plain = export_module.render_csv(rows, bom=False)
        with_bom = export_module.render_csv(rows, bom=True)
        assert with_bom == BOM + plain, "seed=%d guard=%s: bom output is not BOM + plain output" % (seed, guard)
        table_plain = _parse(plain.decode("utf-8"))
        table_bom = _parse(with_bom.decode("utf-8-sig"))
        assert table_bom == table_plain, "seed=%d guard=%s: tables differ; rows=%s" % (seed, guard, _p9_clip(rows, 600))
        assert table_bom[0] == HEADER


@pytest.mark.parametrize("seed", P9_SEEDS[:40])
def test_property_9_pipe_inside_a_tag_is_the_documented_ambiguity(seed):
    """Req 11.9 (limitation): a tag containing "|" is written verbatim but cannot be split back."""
    from keepstack import export as export_module

    rng = random.Random(seed)
    rows = _p9_rows(seed, allow_pipe_tags=True)
    for r in rows:
        r["tags"].insert(rng.randint(0, len(r["tags"])), "%s|%s" % (_p9_tag(rng), _p9_tag(rng)))
    parsed = _parse(export_module.render_csv(rows).decode("utf-8"))
    assert len(parsed) == len(rows) + 1
    for i, (r, cells) in enumerate(zip(rows, parsed[1:])):
        # The cell is still the plain join, so the other columns are unaffected ...
        assert cells[5] == "|".join(r["tags"]), "seed=%d row=%d" % (seed, i)
        assert cells[:5] + cells[6:] == _p9_expected(r)[:5] + _p9_expected(r)[6:]
        # ... but splitting yields more parts than tags: the round trip is ambiguous.
        assert cells[5].split("|") != r["tags"], "seed=%d row=%d" % (seed, i)
    # Concretely: ["a|b"] and ["a", "b"] render to the same bytes.
    one = [{"uuid": "u", "title": "", "description": "", "filename": "f", "media_type": "", "tags": ["a|b"], "created_at": "t"}]
    two = [dict(one[0], tags=["a", "b"])]
    assert export_module.render_csv(one) == export_module.render_csv(two)


def test_property_9_generator_is_not_trivial():
    """The seeded inputs really contain every awkward class, so the properties above bite."""
    cells = [c for seed in P9_SEEDS for r in _p9_rows(seed) for c in _p9_expected(r)]
    assert len(P9_SEEDS) >= 150
    assert {lead for c in cells for lead in _P9_LEADS if c.startswith(lead)} == set(_P9_LEADS)
    assert any(c == "" for c in cells)
    assert any(c and not c.strip() for c in cells)                       # whitespace only
    assert any(len(c) >= 20000 for c in cells)                            # very long
    for needle in (",", '"', "\r\n", "😀", "中"):
        assert any(needle in c for c in cells), needle
    assert any("\n" in c.replace("\r\n", "") for c in cells)              # lone LF
    assert any("\r" in c.replace("\r\n", "") for c in cells)              # lone CR
    assert any(c.startswith(_P9_LEADS) is False and c[:1] in " '" for c in cells if c)
    # Deterministic: the same seed always yields the same rows.
    assert _p9_rows(P9_SEEDS[0]) == _p9_rows(P9_SEEDS[0])
    assert _p9_rows(P9_SEEDS[0]) != _p9_rows(P9_SEEDS[1])
