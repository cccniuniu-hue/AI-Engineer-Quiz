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
