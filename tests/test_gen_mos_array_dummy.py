"""Tests for `mos_array`'s dummy rows and marker-free dummies (issue #11783).

`dummy_rows` adds unit-device rows below and above the array, so with `dummy`
columns the cell is a complete ring, corners included. `dummy_marker: false`
leaves the PDK's dummy-device marker off, so dummies extract as ordinary
devices a schematic can list as tied off. `device_count` keeps counting the
real `rows` x `cols` array either way.

Kept out of `test_gen.py` (file-size ratchet), the same split
`test_gen_diff_pair_dummy.py` uses.
"""

import json
import re

import pytest

from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate, list_generators
from klayout_tools.gen_layer_params import PDK_ROLE_LAYERS
from klayout_tools.lvs import run_lvs

#: PDK variant to the curated deck name / role-layer family it resolves to.
_FAMILIES = {"sky130A": "sky130", "gf180mcuD": "gf180mcu", "ihp-sg13g2": "sg13g2"}

#: The issue's reproducer.
_REPRO = {
    "w_um": 5.0,
    "l_um": 5.0,
    "rows": 4,
    "cols": 4,
    "dummy": 1,
    "gate_contact": True,
}

#: A small array with a full dummy ring.
_RING = {
    "w_um": 1.0,
    "l_um": 0.5,
    "rows": 2,
    "cols": 3,
    "dummy": 1,
    "dummy_rows": 1,
}


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    for variant in _FAMILIES:
        (root / variant / "libs.tech").mkdir(parents=True)
    return root


def _gen(tmp_path, pdk_root, params, name="cell", variant="sky130A", cell=None):
    return generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": variant, "root": str(pdk_root)},
            "params": params,
            "options": {
                "cell_name": cell or name,
                "output": str(tmp_path / f"{name}.gds"),
            },
        }
    )


def _extract(tmp_path, name="cell", deck="sky130"):
    return run_extract(
        str(tmp_path / f"{name}.gds"), deck, output=str(tmp_path / f"{name}.spice")
    )


def _read(path):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _region(layout, pair):
    import klayout.db as kdb

    li = layout.find_layer(pair[0], pair[1])
    if li is None:
        return kdb.Region()
    return kdb.Region(layout.top_cell().begin_shapes_rec(li)).merged()


def _point_on(layout, pair, x_um, y_um):
    import klayout.db as kdb

    x, y = round(x_um / layout.dbu), round(y_um / layout.dbu)
    probe = kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1))
    return not (_region(layout, pair) & probe).is_empty()


def _geometry_equal(path_a, path_b):
    import klayout.db as kdb

    layout_a, layout_b = _read(path_a), _read(path_b)
    return kdb.LayoutDiff().compare(layout_a.top_cell(), layout_b.top_cell())


def _dummy_ports(report):
    return [p for p in report["ports"] if re.match(r"D\d+_", p["name"])]


# --- contract ------------------------------------------------------------------


def test_list_generators_exposes_dummy_rows_and_dummy_marker():
    generator = next(
        g for g in list_generators()["generators"] if g["name"] == "mos_array"
    )
    by_name = {p["name"]: p for p in generator["params"]}
    assert by_name["dummy_rows"]["type"] == "int"
    assert by_name["dummy_rows"]["default"] == 0
    assert by_name["dummy_marker"]["type"] == "bool"
    assert by_name["dummy_marker"]["default"] is True
    assert "dummy_layer" not in by_name
    assert "dummy_present" not in by_name


def test_negative_dummy_rows_rejected(tmp_path, pdk_root):
    with pytest.raises(GenError, match="params.dummy_rows must be >= 0"):
        _gen(tmp_path, pdk_root, {"dummy_rows": -1})


@pytest.mark.parametrize("variant", sorted(_FAMILIES))
def test_explicit_defaults_match_omitted_params(tmp_path, pdk_root, variant):
    base = {"w_um": 1.0, "l_um": 0.5, "dummy_ports": True, "add_guard_ring": True}
    omitted = _gen(tmp_path, pdk_root, base, "omitted", variant, cell="m")
    explicit = _gen(
        tmp_path,
        pdk_root,
        {**base, "dummy_rows": 0, "dummy_marker": True},
        "explicit",
        variant,
        cell="m",
    )
    for key in ("ports", "bbox_um", "device_count", "drc_hints"):
        assert omitted[key] == explicit[key], key
    assert _geometry_equal(tmp_path / "omitted.gds", tmp_path / "explicit.gds")


# --- the reproducer ------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "devices", "dropped"),
    [
        ({}, 16, 8),
        ({"dummy_rows": 1}, 16, 20),
        ({"dummy_rows": 1, "dummy_marker": False}, 36, 0),
    ],
)
def test_reproducer_extraction_counts(tmp_path, pdk_root, extra, devices, dropped):
    report = _gen(tmp_path, pdk_root, {**_REPRO, **extra})
    # The report keeps meaning the real rows x cols array.
    assert report["device_count"] == 16
    assert report["drc_hints"]["matched_group_id"] == "mos_array:4x4:common_centroid"
    extracted = _extract(tmp_path)
    assert extracted["device_counts"] == {"nfet": devices}
    assert extracted["dummy_devices_dropped"] == dropped
    unmarked_notes = [
        n for n in report["drc_hints"]["notes"] if "params.dummy_marker is false" in n
    ]
    assert len(unmarked_notes) == (extra.get("dummy_marker") is False)


# --- placement and ports -------------------------------------------------------


@pytest.mark.parametrize("gate_contact", [False, True])
@pytest.mark.parametrize("dummy, dummy_rows", [(1, 1), (2, 1), (1, 2), (0, 1)])
def test_ring_units_report_ports_on_their_pads(
    tmp_path, pdk_root, gate_contact, dummy, dummy_rows
):
    rows, cols = 2, 3
    params = {
        **_RING,
        "dummy": dummy,
        "dummy_rows": dummy_rows,
        "dummy_ports": True,
        "gate_contact": gate_contact,
    }
    report = _gen(tmp_path, pdk_root, params)
    layout = _read(tmp_path / "cell.gds")
    total_rows, total_cols = rows + 2 * dummy_rows, cols + 2 * dummy
    n_dummy = total_rows * total_cols - rows * cols

    ports = _dummy_ports(report)
    assert [p["name"] for p in ports] == [
        f"D{k}_{t}" for k in range(n_dummy) for t in "SDG"
    ]
    sky = PDK_ROLE_LAYERS["sky130"]
    for p in ports:
        pair = (p["layer"]["layer"], p["layer"]["datatype"])
        gate_pair = sky["metal"] if gate_contact else sky["poly"]
        assert pair == (gate_pair if p["name"].endswith("_G") else sky["metal"])
        assert _point_on(layout, pair, p["x_um"], p["y_um"]), p["name"]

    # Real and dummy source ports together form a full grid, corners included.
    sources = [p for p in report["ports"] if p["name"].endswith("_S")]
    xs = sorted({round(p["x_um"], 6) for p in sources})
    ys = sorted({round(p["y_um"], 6) for p in sources})
    assert (len(xs), len(ys)) == (total_cols, total_rows)
    positions = {(round(p["x_um"], 6), round(p["y_um"], 6)) for p in sources}
    assert len(positions) == len(sources) == total_rows * total_cols

    # ...and every one of those units is drawn: one gate each.
    gates = _region(layout, sky["poly"]) & _region(layout, sky["active"])
    assert gates.count() == total_rows * total_cols
    marked = gates.interacting(_region(layout, sky["dummy"]))
    assert marked.count() == n_dummy


def test_omitted_marker_draws_the_same_cell_without_the_marker(tmp_path, pdk_root):
    marked = _gen(tmp_path, pdk_root, _RING, "marked", cell="m")
    bare = _gen(tmp_path, pdk_root, {**_RING, "dummy_marker": False}, "bare", cell="m")
    assert marked["ports"] == bare["ports"]
    assert marked["bbox_um"] == bare["bbox_um"]

    pair = PDK_ROLE_LAYERS["sky130"]["dummy"]
    layout_marked = _read(tmp_path / "marked.gds")
    layout_bare = _read(tmp_path / "bare.gds")
    assert not _region(layout_marked, pair).is_empty()
    assert _region(layout_bare, pair).is_empty()
    layers = {(i.layer, i.datatype) for i in layout_marked.layer_infos()}
    for other in layers - {pair}:
        difference = _region(layout_marked, other) ^ _region(layout_bare, other)
        assert difference.is_empty(), other


# --- DRC -----------------------------------------------------------------------


@pytest.mark.parametrize("add_guard_ring", [False, True])
@pytest.mark.parametrize("flavor", ["nfet", "pfet"])
@pytest.mark.parametrize("variant", sorted(_FAMILIES))
def test_dummy_rows_are_drc_clean_and_enclosed(
    tmp_path, pdk_root, variant, flavor, add_guard_ring
):
    deck = _FAMILIES[variant]
    params = {**_RING, "flavor": flavor, "add_guard_ring": add_guard_ring}
    _gen(tmp_path, pdk_root, params, variant=variant)
    assert run_drc(str(tmp_path / "cell.gds"), deck)["violation_count"] == 0

    layout = _read(tmp_path / "cell.gds")
    roles = PDK_ROLE_LAYERS[deck]
    active = _region(layout, roles["active"])
    gates = _region(layout, roles["poly"]) & active
    assert gates.count() == 4 * 5  # two dummy rows of five, two real rows
    if flavor == "pfet":
        assert (active - _region(layout, roles["well"])).is_empty()
    if add_guard_ring:
        # Every unit, dummy rows included, sits in the ring's opening.
        assert (gates - _region(layout, roles["tap"]).holes()).is_empty()


# --- combinations with the other placement params ------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"share_sd": True, "topology": "array"},
        {"share_sd": True, "topology": "array", "gate_contact": True},
        {"mirror": True, "topology": "array"},
        {"mirror": True, "share_sd": True, "topology": "array"},
        {"pitch_x_um": 6.0, "pitch_y_um": 5.0},
        {"pitch_x_um": 0.1, "pitch_y_um": 0.1},
        {"interior_channel_um": 1.5},
    ],
    ids=[
        "share_sd",
        "share_sd-gate_contact",
        "mirror",
        "mirror-share_sd",
        "pitch",
        "pitch-clamped",
        "channel",
    ],
)
def test_placement_params_keep_dummy_rows_legal(tmp_path, pdk_root, extra):
    params = {**_RING, **extra, "dummy_marker": False, "dummy_ports": True}
    report = _gen(tmp_path, pdk_root, params)
    assert run_drc(str(tmp_path / "cell.gds"), "sky130")["violation_count"] == 0
    # One device per drawn unit: nothing overlaps into a merged or lost gate.
    extracted = _extract(tmp_path)
    assert extracted["device_counts"] == {"nfet": 4 * 5}

    # Each dummy row repeats a real row's x positions and terminal sides.
    by_row = {}
    for p in report["ports"]:
        match = re.match(r"([UD]\d+)_S$", p["name"])
        if match:
            by_row.setdefault(round(p["y_um"], 6), []).append(
                (round(p["x_um"], 6), p["direction_deg"])
            )
    assert len(by_row) == 4
    assert len({tuple(sorted(row)) for row in by_row.values()}) == 1


# --- LVS with dummies tied off -------------------------------------------------


def _tie_off(tmp_path, report):
    """Short every dummy terminal and the guard ring to one labelled met1
    plate, and label the real units' own pads."""
    import klayout.db as kdb

    layout = _read(tmp_path / "cell.gds")
    top = layout.top_cell()
    mcon, met1, met1_label, li1_label = (
        layout.layer(*pair) for pair in ((67, 44), (68, 20), (68, 5), (67, 5))
    )
    for p in report["ports"]:
        if p["name"].startswith("U"):
            top.shapes(li1_label).insert(kdb.DText(p["name"], p["x_um"], p["y_um"]))
        else:
            x, y = p["x_um"], p["y_um"]
            top.shapes(mcon).insert(
                kdb.DBox(x - 0.085, y - 0.085, x + 0.085, y + 0.085)
            )
    bbox = top.dbbox()
    top.shapes(met1).insert(bbox.enlarged(0.5, 0.5))
    top.shapes(met1_label).insert(kdb.DText("VSS", bbox.center().x, bbox.center().y))
    layout.write(str(tmp_path / "tied.gds"))


def _lvs(tmp_path, dummies):
    units = [f"U{i}_{t}" for i in range(4) for t in "DGS"]
    lines = [f".SUBCKT cell {' '.join(units)} VSS"]
    lines += [f"M{i} U{i}_D U{i}_G U{i}_S VSS nfet L=0.5U W=1U" for i in range(4)]
    lines += [f"MD{k} VSS VSS VSS VSS nfet L=0.5U W=1U" for k in range(dummies)]
    lines.append(".ENDS cell")
    reference = tmp_path / f"reference_{dummies}.spice"
    reference.write_text("\n".join(lines) + "\n")
    return run_lvs(
        json.dumps(
            {
                "schema": "klt.lvs.request/1",
                "engine": "klayout",
                "layout": {
                    "file": str(tmp_path / "tied.gds"),
                    "deck": "sky130",
                    "top": "cell",
                },
                "reference": {"netlist": str(reference), "top": "cell"},
            }
        )
    )


def test_unmarked_tied_dummies_are_checked_by_lvs(tmp_path, pdk_root):
    params = {
        "w_um": 1.0,
        "l_um": 0.5,
        "rows": 2,
        "cols": 2,
        "dummy": 1,
        "dummy_rows": 1,
        "dummy_marker": False,
        "dummy_ports": True,
        "gate_contact": True,
        "add_guard_ring": True,
    }
    _tie_off(tmp_path, _gen(tmp_path, pdk_root, params, cell="cell"))

    assert _lvs(tmp_path, 12)["status"] == "match"
    short_one = _lvs(tmp_path, 11)
    assert short_one["status"] == "mismatch"
    assert short_one["error_count"] > 0
