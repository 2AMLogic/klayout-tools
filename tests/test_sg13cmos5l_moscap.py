"""Synthetic gate, well and substrate nets for the CMOS5L MOS-capacitor runset."""

import json

import klayout.db as kdb
import pytest

from klayout_tools.decks.history import deck_devices
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs

DECK = "sg13cmos5l"


def _layout(
    tmp_path, polarity, *, marker=None, exclude=None, neighbour=False, tie=True
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("CAPBLOCK")
    cell = layout.create_cell("unit")
    top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(4700, 9800)))

    def box(layer, x1, y1, x2, y2):
        cell.shapes(layout.layer(*layer)).insert(kdb.Box(x1, y1, x2, y2))

    def text(layer, name, x, y):
        cell.shapes(layout.layer(*layer)).insert(kdb.Text(name, x, y))

    # Share active with an ordinary transistor when requested. Only the first
    # poly crossing carries recognition text, including after instance placement.
    right = 3500 if neighbour else 1500
    box((1, 0), -500, 0, right, 2000)
    box((5, 0), 0, -250, 1000, 2250)
    text((5, 2), "GATE", 500, 2200)
    text((63, 0), marker if marker is not None else f"MosCap_{polarity}", 500, 1000)
    if neighbour:
        box((5, 0), 2300, -250, 2500, 2250)
    if polarity == "p":
        box((31, 0), -2000, -600, right + 500, 2600)
        box((14, 0), -600, -100, right + 100, 2100)
    if tie:
        box((1, 0), -1300, 300, -900, 1700)
        if polarity == "n":
            box((14, 0), -1400, 200, -800, 1800)
        box((6, 0), -1250, 600, -950, 1000)
        box((8, 0), -1350, 500, -850, 1100)
        text((8, 2), "WELL" if polarity == "p" else "VSS", -1100, 800)
    if exclude is not None:
        box(exclude, -1, -1, 1001, 2001)
    path = tmp_path / "unit.gds"
    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize(
    "polarity,body,net", [("p", "nw", "WELL"), ("n", "sub", "VSS")]
)
def test_extract_connections_dimensions_and_card(tmp_path, polarity, body, net):
    model = f"sg13_moscap_{polarity}"
    spice = tmp_path / "caps.spice"
    report = run_extract(
        _layout(tmp_path, polarity, neighbour=True), DECK, output=str(spice)
    )
    assert report["device_counts"] == {model: 1, f"{polarity}fet": 1}
    device = next(d for d in report["devices"] if d["class"] == model)
    assert device["nets"] == {"g": "GATE", body: net}
    assert device["params"] == {"w_um": 2, "l_um": 1}
    (card,) = [
        line.split() for line in spice.read_text().splitlines() if line.startswith("X")
    ]
    assert card[1:] == ["GATE", net, model, "W=2U", "L=1U"]
    assert not any(model in warning for warning in report["warnings"])


@pytest.mark.parametrize("excluded", [(44, 0), (99, 31), (7, 21), (128, 0)])
def test_excluded_core_warns_and_preserves_neighbour(tmp_path, excluded):
    result = run_extract(_layout(tmp_path, "n", exclude=excluded, neighbour=True), DECK)
    assert result["device_counts"] == {"nfet": 1}
    assert any(
        "sg13_moscap_n" in w and "no eligible gate" in w for w in result["warnings"]
    )


def test_shared_well_preserves_separate_cores(tmp_path):
    # The second p-type gate shares the device class and well with the first.
    # Its rotated child places both gate geometry and text in top coordinates.
    gds = _layout(tmp_path, "p")
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.top_cell()
    top.insert(
        kdb.CellInstArray(
            layout.cell("unit").cell_index(), kdb.Trans(1, False, 13000, 9800)
        )
    )
    top.shapes(layout.layer(31, 0)).insert(kdb.Box(2700, 7000, 15000, 13000))
    layout.write(gds)
    report = run_extract(gds, DECK)
    assert report["device_counts"] == {"sg13_moscap_p": 2}
    assert {d["nets"]["nw"] for d in report["devices"]} == {"WELL"}
    assert sorted(
        (d["params"]["w_um"], d["params"]["l_um"]) for d in report["devices"]
    ) == [(1, 2), (2, 1)]


def test_missing_tie_warns(tmp_path):
    result = run_extract(_layout(tmp_path, "p", tie=False, neighbour=True), DECK)
    assert result["device_counts"] == {"pfet": 1}
    assert any(
        "sg13_moscap_p" in w and "missing contacted NW tie" in w
        for w in result["warnings"]
    )


def test_nearby_tie_in_another_well_cannot_supply_the_body(tmp_path):
    gds = _layout(tmp_path, "p", neighbour=True)
    layout = kdb.Layout()
    layout.read(gds)
    wells = layout.cell("unit").shapes(layout.layer(31, 0))
    wells.clear()
    wells.insert(kdb.Box(-2000, -600, -800, 2600))  # contacted tie
    wells.insert(kdb.Box(-700, -600, 4000, 2600))  # both gates
    layout.write(gds)
    result = run_extract(gds, DECK)
    assert result["device_counts"] == {"pfet": 1}
    assert any("missing contacted NW tie" in w for w in result["warnings"])


def test_dummy_gate_is_dropped(tmp_path):
    result = run_extract(
        _layout(tmp_path, "n", exclude=(100, 50), neighbour=True), DECK
    )
    assert result["device_counts"] == {"nfet": 1}
    assert result["dummy_devices_dropped"] == 1


def test_only_exact_recognition_text_claims_a_gate(tmp_path):
    result = run_extract(_layout(tmp_path, "p", marker="moscap_p2"), DECK)
    assert result["device_counts"] == {"pfet": 1}


def test_device_inventory(capsys):
    from klayout_tools.cli import main

    caps = {
        d["name"]: d
        for d in deck_devices(DECK)["device_classes"]
        if d["kind"] == "mos_capacitor"
    }
    assert set(caps) == {"sg13_moscap_n", "sg13_moscap_p"}
    for name, cap in caps.items():
        assert cap["marker_text"] == name.removeprefix("sg13_")
        assert (cap["marker"]["layer"], cap["marker"]["datatype"]) == (63, 0)
        assert [t["name"] for t in cap["terminals"]] == [
            "G",
            "NW" if name.endswith("_p") else "SUB",
        ]
        # The CMOS5L path is a symlink upstream; cite where the rule text is.
        assert cap["provenance"]["source_path"] == (
            "ihp-sg13g2/libs.tech/klayout/tech/lvs/rule_decks/cap_derivations.lvs"
        )
    assert not any(
        d["kind"] == "mos_capacitor" for d in deck_devices("sg13g2")["device_classes"]
    )
    assert main(["deck", "devices", "--deck", DECK, "--format", "text"]) == 0
    output = capsys.readouterr().out
    for cap in caps.values():
        assert f"marker text: {cap['marker_text']} (case-insensitive)" in output


@pytest.mark.parametrize("polarity", ["n", "p"])
@pytest.mark.parametrize(
    "width,length,swap_pins",
    [(2, 1, False), (3, 1, False), (2, 3, False), (2, 1, True)],
)
def test_lvs_compares_subcircuit(tmp_path, polarity, width, length, swap_pins):
    gds = _layout(tmp_path, polarity)
    model = f"sg13_moscap_{polarity}"
    bulk = "WELL" if polarity == "p" else "VSS"
    pins = f"{bulk} GATE" if swap_pins else f"GATE {bulk}"
    ref = tmp_path / "ref.spice"
    ref.write_text(
        f".subckt CAPBLOCK GATE {bulk}\n"
        f"Xc {pins} {model} w={width}u l={length}u\n.ends\n"
    )
    netlist = tmp_path / "extracted.spice"
    run_extract(gds, DECK, output=str(netlist))
    for layout in ({"file": gds}, {"netlist": str(netlist)}):
        spec = tmp_path / "request.json"
        spec.write_text(
            json.dumps(
                {
                    "layout": {**layout, "deck": DECK, "top": "CAPBLOCK"},
                    "reference": {"netlist": str(ref), "deck": DECK, "top": "CAPBLOCK"},
                    "options": {"anchor_top_level_pins": True},
                }
            )
        )
        report = run_lvs(str(spec))
        if swap_pins:
            assert report["status"] == "mismatch"
        elif (width, length) == (2, 1):
            assert report["status"] == "match"
            assert report["counts"]["devices"]["matched"] == 1
        else:
            assert report["status"] == "mismatch"
            (difference,) = [
                m for m in report["mismatches"] if m["category"] == "device.property"
            ]
            assert difference["device"]["class"] == model
            assert difference["property"]["name"] == ("w_um" if width != 2 else "l_um")
