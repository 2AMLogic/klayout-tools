"""What item 11 also requires of a ``--from-def`` PDN citation (issue
#11569): its ``from_def`` block, the checked top cell, a measured grid for
every declared supply, and unchanged artifacts.

The hand-built response and report writers are
``tests/test_signoff_routed_def_pdn.py``'s.
"""

from __future__ import annotations

import pytest

from klayout_tools.signoff import build_tier_report
from test_signoff import (
    ERC_SUPPLY_SPEC,
    _hash_of,
    _item_11,
    _manifest,
)
from test_signoff_routed_def_pdn import (
    FROM_DEF_ENVELOPE,
    _erc_part,
    _gds,
    _grade,
    _lvs_part,
    _pdn_part,
)

# --------------------------------------------------------------------------- #
# What the tie also requires: the block, the checked cell, the supplies
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("block", ["omitted", None], ids=["omitted", "null"])
def test_item_11_requires_the_from_def_block_of_a_merge_stage_part(tmp_path, block):
    envelope = {**FROM_DEF_ENVELOPE, "from_def": block}
    if block == "omitted":
        del envelope["from_def"]

    item = _item_11(_grade(tmp_path, pdn=envelope, erc_layout_hash="sha256:other"))

    assert item["reason"] == "def_gds_unverified"
    assert item["detail"]["routed_def"]["problem"] == "no_from_def_block"


def test_item_11_unmet_when_the_reports_checked_another_top_cell(tmp_path):
    """One file, one digest, two top cells: the grid was measured for `gcd`,
    the electrical reports ran on `other`."""
    evidence = [
        _erc_part(tmp_path, top="other"),
        _lvs_part(tmp_path, top="other"),
        _pdn_part(tmp_path),
    ]
    item = _item_11(
        build_tier_report(_manifest(kind="digital", evidence={"11": evidence}))
    )

    assert item["reason"] == "def_gds_mismatch"
    assert item["detail"]["routed_def"]["gds_top_cell"] == "gcd"
    assert item["detail"]["routed_def"]["cited_tops"] == {
        "erc": "other",
        "lvs": "other",
    }


def test_item_11_unverified_when_no_compared_cell_is_recorded(tmp_path):
    gds = _gds()
    del gds["top_cell"]
    envelope = {
        **FROM_DEF_ENVELOPE,
        "from_def": {**FROM_DEF_ENVELOPE["from_def"], "gds": gds},
    }

    item = _item_11(_grade(tmp_path, pdn=envelope))

    assert item["reason"] == "def_gds_unverified"
    assert item["detail"]["routed_def"]["problem"] == "no_layout_top"


def _measured(*nets: str) -> dict:
    power = FROM_DEF_ENVELOPE["power"]
    special = [{"name": name, "stripe_segments": 2, "vias": 4} for name in nets]
    placed = {**power["placed"], "special_nets": special}
    return {**FROM_DEF_ENVELOPE, "power": {**power, "placed": placed}}


def test_item_11_unmet_when_a_declared_supply_has_no_measured_grid(tmp_path):
    item = _item_11(_grade(tmp_path, pdn=_measured("VPWR")))

    assert item["reason"] == "no_pdn"
    assert item["detail"]["supplies_without_grid"] == ["VGND"]


def test_item_11_covers_a_supply_through_its_declared_alias(tmp_path):
    spec = {
        **ERC_SUPPLY_SPEC,
        "nets": [
            {**net, "same_net_as": "VSS"} if net["name"] == "VGND" else net
            for net in ERC_SUPPLY_SPEC["nets"]
        ]
        + [{"name": "VSS", "kind": "supply"}],
    }

    item = _item_11(_grade(tmp_path, pdn=_measured("VPWR", "VSS"), spec=spec))

    assert item["reason"] != "no_pdn", item["detail"]


def _on_disk(tmp_path, *, portable: bool) -> tuple[dict, dict]:
    """A response naming a real DEF and GDS in ``tmp_path``'s checkout."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / "gcd.def").write_text("DESIGN gcd ;\n", encoding="utf-8")
    (tmp_path / "gcd.gds").write_bytes(b"committed stream")
    files = {name: tmp_path / f"gcd.{name}" for name in ("def", "gds")}
    hashes = {name: _hash_of(path) for name, path in files.items()}
    paths = {
        name: {"path": path.name, "scope": "repo"} if portable else str(path)
        for name, path in files.items()
    }
    envelope = {
        **FROM_DEF_ENVELOPE,
        "from_def": {
            "def_path": paths["def"],
            "def_content_hash": hashes["def"],
            "gds": _gds(path=paths["gds"], content_hash=hashes["gds"]),
        },
    }
    return envelope, files


@pytest.mark.parametrize("portable", [False, True], ids=["absolute", "portable"])
@pytest.mark.parametrize("changed", [None, "def", "gds"])
def test_item_11_rechecks_both_recorded_artifacts(tmp_path, portable, changed):
    envelope, files = _on_disk(tmp_path, portable=portable)
    cited = envelope["from_def"]["gds"]["content_hash"]
    if changed:
        files[changed].write_bytes(b"something else")

    item = _item_11(
        _grade(tmp_path, pdn=envelope, erc_layout_hash=cited, lvs_layout_hash=cited)
    )

    if changed is None:
        assert item["status"] == "met", item["detail"]
    else:
        assert item["reason"] == "stale_evidence"
        assert item["detail"]["routed_def"]["problem"] == f"{changed}_changed"
