"""The ``routed_def`` block under ``klt signoff --check`` (issue #11569).

``--check`` re-grades a manifest and diffs the result against a committed tier
report. The two *paths* a ``routed_def`` block names are where the artifacts
sat on the producing host, so they are excluded from that diff -- a report
re-verified on another host reproduces -- while the content hashes beside
them stay compared, since they are the identity the verdict rests on. The
cross-module pattern ``test_signoff_reference_drift_check`` uses; fixtures
from ``test_signoff_routed_def_pdn``.
"""

from __future__ import annotations

import json

from klayout_tools._report_verify import LIST_ITEM
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_power_delivery_routed_def import (
    ROUTED_DEF_REPORT_PATHS,
)
from test_signoff import _manifest, _write
from test_signoff_routed_def_pdn import (
    FROM_DEF_ENVELOPE,
    LAYOUT_HASH,
    _erc_part,
    _gds,
    _item_11,
    _lvs_part,
    _pdn_part,
)


def _evidence(tmp_path, *, pdn=None) -> list:
    return [_erc_part(tmp_path), _lvs_part(tmp_path), _pdn_part(tmp_path, pdn)]


def _grouped_evidence(tmp_path) -> list:
    return [
        [
            _erc_part(tmp_path, prefix=prefix),
            _lvs_part(tmp_path, prefix=prefix),
            _pdn_part(tmp_path, name=f"{prefix}-pdn"),
        ]
        for prefix in ("a", "b")
    ]


def _routed_def_path_sites(value, path=()) -> set[tuple[str, ...]]:
    """Every path a `def_path`/`gds_path` key sits at *under* a
    ``routed_def`` block, in the ``LIST_ITEM`` spelling the exclusion uses."""
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if path and path[-1] == "routed_def" and key in ("def_path", "gds_path"):
                found.add((*path, key))
            found |= _routed_def_path_sites(item, (*path, key))
    elif isinstance(value, list):
        for item in value:
            found |= _routed_def_path_sites(item, (*path, LIST_ITEM))
    return found


def _check(tmp_path, committed: dict, evidence: list) -> dict:
    (tmp_path / "out").mkdir(exist_ok=True)
    return check_tier_report(
        _write(tmp_path / "out", "committed.json", committed),
        _manifest(kind="digital", evidence={"11": evidence}),
    )


def test_check_exclusion_covers_every_routed_def_path_in_a_built_report(tmp_path):
    """The sites are read off reports the grader actually builds -- a met
    citation, a grouped citation's per-group entries, and an unmet item's
    ``detail`` -- not restated from the constant, so a missed site cannot hide
    behind a test of the constant."""
    unmatched = {
        **FROM_DEF_ENVELOPE,
        "from_def": {**FROM_DEF_ENVELOPE["from_def"], "gds": _gds(matches_def=False)},
    }
    sites = set()
    for evidence in (
        _evidence(tmp_path),
        _grouped_evidence(tmp_path),
        _evidence(tmp_path, pdn=unmatched),
    ):
        report = build_tier_report(_manifest(kind="digital", evidence={"11": evidence}))
        sites |= _routed_def_path_sites(report)

    assert sites == ROUTED_DEF_REPORT_PATHS


def test_check_drops_the_paths_and_keeps_the_hashes(tmp_path):
    """A committed report whose ``routed_def`` paths name another host's
    layout reproduces; one whose GDS hash differs does not."""
    evidence = _evidence(tmp_path)
    fresh = build_tier_report(_manifest(kind="digital", evidence={"11": evidence}))
    elsewhere = json.loads(json.dumps(fresh))
    routed = _item_11(elsewhere)["citation"]["power_delivery"]["routed_def"]
    assert routed["gds_content_hash"] == LAYOUT_HASH
    routed["def_path"] = "/other/host/gcd.def"
    routed["gds_path"] = "/other/host/gcd.gds"

    assert _check(tmp_path, elsewhere, evidence)["status"] == "match"

    routed["gds_content_hash"] = "sha256:anotherLayout"
    assert _check(tmp_path, elsewhere, evidence)["status"] == "drifted"
