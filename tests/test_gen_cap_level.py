"""sky130 ``cap_array``: the upper MiM level alone (``level: 2``) and the
two-dimensional shared-plate parallel bank (``sites``), issue #11775."""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate
from test_gen import _assert_gds_geometry_equal, _make_install
from test_gen import both_pdk_root as both_pdk_root
from test_gen import pdk_root as pdk_root
from test_gen import sg13g2_pdk_root as sg13g2_pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_CAPM = (89, 44)
_CAPM2 = (97, 44)
_MET4 = (71, 20)
_MET5 = (72, 20)
_UPPER_LAYERS = {_CAPM2, _MET4, (71, 44), _MET5}
_CLASS = {
    1: "sky130_fd_pr__model__cap_mim",
    2: "sky130_fd_pr__model__cap_mim_m4",
}
#: ``<metal>.pin``: the label layers the sky130 extraction deck names nets from.
_LABEL_LAYER = {70: (70, 5), 71: (71, 5), 72: (72, 5)}

_GRID_2X2 = [[0, 0], [1, 0], [0, 1], [1, 1]]


def _gen(tmp_path, root, name="cap", variant="sky130A", **params):
    output = tmp_path / f"{name}.gds"
    report = generate(
        {
            "generator": "cap_array",
            "pdk": {"variant": variant, "root": str(root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    return output, report


def _regions(path):
    """``{(layer, datatype): Region}`` of every non-empty layer, plus the dbu."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    regions = {}
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        region = kdb.Region()
        region.insert(top.begin_shapes_rec(index))  # a copy: outlives `layout`
        if not region.is_empty():
            regions[(info.layer, info.datatype)] = region
    return regions, layout.dbu


def _extract_labelled(source, tmp_path, ports):
    """Extracted MiM devices of ``source`` with a pin label, named after the
    port, at every reported port on that port's own metal."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(source))
    top = layout.top_cell()
    top.flatten(True)
    for port in ports:
        top.shapes(layout.layer(*_LABEL_LAYER[port["layer"]["layer"]])).insert(
            kdb.Text(
                port["name"].lower(),
                round(port["x_um"] / layout.dbu),
                round(port["y_um"] / layout.dbu),
            )
        )
    labelled = tmp_path / "labelled.gds"
    layout.write(str(labelled))
    devices = run_extract(str(labelled), "sky130")["devices"]
    return [d for d in devices if d["class"].startswith("sky130_fd_pr__model__cap")]


def _nets(device):
    return {str(net).lower() for net in device["nets"].values()}


def _assert_drc_clean(path):
    report = run_drc(str(path), "sky130")
    assert report["status"] == "clean_partial", report["violations"]


def _unit_c_f(w_um, h_um):
    return 2.0e-15 * w_um * h_um + 1.9e-16 * 2 * (w_um + h_um)


# --- level: 2, independent units ------------------------------------------- #


@pytest.mark.parametrize("w,h", [(5.0, 5.0), (1.2, 1.2), (1.2, 12.0), (30.0, 30.0)])
def test_upper_level_independent_units_extract_and_connect(tmp_path, pdk_root, w, h):
    path, report = _gen(tmp_path, pdk_root, level=2, num=3, plate_w_um=w, plate_h_um=h)

    assert set(_regions(path)[0]) == _UPPER_LAYERS  # in particular, no capm
    _assert_drc_clean(path)
    assert report["device_count"] == 3
    assert {p["name"]: p["layer"]["layer"] for p in report["ports"]} == {
        f"C{i}_{end}": metal
        for i in range(3)
        for end, metal in (("BOT", 71), ("TOP", 72))
    }

    devices = _extract_labelled(path, tmp_path, report["ports"])
    assert [d["class"] for d in devices] == [_CLASS[2]] * 3
    for device in devices:
        assert device["params"]["c_f"] == pytest.approx(_unit_c_f(w, h), rel=0.02)
    # Each device sits between its own unit's two ports: nothing open, and no
    # unit shorted to a neighbour.
    assert sorted(sorted(_nets(d)) for d in devices) == [
        [f"c{i}_bot", f"c{i}_top"] for i in range(3)
    ]


def test_upper_level_keeps_independent_bottom_plates_apart(tmp_path, pdk_root):
    """sky130A_mr.drc's cap2m.2b_a (met4 under capm2, 1.2um apart) is not in
    the curated deck, so it is checked here directly."""
    path, report = _gen(tmp_path, pdk_root, level=2, spacing_um=0.0)

    regions, dbu = _regions(path)
    plates = regions[_MET4].interacting(regions[_CAPM2])
    assert plates.merged().count() == 4
    assert plates.isolated_check(round(1.2 / dbu) - 1).count() == 0
    assert report["drc_hints"]["min_spacing_um"] == 1.2
    assert report["drc_hints"]["foreign_clearance_um"] == 1.6  # met5.space.1
    assert any("cap2m.2b_a" in note for note in report["drc_hints"]["notes"])


def test_upper_level_parallel_bank_is_not_widened(tmp_path, pdk_root):
    _, report = _gen(tmp_path, pdk_root, level=2, connect="parallel")

    assert report["drc_hints"]["min_spacing_um"] == 0.5


def test_explicit_level_1_is_the_default(tmp_path, pdk_root):
    default, default_report = _gen(tmp_path, pdk_root, name="default")
    explicit, explicit_report = _gen(tmp_path, pdk_root, name="explicit", level=1)

    _assert_gds_geometry_equal(default, explicit)
    assert default_report["ports"] == explicit_report["ports"]
    assert _CAPM2 not in _regions(default)[0]


# --- parallel banks on a sites grid ---------------------------------------- #


@pytest.mark.parametrize("level", [1, 2])
@pytest.mark.parametrize(
    "sites",
    [
        _GRID_2X2,
        [[0, 0], [1, 0], [0, 1]],
        [[0, 0], [2, 2]],
        [[0, 0], [0, 1], [0, 2]],
        [[3, 5], [2, 4]],
    ],
    ids=["2x2", "L", "diagonal", "column", "offset-reordered"],
)
def test_parallel_grid_is_one_two_net_capacitor(tmp_path, pdk_root, level, sites):
    path, report = _gen(
        tmp_path, pdk_root, level=level, connect="parallel", sites=sites
    )

    _assert_drc_clean(path)
    assert [p["name"] for p in report["ports"]] == ["C_BOT", "C_TOP"]
    assert [p["layer"]["layer"] for p in report["ports"]] == (
        [70, 71] if level == 1 else [71, 72]
    )
    assert report["device_count"] == 1
    if level == 2:
        assert set(_regions(path)[0]) == _UPPER_LAYERS

    devices = _extract_labelled(path, tmp_path, report["ports"])
    assert [d["class"] for d in devices] == [_CLASS[level]] * len(sites)
    # Every unit lies between the two reported terminals: no open row or unit,
    # and two distinct nets, so no short.
    assert all(_nets(d) == {"c_bot", "c_top"} for d in devices), devices
    expected = report["expected"]
    assert expected["device_class"] == _CLASS[level]
    assert expected["capacitance_f"] == pytest.approx(len(sites) * _unit_c_f(5, 5))
    assert sum(d["params"]["c_f"] for d in devices) == pytest.approx(
        expected["capacitance_f"], rel=0.02
    )


@pytest.mark.parametrize("level", [1, 2])
@pytest.mark.parametrize("side", [2.0, 4.6, 30.0])
def test_parallel_grid_top_metal_is_one_unnotched_shape(
    tmp_path, pdk_root, level, side
):
    """A single merged top-metal shape that is notch-clean at the level's own
    metal spacing (met4 0.3um, met5 1.6um), with no extra inter-unit spacing."""
    path, _ = _gen(
        tmp_path,
        pdk_root,
        level=level,
        connect="parallel",
        sites=_GRID_2X2,
        plate_w_um=side,
        plate_h_um=side,
        spacing_um=0.0,
    )

    _assert_drc_clean(path)
    regions, dbu = _regions(path)
    metal, space = (_MET4, 0.3) if level == 1 else (_MET5, 1.6)
    top = regions[metal].merged()
    assert top.count() == 1
    assert top.space_check(round(space / dbu)).count() == 0


def test_parallel_grid_places_units_in_two_dimensions(tmp_path, pdk_root):
    _, row = _gen(tmp_path, pdk_root, name="row", connect="parallel")
    _, grid = _gen(tmp_path, pdk_root, name="grid", connect="parallel", sites=_GRID_2X2)

    def size(report):
        box = report["bbox_um"]
        return box["x1"] - box["x0"], box["y1"] - box["y0"]

    assert size(grid)[0] < size(row)[0] / 1.9
    assert size(grid)[1] > size(row)[1] * 1.6
    assert grid["expected"]["capacitance_f"] == row["expected"]["capacitance_f"]
    assert not any("vacant" in note for note in grid["drc_hints"]["notes"])


def test_parallel_row_of_sites_matches_the_default_row(tmp_path, pdk_root):
    row, _ = _gen(tmp_path, pdk_root, name="row", connect="parallel")
    listed, _ = _gen(
        tmp_path,
        pdk_root,
        name="listed",
        connect="parallel",
        sites=[[i, 0] for i in range(4)],
    )

    _assert_gds_geometry_equal(row, listed)


def test_parallel_grid_notes_covered_vacancies(tmp_path, pdk_root):
    _, report = _gen(tmp_path, pdk_root, connect="parallel", sites=[[0, 0], [1, 1]])

    assert report["navigable_regions"] == []
    assert any("2 site(s) left vacant" in n for n in report["drc_hints"]["notes"])


# --- rejected requests ----------------------------------------------------- #


@pytest.mark.parametrize(
    "params,match",
    [
        ({"level": 3}, "level must be 1 or 2"),
        ({"level": 2, "stack": 2, "connect": "parallel"}, "stack=2"),
        ({"level": 1, "stack": 2, "connect": "parallel"}, "stack=2"),
        ({"level": 2, "plate_w_um": 1.19}, r"plate_w_um .*cap2m\.4"),
        ({"level": 2, "plate_h_um": 1.0}, r"plate_h_um .*cap2m\.4"),
        (
            {"level": 2, "connect": "parallel", "top_via_pitch_um": 1.5},
            "top_via_pitch_um must be >= 1.6",
        ),
        (
            {"stack": 2, "connect": "parallel", "sites": [[0, 0], [0, 1]]},
            "sites requires stack=1",
        ),
    ],
)
def test_invalid_combinations_are_rejected(tmp_path, pdk_root, params, match):
    with pytest.raises(GenError, match=match):
        _gen(tmp_path, pdk_root, **params)


def test_upper_level_rejected_on_gf180mcu(tmp_path, both_pdk_root):
    with pytest.raises(GenError, match="level=2 is only supported on sky130"):
        _gen(tmp_path, both_pdk_root, variant="gf180mcuD", level=2)


def test_upper_level_rejected_on_sg13g2(tmp_path, sg13g2_pdk_root):
    with pytest.raises(GenError, match="level=2 is only supported on sky130"):
        _gen(tmp_path, sg13g2_pdk_root, variant="ihp-sg13g2", level=2)


def test_sites_still_rejected_on_unverified_variant(tmp_path, pdk_root):
    _make_install(pdk_root, "gf180mcuC")
    with pytest.raises(GenError, match="only verified.*gf180mcuC"):
        _gen(
            tmp_path,
            pdk_root,
            variant="gf180mcuC",
            connect="parallel",
            sites=_GRID_2X2,
        )
