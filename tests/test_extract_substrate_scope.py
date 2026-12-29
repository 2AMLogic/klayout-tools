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
    substrate_node_scope,
    unshadow_global_ports,
)
from klayout_tools.pex import run_pex
from klayout_tools.pex_multi_top import _concatenate_extractions
from klayout_tools.pex_multi_top_report import (
    _combine_extract_reports,
    _combine_parasitics,
)
from klayout_tools.pex_port_binding import bound_netlist_text
from test_extract import (
    _make_floating_substrate_layout,
    _make_inverter_layout,
    _make_multi_layer_pin_macro_layout,
    _write_gds,
)
from test_pex import _write_request

_OMEGA = 2 * math.pi * 1e6
_MODELS = ".model nfet nmos level=1\n.model pfet pmos level=1\n"
# The inverter's ports ahead of `vsubs`, as the testbenches spell the nodes.
_SIGNALS = ("a", "vgnd", "vpb", "vpwr", "y", "y1")


def _extract(
    tmp_path: Path, name: str, layout: kdb.Layout, **options
) -> tuple[Path, dict]:
    layout.top_cell().name = name
    netlist = tmp_path / f"{name}.spice"
    report = run_extract(
        _write_gds(layout, tmp_path / f"{name}.gds"),
        "sky130",
        output=str(netlist),
        parasitics=True,
        **options,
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
    assert result.returncode == 0, output
    for failure in ("singular matrix", "interrupted", "no simulations run"):
        assert failure not in output.lower(), output
    return output


def _voltages(
    tmp_path: Path, netlist: Path, bench: str, *nodes: str
) -> dict[str, float]:
    """Each node's DC operating-point voltage; fails if none was computed."""
    probes = " ".join(f"v({node})" for node in nodes)
    output = _ngspice(tmp_path, netlist, bench, f"op\nprint {probes}").lower()
    values = {}
    for node in nodes:
        match = re.search(rf"v\({re.escape(node.lower())}\) = (\S+)", output)
        assert match, output
        values[node] = float(match[1])
    return values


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

    voltage = _voltages(tmp_path, netlist, _inverter_bench("nowhere"), "nowhere")

    assert voltage["nowhere"] == pytest.approx(0, abs=1e-9)


@SKIP_NO_NGSPICE
def test_dc_helper_rejects_a_deck_that_never_runs(tmp_path):
    netlist, _report = _extract(tmp_path, "INV", _make_inverter_layout())

    with pytest.raises(AssertionError):
        _voltages(tmp_path, netlist, "Va a 0 DC 1\nXz a MISSING\n", "a")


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


def _mixed_tops(
    tmp_path: Path, portless_name: str = "WIRES", **options
) -> tuple[Path, Path, Path]:
    """``(combined, port top, port-less top)`` netlists."""
    port, _ = _extract(tmp_path, "INV", _make_inverter_layout(), **options)
    portless, _ = _extract(
        tmp_path, portless_name, _make_floating_substrate_layout(), **options
    )
    combined = tmp_path / "combined.spice"
    _concatenate_extractions(
        [str(port), str(portless)], ["INV", portless_name], str(combined)
    )
    return combined, port, portless


def _wires_bench(cell: str = "WIRES") -> str:
    return f"Vagr agr 0 DC 0\nVvic vic 0 DC 0\nXw agr vic {cell}\n"


@SKIP_NO_NGSPICE
@pytest.mark.parametrize("cell", ["WIRES", "VSUBS"])
def test_concatenated_mixed_tops_each_keep_their_substrate(tmp_path, cell):
    # `VSUBS`: a cell spelled like the global keeps its name.
    combined, port, portless = _mixed_tops(tmp_path, cell)
    bench = (
        _inverter_bench("0", a="1") + _wires_bench(cell) + "Vsubs vsubs 0 DC 0 AC 1\n"
    )

    current = _currents(tmp_path, combined, bench, "Va", "Vsubs")

    # The port top's substrate follows its port (node 0) ...
    assert current["Va"] == pytest.approx(_OMEGA * _substrate_caps(port)["A"], rel=1e-3)
    # ... and node `vsubs` reaches the port-less top, and only that one.
    expected = _OMEGA * sum(_substrate_caps(portless).values())
    assert current["Vsubs"] == pytest.approx(expected, rel=1e-3)


@SKIP_NO_NGSPICE
@pytest.mark.parametrize("ohms", [0.0, 1e12, 1e15])
def test_concatenated_mixed_tops_keep_the_configured_tie(tmp_path, ohms):
    combined, _port, portless = _mixed_tops(tmp_path, substrate_tie_ohms=ohms)
    # A source behind a resistor as large as the tie: the substrate sits at the
    # middle of the divider only if the tie is exactly the configured one.
    series = ohms or 1e-3
    bench = _wires_bench() + f"Vs src 0 DC 1m\nRs src vsubs {series:g}\n"

    alone = _voltages(tmp_path, portless, bench, "vsubs")
    mixed = _voltages(tmp_path, combined, bench, "vsubs")

    assert alone["vsubs"] == pytest.approx(0.5e-3, rel=1e-3)
    assert mixed["vsubs"] == pytest.approx(alone["vsubs"], rel=1e-6)


@SKIP_NO_NGSPICE
def test_concatenated_mixed_tops_need_not_all_be_instantiated(tmp_path):
    combined, _port, _portless = _mixed_tops(tmp_path)

    # Only the port top, then only the port-less one with `vsubs` left alone.
    voltage = _voltages(tmp_path, combined, _inverter_bench("sub"), "sub")
    assert voltage["sub"] == pytest.approx(0, abs=1e-9)
    voltage = _voltages(tmp_path, combined, _wires_bench(), "vsubs")
    assert voltage["vsubs"] == pytest.approx(0, abs=1e-9)


@SKIP_NO_NGSPICE
@pytest.mark.parametrize("reorder", [False, True])
def test_pex_pin_order_uses_only_the_renames_of_each_subcircuit(tmp_path, reorder):
    layout = _make_inverter_layout()
    layout.top_cell().name = "INV"
    wires = _make_floating_substrate_layout()
    labels = wires.top_cell().shapes(wires.layer(68, 5))
    for shape in labels.each():
        if shape.text_string == "VIC":
            text = shape.text
            text.string = "vsubs__port"
            shape.text = text
    layout.create_cell("WIRES").copy_tree(wires.top_cell())
    gds = _write_gds(layout, tmp_path / "mixed.gds")

    inverter_pins = ["A", "VGND", "VPB", "VPWR", "Y", "Y$1"]
    inverter_pins.insert(0 if reorder else len(inverter_pins), "vsubs")
    dut = tmp_path / "schematic.spice"
    dut.write_text(
        f".SUBCKT INV {' '.join(inverter_pins)}\n.ENDS INV\n"
        ".SUBCKT WIRES vsubs AGR\nR1 vsubs AGR 1k\n.ENDS WIRES\n"
    )
    bench = tmp_path / "testbench.spice"
    bench.write_text(f'.include "{dut}"\nV1 agr 0 1\nXw agr 0 WIRES\n')
    request = _write_request(tmp_path / "request.json", bench, node="agr")
    combined = tmp_path / "combined.spice"

    report = run_pex(
        gds, [str(request)], "sky130", top=["INV", "WIRES"], output=str(combined)
    )

    assert "Y$1 vsubs__port_\n" in combined.read_text()
    inverter, wires_report = report["tops"]
    assert wires_report["pin_order_mismatch"] is None
    if reorder:
        assert inverter["pin_order_mismatch"]["extracted"]["pins"][-1] == "vsubs__port_"
        assert report["pin_order_mismatch"]["subcircuit"] == "INV"
        assert report["status"] == "error"
    else:
        assert report["pin_order_mismatch"] is None
        (measurement,) = report["delta"]
        assert measurement["extracted_value"] == pytest.approx(1.0)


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


def test_unshadow_leaves_agreeing_decks_alone():
    decks = [
        ".GLOBAL vsubs\n.SUBCKT A p\n.ENDS A\n",
        ".GLOBAL vsubs\n.SUBCKT B q\n.ENDS B\n",
    ]

    assert unshadow_global_ports(decks) == (decks, [{}, {}])


def test_unshadow_renames_only_node_positions_of_the_clashing_subckt():
    port = (
        "* vsubs\n.SUBCKT VSUBS p\n+ VSUBS\nC1 p VSUBS 1f\n"
        "R2 p vsubs 5 vsubs\nR3 p vsubs vsubs 5 vsubs\n"
        "M4 p p vsubs vsubs vsubs L=1U\nXi p\n+vsubs vsubs\n.ENDS vsubs\n"
    )
    portless = (
        ".GLOBAL vsubs\n.SUBCKT B q\nC1 q vsubs 1f\n"
        "C3 q vsubs__port 1f\nXb q vsubs VSUBS\n.ENDS B\n"
    )

    texts, renames = unshadow_global_ports([port, portless])

    # `vsubs__port` is taken by a net, so the alias moves on. Cell names, model
    # names, comments and the global deck are untouched.
    assert texts == [
        "* vsubs\n.SUBCKT VSUBS p\n+ VSUBS__port_\nC1 p VSUBS__port_ 1f\n"
        "R2 p VSUBS__port_ 5 vsubs\nR3 p VSUBS__port_ VSUBS__port_ 5 vsubs\n"
        "M4 p p VSUBS__port_ VSUBS__port_ vsubs L=1U\n"
        "Xi p\n+VSUBS__port_ vsubs\n.ENDS vsubs\n",
        portless,
    ]
    assert renames == [{"vsubs": {"vsubs": "VSUBS__port_"}}, {}]


def test_unshadow_renames_a_stub_pin_in_a_single_deck():
    deck = (
        ".GLOBAL vsubs\n.SUBCKT TOP NA\nXM NA NB MACRO\nC1 NA vsubs 1f\n"
        ".ENDS TOP\n.SUBCKT MACRO PB vsubs\n.ENDS MACRO\n"
    )

    (text,), (renames,) = unshadow_global_ports([deck])

    assert text == deck.replace("MACRO PB vsubs", "MACRO PB vsubs__port")
    assert renames == {"macro": {"vsubs": "vsubs__port"}}


def test_abstract_cell_stub_pin_is_not_captured_by_the_global(tmp_path):
    layout = _make_multi_layer_pin_macro_layout()
    for cell in layout.each_cell():
        for layer in layout.layer_indexes():
            for shape in cell.shapes(layer).each():
                if shape.is_text() and shape.text_string == "PA":
                    text = shape.text
                    text.string = "vsubs"
                    shape.text = text
    netlist = tmp_path / "macro.spice"
    report = run_extract(
        _write_gds(layout, tmp_path / "macro.gds"),
        "sky130",
        output=str(netlist),
        parasitics=True,
        abstract_cell_patterns=("MACRO",),
    )

    text = netlist.read_text()
    assert ".GLOBAL vsubs" in text.splitlines()
    assert re.search(r"^\.SUBCKT MACRO PB PC vsubs__port$", text, re.M), text
    assert report["global_port_renames"] == {"macro": {"vsubs": "vsubs__port"}}


def test_tied_declared_pin_port_is_reported_as_a_port(tmp_path):
    layout = _make_floating_substrate_layout()
    # A second name on the `AGR` conductor, spelled like the substrate net.
    layout.top_cell().shapes(layout.layer(68, 5)).insert(
        kdb.Text("vsubs", kdb.Trans(500, 500))
    )

    netlist, report = _extract(
        tmp_path,
        "TOP",
        layout,
        declared_pins=frozenset({"AGR", "vsubs", "VIC"}),
        tie_declared_pins=True,
    )

    text = netlist.read_text()
    assert re.search(r"^\.SUBCKT TOP .*\bvsubs\b", text, re.M), text
    assert ".GLOBAL" not in text
    tie = report["parasitics"]["substrate_dc_tie"]
    assert [entry["scope"] for entry in tie["nets"]] == ["port"]
    assert tie["node_scope"] == "port"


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


def test_combined_report_names_the_deck_node_of_a_renamed_port():
    reports = [
        {
            "top": scope.upper(),
            "device_count": 1,
            "net_count": 1,
            "parasitics": {
                "substrate_dc_tie": {"nets": [{"net": "vsubs", "scope": scope}]}
            },
        }
        for scope in ("port", "global")
    ]

    combined = _combine_extract_reports(
        reports,
        netlist_path="c.spice",
        netlist_sha256=None,
        port_renames={"port": {"vsubs": "vsubs__port"}},
    )

    assert combined["parasitics"]["substrate_dc_tie"]["nets"] == [
        {"net": "vsubs", "scope": "port", "deck_node": "vsubs__port"},
        {"net": "vsubs", "scope": "global"},
    ]
