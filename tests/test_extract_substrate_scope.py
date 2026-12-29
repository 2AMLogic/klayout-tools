"""A substrate net is a ``.SUBCKT`` port or ``.GLOBAL``, never both (#11838).

ngspice resolves a ``.GLOBAL`` name ahead of a subcircuit's formal ports, so
the two together make the instance's port connection a silent no-op. The
electrical tests here are AC analyses of extracted netlists: with every other
node held by a 0 V source, a source's current is ``omega`` times the
capacitance its node actually reaches.
"""

from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import run_extract
from klayout_tools.extract_substrate_global import (
    global_substrate_nets,
    join_global_scopes,
    substrate_node_scope,
)
from klayout_tools.pex_multi_top import _concatenate_extractions
from klayout_tools.pex_multi_top_report import _combine_parasitics
from klayout_tools.pex_port_binding import bound_netlist_text
from test_extract import (
    _make_floating_substrate_layout,
    _make_inverter_layout,
    _write_gds,
)

_OMEGA = 2 * math.pi * 1e6
_MODELS = ".model nfet nmos level=1\n.model pfet pmos level=1\n"
# The inverter's ports ahead of `vsubs`, as the testbenches spell the nodes.
_SIGNALS = ("a", "vgnd", "vpb", "vpwr", "y", "y1")


def _extract(tmp_path: Path, name: str, layout: kdb.Layout) -> tuple[Path, dict]:
    layout.top_cell().name = name
    netlist = tmp_path / f"{name}.spice"
    report = run_extract(
        _write_gds(layout, tmp_path / f"{name}.gds"),
        "sky130",
        output=str(netlist),
        parasitics=True,
    )
    return netlist, report


def _substrate_caps(netlist: Path) -> dict[str, float]:
    """``node -> farads`` of every capacitor to ``vsubs`` in the netlist."""
    cards = re.findall(r"^C\S+ (\S+) vsubs (\S+)$", netlist.read_text(), re.M)
    return {node: float(value) for node, value in cards}


def _inverter_bench(substrate_node: str, **ac: str) -> str:
    """One inverter instance, every signal port on its own 0 V source (``ac``
    names the ones that also carry a 1 V AC stimulus)."""
    sources = "".join(
        f"V{node} {node} 0 DC 0{' AC 1' if node in ac else ''}\n" for node in _SIGNALS
    )
    return f"{_MODELS}{sources}Xp {' '.join(_SIGNALS)} {substrate_node} INV\n"


def _ngspice(tmp_path: Path, netlist: Path, bench: str, control: str) -> str:
    deck = tmp_path / "bench.cir"
    deck.write_text(
        f'* substrate scope bench\n.include "{netlist}"\n{bench}'
        f".control\n{control}\nquit\n.endc\n.end\n"
    )
    result = subprocess.run(
        ["ngspice", "-b", str(deck)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    output = result.stdout + result.stderr
    assert "singular matrix" not in output, output
    return output


def _currents(
    tmp_path: Path, netlist: Path, bench: str, *sources: str
) -> dict[str, float]:
    probes = " ".join(f"mag(i({source}))" for source in sources)
    output = _ngspice(
        tmp_path, netlist, bench, f"ac lin 1 1meg 1meg\nprint {probes}"
    ).lower()
    values = {}
    for source in sources:
        match = re.search(rf"mag\(i\({source.lower()}\)\) = (\S+)", output)
        assert match, output
        values[source] = float(match[1])
    return values


def test_port_substrate_net_gets_no_global_card(tmp_path):
    netlist, report = _extract(tmp_path, "INV", _make_inverter_layout())
    text = netlist.read_text()

    assert re.search(r"^\.SUBCKT INV .* vsubs$", text, re.M)
    assert ".GLOBAL" not in text
    assert "Rvsubs_dctie vsubs 0 1e+12" in text
    tie = report["parasitics"]["substrate_dc_tie"]
    assert [(entry["net"], entry["scope"]) for entry in tie["nets"]] == [
        ("vsubs", "port")
    ]
    assert tie["node_scope"] == "port"


@SKIP_NO_NGSPICE
def test_port_on_ground_behaves_as_a_grounded_substrate(tmp_path):
    netlist, _report = _extract(tmp_path, "INV", _make_inverter_layout())

    current = _currents(tmp_path, netlist, _inverter_bench("0", a="1"), "Va")

    # The whole of CA. A floating substrate would put it in series with every
    # other net's capacitance, roughly halving it.
    expected = _OMEGA * _substrate_caps(netlist)["A"]
    assert current["Va"] == pytest.approx(expected, rel=1e-3)


@SKIP_NO_NGSPICE
def test_port_connection_drives_the_substrate(tmp_path):
    netlist, _report = _extract(tmp_path, "INV", _make_inverter_layout())
    bench = _inverter_bench("sub") + "Vsub sub 0 DC 0 AC 1\n"

    current = _currents(tmp_path, netlist, bench, "Vsub")

    expected = _OMEGA * sum(_substrate_caps(netlist).values())
    assert current["Vsub"] == pytest.approx(expected, rel=1e-3)


@SKIP_NO_NGSPICE
def test_port_left_floating_still_has_a_dc_path(tmp_path):
    netlist, _report = _extract(tmp_path, "INV", _make_inverter_layout())

    # `_ngspice` fails on "singular matrix".
    _ngspice(tmp_path, netlist, _inverter_bench("nowhere"), "op")


@SKIP_NO_NGSPICE
def test_bind_pins_by_name_holds_or_drives_the_substrate(tmp_path):
    netlist, _report = _extract(tmp_path, "INV", _make_inverter_layout())
    signals = ["A", "VGND", "VPB", "VPWR", "Y", "Y$1"]
    caps = _substrate_caps(netlist)

    def bind(pins: list[str]) -> Path:
        text, _extracted, _grounded = bound_netlist_text(
            netlist.read_text(), top="INV", schematic_pins=pins, substrate={"vsubs"}
        )
        path = tmp_path / f"bound{len(pins)}.spice"
        path.write_text(text)
        return path

    # Schematic without `vsubs`: the port is dropped and held at node 0.
    lacking = f"{_MODELS}" + "".join(
        f"V{node} {node} 0 DC 0{' AC 1' if node == 'a' else ''}\n" for node in _SIGNALS
    )
    lacking += f"Xp {' '.join(_SIGNALS)} INV\n"
    current = _currents(tmp_path, bind(signals), lacking, "Va")
    assert current["Va"] == pytest.approx(_OMEGA * caps["A"], rel=1e-3)

    # Schematic declaring `vsubs` (first here): the instance line drives it.
    declaring = (
        f"{_MODELS}Vsub sub 0 DC 0 AC 1\n"
        + "".join(f"V{node} {node} 0 DC 0\n" for node in _SIGNALS)
        + f"Xp sub {' '.join(_SIGNALS)} INV\n"
    )
    current = _currents(tmp_path, bind(["vsubs", *signals]), declaring, "Vsub")
    assert current["Vsub"] == pytest.approx(_OMEGA * sum(caps.values()), rel=1e-3)


def _mixed_tops(tmp_path: Path) -> tuple[Path, Path, Path]:
    """``(combined, port top, port-less top)`` netlists."""
    port, _ = _extract(tmp_path, "INV", _make_inverter_layout())
    portless, _ = _extract(tmp_path, "WIRES", _make_floating_substrate_layout())
    combined = tmp_path / "combined.spice"
    _concatenate_extractions(
        [str(port), str(portless)], ["INV", "WIRES"], str(combined)
    )
    return combined, port, portless


@SKIP_NO_NGSPICE
def test_concatenated_mixed_tops_each_keep_their_substrate(tmp_path):
    combined, port, portless = _mixed_tops(tmp_path)
    bench = (
        _inverter_bench("0", a="1")
        + "Vagr agr 0 DC 0\nVvic vic 0 DC 0\nXw agr vic WIRES\n"
        + "Vsubs vsubs 0 DC 0 AC 1\n"
    )

    current = _currents(tmp_path, combined, bench, "Va", "Vsubs")

    # The port top's substrate follows its port (node 0) ...
    assert current["Va"] == pytest.approx(_OMEGA * _substrate_caps(port)["A"], rel=1e-3)
    # ... and node `vsubs` reaches the port-less top, and only that one.
    expected = _OMEGA * sum(_substrate_caps(portless).values())
    assert current["Vsubs"] == pytest.approx(expected, rel=1e-3)


@SKIP_NO_NGSPICE
def test_concatenated_mixed_tops_need_not_all_be_instantiated(tmp_path):
    combined, _port, _portless = _mixed_tops(tmp_path)

    # Only the port top: nothing floats on the bridged `vsubs` pair.
    _ngspice(tmp_path, combined, _inverter_bench("0"), "op")
    # Only the port-less top, with no testbench source on `vsubs`.
    bench = "Vagr agr 0 DC 0\nVvic vic 0 DC 0\nXw agr vic WIRES\n"
    _ngspice(tmp_path, combined, bench, "op")


def test_finfet_deck_declares_a_non_port_substrate_net(tmp_path):
    # The FinFET card writer is its own delegate, so it writes its own card.
    deck = get_extraction_deck("asap7")
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("TOP")
    for y, name in ((0, "A"), (400, "B")):
        top.shapes(layout.layer(*deck.metals[0])).insert(kdb.Box(0, y, 8000, y + 72))
        top.shapes(layout.layer(*deck.metal_labels[0])).insert(
            kdb.Text(name, kdb.Trans(400, y + 36))
        )
    netlist = tmp_path / "wires.spice"
    report = run_extract(
        _write_gds(layout, tmp_path / "wires.gds"),
        "asap7",
        output=str(netlist),
        parasitics=True,
    )

    assert ".GLOBAL vsubs" in netlist.read_text().splitlines()
    assert report["parasitics"]["substrate_dc_tie"]["node_scope"] == "global"


def test_join_global_scopes_leaves_agreeing_decks_alone():
    decks = [
        ".GLOBAL vsubs\n.SUBCKT A p\n.ENDS A\n",
        ".GLOBAL vsubs\n.SUBCKT B q\n.ENDS B\n",
    ]

    assert join_global_scopes(decks) == (decks, [])


def test_join_global_scopes_renames_only_the_conflicting_name():
    port = "* vsubs\n.SUBCKT A p\n+ VSUBS\nC1 p VSUBS 1f\n.ENDS A\n"
    portless = (
        "* stays: vsubs\n.GLOBAL vsubs\n+ vsubs_iso0\n.SUBCKT B q\n"
        "C1 q vsubs 1f\nC2 q vsubs_iso0 1f\nRvsubs_dctie vsubs 0 1e12\n"
        "C3 q vsubs__global 1f\n.ENDS B\n"
    )

    texts, cards = join_global_scopes([port, portless])

    assert texts[0] == port
    # `vsubs__global` is taken by a net of this deck, so the alias moves on.
    assert texts[1] == (
        "* stays: vsubs\n.GLOBAL vsubs__global_\n+ vsubs_iso0\n.SUBCKT B q\n"
        "C1 q vsubs__global_ 1f\nC2 q vsubs_iso0 1f\n"
        "Rvsubs_dctie vsubs__global_ 0 1e12\nC3 q vsubs__global 1f\n.ENDS B\n"
    )
    assert cards == [
        "Rvsubs__global__bridge vsubs vsubs__global_ 0.001",
        "Rvsubs__global__dctie vsubs__global_ 0 1e+12",
    ]


def test_global_substrate_nets_skips_ports_and_absent_nets():
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "C"
    netlist.add(circuit)
    port = circuit.create_net("vsubs")
    circuit.connect_pin(circuit.create_pin("vsubs").id(), port)
    circuit.create_net("vsubs_iso0")
    circuit.create_net("vsubs_iso1")
    tied = ["vsubs", "vsubs_iso0", "vsubs_iso1", "vsubs_iso2"]

    # `vsubs` is a pin, `_iso1` a port a later text pass appends, `_iso2` gone.
    assert global_substrate_nets(tied, circuit, ["VSUBS_ISO1"]) == ["vsubs_iso0"]
    assert global_substrate_nets(tied, None) == []


def test_combined_report_marks_disagreeing_tops_as_mixed():
    blocks = [
        {
            "substrate_dc_tie": {
                "nets": [{"net": "vsubs", "scope": scope}],
                "node_scope": scope,
            }
        }
        for scope in ("port", "global")
    ]

    assert _combine_parasitics(blocks)["substrate_dc_tie"]["node_scope"] == "mixed"
    assert substrate_node_scope([]) == "global"
