"""GF180 contact resistance measured through extracted MOS terminal paths (#8907)."""

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract


def _two_gates(*, mixed=False):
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
        contacts = [
            i for i, name in enumerate(graph["terminals"]) if name.endswith(",1.0000")
        ]
        left, right = contacts
        assert graph["pair_resistance_ohm"][left][right] == pytest.approx(
            47.5223, abs=0.0001
        )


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
