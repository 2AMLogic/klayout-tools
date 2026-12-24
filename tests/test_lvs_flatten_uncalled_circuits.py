"""Issue #10816: a flatten names the circuits nothing instantiates instead of
counting them as top-level circuits.

``Netlist.flatten()`` inlines only what something calls. Beside the top it
leaves every uncalled circuit -- a device-less fill or tap cell, which the
inline extraction keeps for its nets or pin text but writes no instance call
for, or an unrelated circuit of a SPICE file -- and ``topology.flattened``
counted each as a further top-level circuit, naming none: "5 circuit(s) were
collapsed into 4 top-level circuit(s)" for a block with exactly one top.

Every layout below collapses to ``_FLAT_INVERTER``, the reference each
compare runs against. ``_LEAF_LAYOUT`` is the plain design: a called leaf
under ``top``. ``_FILLER_LAYOUT`` adds three device-less cells nothing calls.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_combine import _flatten_netlist_safely
from klayout_tools.lvs_flatten import uncalled_survivors
from klayout_tools.lvs_layout_stage import _stack_normalise

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LEAF = """
.subckt inv a y vdd vss
m0 y a vss vss nfet W=1U L=0.15U
m1 y a vdd vdd pfet W=1U L=0.15U
.ends
"""

_LEAF_LAYOUT = (
    _LEAF
    + """
.subckt top a y vdd vss
x1 a y vdd vss inv
.ends
"""
)

_FILLERS = """
.subckt fill vdd vss
.ends
.subckt tap vdd vss
.ends
.subckt decap vdd vss
.ends
"""

_FILLER_LAYOUT = (
    _LEAF
    + _FILLERS
    + """
.subckt top a y vdd vss
x1 a y vdd vss inv
.ends
"""
)

_FLAT_INVERTER = """
.subckt top a y vdd vss
m0 y a vss vss nfet W=1U L=0.15U
m1 y a vdd vdd pfet W=1U L=0.15U
.ends
"""

_FLAT_LAYOUT_WITH_FILLERS = _FILLERS + _FLAT_INVERTER

_PRUNED = "pruned before the compare"
_NAMED = (
    f"3 circuit(s) that nothing instantiates are {_PRUNED}: "
    "DECAP, FILL, TAP (no devices)"
)


def _flat_lvs(tmp_path: Path, layout: str, **options: Any) -> dict[str, Any]:
    """``flatten_layout`` on a pre-extracted layout netlist."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "layout.spice").write_text(layout)
    (tmp_path / "ref.spice").write_text(_FLAT_INVERTER)
    request: dict[str, Any] = {
        "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "top"},
        "reference": {"netlist": str(tmp_path / "ref.spice"), "top": "top"},
        "options": {"flatten_layout": True, **options},
    }
    return run_lvs(json.dumps(request))


def _flattened(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in report["mismatches"] if m["category"] == "topology.flattened"]


def _other(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in report["mismatches"] if m["category"] != "topology.flattened"]


def _paired(report: dict[str, Any]) -> set[tuple[str, str]]:
    """``(layout circuit, reference circuit)`` the comparer actually paired."""
    return {
        (e["layout_circuit"], e["reference_circuit"])
        for e in report["net_correspondence"]
        if e["layout_circuit"] and e["reference_circuit"]
    }


def _read(tmp_path: Path, name: str, text: str) -> kdb.Netlist:
    path = tmp_path / name
    path.write_text(text)
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    return netlist


def _opts(**overrides: Any) -> SimpleNamespace:
    settings = {
        "normalize_stacks": True,
        "flatten_layout": True,
        "flatten_reference": False,
        "finfet_layout": False,
    }
    return SimpleNamespace(**{**settings, **overrides})


def test_a_netlist_without_uncalled_circuits_reads_as_before(tmp_path):
    """Nothing instantiates nothing here: the description is the one issued
    before issue #10816, word for word."""
    (entry,) = _flattened(_flat_lvs(tmp_path, _LEAF_LAYOUT))
    assert entry["description"] == (
        "options.flatten_layout flattened the layout netlist before comparing: "
        "2 circuit(s) were collapsed into 1 top-level circuit(s), substituting "
        "every subcircuit-call instance in place -- this compare verified "
        "topology only after removing the original hierarchy boundaries on "
        'this side (see docs/cli/lvs.md, "topology.flattened")'
    )


def test_the_uncalled_cells_change_nothing_but_that_sentence(tmp_path):
    """``status``, every other entry and the circuits compared are those of
    the same design without the uncalled cells."""
    with_fillers = _flat_lvs(tmp_path / "fillers", _FILLER_LAYOUT)
    without = _flat_lvs(tmp_path / "plain", _LEAF_LAYOUT)
    assert with_fillers["status"] == without["status"] == "match"
    assert with_fillers["counts"] == without["counts"]
    assert with_fillers["category_counts"] == without["category_counts"]
    assert _paired(with_fillers) == _paired(without) == {("TOP", "TOP")}
    assert _other(with_fillers) == _other(without)
    assert _NAMED in _flattened(with_fillers)[0]["description"]
    assert _PRUNED not in _flattened(without)[0]["description"]


def test_nothing_to_flatten_still_adds_no_entry(tmp_path):
    """A top that is already flat beside the uncalled cells has nothing to
    collapse, so the side is disclosed not at all, exactly as before."""
    report = _flat_lvs(tmp_path, _FLAT_LAYOUT_WITH_FILLERS)
    assert report["status"] == "match"
    assert "topology.flattened" not in report["category_counts"]


def test_an_uncalled_circuit_with_devices_is_not_called_device_less(tmp_path):
    """A SPICE file may hold unrelated uncalled circuits that do carry
    devices; they are named apart from the device-less ones."""
    layout = _FILLER_LAYOUT.replace(
        ".subckt decap vdd vss\n.ends\n",
        ".subckt decap vdd vss\nm0 vdd vdd vss vss nfet W=1U L=0.15U\n.ends\n",
    )
    (entry,) = _flattened(_flat_lvs(tmp_path, layout))
    assert (
        f"3 circuit(s) that nothing instantiates are {_PRUNED}: "
        "FILL, TAP (no devices) and DECAP (with devices) -- " in entry["description"]
    )
    assert "(no devices)" not in entry["description"].split("(with devices)")[-1]


def test_the_reference_side_names_its_own_uncalled_circuits(tmp_path):
    """``flatten_reference`` discloses the uncalled circuits of a
    hierarchical reference the same way."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "layout.spice").write_text(_FLAT_INVERTER)
    (tmp_path / "ref.spice").write_text(_FILLER_LAYOUT)
    report = run_lvs(
        json.dumps(
            {
                "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "top"},
                "reference": {"netlist": str(tmp_path / "ref.spice"), "top": "top"},
                "options": {"flatten_reference": True},
            }
        )
    )
    (entry,) = _flattened(report)
    assert entry["side"] == "reference"
    assert _NAMED in entry["description"]
    assert report["status"] == "match"


def test_normalize_stacks_path_names_the_uncalled_cells(tmp_path):
    """With ``options.normalize_stacks`` the layout flatten is deferred to
    ``_stack_normalise``; it names the cells the same way."""
    layout = _read(tmp_path, "layout.spice", _FILLER_LAYOUT)
    reference = _read(tmp_path, "ref.spice", _FLAT_INVERTER)
    warnings: list[dict[str, Any]] = []
    _stack_normalise(
        (layout, reference),
        {"layout": {"top": "TOP"}, "reference": {"top": "TOP"}},
        _opts(),
        warnings,
    )
    (entry,) = warnings
    assert entry["category"] == "topology.flattened"
    assert _NAMED in entry["description"]


def test_without_a_selected_top_the_description_is_unchanged(tmp_path):
    """Several circuits nothing instantiates and no ``top`` naming the real
    one: nothing can be told apart as pruned, so the count stays what it
    was."""
    layout = _read(tmp_path, "layout.spice", _FILLER_LAYOUT)
    reference = _read(tmp_path, "ref.spice", _FLAT_INVERTER)
    warnings: list[dict[str, Any]] = []
    _stack_normalise(
        (layout, reference),
        {"layout": {}, "reference": {"top": "TOP"}},
        _opts(),
        warnings,
    )
    (entry,) = warnings
    assert (
        "5 circuit(s) were collapsed into 4 top-level circuit(s)"
        in (entry["description"])
    )
    assert _PRUNED not in entry["description"]


def test_a_top_absent_from_the_netlist_names_nothing(tmp_path):
    layout = _read(tmp_path, "layout.spice", _FILLER_LAYOUT)
    entry = _flatten_netlist_safely(layout, "layout", top="nope")
    assert (
        "5 circuit(s) were collapsed into 4 top-level circuit(s)"
        in (entry["description"])
    )
    assert _PRUNED not in entry["description"]


def test_a_kept_circuit_stays_with_the_kept_suffix(tmp_path):
    """A keep glob naming an uncalled circuit already discloses it: it is
    excluded from the counts and named there, not repeated as pruned."""
    layout = _read(tmp_path, "layout.spice", _FILLER_LAYOUT)
    entry = _flatten_netlist_safely(layout, "layout", keep=["fill"], top="TOP")
    assert (
        "4 circuit(s) were collapsed into 1 top-level circuit(s)"
        in (entry["description"])
    )
    assert "kept un-flattened: FILL" in entry["description"]
    assert (
        f"2 circuit(s) that nothing instantiates are {_PRUNED}: DECAP, TAP "
        "(no devices)" in entry["description"]
    )


def test_uncalled_survivors_report_devices_per_circuit(tmp_path):
    """``(name, has_devices)`` for every uncalled circuit beside the top:
    never the top, a called circuit or a kept one, and nothing at all
    without a top to tell the real one from."""
    layout = _read(
        tmp_path,
        "layout.spice",
        _FILLER_LAYOUT.replace(
            ".subckt decap vdd vss\n.ends\n",
            ".subckt decap vdd vss\nm0 vdd vdd vss vss nfet W=1U L=0.15U\n.ends\n",
        ),
    )
    assert uncalled_survivors(layout, None, "TOP") == [
        ("DECAP", True),
        ("FILL", False),
        ("TAP", False),
    ]
    assert uncalled_survivors(layout, ["FILL"], "TOP") == [
        ("DECAP", True),
        ("TAP", False),
    ]
    assert uncalled_survivors(layout, ["*"], "TOP") == []
    assert uncalled_survivors(layout, None, None) == []
    assert uncalled_survivors(layout, None, "nope") == []
