"""Shared fixtures for ``klt extract --net-names-from-lvs`` (issue #9334).

A five-inverter chain on sky130 whose four internal nodes carry no label.
A 90-degree rotation of the same drawing is the "regeneration": the
connectivity is unchanged and ``klt lvs`` matches both against one
reference, but KLayout numbers the internal nodes differently. The exact
numbers are KLayout's, not this repo's, so the tests assert the property that
matters -- a ``$N`` name shared by both extractions names a *different* stage
in each -- rather than the spellings themselves.

Lifted into ``helpers/`` so the end-to-end and the unit-test modules can both
stay under the file-size ratchet's 500-line limit.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path

import klayout.db as kdb

from klayout_tools.lvs import run_lvs

_PITCH_NM = 4000
_STAGES = 5
#: The schematic's names for the chain's four internal nodes, in signal order.
_REFERENCE_NODES = ("N1", "N2", "N3", "N4")

#: Issue #9342's motivating shape: this many sibling inverters whose output
#: nets all carry the one label ``y``, so every one extracts as ``y`` (the
#: #1540 collision) and the SPICE writer disambiguates them as ``y``,
#: ``y$1``, ... only at write time. The schematic names them ``IN<i>``/``OUT<i>``
#: per sibling.
_SIBLINGS = 6
_SIBLING_OUTPUTS = tuple(f"OUT{i}" for i in range(_SIBLINGS))


def _draw_inverter(
    draw: Callable[[int, int, kdb.Box], None],
    label: Callable[[int, int, str, int, int], None],
    x0: int,
    stage: int,
    gate_label: str | None,
) -> None:
    """One inverter at ``x0`` on sky130 layers: an NMOS strip outside the
    n-well and a PMOS strip inside it, sharing a poly gate. Every net carries
    exactly one label -- the supplies with a per-stage suffix, so no two nets
    of the chain share a name -- except the output node, which is left
    unlabelled and therefore anonymous."""
    draw(65, 20, kdb.Box(x0, 0, x0 + 2000, 1000))  # diff (NMOS)
    draw(65, 20, kdb.Box(x0, 2000, x0 + 2000, 3000))  # diff (PMOS, in nwell)
    draw(64, 20, kdb.Box(x0 - 500, 1500, x0 + 2500, 3500))  # nwell
    draw(66, 20, kdb.Box(x0 + 800, -200, x0 + 1200, 3200))  # shared poly gate
    for y0 in (0, 2000):
        draw(66, 44, kdb.Box(x0 + 100, y0 + 300, x0 + 300, y0 + 700))  # licon1
        draw(66, 44, kdb.Box(x0 + 1700, y0 + 300, x0 + 1900, y0 + 700))  # licon1
        draw(67, 20, kdb.Box(x0, y0 + 200, x0 + 400, y0 + 800))  # li1 (source)
        draw(67, 20, kdb.Box(x0 + 1600, y0 + 200, x0 + 2000, y0 + 800))  # li1 (drain)
    # Both drains are one node: a li1 strip between the pads.
    draw(67, 20, kdb.Box(x0 + 1600, 200, x0 + 2000, 2800))
    draw(66, 44, kdb.Box(x0 + 900, 1400, x0 + 1100, 1600))  # gate licon1
    draw(67, 20, kdb.Box(x0 + 850, 1350, x0 + 1150, 1650))  # gate li1
    # Well tap (PMOS body) and substrate tap, the latter joined to the source.
    draw(65, 44, kdb.Box(x0 - 400, 2400, x0 - 200, 2600))  # tap
    draw(66, 44, kdb.Box(x0 - 380, 2450, x0 - 220, 2550))  # licon1
    draw(67, 20, kdb.Box(x0 - 450, 2400, x0 - 150, 2600))  # li1
    label(64, 5, f"VPB{stage}", x0 - 300, 2500)
    draw(65, 44, kdb.Box(x0 - 400, -800, x0 - 200, -200))  # tap
    draw(66, 44, kdb.Box(x0 - 380, -650, x0 - 220, -550))  # licon1
    draw(67, 20, kdb.Box(x0 - 450, -700, x0 - 150, -500))  # li1
    draw(67, 20, kdb.Box(x0 + 100, -600, x0 + 300, 300))  # li1 to the source pad
    label(67, 5, f"VGND{stage}", x0 - 300, -600)
    label(67, 5, f"VGND{stage}", x0 + 200, 500)
    label(67, 5, f"VPWR{stage}", x0 + 200, 2500)
    if gate_label is not None:
        label(67, 5, gate_label, x0 + 1000, 1500)


def make_chain(transform: kdb.Trans) -> kdb.Layout:
    """``_STAGES`` inverters in a row, ``A`` into the first and ``Y`` out of
    the last, the internal nodes unlabelled; ``transform`` applied whole."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer: int, datatype: int, text: str, x: int, y: int) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    starts = [index * _PITCH_NM for index in range(_STAGES)]
    for index, x0 in enumerate(starts):
        _draw_inverter(draw, label, x0, index, "A" if index == 0 else None)
    for x0 in starts[:-1]:
        # This stage's drain strip to the next stage's gate pad.
        draw(67, 20, kdb.Box(x0 + 1600, 1150, x0 + 5150, 1380))
    label(67, 5, "Y", starts[-1] + 1800, 500)
    top.transform(transform)
    return layout


def write_gds(layout: kdb.Layout, path: Path) -> str:
    layout.write(str(path))
    return str(path)


def make_siblings() -> kdb.Layout:
    """``_SIBLINGS`` independent inverters in a row, each gate labelled
    ``IN<i>`` and each drain labelled ``y``: six distinct nets that all
    extract under the one name ``y`` -- the sibling-collision shape of
    #1540, and the case a display name alone cannot resolve (#9342)."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer: int, datatype: int, text: str, x: int, y: int) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    for index in range(_SIBLINGS):
        x0 = index * _PITCH_NM
        _draw_inverter(draw, label, x0, index, f"IN{index}")
        label(67, 5, "y", x0 + 1800, 1800)  # on the drain strip, mid-height
    return layout


def _stage_output(nets: Mapping[str, str]) -> str:
    """An NMOS's drain, read as "the terminal that is not its VGND supply" --
    the orientation-independent spelling, so a rotated layout reads the same."""
    return nets["s"] if nets["s"].startswith("\\$") else nets["d"]


def chain_outputs(devices: list[dict]) -> list[str]:
    """The anonymous output nodes in signal order: ``N1`` is the drain of the
    inverter whose gate is ``A``, and so on down the chain."""
    by_gate = {
        device["nets"]["g"]: device["nets"]
        for device in devices
        if device["class"] == "nfet"
    }
    outputs = []
    nets = by_gate["A"]
    while _stage_output(nets) in by_gate:
        outputs.append(_stage_output(nets))
        nets = by_gate[outputs[-1]]
    return outputs


def reference_netlist(extract_report: Mapping, path: Path) -> str:
    """The plain layout's written netlist with its anonymous nodes replaced by
    the schematic's own names -- the reference ``klt lvs`` compares against."""
    text = Path(extract_report["netlist_path"]).read_text()
    anonymous_nodes = zip(
        _REFERENCE_NODES, chain_outputs(extract_report["devices"]), strict=True
    )
    for node, anonymous in anonymous_nodes:
        text = re.sub(re.escape(anonymous) + r"(?!\d)", node, text)
    path.write_text(text)
    return str(path)


def lvs_report(gds: str, reference: str, path: Path) -> str:
    """``klt lvs`` of ``gds`` against ``reference``, written to ``path`` as
    the JSON report ``klt extract --net-names-from-lvs`` reads."""
    request = path.with_suffix(".request.json")
    request.write_text(
        json.dumps(
            {
                "layout": {"file": gds, "deck": "sky130", "top": "TOP"},
                "reference": {"netlist": reference, "top": "TOP"},
            }
        )
    )
    report = run_lvs(str(request))
    assert report["status"] == "match", report["mismatches"]
    path.write_text(json.dumps(report))
    return str(path)


def device_cards(netlist_path: str) -> list[str]:
    """The written deck without its placement comments, which a rotation
    changes and nothing else here does."""
    return [
        line
        for line in Path(netlist_path).read_text().splitlines()
        if not line.startswith("* device instance")
    ]


def sibling_reference(extract_report: Mapping, path: Path) -> str:
    """The siblings' written netlist with each stage's output token replaced
    by the schematic's ``OUT<i>`` -- the reference ``klt lvs`` compares
    against. The writer tells the six ``y`` nets apart as ``y``, ``y$1``, ...
    only here, so the token of stage ``i`` is read off its own devices: the
    drain of the n-device whose gate is ``IN<i>``."""
    text = Path(extract_report["netlist_path"]).read_text()
    cards = text.replace("\n+", " ").splitlines()
    schematic_name = {}
    for card in cards:
        if card.startswith("M") and " nfet " in card:
            drain, gate = card.split()[1:3]
            schematic_name[drain] = f"OUT{gate.removeprefix('IN')}"
    assert sorted(schematic_name.values()) == sorted(_SIBLING_OUTPUTS), schematic_name
    lines = [
        line
        if line.startswith("*")
        else " ".join(schematic_name.get(token, token) for token in line.split(" "))
        for line in text.splitlines()
    ]
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def sibling_outputs(devices: list[dict]) -> dict[str, str]:
    """``{input net: the output net of the inverter it drives}`` -- which
    name each sibling's output carries, read off the n-device's own gate and
    its non-supply terminal rather than trusted to position or to the shared
    name."""
    return {
        device["nets"]["g"]: device["nets"]["d"]
        if device["nets"]["s"].startswith("VGND")
        else device["nets"]["s"]
        for device in devices
        if device["class"] == "nfet"
    }


def subckt_ports(cards: list[str]) -> list[str]:
    """The ``.SUBCKT`` header's port list, continuation lines joined."""
    start = next(i for i, line in enumerate(cards) if line.startswith(".SUBCKT "))
    header = [cards[start].removeprefix(".SUBCKT ")]
    for line in cards[start + 1 :]:
        if not line.startswith("+"):
            break
        header.append(line[1:].strip())
    return " ".join(header).split()[1:]
