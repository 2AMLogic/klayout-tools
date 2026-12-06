"""GF180 contact resistance measured through extracted MOS terminal paths (#8907)."""

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ldmos import (
    make_ldmos_layout,
    make_shared_drain_ldmos_layout,
)
from klayout_tools.extract import run_extract


def _two_gates(*, mixed=False, bent=False):
    """The reported two-gate layout, optionally with a PMOS and a shared S/D bus."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TWO_GATES")

    def rect(layer, *coords):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(*coords))

    def label(name, x, y):
        top.shapes(layout.layer(34, 10)).insert(kdb.Text(name, x, y))

    for x in (0, 4000):
        pmos = mixed and x == 4000
        rect(22, x, 0, x + 1400, 1000)
        rect(31 if pmos else 32, x - 200, -200, x + 1600, 1200)
        if pmos:
            rect(21, x - 500, -500, x + 1900, 1500)
        if bent:
            # Turn inside COMP, then return to the original gate-contact pad.
            rect(30, x + 560, -300, x + 840, 940)
            rect(30, x + 560, 660, x + 1900, 940)
            rect(30, x + 1620, 660, x + 1900, 1790)
            rect(30, x + 560, 1510, x + 1900, 1790)
        else:
            rect(30, x + 560, -300, x + 840, 1700)
        rect(30, x + 400, 1350, x + 1000, 1950)
        for dx, dy in ((240, 500), (1160, 500), (700, 1650)):
            rect(33, x + dx - 110, dy - 110, x + dx + 110, dy + 110)
            rect(34, x + dx - 210, dy - 210, x + dx + 210, dy + 210)
    rect(34, 490, 1440, 4910, 1860)
    label("G", 700, 1650)
    if mixed:
        # Isolated outer terminals have promoted M1 pins. The two inner
        # contacts share M1 so their distinct resistances appear in series.
        rect(34, 950, 290, 4450, 710)
        label("NP", 2500, 500)
        label("N", 240, 500)
        label("P", 5160, 500)
    return layout


def _extract(path, corner="nominal", override=None):
    return run_extract(
        str(path),
        "gf180mcu",
        output=str(path.with_suffix(".spice")),
        parasitics=True,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=override,
        deck_options={"parasitic_corner": corner},
    )


def _graphs(path, corner="nominal", override=None):
    nets = _extract(path, corner, override)["parasitics"]["nets"]
    return {n["net"]: n["resistance_graph"] for n in nets}


def test_nominal_gate_pair_matches_eight_ohm_control(tmp_path):
    path = tmp_path / "two-gates.gds"
    _two_gates().write(str(path))
    for graph in (_graphs(path, override=8)["G"], _graphs(path)["G"]):
        assert graph["status"] == "ok"
        assert all(d["code"] != "via_resistance_unknown" for d in graph["diagnostics"])
        # Each gate is one device terminal (#8909); the pair crosses both poly
        # contacts and the shared M1 bus.
        assert graph["terminals"] == ["device@0.7000,0.0000", "device@4.7000,0.0000"]
        assert graph["pair_resistance_ohm"][0][1] == pytest.approx(47.5223, abs=0.0001)


@pytest.mark.parametrize(
    ("corner", "override", "n_ohm", "p_ohm"),
    [
        ("nominal", None, 6.3, 5.2),
        ("hrhc", None, 15, 15),
        ("hrlc", None, 15, 15),
        ("lrhc", None, 0, 0),
        ("lrlc", None, 0, 0),
        ("nominal", 2.5, 2.5, 2.5),
    ],
)
def test_mos_diffusion_contacts_add_series_resistance(
    tmp_path, corner, override, n_ohm, p_ohm
):
    path = tmp_path / "cmos.gds"
    _two_gates(mixed=True).write(str(path))
    actual = _graphs(path, corner, override)
    ideal = _graphs(path, corner, 0)
    for name, expected in (("N", n_ohm), ("P", p_ohm), ("NP", n_ohm + p_ohm)):
        graph, control = actual[name], ideal[name]
        for result in (graph, control):
            assert result["resistance_source"] == "graph", (name, result)
        delta = graph["selected_resistance_ohm"] - control["selected_resistance_ohm"]
        assert delta == pytest.approx(expected)


def test_bent_mos_faces_measure_from_one_device_terminal_to_its_pin(tmp_path):
    path = tmp_path / "bent-cmos.gds"
    _two_gates(mixed=True, bent=True).write(str(path))
    zero, nominal, override = (_graphs(path, override=r) for r in (0, None, 20))
    for net, r_cut in (("N", 6.3), ("P", 5.2)):
        for graphs in (zero, nominal, override):
            graph = graphs[net]
            assert graph["resistance_source"] == "graph"
            assert graph["diagnostics"] == []
            device, pin = graph["terminals"]
            assert device.startswith("device@")
            assert pin.startswith(f"pin:{net}@")
        control = zero[net]["selected_resistance_ohm"]
        assert nominal[net]["selected_resistance_ohm"] - control == pytest.approx(r_cut)
        assert override[net]["selected_resistance_ohm"] - control == pytest.approx(20)


def test_bent_devices_sharing_diffusion_keep_distinct_terminals(tmp_path):
    layout = _two_gates(bent=True)
    top = layout.top_cell()
    # Extend N+ active from the right side of the first gate to the left of
    # the second. Both contacted terminals then share one diffusion polygon.
    for layer in (22, 32):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(1300, 300, 4100, 550))
    top.shapes(layout.layer(34, 10)).insert(kdb.Text("SHARED", 1160, 500))
    path = tmp_path / "shared-diffusion.gds"
    layout.write(str(path))
    graph = _graphs(path)["SHARED"]
    assert graph["resistance_source"] == "graph", graph
    assert graph["terminals"] == ["device@0.8400,0.3300", "device@4.5600,0.4700"]
    assert graph["selected_resistance_ohm"] == pytest.approx(0)


def test_missing_poly_row_reports_both_unknown_landings(tmp_path, monkeypatch):
    from dataclasses import replace

    from klayout_tools import extract

    path = tmp_path / "two-gates.gds"
    _two_gates().write(str(path))
    deck = replace(extract.get_parasitics_deck("gf180mcu"), poly_contact=None)
    monkeypatch.setattr(extract, "get_parasitics_deck", lambda name: deck)
    graph = _graphs(path)["G"]
    assert graph["status"] == "unsupported"
    assert graph["resistance_source"] == "legacy"
    assert [(d["code"], d["detail"]) for d in graph["diagnostics"]] == [
        ("via_resistance_unknown", {"lower": "poly", "upper": "metal0"})
    ] * 2


def test_parallel_cuts_on_one_diffusion_share_the_device_terminal(tmp_path):
    layout = _two_gates(mixed=True)
    top = layout.top_cell()
    # A symmetric pair around the N pin, on a single thick-oxide NMOS source.
    top.shapes(layout.layer(55, 0)).insert(kdb.Box(-500, -500, 1900, 2100))
    cuts = top.shapes(layout.layer(33, 0))
    original = next(
        shape for shape in cuts.each() if shape.bbox().center() == kdb.Point(240, 500)
    )
    original.delete()
    for y in (270, 730):
        cuts.insert(kdb.Box(130, y - 110, 350, y + 110))
    top.shapes(layout.layer(34, 0)).insert(kdb.Box(30, 60, 450, 940))
    path = tmp_path / "two-cuts.gds"
    layout.write(str(path))
    graph, ideal = (_graphs(path, override=r)["N"] for r in (None, 0))
    assert graph["resistance_source"] == ideal["resistance_source"] == "graph"
    assert len(graph["terminals"]) == 2
    delta = graph["selected_resistance_ohm"] - ideal["selected_resistance_ohm"]
    assert delta == pytest.approx(6.3 / 2)


def test_junction_geometry_stays_with_the_extracted_devices(tmp_path):
    path = tmp_path / "junctions.gds"
    _two_gates(mixed=True).write(str(path))
    report = _extract(path)
    assert {dev["class"] for dev in report["devices"]} == {"nfet", "pfet"}
    for dev in report["devices"]:
        params = dev["params"]
        assert params["as_um2"] == params["ad_um2"] == pytest.approx(0.56)
        assert params["ps_um"] == params["pd_um"] == pytest.approx(3.12)
    nets = {net["net"]: net for net in report["parasitics"]["nets"]}
    for name in ("N", "P", "NP"):
        (metal,) = nets[name]["by_layer"]
        assert metal["layer"] == "metal0"
        assert metal["capacitance_ff"] == nets[name]["capacitance_ff"]


def _stacked_ldmos(kind, pad, *, split_drain=False):
    """Two LDMOS copies 4 um apart whose ``pad`` (``S`` or ``D``) M1 pads are
    joined by one M1 box, so the net's two ports are the two device cuts."""
    source = make_ldmos_layout(kind)
    if split_drain:
        # The drain marker spans the gap from the device face to its contacted stripe.
        active = source.top_cell().shapes(source.layer(22, 0))
        stripes = kdb.Region(active) - kdb.Region(kdb.Box(1750, -1, 2550, 1001))
        active.clear()
        active.insert(stripes)
    layout = kdb.Layout()
    layout.dbu = source.dbu
    top = layout.create_cell("TOP")
    for copy, dy in enumerate((0, 4000)):
        for index in source.layer_indexes():
            target = layout.layer(source.get_info(index))
            for shape in source.top_cell().shapes(index).each():
                if shape.is_text() and copy:
                    text = shape.text
                    shape = kdb.Text(text.string + "2", text.x, text.y)
                top.shapes(target).insert(shape, kdb.Trans(0, dy))
    left, right = (0, 400) if pad == "S" else (2600, 3000)
    top.shapes(layout.layer(34, 0)).insert(kdb.Box(left, 500, right, 4500))
    return layout


@pytest.mark.parametrize(("kind", "cut_ohm"), [("n", 6.3), ("p", 5.2)])
@pytest.mark.parametrize(
    ("pad", "split_drain"),
    [("S", False), ("D", False), ("D", True)],
    ids=["source", "drain", "split-drain"],
)
def test_ldmos_terminals_add_contact_resistance(
    tmp_path, kind, pad, cut_ohm, split_drain
):
    path = tmp_path / "ldmos.gds"
    _stacked_ldmos(kind, pad, split_drain=split_drain).write(str(path))

    def graph(override):
        graphs = _graphs(path, override=override)
        (net,) = (name for name in graphs if name.startswith(pad))
        result = graphs[net]
        assert result["status"] == "ok", result
        assert result["resistance_source"] == "graph"
        assert len(result["terminals"]) == 2
        assert all(name.startswith("device@") for name in result["terminals"])
        return result["selected_resistance_ohm"]

    zero_cut = graph(0)
    assert graph(20) - zero_cut == pytest.approx(40)
    assert graph(None) - zero_cut == pytest.approx(2 * cut_ohm)


@pytest.mark.parametrize(("kind", "cut_ohm"), [("n", 6.3), ("p", 5.2)])
def test_pcell_fingers_share_one_drain_contact(tmp_path, kind, cut_ohm):
    layout = make_shared_drain_ldmos_layout(kind)
    top = layout.top_cell()
    # Join the left source pad to the central drain stripe on M1 so that the
    # path from either drain face to that source crosses two physical cuts.
    top.shapes(layout.layer(34, 0)).insert(kdb.Box(-1720, -110, 0, 110))
    labels = top.shapes(layout.layer(34, 10))
    labels.clear()
    labels.insert(kdb.Text("BUS", 0, 0))
    path = tmp_path / "shared-drain.gds"
    layout.write(str(path))

    def pairs(override):
        graph = _graphs(path, override=override)["BUS"]
        assert graph["status"] == "ok"
        assert graph["terminals"] == [
            "device@-0.8700,0.0000",
            "device@-1.4700,0.0000",
            "device@0.8700,0.0000",
        ]
        matrix = graph["pair_resistance_ohm"]
        assert matrix[0][2] == 0  # Both faces are on the same side of the drain cut.
        assert matrix[1][0] == pytest.approx(matrix[1][2])
        return matrix[1][0]

    zero = pairs(0)
    assert pairs(None) - zero == pytest.approx(2 * cut_ohm)
    assert pairs(20) - zero == pytest.approx(40)
