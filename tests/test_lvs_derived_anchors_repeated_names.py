"""``options.derive_net_anchors`` on a layout whose nets share a name (issue
#12048).

An in-process extraction names a net after every drawn label that reaches it,
in-cell labels included, so each net between two placed standard cells comes
out as ``A,Y``. The SPICE writer suffixes those apart (``A|Y``, ``A|Y$1``),
so the netlist kept from the same extraction has unique names. A refinement
that looked nets up by name therefore anchored the kept netlist and asserted
nothing on the inline one, and on a large array the compare that followed did
not finish. Lives apart from ``test_lvs_derived_anchors.py`` to respect the
file-size ratchet.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_derived_anchors import apply_derived_net_anchors

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SKY130_INV = (
    Path(__file__).resolve().parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"
)

#: Instance pitch of the chain, in database units.
_PITCH = 1840

_STAGES = (("IN", "N1"), ("N1", "N2"), ("N2", "OUT"))

_PORTS = ["IN", "OUT", "VGND", "VPWR", "VPB", "vsubs"]


def _inverter_chain_gds(path: Path) -> str:
    """Three of the sky130 ``inv_1`` corpus cell in series, joined on met1.
    The cell draws its own ``A``/``Y`` labels, so both internal nets come out
    named ``A,Y``."""
    layout = kdb.Layout()
    layout.read(str(_SKY130_INV))
    leaf = layout.top_cell()
    top = layout.create_cell("chain")

    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer: int, datatype: int, text: str, x: int, y: int) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    for stage in range(len(_STAGES)):
        x = stage * _PITCH
        top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(x, 0)))
        if stage:
            # The previous stage's Y to this stage's A: mcon at each end.
            previous = x - _PITCH + 905
            for end in (previous, x + 445):
                draw(67, 44, kdb.Box(end - 85, 1105, end + 85, 1275))
            draw(68, 20, kdb.Box(previous - 150, 1040, x + 595, 1340))
    width = len(_STAGES) * _PITCH
    draw(68, 20, kdb.Box(0, -240, width, 240))  # VGND rail
    draw(68, 20, kdb.Box(0, 2480, width, 2960))  # VPWR rail
    draw(64, 20, kdb.Box(0, 1305, width, 2910))  # one n-well
    label(67, 5, "IN", 445, 1190)
    label(67, 5, "OUT", (len(_STAGES) - 1) * _PITCH + 905, 1190)
    label(68, 5, "VGND", 230, 0)
    label(68, 5, "VPWR", 230, 2720)
    label(64, 5, "VPB", 230, 2720)
    layout.write(str(path))
    return str(path)


def _reference() -> str:
    devices = []
    for index, (a, y) in enumerate(_STAGES):
        devices.append(f"MN{index} {y} {a} VGND vsubs nfet W=0.65U L=0.15U")
        devices.append(f"MP{index} {y} {a} VPWR VPB pfet W=1U L=0.15U")
    return "\n".join([f".SUBCKT chain {' '.join(_PORTS)}", *devices, ".ENDS", ""])


def _chain_request(tmp_path: Path) -> dict:
    """The inline ``layout.file`` request, with its input files written."""
    (tmp_path / "ref.spice").write_text(_reference())
    return {
        "layout": {
            "file": _inverter_chain_gds(tmp_path / "chain.gds"),
            "deck": "sky130",
            "top": "chain",
            "top_cell_pins": True,
            "declared_pins": _PORTS,
            "rename_declared_pins": True,
        },
        "reference": {"netlist": str(tmp_path / "ref.spice"), "top": "chain"},
        "options": {
            "anchor_top_level_pins": True,
            "derive_net_anchors": True,
            "keep_extracted": True,
        },
    }


def _chain_reports(tmp_path: Path) -> tuple[dict, dict]:
    """The inline ``layout.file`` report and the report for the netlist kept
    from that same extraction."""
    request = _chain_request(tmp_path)
    (tmp_path / "inline.json").write_text(json.dumps(request))
    inline = run_lvs(str(tmp_path / "inline.json"))

    kept = tmp_path / ".klt" / "lvs" / "chain.spice"
    request["layout"] = {"netlist": str(kept), "top": "chain"}
    del request["options"]["keep_extracted"]
    (tmp_path / "netlist.json").write_text(json.dumps(request))
    return inline, run_lvs(str(tmp_path / "netlist.json"))


def test_inline_extraction_anchors_nets_that_share_a_name(tmp_path):
    inline, kept = _chain_reports(tmp_path)

    assert inline["status"] == kept["status"] == "match", inline["mismatches"]
    assert inline["counts"] == kept["counts"]
    block = inline["derived_net_anchors"]
    assert block["unmatched_class_count"] == 0
    assert block["pair_count"] == kept["derived_net_anchors"]["pair_count"] == 2
    # Both internal nets keep the name the extraction gave them.
    assert block["pairs"] == [["A,Y", "N1"], ["A,Y", "N2"]]


@pytest.mark.parametrize(
    ("reference_net", "status"), [("N1", "match"), ("N2", "mismatch")]
)
def test_a_position_selector_occupies_the_one_net_it_picks(
    tmp_path, reference_net, status
):
    """``at_um`` picks the first internal wire, ``N1``'s counterpart, out of
    the two named ``A,Y``. No derived anchor may re-pair that wire, so a hint
    tying it to ``N2`` stays refused; the other ``A,Y`` net is not occupied by
    a hint that agrees with the structure."""
    request = _chain_request(tmp_path)
    selector = {"net": "A,Y", "at_um": [0.905, 1.19]}
    request["hints"] = {"same_nets": [[selector, reference_net]]}

    report = run_lvs(json.dumps(request))

    assert report["status"] == status, report["mismatches"]
    pairs = report["derived_net_anchors"]["pairs"]
    assert pairs == ([["A,Y", "N2"]] if status == "match" else [])


def _chain_netlist(
    internal: tuple[str, str], port: str
) -> tuple[kdb.Netlist, kdb.Circuit]:
    """``IN``-R-n1-R-n2-R-``port``, the two ends pinned, the internal nets
    named ``internal``."""
    netlist = kdb.Netlist()
    resistor = kdb.DeviceClassResistor()
    resistor.name = "RES"
    netlist.add(resistor)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    nets = [circuit.create_net(name) for name in ("IN", *internal, port)]
    for name, net in (("IN", nets[0]), (port, nets[-1])):
        circuit.connect_pin(circuit.create_pin(name), net)
    for a, b in zip(nets, nets[1:], strict=False):
        device = circuit.create_device(resistor)
        device.connect_terminal("A", a)
        device.connect_terminal("B", b)
    return netlist, circuit


def test_an_anchored_pin_does_not_occupy_the_nets_sharing_its_name():
    """The pinned net ``Y`` is anchored by its pin; two internal nets that are
    also named ``Y`` are different nets and still get their own anchors."""
    layout, layout_circuit = _chain_netlist(("Y", "Y"), "Y")
    reference, reference_circuit = _chain_netlist(("N1", "N2"), "Y")
    comparer = kdb.NetlistComparer()
    # The pins' own nets, fetched anew: the anchor skips them by net.
    pinned = [
        (circuit.net_by_name("IN"), list(circuit.each_net())[-1])
        for circuit in (layout_circuit, reference_circuit)
    ]

    derived = apply_derived_net_anchors(
        comparer,
        layout_circuit,
        reference_circuit,
        hints={},
        occupied=list(zip(*pinned, strict=True)),
        check=lambda: None,
    )

    assert derived.pairs == [("Y", "N1"), ("Y", "N2")]
    assert derived.skipped_occupied == 2
    assert comparer.compare(layout, reference)
