"""Issue #8191: the 28 pinned ASAP7 RVT masters match their CDL under
``options.normalize_stacks``.

These corpus tests skip with a reason unless ``scripts/fetch-pdks.sh`` has
fetched lambdapdk v0.2.17. They pin the partition the option is allowed to
change: exactly ``KNOWN_UNSUPPORTED_ASAP7_CELLS`` reaches ``match`` with the
pins anchored, each carrying ``topology.stack_normalised`` entries, while the
other 181 cells keep their verdict and get no entry (ICG cells included).
Synthetic, no-PDK coverage of the reduction itself lives in
``tests/test_lvs_stack_normalise.py``.
"""

from __future__ import annotations

import itertools
import json
import re

import klayout.db as kdb
import pytest

from klayout_tools.lvs import _reconstruct_lvs_request, run_lvs
from klayout_tools.lvs_base import CATEGORY_TOPOLOGY_STACK_NORMALISED
from klayout_tools.lvs_finfet import apply_finfet_bulk
from klayout_tools.lvs_known_limits import KNOWN_UNSUPPORTED_ASAP7_CELLS
from klayout_tools.lvs_stack_normalise import normalise_circuit
from test_asap7_finfet import (
    _COMBINATIONAL_SERIES_ORDER_CELLS,
    _RVT_CDL,
    _RVT_CDL_SHA256,
    _RVT_GDS,
    _RVT_GDS_SHA256,
    _cdl_block,
    _corpus_lvs,
    _errors,
    _extracted,
    _needs_corpus,
    _read_cdl_netlist,
    _sha256,
)
from test_asap7_port_swap import _PINNED_CELLS

_PINNED = sorted(KNOWN_UNSUPPORTED_ASAP7_CELLS)
_OPTION = {"anchor_top_level_pins": True, "normalize_stacks": True}


def _normalised_entries(report: dict) -> list[tuple[str, str, str]]:
    return sorted(
        (m["side"], m["details"]["circuit"], m["details"]["kind"])
        for m in report["mismatches"]
        if m["category"] == CATEGORY_TOPOLOGY_STACK_NORMALISED
    )


@_needs_corpus
@pytest.mark.parametrize("cell", _PINNED)
def test_corpus_pinned_cells_match_anchored_under_normalisation(cell):
    """Without the option the anchored compare mismatches (the corpus pins
    that elsewhere); with it the cell matches, discloses what was applied
    on each side, and echoes the option for ``--rerun``."""
    assert _PINNED == sorted(_PINNED_CELLS) and len(_PINNED) == 28
    assert cell in KNOWN_UNSUPPORTED_ASAP7_CELLS

    report = _corpus_lvs(cell, options=dict(_OPTION))

    assert report["status"] == "match", _errors(report)[:3]
    assert report["error_count"] == 0
    assert report["options"]["normalize_stacks"] is True
    assert "topology.known_limitation" not in report["category_counts"]
    entries = _normalised_entries(report)
    assert entries, cell
    assert {circuit.upper() for _, circuit, _ in entries} == {cell.upper()}
    assert {side for side, _, _ in entries} <= {"layout", "reference"}
    for entry in report["mismatches"]:
        if entry["category"] != CATEGORY_TOPOLOGY_STACK_NORMALISED:
            continue
        details = entry["details"]
        assert entry["severity"] == "warning"
        assert {"circuit", "kind", "chains", "devices_before", "devices_after"} <= set(
            details
        )
        assert details["chains"] + details.get("stages", 0) >= 1
        assert details["kind"] in ("series-order", "parallel-fold")
    assert _reconstruct_lvs_request(report)["options"]["normalize_stacks"] is True


_NORMALISING_SWEEP_SCRIPT = """
import json, re, sys
from klayout_tools import build_identity
from klayout_tools.lvs import LvsError, run_lvs

build_identity._checkout_identity = lambda *a, **k: {
    "git_commit": None, "git_tag": None, "dirty": None, "is_release": False}
gds, cdl, out = sys.argv[1:4]
cells = re.findall(r"^\\.SUBCKT (\\S+)", open(cdl).read(), re.M | re.I)
results = {}
for cell in cells:
    request = {
        "layout": {"file": gds, "deck": "asap7", "top": cell},
        "reference": {"netlist": cdl, "top": cell},
        "options": {
            "finfet_bulk": {"nmos": "VSS", "pmos": "VDD"},
            "anchor_top_level_pins": True,
            "normalize_stacks": True,
        },
    }
    try:
        report = run_lvs(json.dumps(request))
        results[cell] = {
            "status": report["status"],
            "errors": report["error_count"],
            # Circuit names differ in case between the two sides (the SPICE
            # reader upper-cases), so the census is over upper-cased names.
            "normalised": sorted(
                {m["details"]["circuit"].upper() for m in report["mismatches"]
                 if m["category"] == "topology.stack_normalised"}
            ),
        }
    except LvsError as exc:
        results[cell] = {"status": "error: " + str(exc), "errors": -1,
                         "normalised": []}
json.dump(results, open(out, "w"))
"""


@_needs_corpus
def test_corpus_full_library_with_the_option_in_a_checked_subprocess(tmp_path):
    """Every CDL cell once more, anchored and normalised, through
    ``run_lvs`` in one subprocess (so a native KLayout crash fails this test
    instead of killing pytest): all 209 match, exactly the 28 pinned cells
    carry a normalisation entry, and the 181 that matched before get none --
    the ICG latch cells included, which the fold must leave alone."""
    import subprocess
    import sys

    if (_sha256(_RVT_GDS), _sha256(_RVT_CDL)) != (_RVT_GDS_SHA256, _RVT_CDL_SHA256):
        pytest.skip("pinned RVT assets do not match the recorded sha256 hashes")
    script_dir = tmp_path / "script"
    script_dir.mkdir()
    script = script_dir / "sweep.py"
    script.write_text(_NORMALISING_SWEEP_SCRIPT)
    out = tmp_path / "results.json"
    completed = subprocess.run(
        [sys.executable, "-I", str(script), str(_RVT_GDS), str(_RVT_CDL), str(out)],
        capture_output=True,
        text=True,
        timeout=3600,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    results = json.loads(out.read_text())

    assert len(results) == 209
    assert {r["status"] for r in results.values()} == {"match"}, {
        cell: r for cell, r in results.items() if r["status"] != "match"
    }
    assert all(r["errors"] == 0 for r in results.values())
    touched = {cell for cell, r in results.items() if r["normalised"]}
    assert touched == set(_PINNED)
    assert all(results[cell]["normalised"] == [cell.upper()] for cell in _PINNED)
    untouched = [cell for cell in results if cell not in touched]
    assert len(untouched) == 181
    assert any(cell.startswith("ICG") for cell in untouched), "ICG cells absent"


def _switch_table(
    netlist: kdb.Netlist, inputs: list[str]
) -> dict[tuple, tuple[bool, bool]]:
    """``{input assignment: (Y pulled to VSS, Y pulled to VDD)}`` over every
    assignment, with each MOS an ideal switch -- the adjudication used for
    the series-order cells in ``test_asap7_finfet.py``."""

    def find(parent: dict[str, str], node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    circuit = next(netlist.each_circuit())
    devices = []
    for device in circuit.each_device():
        cls = device.device_class()
        nets = {
            name: device.net_for_terminal(cls.terminal_id(name)).expanded_name()
            for name in ("G", "S", "D")
        }
        devices.append(
            (
                cls.name.startswith("nmos"),
                *(nets[name].split(",")[0].upper() for name in ("G", "S", "D")),
            )
        )
    table = {}
    for bits in itertools.product((0, 1), repeat=len(inputs)):
        env = dict(zip(inputs, bits, strict=True))
        parent: dict[str, str] = {}
        for is_nmos, gate, source, drain in devices:
            if (env[gate] == 1) == is_nmos:
                parent[find(parent, source)] = find(parent, drain)
        out = find(parent, "Y")
        table[bits] = (find(parent, "VSS") == out, find(parent, "VDD") == out)
    return table


@pytest.fixture(scope="module")
def rvt_layout():
    layout = kdb.Layout()
    layout.read(str(_RVT_GDS))
    return layout


@_needs_corpus
@pytest.mark.parametrize("cell", _COMBINATIONAL_SERIES_ORDER_CELLS)
def test_corpus_normalised_match_agrees_with_the_truth_tables(rvt_layout, cell):
    """The switch-level truth tables of the layout and the CDL -- the
    adjudication ``test_asap7_finfet.py`` records for these three cells --
    are identical and fully driven before and after the normalisation, and
    the normalised pair compares equal. The table function is recomputed
    here because the original lives inside that module's test body."""
    from klayout_tools.lvs_finfet import configure_finfet_comparison

    reference = _read_cdl_netlist(cell)
    inputs = sorted(
        {
            device.net_for_terminal(device.device_class().terminal_id("G"))
            .expanded_name()
            .upper()
            for device in next(reference.each_circuit()).each_device()
        }
        - {"VDD", "VSS", "Y"}
    )
    layout = _extracted(rvt_layout, cell)
    layout_circuit = next(layout.each_circuit())
    apply_finfet_bulk(layout_circuit, {"nmos": "VSS", "pmos": "VDD"})
    reference_circuit = next(reference.each_circuit())
    reference_circuit.name = layout_circuit.name
    before = _switch_table(layout, inputs), _switch_table(reference, inputs)
    assert before[0] == before[1]
    assert all(low != high for low, high in before[0].values())

    assert normalise_circuit(layout, layout_circuit, "layout")
    normalise_circuit(reference, reference_circuit, "reference")

    after = _switch_table(layout, inputs), _switch_table(reference, inputs)
    assert after == before
    configure_finfet_comparison(layout, reference)
    assert kdb.NetlistComparer().compare(layout, reference)
    assert _corpus_lvs(cell, options=dict(_OPTION))["status"] == "match"


@_needs_corpus
@pytest.mark.parametrize(
    "cell,edit",
    [
        ("AOI211xp5_ASAP7_75t_R", "omitted-series-device"),
        ("AOI211xp5_ASAP7_75t_R", "non-commutative-gate-swap"),
        ("AOI21x1_ASAP7_75t_R", "open-folded-leg"),
    ],
)
def test_corpus_negative_controls_still_mismatch_under_normalisation(
    tmp_path, cell, edit
):
    """A real defect is not papered over: a series device dropped from the
    CDL, gates exchanged between non-commutative positions, and one leg of
    an unfolded stack left open all still mismatch with the option on."""
    block = _cdl_block(cell)
    if edit == "omitted-series-device":
        # MM5 (A1, the lower half of the A1/A2 series stack) is dropped and
        # its node shorted: one device fewer than the layout draws.
        text = re.sub(r"^MM5 net32 A1 VSS.*\n", "", block, count=1, flags=re.M)
        text = text.replace("MM4 Y A2 net32", "MM4 Y A2 VSS", 1)
        assert text != block and "MM5" not in text
    elif edit == "non-commutative-gate-swap":
        # A2 and B exchange gates between the parallel pair and the series
        # device above it: ~(C & (A1|A2|B)) becomes ~(C & (A1|B) | ...).
        swapped = re.sub(
            r"^(MM21 net17 )A2( VDD.*)$", r"\1B\2", block, count=1, flags=re.M
        )
        text = re.sub(
            r"^(MM6 net34 )B( net17.*)$", r"\1A2\2", swapped, count=1, flags=re.M
        )
        assert text != block and text != swapped
    else:
        # Unfold the CDL's single 6-fin A1/A2 stack into two 3-fin legs and
        # leave the second leg open after its first device.
        unfolded = block.replace(
            "MM3 Y A1 net29 VSS nmos_rvt w=162.00n l=20n nfin=6",
            "MM3 Y A1 n1 VSS nmos_rvt w=81n l=20n nfin=3\n"
            "MM3B Y A1 n2 VSS nmos_rvt w=81n l=20n nfin=3",
        )
        unfolded = unfolded.replace(
            "MM2 net29 A2 VSS VSS nmos_rvt w=162.00n l=20n nfin=6",
            "MM2 n1 A2 VSS VSS nmos_rvt w=81n l=20n nfin=3",
        )
        text = unfolded
        assert text != block and "MM3B" in text and "nfin=6\nMM0" in text
    reference = tmp_path / "control.cdl"
    reference.write_text(text)
    for options in ({"anchor_top_level_pins": True}, dict(_OPTION)):
        report = _corpus_lvs(cell, reference, options=options)
        assert report["status"] == "mismatch", (edit, options, _errors(report)[:3])
        assert _errors(report)


#: A stand-in for ``examples/asap7-lvs-keepout``'s routed block: pinned masters
#: of every limitation kind abutted in one row (rails touching) beside two
#: cells that match today, so the block-level path -- per-cell pairing before
#: the deferred flatten, a ``gate-level-verilog`` reference -- runs on real
#: masters without a place-and-route flow.
_BLOCK = {
    "AND4x1_ASAP7_75t_R": ("A B C D", "Y"),
    "AOI211xp5_ASAP7_75t_R": ("A1 A2 B C", "Y"),
    "AOI21x1_ASAP7_75t_R": ("A1 A2 B", "Y"),
    "XOR2x1_ASAP7_75t_R": ("A B", "Y"),
    "FAx1_ASAP7_75t_R": ("A B CI", "CON SN"),
    "SDFLx1_ASAP7_75t_R": ("CLK D SE SI", "QN"),
    "ICGx1_ASAP7_75t_R": ("CLK ENA SE", "GCLK"),
    "INVx1_ASAP7_75t_R": ("A", "Y"),
}
_BLOCK_RECIPE = {"finfet_bulk": {"nmos": "VSS", "pmos": "VDD"}, "flatten_layout": True}


def _block_lvs(tmp_path, options: dict) -> dict:
    layout = kdb.Layout()
    layout.read(str(_RVT_GDS))
    top = layout.create_cell("BLOCK")
    boundary = layout.layer(100, 0)
    x = 0
    ports: list[str] = []
    instances: list[str] = []
    for index, (cell, (inputs, outputs)) in enumerate(_BLOCK.items()):
        source = layout.cell(cell)
        box = kdb.Region(source.shapes(boundary)).bbox()
        top.insert(
            kdb.CellInstArray(source.cell_index(), kdb.Trans(x - box.left, -box.bottom))
        )
        x += box.width()
        nets = {
            pin: f"n{index}_{pin.lower()}"
            for pin in (*inputs.split(), *outputs.split())
        }
        ports += [
            f"{kind} {nets[pin]};"
            for kind, pins in (("input", inputs), ("output", outputs))
            for pin in pins.split()
        ]
        instances.append(
            f"  {cell} u{index} ("
            + ", ".join(f".{pin}({net})" for pin, net in nets.items())
            + ");"
        )
    gds = tmp_path / "block.gds"
    layout.write(str(gds))
    verilog = tmp_path / "block.v"
    verilog.write_text(
        "module BLOCK();\n" + "\n".join(ports + instances) + "\nendmodule\n"
    )
    request = {
        "layout": {"file": str(gds), "deck": "asap7", "top": "BLOCK"},
        "reference": {
            "netlist": str(verilog),
            "top": "BLOCK",
            "form": "gate-level-verilog",
            "pin_order_files": [str(_RVT_CDL)],
        },
        "options": {**_BLOCK_RECIPE, **options},
    }
    return run_lvs(json.dumps(request))


@_needs_corpus
def test_corpus_block_of_pinned_masters_matches_under_normalisation(tmp_path):
    """Without the option the block mismatches on its pinned instances, each
    named by a ``topology.known_limitation`` warning; with it the block
    matches without any keep-out, and the normalisation entries name exactly
    the six pinned masters -- the ICG and inverter beside them get none."""
    off = _block_lvs(tmp_path, {})
    assert off["status"] == "mismatch" and off["error_count"] > 0
    named = {
        entry["details"]["cell"]
        for entry in off["mismatches"]
        if entry["category"] == "topology.known_limitation"
    }
    assert named == set(_BLOCK) - {"ICGx1_ASAP7_75t_R", "INVx1_ASAP7_75t_R"}

    report = _block_lvs(tmp_path, {"normalize_stacks": True})

    assert report["status"] == "match", _errors(report)[:3]
    assert report["error_count"] == 0
    assert report["counts"]["devices"] == {
        "layout": 116,
        "reference": 116,
        "matched": 116,
    }
    assert "topology.known_limitation" not in report["category_counts"]
    assert _normalised_entries(report)
    assert {circuit.upper() for _, circuit, _ in _normalised_entries(report)} == {
        cell.upper() for cell in _BLOCK if cell in KNOWN_UNSUPPORTED_ASAP7_CELLS
    }
    assert {side for side, _, _ in _normalised_entries(report)} == {
        "layout",
        "reference",
    }
