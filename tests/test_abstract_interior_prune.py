"""A LEF-backed abstracted macro's isolated routing is not traced (issue #12398).

``--abstract-cells`` keeps a matched macro's ``contact``/``metals``/``vias`` so
the parent can reach its pins, and connectivity extraction used to trace all of
it, once per placement. It now drops the clusters nothing can observe. These
tests build one synthetic macro, place it four times under routed parent wires,
and compare every result with the full-routing path (pruning switched off) on
the same files.

The macro (30 x 30 um, sky130 layers) carries, besides its LEF pins:

- a ``met1`` strap running inward from pin ``A``, beyond its LEF port;
- ``TIE1``/``TIE2``, shorted to each other only through internal ``met2``;
- a supply grid on ``VDD``;
- a ``met2`` feed-through no pin reaches, which two parent wires land on;
- a nested array of metal and vias isolated from all of the above (its size is
  the fixture's ``array`` parameter);
- a transistor cell, also placed on its own outside the macro.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract, extract_abstract, extract_abstract_trace
from klayout_tools.extract import run_extract
from klayout_tools.extract_abstract_prune import UNPRUNED
from klayout_tools.lvs import run_lvs

_ACTIVE, _POLY, _CONTACT = (65, 20), (66, 20), (66, 44)
_LI1, _MCON, _MET1, _VIA, _MET2 = (67, 20), (67, 44), (68, 20), (68, 44), (69, 20)
_LI1_LABEL, _MET1_LABEL, _MET2_LABEL = (67, 5), (68, 5), (69, 5)

#: Pin name -> its LEF ``PORT`` box, macro-local micrometres, on ``met1``.
_PORTS = {
    "A": (0.0, 5.0, 2.0, 6.0),
    "B": (28.0, 5.0, 30.0, 6.0),
    "TIE1": (0.0, 10.0, 2.0, 11.0),
    "TIE2": (28.0, 10.0, 30.0, 11.0),
    "VDD": (0.0, 25.0, 2.0, 26.0),
}

#: Four placements: as drawn, rotated, mirrored, rotated half a turn.
_PLACEMENTS = (
    kdb.Trans(0, False, 0, 0),
    kdb.Trans(1, False, 80_000, 0),
    kdb.Trans(0, True, 0, 80_000),
    kdb.Trans(2, False, 80_000, 80_000),
)


def _box(box_um) -> kdb.Box:
    return kdb.Box(*(round(value * 1000) for value in box_um))


def _draw(layout, cell, layer, box_um) -> None:
    cell.shapes(layout.layer(*layer)).insert(_box(box_um))


def _place(layout, parent, child, x_um=0.0, y_um=0.0, **array) -> None:
    trans = kdb.Trans(round(x_um * 1000), round(y_um * 1000))
    if not array:
        parent.insert(kdb.CellInstArray(child.cell_index(), trans))
        return
    parent.insert(
        kdb.CellInstArray(
            child.cell_index(),
            trans,
            kdb.Vector(round(array.get("dx", 0) * 1000), 0),
            kdb.Vector(0, round(array.get("dy", 0) * 1000)),
            array.get("nx", 1),
            array.get("ny", 1),
        )
    )


def _transistor(layout) -> kdb.Cell:
    """One NMOS with its source, drain and gate brought up to ``li1``."""
    cell = layout.create_cell("DEV")
    _draw(layout, cell, _ACTIVE, (0.0, 0.0, 2.0, 0.6))
    _draw(layout, cell, _POLY, (0.9, -0.5, 1.1, 1.6))
    for x0, y0 in ((0.2, 0.2), (1.6, 0.2), (0.9, 1.2)):
        _draw(layout, cell, _CONTACT, (x0, y0, x0 + 0.17, y0 + 0.17))
        _draw(layout, cell, _LI1, (x0 - 0.1, y0 - 0.1, x0 + 0.3, y0 + 0.3))
    return cell


def _isolated_array(layout, size: int) -> kdb.Cell:
    """``size`` x ``size`` stacks of li1/mcon/met1/via/met2, two levels deep."""
    bit = layout.create_cell("BIT")
    for layer in (_LI1, _MET1, _MET2):
        _draw(layout, bit, layer, (0.0, 0.0, 0.4, 0.4))
    for layer in (_CONTACT, _MCON, _VIA):
        _draw(layout, bit, layer, (0.1, 0.1, 0.25, 0.25))
    row = layout.create_cell("ROW")
    _place(layout, row, bit, dx=0.5, nx=size)
    array = layout.create_cell("ARRAY")
    _place(layout, array, row, dy=0.5, ny=size)
    return array


def _macro(layout, array: int, labelled: bool) -> kdb.Cell:
    macro = layout.create_cell("MAC")
    for name, box in _PORTS.items():
        _draw(layout, macro, _MET1, box)
        if labelled:
            x0, y0, x1, y1 = box
            at = kdb.Trans(round((x0 + x1) * 500), round((y0 + y1) * 500))
            macro.shapes(layout.layer(*_MET1_LABEL)).insert(kdb.Text(name, at))
    # Pin A's internal strap, beyond its port.
    _draw(layout, macro, _MET1, (2.0, 5.3, 8.0, 5.7))
    # TIE1 and TIE2 meet only through met2.
    _draw(layout, macro, _MET1, (2.0, 10.2, 3.0, 10.8))
    _draw(layout, macro, _MET1, (27.0, 10.2, 28.0, 10.8))
    _draw(layout, macro, _VIA, (2.4, 10.4, 2.6, 10.6))
    _draw(layout, macro, _VIA, (27.4, 10.4, 27.6, 10.6))
    _draw(layout, macro, _MET2, (2.0, 10.2, 28.0, 10.8))
    # Supply grid.
    _draw(layout, macro, _MET1, (0.0, 25.2, 30.0, 25.8))
    for x0 in (5.0, 23.0, 27.0):  # clear of the isolated array
        _draw(layout, macro, _VIA, (x0, 25.4, x0 + 0.2, 25.6))
        _draw(layout, macro, _MET2, (x0 - 0.2, 15.0, x0 + 0.4, 29.0))
    # Feed-through no pin reaches, and a strap nothing reaches.
    _draw(layout, macro, _MET2, (5.0, 2.0, 25.0, 2.6))
    _draw(layout, macro, _MET2, (5.0, 29.3, 25.0, 29.8))
    _place(layout, macro, _isolated_array(layout, array), 8.0, 11.5)
    return macro


def _wire(layout, top, trans, layer, box_um, label=None, at_um=None) -> None:
    """A parent shape given in macro-local coordinates, placed by ``trans``."""
    top.shapes(layout.layer(*layer)).insert(trans * _box(box_um))
    if label is not None:
        purpose = {_LI1: _LI1_LABEL, _MET1: _MET1_LABEL, _MET2: _MET2_LABEL}[layer]
        point = trans * kdb.Point(round(at_um[0] * 1000), round(at_um[1] * 1000))
        text = kdb.Text(label, kdb.Trans(point.x, point.y))
        top.shapes(layout.layer(*purpose)).insert(text)


def _write_design(
    path: Path, *, array: int = 16, labelled: bool = False, open_pin: bool = False
) -> str:
    """The routed top cell. ``open_pin`` stops instance 0's ``B`` wire short."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    macro = _macro(layout, array, labelled)
    device = _transistor(layout)
    _place(layout, macro, device, 24.0, 13.0)
    _place(layout, top, device, 100.0, 0.0)
    _wire(layout, top, kdb.Trans(), _LI1, (99.0, 0.1, 100.2, 0.4), "s", (99.5, 0.25))
    _wire(layout, top, kdb.Trans(), _LI1, (101.8, 0.1, 103.0, 0.4), "d", (102.5, 0.25))
    _wire(layout, top, kdb.Trans(), _LI1, (100.9, 1.3, 103.0, 1.5), "g", (102.5, 1.4))

    for k, trans in enumerate(_PLACEMENTS):
        top.insert(kdb.CellInstArray(macro.cell_index(), trans))
        if k == 1:
            # Lands on pin A's internal strap, not on its port.
            box = (6.0, -4.0, 6.5, 5.5)
            _wire(layout, top, trans, _MET1, box, f"a{k}", (6.25, -3.0))
        else:
            box = (-4.0, 5.2, 1.0, 5.8)
            _wire(layout, top, trans, _MET1, box, f"a{k}", (-3.0, 5.5))
        start = 31.0 if open_pin and k == 0 else 29.0
        box = (start, 5.2, 34.0, 5.8)
        _wire(layout, top, trans, _MET1, box, f"b{k}", (33.0, 5.5))
        box = (-4.0, 10.2, 1.0, 10.8)
        _wire(layout, top, trans, _MET1, box, f"t{k}", (-3.0, 10.5))
        box = (29.0, 10.2, 34.0, 10.8)
        _wire(layout, top, trans, _MET1, box, f"u{k}", (33.0, 10.5))
        box = (-4.0, 25.2, 1.0, 25.8)
        _wire(layout, top, trans, _MET1, box, f"p{k}", (-3.0, 25.5))
        box = (5.5, -4.0, 6.0, 2.3)
        _wire(layout, top, trans, _MET2, box, f"f{k}", (5.75, -3.0))
        box = (24.0, -4.0, 24.5, 2.3)
        _wire(layout, top, trans, _MET2, box, f"g{k}", (24.25, -3.0))
    layout.write(str(path))
    return str(path)


def _write_lef(path: Path, ports=None, extra: str = "") -> str:
    """A LEF ``MACRO MAC`` declaring ``ports`` on ``met1``."""
    lines = ["VERSION 5.8 ;", "MACRO MAC", "  ORIGIN 0.000 0.000 ;"]
    for name, (x0, y0, x1, y1) in (ports or _PORTS).items():
        lines += [
            f"  PIN {name}",
            "    DIRECTION INOUT ;",
            "    PORT",
            "      LAYER met1 ;",
            f"        RECT {x0:.3f} {y0:.3f} {x1:.3f} {y1:.3f} ;",
            "    END",
            f"  END {name}",
        ]
    lines += [extra, "END MAC", "END LIBRARY", ""]
    path.write_text("\n".join(lines))
    return str(path)


def _full_routing(monkeypatch) -> None:
    """Extract the way this code did before issue #12398."""
    monkeypatch.setattr(
        extract, "prune_abstract_interiors", lambda *_args, **_kwargs: UNPRUNED
    )
    monkeypatch.setattr(
        extract_abstract,
        "labelled_conductors",
        lambda _layout, _cell, _deck, *regions: regions,
    )


def _normalized(value):
    """A report value with run-specific fields removed: timing, file hashes,
    and what follows KLayout's cluster ids -- anonymous ``$<n>`` net numbers,
    ``net_id`` and the order of the top-level pins (``pin_index``), which is
    not a cross-build contract without ``--pins`` (issue #5534)."""
    if isinstance(value, dict):
        skip = {"net_id", "pin_index", "provenance", "timing", "netlist_path"}
        skip |= {"netlist_sha256", "netlist_normalized_sha256"}
        return {k: _normalized(v) for k, v in value.items() if k not in skip}
    if isinstance(value, list):
        items = [_normalized(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, str):
        return re.sub(r"\$\d+", "$n", value)
    return value


def _kinds(report: dict) -> list[tuple[str, str]]:
    return sorted((m["category"], m["severity"]) for m in report["mismatches"])


def _extract(gds: str, lef: str, out: Path) -> tuple[dict, list[str]]:
    report = run_extract(
        gds,
        "sky130",
        output=str(out),
        top="top",
        abstract_cell_patterns=("MAC",),
        abstract_cell_lef_paths=(lef,),
    )
    cards = out.read_text().replace("\n+", " ").splitlines()
    cards = [card for card in cards if card.startswith((".SUBCKT", "X", "M"))]
    # The top header's port order is not compared; see `_normalized`.
    return report, [
        " ".join([*card.split()[:2], *sorted(card.split()[2:])])
        if card.startswith(".SUBCKT top")
        else card
        for card in cards
    ]


def _pin_nets(cards: list[str]) -> dict[str, dict[str, str]]:
    """``{instance: {pin: net}}`` for the abstracted ``X`` cards."""
    order = next(card for card in cards if card.startswith(".SUBCKT MAC")).split()[2:]
    return {
        card.split()[0]: dict(zip(order, card.split()[1:-1], strict=True))
        for card in cards
        if card.startswith("X")
    }


def _compare_paths(tmp_path, monkeypatch, gds: str, lef: str) -> tuple[dict, list]:
    pruned, pruned_cards = _extract(gds, lef, tmp_path / "pruned.spice")
    with monkeypatch.context() as patched:
        _full_routing(patched)
        full, full_cards = _extract(gds, lef, tmp_path / "full.spice")
    assert _normalized(pruned) == _normalized(full)
    assert _normalized(pruned_cards) == _normalized(full_cards)
    return pruned, pruned_cards


@pytest.fixture
def traced(monkeypatch) -> list[dict[str, int]]:
    """Per extraction, the shapes registered with connectivity extraction,
    by layer name."""
    seen: list[dict[str, int]] = []
    original = extract._extract_connected_netlist

    def counting(l2n, join_same_named_nets):
        seen.append(
            {
                l2n.layer_name(i): l2n.layer_by_index(i).count()
                for i in l2n.layer_indexes()
            }
        )
        original(l2n, join_same_named_nets)

    monkeypatch.setattr(extract, "_extract_connected_netlist", counting)
    return seen


_ROUTING = ("contact", "metal0", "metal1", "metal2", "via0", "via1")


@pytest.mark.parametrize("labelled", [False, True])
def test_extra_interior_shapes_are_not_traced(tmp_path, monkeypatch, traced, labelled):
    """Two interior sizes, same interface and placement."""
    lef = _write_lef(tmp_path / "mac.lef")
    small, large = 16, 26
    counts: dict[tuple[str, int], int] = {}
    for size in (small, large):
        gds = _write_design(tmp_path / f"n{size}.gds", array=size, labelled=labelled)
        _extract(gds, lef, tmp_path / "out.spice")
        counts["pruned", size] = sum(traced[-1][name] for name in _ROUTING)
        with monkeypatch.context() as patched:
            _full_routing(patched)
            _extract(gds, lef, tmp_path / "out.spice")
        counts["full", size] = sum(traced[-1][name] for name in _ROUTING)

    assert counts["pruned", large] == counts["pruned", small]
    # Six shapes per bit, on each of four placements, were traced before.
    extra = 6 * (large**2 - small**2) * len(_PLACEMENTS)
    assert counts["full", large] - counts["full", small] == extra
    assert counts["pruned", small] <= counts["full", small] - 6 * small**2 * 4


def test_label_candidate_pass_skips_the_isolated_interior(tmp_path, monkeypatch):
    """A labelled macro is also traced once per cell type, before erasure."""
    seen: list[int] = []

    class Counting(kdb.LayoutToNetlist):
        def extract_netlist(self):
            seen.append(
                sum(self.layer_by_index(i).count() for i in self.layer_indexes())
            )
            super().extract_netlist()

    monkeypatch.setattr(kdb, "LayoutToNetlist", Counting)
    lef = _write_lef(tmp_path / "mac.lef")
    for size in (16, 26):
        gds = _write_design(tmp_path / f"n{size}.gds", array=size, labelled=True)
        _extract(gds, lef, tmp_path / "out.spice")
    # Two passes per run: label candidates, then the whole design.
    assert len(seen) == 4
    assert seen[0] == seen[2]
    assert seen[1] == seen[3]


@pytest.mark.parametrize("labelled", [False, True])
def test_extract_matches_the_full_routing_path(tmp_path, monkeypatch, labelled):
    gds = _write_design(tmp_path / "top.gds", labelled=labelled)
    lef = _write_lef(tmp_path / "mac.lef")
    report, cards = _compare_paths(tmp_path, monkeypatch, gds, lef)

    assert report["abstracted_cells"][0]["instance_count"] == 4
    assert report["abstracted_cells"][0]["pin_count"] == len(_PORTS)
    # The top-level copy of the macro's transistor cell keeps its device.
    assert report["device_count"] == 1
    mos = next(card for card in cards if card.startswith("M")).split()
    assert {mos[1], mos[2], mos[3]} == {"s", "g", "d"}

    instances = _pin_nets(cards)
    assert len(instances) == 4
    by_a = {nets["A"]: nets for nets in instances.values()}
    assert set(by_a) == {"a0", "a1", "a2", "a3"}  # a1 landed past the port
    for k in range(4):
        nets = by_a[f"a{k}"]
        assert nets["TIE1"] == nets["TIE2"] == f"t{k}|u{k}"
        assert nets["B"] == f"b{k}"
        assert nets["VDD"] == f"p{k}"
    # The feed-through still joins the two parent wires that land on it.
    names = {net["name"] for net in report["nets"]}
    assert {f"f{k}|g{k}" for k in range(4)} <= names
    # Dropped geometry is still reported as dead, as before.
    assert len(report["dead_metal"]) > 4 * 16 * 16


def test_open_parent_route_stays_open(tmp_path, monkeypatch):
    gds = _write_design(tmp_path / "open.gds", open_pin=True)
    lef = _write_lef(tmp_path / "mac.lef")
    _report, cards = _compare_paths(tmp_path, monkeypatch, gds, lef)
    b_nets = sorted(nets["B"] for nets in _pin_nets(cards).values())
    assert "b0" not in b_nets
    assert {"b1", "b2", "b3"} <= set(b_nets)


@pytest.mark.parametrize("open_pin", [False, True])
def test_lvs_verdict_matches_the_full_routing_path(tmp_path, monkeypatch, open_pin):
    lef = _write_lef(tmp_path / "mac.lef")
    connected = _write_design(tmp_path / "connected.gds")
    reference = tmp_path / "reference.spice"
    with monkeypatch.context() as patched:
        _full_routing(patched)
        _extract(connected, lef, reference)
    gds = _write_design(tmp_path / "layout.gds", open_pin=open_pin)
    request = json.dumps(
        {
            "layout": {
                "file": gds,
                "deck": "sky130",
                "abstract_cells": ["MAC"],
                "abstract_cell_lef": [lef],
            },
            "reference": {"netlist": str(reference), "top": "top"},
        }
    )
    pruned = run_lvs(request)
    with monkeypatch.context() as patched:
        _full_routing(patched)
        full = run_lvs(request)

    assert pruned["status"] == ("mismatch" if open_pin else "match")
    for field in ("status", "mismatch_count", "abstracted_cells"):
        assert _normalized(pruned.get(field)) == _normalized(full.get(field)), field
    # Which of the symmetric nets a finding names depends on the comparer's
    # pairing order, so compare the findings by kind.
    assert _kinds(pruned) == _kinds(full)


@pytest.mark.parametrize(
    "ports",
    [
        # Only some of the macro's terminals are declared.
        {name: _PORTS[name] for name in ("A", "B")},
        # Pin B's port sits where nothing is drawn.
        {**_PORTS, "B": (28.0, 7.0, 30.0, 8.0)},
        # Pin B's port spans the isolated array; its centre is on one stack.
        {**_PORTS, "B": (8.0, 11.5, 8.4, 11.9)},
    ],
    ids=["incomplete", "no-drawn-access", "inside-the-array"],
)
def test_imperfect_lef_keeps_the_full_routing_result(tmp_path, monkeypatch, ports):
    gds = _write_design(tmp_path / "top.gds")
    lef = _write_lef(tmp_path / "mac.lef", ports=ports)
    report, _cards = _compare_paths(tmp_path, monkeypatch, gds, lef)
    assert report["abstracted_cells"][0]["pin_count"] == len(ports)


def test_port_over_missing_access_creates_no_connection(tmp_path, monkeypatch):
    gds = _write_design(tmp_path / "top.gds")
    lef = _write_lef(tmp_path / "mac.lef", {**_PORTS, "B": (28.0, 7.0, 30.0, 8.0)})
    report, cards = _compare_paths(tmp_path, monkeypatch, gds, lef)
    assert not {nets["B"] for nets in _pin_nets(cards).values()} & {"b0", "b1"}
    assert any("no conductor found" in w for w in report["warnings"])


def test_pin_without_port_geometry_keeps_every_shape(tmp_path, monkeypatch, traced):
    """An unreadable interface is no basis for dropping anything."""
    gds = _write_design(tmp_path / "top.gds")
    bad = "  PIN NC\n    DIRECTION INOUT ;\n  END NC"
    lef = _write_lef(tmp_path / "mac.lef", extra=bad)
    report, _cards = _compare_paths(tmp_path, monkeypatch, gds, lef)
    assert traced[0] == traced[1]
    assert any("'NC'" in warning for warning in report["warnings"])


def test_label_only_macro_is_traced_whole(tmp_path, monkeypatch, traced):
    gds = _write_design(tmp_path / "top.gds", labelled=True)
    lef = tmp_path / "other.lef"
    lef.write_text("VERSION 5.8 ;\nMACRO OTHER\nEND OTHER\nEND LIBRARY\n")
    _compare_paths(tmp_path, monkeypatch, gds, str(lef))
    assert traced[0] == traced[1]


def test_unsettled_trace_keeps_every_shape(tmp_path, monkeypatch, traced):
    monkeypatch.setattr(extract_abstract_trace, "_MAX_TRACE_ROUNDS", 1)
    gds = _write_design(tmp_path / "top.gds")
    lef = _write_lef(tmp_path / "mac.lef")
    _compare_paths(tmp_path, monkeypatch, gds, lef)
    assert traced[0] == traced[1]
