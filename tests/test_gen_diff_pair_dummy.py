"""Tests for `diff_pair`'s flanking dummy columns (issue #8609).

`dummy` adds unit-device columns on each side of both checkerboard rows at
the resolved column pitch, each gate covered by the PDK's dummy-device
marker so `klt extract` drops it; `dummy_ports` reports their terminals as
`D<k>_S/_D/_G` (k from 0, row-major, left to right) -- the `mos_array`
convention (#491, #2904). Kept out of `test_gen.py`/`test_extract.py`
(file-size ratchet), the same split `test_gen_diff_pair_strap.py` uses.
"""

import re

import pytest

from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate, list_generators
from klayout_tools.gen_layer_params import PDK_ROLE_LAYERS

_SKY = PDK_ROLE_LAYERS["sky130"]

#: The issue's standalone reproducer.
_REPRO = {
    "w_um": 2.0,
    "l_um": 0.5,
    "splits": 2,
    "dummy": 1,
    "dummy_ports": True,
    "gate_contact": True,
    "add_guard_ring": True,
}


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _gen(tmp_path, pdk_root, params, name, cell_name=None):
    return generate(
        {
            "generator": "diff_pair",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": params,
            "options": {
                "cell_name": cell_name or name,
                "output": str(tmp_path / f"{name}.gds"),
            },
        }
    )


def _read(path):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _region(layout, pair):
    import klayout.db as kdb

    top = layout.top_cell()
    li = layout.find_layer(pair[0], pair[1])
    if li is None:
        return kdb.Region()
    return kdb.Region(top.begin_shapes_rec(li)).merged()


def _geometry_equal(path_a, path_b):
    import klayout.db as kdb

    layout_a, layout_b = _read(path_a), _read(path_b)
    return kdb.LayoutDiff().compare(layout_a.top_cell(), layout_b.top_cell())


def _dummy_ports(report):
    return [p for p in report["ports"] if re.match(r"D\d+_[SDG]$", p["name"])]


def _active_ports(report):
    return [p for p in report["ports"] if re.match(r"[QM][12]", p["name"])]


def _point_on(layout, pair, x_um, y_um):
    import klayout.db as kdb

    dbu = layout.dbu
    probe = kdb.Region(
        kdb.Box(
            round(x_um / dbu) - 1,
            round(y_um / dbu) - 1,
            round(x_um / dbu) + 1,
            round(y_um / dbu) + 1,
        )
    )
    return not (_region(layout, pair) & probe).is_empty()


# --- contract ------------------------------------------------------------------


def test_list_generators_exposes_dummy_and_dummy_ports():
    generator = next(
        g for g in list_generators()["generators"] if g["name"] == "diff_pair"
    )
    by_name = {p["name"]: p for p in generator["params"]}
    assert by_name["dummy"]["type"] == "int"
    assert by_name["dummy"]["default"] == 0
    assert by_name["dummy_ports"]["type"] == "bool"
    assert by_name["dummy_ports"]["default"] is False
    # Harness-resolved marker plumbing stays hidden.
    assert "dummy_layer" not in by_name
    assert "dummy_present" not in by_name


def test_negative_dummy_rejected(tmp_path, pdk_root):
    with pytest.raises(GenError, match="params.dummy must be >= 0"):
        _gen(tmp_path, pdk_root, {"dummy": -1}, "neg")


@pytest.mark.parametrize("dummy_ports", [False, True])
def test_zero_dummies_match_omitted_params(tmp_path, pdk_root, dummy_ports):
    """`dummy: 0` under either port setting is today's cell exactly."""
    base = {"w_um": 2.0, "l_um": 0.5, "gate_contact": True}
    omitted = _gen(tmp_path, pdk_root, base, "omitted", cell_name="dp")
    explicit = _gen(
        tmp_path,
        pdk_root,
        {**base, "dummy": 0, "dummy_ports": dummy_ports},
        "explicit",
        cell_name="dp",
    )
    assert omitted["ports"] == explicit["ports"]
    assert omitted["bbox_um"] == explicit["bbox_um"]
    assert omitted["device_count"] == explicit["device_count"] == 4
    assert omitted["drc_hints"] == explicit["drc_hints"]
    assert _geometry_equal(tmp_path / "omitted.gds", tmp_path / "explicit.gds")


# --- the reproducer ------------------------------------------------------------


def test_reproducer_reports_dummy_ports_and_extracts_four_nfets(tmp_path, pdk_root):
    report = _gen(tmp_path, pdk_root, _REPRO, "repro")
    assert report["device_count"] == 4
    names = [p["name"] for p in _dummy_ports(report)]
    assert names == [f"D{k}_{t}" for k in range(4) for t in "SDG"]

    gds = tmp_path / "repro.gds"
    assert run_drc(str(gds), "sky130")["violation_count"] == 0
    extracted = run_extract(str(gds), "sky130", output=str(tmp_path / "repro.spice"))
    assert extracted["device_counts"] == {"nfet": 4}
    assert extracted["dummy_devices_dropped"] == 4


def test_dummy_ports_toggle_changes_only_dummy_ports(tmp_path, pdk_root):
    on = _gen(tmp_path, pdk_root, _REPRO, "on", cell_name="dp")
    off = _gen(
        tmp_path, pdk_root, {**_REPRO, "dummy_ports": False}, "off", cell_name="dp"
    )
    assert _dummy_ports(off) == []
    assert len(_dummy_ports(on)) == 12
    assert _active_ports(on) == _active_ports(off)
    assert [p for p in on["ports"] if p not in _dummy_ports(on)] == off["ports"]
    assert on["bbox_um"] == off["bbox_um"]
    assert _geometry_equal(tmp_path / "on.gds", tmp_path / "off.gds")


# --- placement, enclosure and marker -------------------------------------------


@pytest.mark.parametrize("gate_contact", [False, True])
def test_two_dummies_at_wide_pitch(tmp_path, pdk_root, gate_contact):
    """`dummy=2` at a widened pitch: both edges of each row get two
    dummies at the resolved pitch, every dummy port lands on its drawn
    terminal (gate on li1 or poly per `gate_contact`), the marker covers
    every dummy gate and no active one, and the ring keeps its padding."""
    from klayout_tools.gen import GUARD_RING_DEFAULT_WIDTH_UM

    splits, pitch, padding = 3, 3.0, 0.6
    params = {
        "w_um": 2.0,
        "l_um": 0.5,
        "splits": splits,
        "dummy": 2,
        "dummy_ports": True,
        "pitch_x_um": pitch,
        "ring_padding_um": padding,
        "gate_contact": gate_contact,
    }
    report = _gen(tmp_path, pdk_root, params, "wide")
    layout = _read(tmp_path / "wide.gds")

    dummies = _dummy_ports(report)
    assert len(dummies) == 2 * 2 * 2 * 3  # rows * sides * dummy * S/D/G
    active_s = sorted(
        {p["x_um"] for p in _active_ports(report) if p["name"].endswith("_S")}
    )
    assert len(active_s) == splits
    for row_ports in (dummies[:12], dummies[12:]):
        s_x = [p["x_um"] for p in row_ports if p["name"].endswith("_S")]
        expected = [active_s[0] - 2 * pitch, active_s[0] - pitch] + [
            active_s[-1] + pitch,
            active_s[-1] + 2 * pitch,
        ]
        assert s_x == pytest.approx(expected)
        assert len({p["y_um"] for p in row_ports if p["name"].endswith("_S")}) == 1

    gate_pair = _SKY["metal"] if gate_contact else _SKY["poly"]
    for p in dummies:
        pair = gate_pair if p["name"].endswith("_G") else _SKY["metal"]
        assert (p["layer"]["layer"], p["layer"]["datatype"]) == pair
        assert _point_on(layout, pair, p["x_um"], p["y_um"]), p["name"]

    # Marker: every dummy gate (poly over diff) is covered, no active one.
    gates = _region(layout, _SKY["poly"]) & _region(layout, _SKY["active"])
    marker = _region(layout, _SKY["dummy"])
    marked = gates.interacting(marker)
    assert marked.count() == 2 * 2 * 2
    assert (gates - marker).count() == 2 * splits
    assert (marked - marker).is_empty()

    # Ring: the device diffusion sits inside the ring's inner edge with at
    # least the requested padding on every side.
    diff = _region(layout, _SKY["active"]).bbox()
    ring = _region(layout, _SKY["tap"]).bbox()
    dbu = layout.dbu
    inset = round((GUARD_RING_DEFAULT_WIDTH_UM + padding) / dbu) - 1
    assert diff.left - ring.left >= inset
    assert ring.right - diff.right >= inset
    assert run_drc(str(tmp_path / "wide.gds"), "sky130")["violation_count"] == 0


def test_implant_and_well_cover_dummies(tmp_path, pdk_root):
    """pfet + mirror: the S/D implant and the device well cover every drawn
    diffusion, dummies included; ports keep the M1/M2 naming."""
    params = {
        "w_um": 2.0,
        "l_um": 0.5,
        "dummy": 1,
        "dummy_ports": True,
        "flavor": "pfet",
        "mirror": True,
        "add_guard_ring": False,
    }
    report = _gen(tmp_path, pdk_root, params, "pdp")
    assert {p["name"][:2] for p in _active_ports(report)} == {"M1", "M2"}
    assert len(_dummy_ports(report)) == 12
    layout = _read(tmp_path / "pdp.gds")
    diff = _region(layout, _SKY["active"])
    assert (diff - _region(layout, _SKY["well"])).is_empty()
    assert (diff - _region(layout, _SKY["pplus"])).is_empty()
    assert run_drc(str(tmp_path / "pdp.gds"), "sky130")["violation_count"] == 0
    extracted = run_extract(
        str(tmp_path / "pdp.gds"), "sky130", output=str(tmp_path / "pdp.spice")
    )
    assert extracted["device_counts"] == {"pfet": 4}
    assert extracted["dummy_devices_dropped"] == 4


# --- strap_splits --------------------------------------------------------------


@pytest.mark.parametrize("w_um", [1.0, 2.35])
def test_strapped_dummy_diffusion_aligns_with_active_rows(tmp_path, pdk_root, w_um):
    params = {**_REPRO, "w_um": w_um, "strap_splits": True, "add_guard_ring": False}
    _gen(tmp_path, pdk_root, params, "aligned")
    layout = _read(tmp_path / "aligned.gds")
    # Outer columns are dummies, inner columns are active splits. Compare
    # both diffusion edges in database units, independently for each row.
    columns = {}
    for shape in _region(layout, _SKY["active"]).each():
        box = shape.bbox()
        columns.setdefault(box.left, []).append((box.bottom, box.top))
    assert len(columns) == 4
    left, inner_left, inner_right, right = [sorted(columns[x]) for x in sorted(columns)]
    assert len(inner_left) == 2 and inner_left[0][1] < inner_left[1][0]
    assert left == inner_left == inner_right == right


def test_strapped_pair_with_dummies_straps_only_active_devices(tmp_path, pdk_root):
    params = {
        "w_um": 3.0,
        "l_um": 0.5,
        "splits": 2,
        "gate_contact": True,
        "strap_splits": True,
        "dummy": 1,
        "dummy_ports": True,
    }
    report = _gen(tmp_path, pdk_root, params, "strap")
    assert [p["name"] for p in _active_ports(report)] == [
        "Q1_S",
        "Q1_D",
        "Q1_G",
        "Q2_S",
        "Q2_D",
        "Q2_G",
    ]
    dummies = _dummy_ports(report)
    assert len(dummies) == 12
    # Dummy terminals stay on the unit's own local-metal pads, not the
    # strap's metal2 rails.
    assert {(p["layer"]["layer"], p["layer"]["datatype"]) for p in dummies} == {
        _SKY["metal"]
    }

    gds = tmp_path / "strap.gds"
    assert run_drc(str(gds), "sky130")["violation_count"] == 0
    extracted = run_extract(str(gds), "sky130", output=str(tmp_path / "strap.spice"))
    assert extracted["device_counts"] == {"nfet": 4}
    assert extracted["dummy_devices_dropped"] == 4
    # The four active sub-instances collapse onto exactly two strapped
    # terminal sets -- one per device -- with no dummy net joined in.
    terminal_sets = {
        (d["nets"]["s"], d["nets"]["d"], d["nets"]["g"]) for d in extracted["devices"]
    }
    assert len(terminal_sets) == 2
    assert len({n for ts in terminal_sets for n in ts}) == 6


def test_strapped_zero_dummies_unchanged(tmp_path, pdk_root):
    base = {"w_um": 3.0, "l_um": 0.5, "gate_contact": True, "strap_splits": True}
    omitted = _gen(tmp_path, pdk_root, base, "s_omit", cell_name="dp")
    explicit = _gen(
        tmp_path,
        pdk_root,
        {**base, "dummy": 0, "dummy_ports": True},
        "s_zero",
        cell_name="dp",
    )
    assert omitted["ports"] == explicit["ports"]
    assert _geometry_equal(tmp_path / "s_omit.gds", tmp_path / "s_zero.gds")


# --- shared S/D/G triple (#8815) -----------------------------------------------


def _sdg_shape(ports):
    """Widths, directions and offsets from S of one S/D/G triple."""
    sx, sy = ports[0]["x_um"], ports[0]["y_um"]
    return (
        tuple(p["width_um"] for p in ports),
        tuple(p["direction_deg"] for p in ports),
        tuple(round(p["x_um"] - sx, 6) for p in ports),
        tuple(round(p["y_um"] - sy, 6) for p in ports),
    )


@pytest.mark.parametrize("gate_contact", [False, True])
def test_sdg_triples_share_one_table(tmp_path, pdk_root, gate_contact):
    """The active cells, their dummies and `esd_device` build their S/D/G
    triples from one table (#8815): each is S, D, G in that order, S and D
    report the same width at 180 and 0 degrees, G its gate width at 90
    degrees; within a pair, active and dummy triples are the same unit
    device placed at each cell origin."""
    shared = {"l_um": 0.5, "gate_contact": gate_contact, "add_guard_ring": False}
    pair = _gen(
        tmp_path,
        pdk_root,
        {**shared, "w_um": 2.0, "splits": 1, "dummy": 1, "dummy_ports": True},
        "pair",
    )
    esd = generate(
        {
            "generator": "esd_device",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": {**shared, "finger_width_um": 2.0},
            "options": {"output": str(tmp_path / "esd.gds"), "cell_name": "esd"},
        }
    )
    assert [p["name"] for p in esd["ports"]] == ["M1_S", "M1_D", "M1_G"]

    by_device = {}
    for p in pair["ports"]:
        by_device.setdefault(p["name"].rsplit("_", 1)[0], []).append(p)
    assert {device[0] for device in by_device} == {"Q", "D"}

    for ports in [esd["ports"], *by_device.values()]:
        assert [p["name"][-1] for p in ports] == list("SDG")
        widths, directions, _, _ = _sdg_shape(ports)
        assert directions == (180, 0, 90)
        assert widths[0] == widths[1]
    assert len({_sdg_shape(ports) for ports in by_device.values()}) == 1
