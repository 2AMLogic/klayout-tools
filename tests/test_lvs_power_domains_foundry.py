"""Issue #8996's own reproducer, on the real ``gf180mcu_fd_io__dvdd`` cell.

A top with two instances of the foundry IO cell, abstracted, against a
gate-level reference: every supply pin of each instance sits on an island of
its own, so the consistency check reports three ``power.inconsistent_pin_net``
findings and no declaration available before #8996 reached ``match``.
``domains`` declares the second instance a domain of its own. Skips without a
gf180mcu install (``$PDK_ROOT`` or the ciel store), like the other foundry
controls.
"""

import json
import os
from glob import glob
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs

_CELL = "gf180mcu_fd_io__dvdd"
_IO_GDS = "gf180mcuD/libs.ref/gf180mcu_fd_io/gds/gf180mcu_fd_io.gds"
_TOP_V = """
module top();
  gf180mcu_fd_io__dvdd a ();
  gf180mcu_fd_io__dvdd b ();
endmodule
"""
_PINS = ("DVDD", "DVSS", "VSS")
#: The second pad, declared a domain of its own per supply pin: each entry is
#: anchored on the pad's own pin, which names its unlabelled island.
_SECOND_PAD = [
    {
        "pin": pin,
        "instances": f"{_CELL}_1",
        "net": {"same_as": {"instance": f"{_CELL}_1", "pin": pin}},
    }
    for pin in _PINS
]


def _pdk_file(relative: str) -> str | None:
    roots = [os.environ.get("PDK_ROOT"), os.path.expanduser("~/.ciel")]
    for root in filter(None, roots):
        hits = sorted(glob(f"{root}/**/{relative}", recursive=True))
        if hits:
            return hits[-1]
    return None


_GDS = _pdk_file(_IO_GDS)
#: The install root the variant directory sits in: the request's ``pdk_root``.
_PDK_ROOT = str(Path(_GDS).parents[len(_IO_GDS.split("/")) - 2]) if _GDS else None

pytestmark = pytest.mark.skipif(_GDS is None, reason="gf180mcuD PDK not installed")


def _two_pads(path: Path, *, strapped: bool = False) -> str:
    """Step 1 of the issue: a new top cell with two instances of the IO cell
    200 um apart, nothing else drawn -- or, strapped, a ``TopMetal1`` bar
    joining the pads' ``DVDD`` bands, so both ride one net."""
    library = kdb.Layout()
    library.read(_GDS)
    layout = kdb.Layout()
    layout.dbu = library.dbu
    cell = layout.create_cell(_CELL)
    cell.copy_tree(library.cell(_CELL))
    top = layout.create_cell("top")
    for x in (0, 200000):
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
    if strapped:
        top.shapes(layout.layer(81, 0)).insert(kdb.Box(70000, 336000, 205000, 339000))
    layout.write(str(path))
    return str(path)


def _request(tmp_path: Path, gds: str, **options) -> str:
    top_v = tmp_path / "top.v"
    top_v.write_text(_TOP_V)
    return json.dumps(
        {
            "layout": {
                "file": gds,
                "deck": "gf180mcu",
                "top": "top",
                "abstract_cells": ["gf180mcu_fd_io__*"],
            },
            "reference": {
                "netlist": str(top_v),
                "form": "gate-level-verilog",
                "top": "top",
                "library": "gf180mcu_fd_io",
                "pdk": "gf180mcuD",
                "pdk_root": _PDK_ROOT,
            },
            "options": options,
        }
    )


def _power(tmp_path: Path, *, strapped=False, **options):
    tmp_path.mkdir(parents=True, exist_ok=True)
    gds = _two_pads(tmp_path / "two_pads.gds", strapped=strapped)
    return run_lvs(_request(tmp_path, gds, **options))["power_connectivity"]


def test_reproducer_without_domains_is_three_inconsistent_pins(tmp_path):
    """The issue's table, first and last rows: omitted, one finding per supply
    pin with one instance on each of two anonymous nets; `false`, unchecked."""
    power = _power(tmp_path / "omitted")
    assert power["status"] == "mismatch"
    assert power["instance_count"] == 2
    assert power["power_pins"] == list(_PINS)
    assert {f["pin"] for f in power["findings"]} == set(_PINS)
    for finding in power["findings"]:
        assert finding["rule"] == "power.inconsistent_pin_net"
        assert [g["instance_count"] for g in finding["nets"]] == [1, 1]
    assert (
        _power(tmp_path / "disabled", power_connectivity=False)["status"] == "unchecked"
    )


def test_second_pad_declared_its_own_domain_matches(tmp_path):
    """AC: the same layout reaches `match` from a request that spells no
    anonymous `$N`."""
    request = _request(
        tmp_path,
        _two_pads(tmp_path / "two_pads.gds"),
        power_connectivity={"domains": _SECOND_PAD},
    )
    assert "$" not in request
    power = run_lvs(request)["power_connectivity"]
    assert power["status"] == "match"
    assert power["findings"] == []
    assert power["expected_nets"] is None
    assert power["unmatched_domains"] == []


def test_strapped_pads_are_a_merged_domain(tmp_path):
    """AC negative control: with both pads on one ``DVDD`` net the same
    declaration reports the merged domain -- which the consistency check
    alone reads as one clean domain."""
    power = _power(
        tmp_path / "declared",
        strapped=True,
        power_connectivity={"domains": _SECOND_PAD},
    )
    assert power["status"] == "mismatch"
    assert [(f["rule"], f["pin"], f["domain_index"]) for f in power["findings"]] == [
        ("power.merged_domains", "DVDD", 0)
    ]
    assert power["findings"][0]["nets"][0]["instance_count"] == 2
    undeclared = _power(tmp_path / "undeclared", strapped=True)["findings"]
    assert "DVDD" not in {f["pin"] for f in undeclared}
