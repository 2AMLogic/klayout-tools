"""Abstract pin wiring of power-only cells across distinct supplies (issue #10077).

A flat block is mostly fill and tap cells: each carries only supply pins, and
every placement used to pay one full ``LayoutToNetlist.probe_net`` per pin to
be told it sits on the same rail as its neighbours. ``NetPolygons`` answers a
net that recurs from its own polygons instead. What must not change is the
physical binding: each placement's pin still lands on the net its geometry
reaches -- a second supply island, a supply wired to the wrong rail, or no
rail at all -- and ``klt lvs`` still reads those bindings for its power check.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract
import klayout_tools.extract_abstract_pin_join as pin_join
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from lvs_power_domains_support import fake_pdk, write

_LI, _LABEL = (67, 20), (67, 5)
_WIDTH, _HEIGHT = 1400, 2720
_PATTERNS = ("mylib__fill*", "mylib__tap*", "mylib__inv*")
_LIBRARY = ".subckt mylib__fill_1 VGND VPWR\n.ends\n"
_LIBRARY += ".subckt mylib__tap_1 VGND VPWR\n.ends\n"
_LIBRARY += ".subckt mylib__inv_1 A VGND VPB VNB VPWR Y\n.ends\n"
_RAIL = 10

#: One strip of placements, left to right: ``x0, VPWR rail label, VGND rail
#: label, power-only cells, inverters``. ``None`` draws no rail, so that pin
#: reaches only the cell's own pad. A strip's ``x`` range is its own, so an
#: instance's rank among its cell type follows its strip.
_MAIN = (0, "VPWR", "VGND", _RAIL, 1)
#: A second, separate island, placed with the other power-only cell type.
_ISLAND = (200_000, "VPWR_B", "VGND_B", _RAIL, 1)
#: Both pads of these cells reach one ground-named rail: the wrong supply.
_WRONG = (400_000, "VGND_C", "VGND_C", 2, 0)
_OPEN = (600_000, None, None, 1, 0)
_HALF_OPEN = (600_000 + 2 * _WIDTH, "VPWR_D", None, 1, 0)
_STRIPS = (_MAIN, _ISLAND, _WRONG, _OPEN, _HALF_OPEN)


def _pad(cell, li, label, name, box):
    cell.shapes(li).insert(box)
    cell.shapes(label).insert(
        kdb.Text(
            name, kdb.Trans((box.left + box.right) // 2, (box.bottom + box.top) // 2)
        )
    )


def _layout(strips=_STRIPS):
    layout = kdb.Layout()
    layout.dbu = 0.001
    li, label = layout.layer(*_LI), layout.layer(*_LABEL)
    fill = layout.create_cell("mylib__fill_1")
    tap = layout.create_cell("mylib__tap_1")
    for cell in (fill, tap):
        _pad(cell, li, label, "VPWR", kdb.Box(0, 0, _WIDTH, 170))
        _pad(cell, li, label, "VGND", kdb.Box(0, _HEIGHT - 170, _WIDTH, _HEIGHT))
    inv = layout.create_cell("mylib__inv_1")
    _pad(inv, li, label, "VPWR", kdb.Box(0, 0, _WIDTH, 170))
    _pad(inv, li, label, "VGND", kdb.Box(0, _HEIGHT - 170, _WIDTH, _HEIGHT))
    for name, box in (
        ("A", kdb.Box(100, 900, 500, 1300)),
        ("Y", kdb.Box(900, 1500, 1300, 1900)),
        ("VPB", kdb.Box(900, 300, 1300, 500)),
        ("VNB", kdb.Box(100, 2200, 500, 2400)),
    ):
        _pad(inv, li, label, name, box)
    top = layout.create_cell("top")
    for x0, vpwr, vgnd, fills, invs in strips:
        # The second island is placed with the other power-only cell type.
        power_only = tap if vpwr == "VPWR_B" else fill
        for index in range(fills):
            top.insert(
                kdb.CellInstArray(
                    power_only.cell_index(), kdb.Trans(x0 + index * _WIDTH, 0)
                )
            )
        x = x0 + fills * _WIDTH
        for net, rail in (("VPWR", vpwr), ("VGND", vgnd)):
            if rail is not None:
                bottom, top_y = (0, 170) if net == "VPWR" else (_HEIGHT - 170, _HEIGHT)
                top.shapes(li).insert(kdb.Box(x0, bottom, x + invs * _WIDTH, top_y))
                top.shapes(label).insert(
                    kdb.Text(
                        rail, kdb.Trans(x0 + 700, 85 if net == "VPWR" else _HEIGHT - 85)
                    )
                )
        if vpwr is not None and vpwr == vgnd:
            # One net under both rails, so both pins of the cell reach it.
            top.shapes(li).insert(kdb.Box(x0 - 340, 0, x0, _HEIGHT))
        for index in range(invs):
            x = x + index * _WIDTH
            top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(x, 0)))
            top.shapes(li).insert(kdb.Box(x + 300, 1000, x + 2000, 1100))
            top.shapes(label).insert(kdb.Text(f"a{x}", kdb.Trans(x + 1500, 1050)))
    return layout


class _DirectProbe:
    """``probe_net`` itself, where ``NetPolygons`` is built."""

    def __init__(self, l2n, dbu):
        self._l2n = l2n

    def __call__(self, region, point):
        return self._l2n.probe_net(region, point)


def _extract(tmp_path, strips=_STRIPS, *, cache=True, probes=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    gds = str(tmp_path / "block.gds")
    _layout(strips).write(gds)
    with pytest.MonkeyPatch.context() as patched:
        if not cache:
            patched.setattr(pin_join, "NetPolygons", _DirectProbe)
        if probes is not None:
            real, wiring = kdb.LayoutToNetlist.probe_net, extract._wire_abstract_cells

            def counting(l2n, region, point):
                return _counted(probes, real, l2n, region, point)

            def wired(*args, **kwargs):
                patched.setattr(kdb.LayoutToNetlist, "probe_net", counting)
                return wiring(*args, **kwargs)

            patched.setattr(extract, "_wire_abstract_cells", wired)
        return run_extract(gds, "sky130", top="top", abstract_cell_patterns=_PATTERNS)


def _pins(report):
    """``{instance: {pin: net}}`` off the written ``X`` cards."""
    lines = Path(report["netlist_path"]).read_text().splitlines()
    order = {
        fields[1]: fields[2:]
        for fields in (
            line.split() for line in lines if line.startswith(".SUBCKT mylib__")
        )
    }
    pins = {}
    for line in lines:
        if line.startswith("Xmylib__"):
            name, *nets, cell = line.split()
            # The writer escapes an anonymous ``$N`` node as ``\\$N``.
            nets = [net.removeprefix("\\") for net in nets]
            pins[name[1:]] = dict(zip(order[cell], nets, strict=True))
    return pins


def _counted(calls, real, l2n, region, point):
    """``real``, having noted the point it is asked for. The class attribute
    is called unbound, so ``l2n`` arrives explicitly."""
    calls.append(point)
    return real(l2n, region, point)


def _fill(index):
    return f"mylib__fill_1_{index}"


def _tap(index):
    return f"mylib__tap_1_{index}"


def test_each_placement_binds_the_net_its_geometry_reaches(tmp_path):
    """The power-only cells of the main island and of a second, separate one
    land on their own rails; the wrong-supply cells land both pins on the
    ground rail; the open ones keep their own isolated pad nets."""
    pins = _pins(_extract(tmp_path))
    for index in range(_RAIL):
        assert pins[_fill(index)] == {"VGND": "VGND", "VPWR": "VPWR"}
        assert pins[_tap(index)] == {"VGND": "VGND_B", "VPWR": "VPWR_B"}
    for index in (_RAIL, _RAIL + 1):
        assert pins[_fill(index)] == {"VGND": "VGND_C", "VPWR": "VGND_C"}
    open_both = pins[_fill(_RAIL + 2)]
    assert len(set(open_both.values())) == 2
    assert all(net.startswith("$") for net in open_both.values())
    half_open = pins[_fill(_RAIL + 3)]
    assert half_open["VPWR"] == "VPWR_D"
    assert half_open["VGND"].startswith("$")
    # The signal-bearing cells ride their own strip's rails.
    assert pins["mylib__inv_1_0"]["VPWR"] == "VPWR"
    assert pins["mylib__inv_1_0"]["VGND"] == "VGND"
    assert pins["mylib__inv_1_1"]["VPWR"] == "VPWR_B"
    assert pins["mylib__inv_1_1"]["VGND"] == "VGND_B"


def test_signal_pins_still_reach_their_routed_nets(tmp_path):
    pins = _pins(_extract(tmp_path))
    for index, x0 in ((0, _MAIN[0]), (1, _ISLAND[0])):
        inv = pins[f"mylib__inv_1_{index}"]
        assert inv["A"] == f"a{x0 + _RAIL * _WIDTH}"
        for pin in ("Y", "VPB", "VNB"):
            assert inv[pin].startswith("$")


def test_wrong_and_open_supplies_keep_their_diagnostics(tmp_path):
    """The tied-pin warning names exactly the two wrong-supply cells; the open
    pads are routing stubs, so they bind without a no-conductor warning."""
    warnings = _extract(tmp_path)["warnings"]
    (tied,) = [w for w in warnings if "separately declared pins" in w]
    for index in (_RAIL, _RAIL + 1):
        assert _fill(index) in tied
    assert tied.count("mylib__fill_1_") == 2
    assert "VGND_C" in tied
    assert not any("no conductor found" in w for w in warnings)


def test_recurring_rails_are_answered_without_a_probe(tmp_path):
    """Each rail is probed until it recurs, then answered from its polygons;
    the pads that never recur keep their plain probes."""
    probes = []
    _extract(tmp_path, probes=probes)
    points = (_RAIL + 4) * 2 + _RAIL * 2 + 2 * 6
    on_rail = _RAIL + 1  # fills plus the inverter on each of the four rails
    served = on_rail - pin_join._POPULAR_NET_PROBES
    assert served > 0
    assert len(probes) == points - 4 * served


def test_cached_and_direct_probes_write_the_same_netlist(tmp_path):
    cached = _extract(tmp_path / "cached")
    direct = _extract(tmp_path / "direct", cache=False)
    assert (
        Path(cached["netlist_path"]).read_bytes()
        == Path(direct["netlist_path"]).read_bytes()
    )
    assert cached["warnings"] == direct["warnings"]
    assert cached["abstracted_cells"] == direct["abstracted_cells"]


def test_a_point_on_a_polygon_edge_is_left_to_the_probe():
    """Inside its polygon the net is answered; on the edge a neighbour could
    also reach the point, so the probe decides there."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    li = layout.layer(*_LI)
    top.shapes(li).insert(kdb.Box(0, 0, 10_000, 170))
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, [li]))
    region = kdb.Region(top.begin_shapes_rec(li))
    l2n.register(region, "li1")
    l2n.connect(region)
    l2n.extract_netlist()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(pin_join, "_POPULAR_NET_PROBES", 1)
        calls = []
        real = kdb.LayoutToNetlist.probe_net
        patched.setattr(
            kdb.LayoutToNetlist,
            "probe_net",
            lambda l2n, region, point: _counted(calls, real, l2n, region, point),
        )
        probe = pin_join.NetPolygons(l2n, layout.dbu)
        net = probe(region, kdb.Point(5000, 85))
        assert net is not None and len(calls) == 1
        for served in (kdb.Point(9000, 85), kdb.Point(9999, 85), kdb.Point(1, 1)):
            assert probe(region, served).cluster_id == net.cluster_id
        assert len(calls) == 1
        for edge in (
            kdb.Point(5000, 0),
            kdb.Point(5000, 170),
            kdb.Point(0, 85),
            kdb.Point(10_000, 85),
        ):
            assert probe(region, edge).cluster_id == net.cluster_id
        assert len(calls) == 5


@pytest.mark.parametrize("complex_rail", [False, True])
def test_non_box_rail_keeps_notch_and_edge_probes(monkeypatch, complex_rail):
    """Cover both cached containment of a small polygon and decomposition
    of a large rail, with a distinct net inside the rail's bounding box."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    li = layout.layer(*_LI)
    rail = kdb.Region(kdb.Box(-1000, 0, 100_000, 170))
    for x in range(0, 100_000 if complex_rail else 1000, 1000):
        rail.insert(kdb.Box(x + 150, 170, x + 310, 500))
    rail.merge()
    (polygon,) = list(rail.each())
    assert not polygon.is_box()
    assert (polygon.num_points() > pin_join._MAX_PROBE_POLYGON_POINTS) == complex_rail
    top.shapes(li).insert(rail)
    # This island is in a notch between the teeth, inside the rail's bbox.
    top.shapes(li).insert(kdb.Box(600, 300, 800, 500))
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, [li]))
    region = kdb.Region(top.begin_shapes_rec(li))
    l2n.register(region, "li1")
    l2n.connect(region)
    l2n.extract_netlist()
    real = kdb.LayoutToNetlist.probe_net
    calls = []
    monkeypatch.setattr(pin_join, "_POPULAR_NET_PROBES", 1)
    monkeypatch.setattr(pin_join, "_MAX_PROBE_BUCKET_ENTRIES", 1)
    monkeypatch.setattr(
        kdb.LayoutToNetlist,
        "probe_net",
        lambda l2n, region, point: _counted(calls, real, l2n, region, point),
    )
    probe = pin_join.NetPolygons(l2n, layout.dbu)
    net = probe(region, kdb.Point(500, 85))
    assert net is not None and len(calls) == 1
    for point in (kdb.Point(-1, 85), kdb.Point(32_000, 85), kdb.Point(95_000, 85)):
        assert probe(region, point).cluster_id == net.cluster_id
    assert len(calls) == 1

    # The small polygon covers the stub. For a complex rail the narrow
    # rectangle is deliberately omitted and is answered by the direct probe.
    assert probe(region, kdb.Point(200, 300)).cluster_id == net.cluster_id
    assert len(calls) == 1 + int(complex_rail)
    for point in (kdb.Point(500, 0), kdb.Point(150, 300)):
        assert probe(region, point).cluster_id == net.cluster_id
        assert calls[-1] == point
    # A bbox-only test would return the supply net for both these points.
    island = probe(region, kdb.Point(700, 400))
    assert island is not None and island.cluster_id != net.cluster_id
    assert calls[-1] == kdb.Point(700, 400)
    # The bucket is full, so the island remains on the direct probe path.
    before = len(calls)
    assert probe(region, kdb.Point(700, 400)).cluster_id == island.cluster_id
    assert len(calls) == before + 1
    assert probe(region, kdb.Point(500, 400)) is None
    assert calls[-1] == kdb.Point(500, 400)


@pytest.mark.parametrize("gap", [False, True])
def test_enclosing_rings_stay_out_of_their_interior_buckets(monkeypatch, gap):
    """Two warmed supply rings around a core must not make every unrelated
    pin inside them pay a containment test against each ring (#10077). A
    closed ring is split into strips; one with a gap has no hole and is kept
    whole, but only in the buckets it touches."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    li = layout.layer(*_LI)
    core = kdb.Box(0, 0, 200_000, 200_000)
    rings = []
    for gap in (4_000, 8_000):
        outer = core.enlarged(gap, gap)
        ring = kdb.Region(outer) - kdb.Region(outer.enlarged(-1_000, -1_000))
        if gap:
            ring -= kdb.Region(kdb.Box(150_000, outer.top - 2_000, 160_000, outer.top))
        (polygon,) = list(ring.each())
        assert polygon.holes() == int(not gap)
        assert polygon.num_points() <= pin_join._MAX_PROBE_POLYGON_POINTS
        top.shapes(li).insert(ring)
        rings.append(outer)
    # Unrelated pads, one per interior bucket row, all inside both rings.
    pads = [kdb.Box(x, x, x + 200, x + 200) for x in range(16_000, 200_000, 32_000)]
    for pad in pads:
        top.shapes(li).insert(pad)
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, [li]))
    region = kdb.Region(top.begin_shapes_rec(li))
    l2n.register(region, "li1")
    l2n.connect(region)
    l2n.extract_netlist()

    probe = pin_join.NetPolygons(l2n, layout.dbu)
    # Warm both rings on their left sides, as a column of ring taps would.
    ring_nets = []
    for outer in rings:
        x = outer.left + 500
        nets = {
            probe(region, kdb.Point(x, outer.bottom + 20_000 * step)).cluster_id
            for step in range(1, pin_join._POPULAR_NET_PROBES + 1)
        }
        (net,) = nets
        ring_nets.append(net)
    assert ring_nets[0] != ring_nets[1]

    real_probe, real_covering = kdb.LayoutToNetlist.probe_net, kdb.Region.covering
    calls, covering = [], []
    monkeypatch.setattr(
        kdb.LayoutToNetlist,
        "probe_net",
        lambda l2n, region, point: _counted(calls, real_probe, l2n, region, point),
    )

    def counted_covering(shape, other):
        covering.append(other)
        return real_covering(shape, other)

    monkeypatch.setattr(kdb.Region, "covering", counted_covering)
    # Every ring side is answered from the cache.
    for outer, net in zip(rings, ring_nets, strict=True):
        for point in (
            kdb.Point(outer.left + 500, outer.center().y),
            kdb.Point(outer.right - 500, outer.center().y),
            kdb.Point(outer.center().x, outer.bottom + 500),
            kdb.Point(outer.center().x, outer.top - 500),
        ):
            assert probe(region, point).cluster_id == net
    assert not calls
    covering.clear()
    # Pins inside the rings resolve to their own pads, with no ring tested.
    for pad in pads:
        net = probe(region, pad.center())
        assert net is not None and net.cluster_id not in ring_nets
    assert len(calls) == len(pads)
    assert not covering
    # No bucket lying wholly inside the core holds a ring piece.
    last = core.right // probe._cell - 1
    for (_, cx, cy), bucket in probe._grid.items():
        assert not (0 <= cx <= last and 0 <= cy <= last and bucket), (cx, cy)


def test_complex_angled_polygon_is_left_to_the_probe():
    # Trapezoid decomposition can round angled edges in integer dbu.
    polygon = kdb.Polygon.ellipse(kdb.Box(0, 0, 100_000, 10_000), 32)
    assert polygon.num_points() > pin_join._MAX_PROBE_POLYGON_POINTS
    assert not polygon.is_rectilinear()
    assert not pin_join._probe_pieces(polygon, 32_000)


def _lvs(tmp_path, strips=_STRIPS, **options):
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    gds = str(tmp_path / "block.gds")
    _layout(strips).write(gds)
    fake_pdk(tmp_path, _LIBRARY)
    # No reference instance connects a supply: the pins every master
    # declares and the reference never names are the power-pin universe.
    lines = []
    for x0, _vpwr, _vgnd, fills, invs in strips:
        master = "mylib__tap_1" if x0 == _ISLAND[0] else "mylib__fill_1"
        lines += [f"{master} c{x0}_{i} ();" for i in range(fills)]
        lines += [
            f"mylib__inv_1 u{x0}_{i} (.A(a{x0}_{i}), .Y(), .VPB(), .VNB());"
            for i in range(invs)
        ]
    request = {
        "layout": {
            "file": gds,
            "deck": "sky130",
            "top": "top",
            "abstract_cells": list(_PATTERNS),
        },
        "reference": {
            "netlist": write(
                tmp_path / "ref.v",
                "module top();\n  " + "\n  ".join(lines) + "\nendmodule\n",
            ),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": str(tmp_path),
        },
    }
    if options:
        request["options"] = options
    return run_lvs(json.dumps(request))["power_connectivity"]


def test_lvs_reads_each_island_as_its_own_domain(tmp_path):
    """Two named islands without a declaration disagree; declared, both are
    clean -- the fillers the signal compare prunes were read first."""
    island = _ISLAND[:4] + (0,)  # taps alone: one entry claims them all
    power = _lvs(tmp_path, (_MAIN, island))
    assert power["status"] == "mismatch"
    assert {f["pin"] for f in power["findings"]} == {"VGND", "VPWR"}
    for finding in power["findings"]:
        assert finding["rule"] == "power.inconsistent_pin_net"
        assert finding["instance_count"] == 2 * _RAIL + 1
        pin = finding["pin"]
        assert {g["net"]: g["instance_count"] for g in finding["nets"]} == {
            pin: _RAIL + 1,
            f"{pin}_B": _RAIL,
        }

    declared = [
        {"pin": pin, "instances": "mylib__tap_1_*", "net": net}
        for pin, net in (("VPWR", "VPWR_B"), ("VGND", "VGND_B"))
    ]
    power = _lvs(
        tmp_path / "declared", (_MAIN, island), power_connectivity={"domains": declared}
    )
    assert power["status"] == "match", power["findings"]
    assert power["findings"] == []
    assert power["unmatched_domains"] == []


def test_lvs_reports_a_wrong_or_open_supply_on_a_power_only_cell(tmp_path):
    """A filler whose supply pin reaches the ground rail, or no rail, is a
    power finding exactly as a signal cell's would be."""
    power = _lvs(
        tmp_path,
        (_MAIN, _WRONG, _OPEN, _HALF_OPEN),
        power_connectivity={"expected_nets": {"VPWR": "VPWR", "VGND": "VGND"}},
    )
    assert power["status"] == "mismatch"
    by_pin = {f["pin"]: f for f in power["findings"]}
    assert by_pin["VPWR"]["rule"] == "power.unexpected_pin_net"
    wrong = {g["net"]: g for g in by_pin["VPWR"]["nets"]}
    assert wrong["VGND_C"]["instance_count"] == 2
    assert sorted(i["instance"] for i in wrong["VGND_C"]["instances"]) == [
        _fill(_RAIL),
        _fill(_RAIL + 1),
    ]
    assert wrong["VPWR_D"]["instance_count"] == 1
    (open_net,) = [net for net in wrong if net.startswith("$")]
    assert wrong[open_net]["instance_count"] == 1
    assert wrong[open_net]["instances"][0]["instance"] == _fill(_RAIL + 2)

    grounded = {g["net"]: g["instance_count"] for g in by_pin["VGND"]["nets"]}
    assert grounded.pop("VGND_C") == 2
    # The nets ``nets[]`` lists are the offending ones only.
    assert sorted(grounded.values()) == [1, 1]
    assert all(net.startswith("$") for net in grounded)
