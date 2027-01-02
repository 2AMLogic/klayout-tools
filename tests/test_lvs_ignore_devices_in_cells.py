from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _box(x0: int, y0: int, x1: int, y1: int) -> kdb.Box:
    return kdb.Box(x0, y0, x1, y1)


def _gf180_layers(ly: kdb.Layout) -> dict[str, int]:
    return {
        "nwell": ly.layer(21, 0),
        "comp": ly.layer(22, 0),
        "poly": ly.layer(30, 0),
        "pplus": ly.layer(31, 0),
        "nplus": ly.layer(32, 0),
        "cont": ly.layer(33, 0),
        "m1": ly.layer(34, 0),
        "m1_lbl": ly.layer(34, 10),
        "via1": ly.layer(35, 0),
        "m2": ly.layer(36, 0),
    }


def _draw_gf180_rails_and_well(
    cell: kdb.Cell,
    layers: dict[str, int],
    width: int,
    *,
    nwell_overhang_left: int = 0,
    with_taps: bool = True,
) -> None:
    cell.shapes(layers["m1"]).insert(_box(0, 0, width, 400))
    cell.shapes(layers["m1"]).insert(_box(0, 3600, width, 4000))
    cell.shapes(layers["nwell"]).insert(_box(-nwell_overhang_left, 2000, width, 4000))
    if with_taps:
        cell.shapes(layers["comp"]).insert(_box(100, 100, 300, 300))
        cell.shapes(layers["pplus"]).insert(_box(50, 50, 350, 350))
        cell.shapes(layers["cont"]).insert(_box(150, 150, 250, 250))
        cell.shapes(layers["comp"]).insert(_box(100, 3700, 300, 3900))
        cell.shapes(layers["nplus"]).insert(_box(50, 3650, 350, 3950))
        cell.shapes(layers["cont"]).insert(_box(150, 3750, 250, 3850))


def _draw_gf180_inverter_cell(
    ly: kdb.Layout, layers: dict[str, int], name: str
) -> kdb.Cell:
    cell = ly.create_cell(name)
    _draw_gf180_rails_and_well(cell, layers, 2000)
    cell.shapes(layers["comp"]).insert(_box(500, 700, 1500, 1300))
    cell.shapes(layers["nplus"]).insert(_box(450, 650, 1550, 1350))
    cell.shapes(layers["comp"]).insert(_box(500, 2500, 1500, 3100))
    cell.shapes(layers["pplus"]).insert(_box(450, 2450, 1550, 3150))
    cell.shapes(layers["poly"]).insert(_box(900, 500, 1100, 3300))
    cell.shapes(layers["cont"]).insert(_box(600, 900, 700, 1100))
    cell.shapes(layers["m1"]).insert(_box(550, 0, 750, 1150))
    cell.shapes(layers["cont"]).insert(_box(600, 2700, 700, 2900))
    cell.shapes(layers["m1"]).insert(_box(550, 2650, 750, 4000))
    cell.shapes(layers["cont"]).insert(_box(1300, 900, 1400, 1100))
    cell.shapes(layers["cont"]).insert(_box(1300, 2700, 1400, 2900))
    cell.shapes(layers["m1"]).insert(_box(1250, 850, 1450, 2950))
    cell.shapes(layers["cont"]).insert(_box(950, 1800, 1050, 1900))
    cell.shapes(layers["m1"]).insert(_box(900, 1750, 1100, 1950))
    return cell


def _draw_gf180_decap_fill_cell(
    ly: kdb.Layout,
    layers: dict[str, int],
    name: str,
    width: int = 2000,
    *,
    nwell_overhang_left: int = 0,
    short_signal_y_to_vss: int | None = None,
    poly_short_y_to_vdd: int | None = None,
) -> kdb.Cell:
    cell = ly.create_cell(name)
    _draw_gf180_rails_and_well(
        cell, layers, width, nwell_overhang_left=nwell_overhang_left, with_taps=False
    )
    cell.shapes(layers["comp"]).insert(_box(500, 700, 1500, 1300))
    cell.shapes(layers["nplus"]).insert(_box(450, 650, 1550, 1350))
    cell.shapes(layers["poly"]).insert(_box(900, 600, 1100, 1400))
    cell.shapes(layers["cont"]).insert(_box(600, 900, 700, 1100))
    cell.shapes(layers["m1"]).insert(_box(550, 0, 750, 1150))
    cell.shapes(layers["comp"]).insert(_box(500, 2500, 1500, 3100))
    cell.shapes(layers["pplus"]).insert(_box(450, 2450, 1550, 3150))
    cell.shapes(layers["poly"]).insert(_box(900, 2400, 1100, 3200))
    cell.shapes(layers["cont"]).insert(_box(600, 2700, 700, 2900))
    cell.shapes(layers["m1"]).insert(_box(550, 2650, 750, 4000))
    if short_signal_y_to_vss is not None:
        cell.shapes(layers["m1"]).insert(
            _box(1500, 0, 1700, short_signal_y_to_vss + 100)
        )
    if poly_short_y_to_vdd is not None:
        cell.shapes(layers["poly"]).insert(_box(900, poly_short_y_to_vdd, 1100, 3900))
        cell.shapes(layers["cont"]).insert(_box(950, 3750, 1050, 3850))
    return cell


def _build_two_inv_with_fills_gds(
    path: Path,
    *,
    short_signal_to_vss: bool = False,
    poly_short_to_vdd: bool = False,
    nwell_overhang_left: int = 0,
    lvpwell_overhang_left: int = 0,
    include_empty_fill: bool = False,
    nested_array_fills: bool = False,
) -> Path:
    ly = kdb.Layout()
    ly.dbu = 0.001
    layers = _gf180_layers(ly)
    top = ly.create_cell("TOP")

    inv = _draw_gf180_inverter_cell(ly, layers, "fl_sc__inv_1")
    fill4 = _draw_gf180_decap_fill_cell(
        ly,
        layers,
        "fl_sc__filltype_4",
        width=2000,
        nwell_overhang_left=nwell_overhang_left,
        short_signal_y_to_vss=1850 if short_signal_to_vss else None,
        poly_short_y_to_vdd=1850 if poly_short_to_vdd else None,
    )
    if lvpwell_overhang_left:
        fill4.shapes(ly.layer(204, 0)).insert(
            _box(-lvpwell_overhang_left, 0, 2000, 2000)
        )
    fill8 = _draw_gf180_decap_fill_cell(ly, layers, "fl_sc__filltype_8", width=2000)

    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(fill4.cell_index(), kdb.Trans(2000, 0)))
    top.insert(kdb.CellInstArray(fill8.cell_index(), kdb.Trans(4000, 0)))
    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(6000, 0)))

    if include_empty_fill:
        empty = ly.create_cell("fl_sc__fill_empty")
        _draw_gf180_rails_and_well(empty, layers, 1000, with_taps=False)
        top.insert(kdb.CellInstArray(empty.cell_index(), kdb.Trans(8000, 0)))

    if nested_array_fills:
        sub = ly.create_cell("fill_bank")
        sub.insert(
            kdb.CellInstArray(
                fill8.cell_index(),
                kdb.Trans(kdb.Trans.R180, 2000, 4000),
                kdb.Vector(2000, 0),
                kdb.Vector(0, 0),
                2,
                1,
            )
        )
        top.insert(kdb.CellInstArray(sub.cell_index(), kdb.Trans(0, 4000)))

    # Route inv1 OUT (x=1350, y=1850) over fill4 and fill8 to inv2 IN (x=7000, y=1850)
    top.shapes(layers["m1"]).insert(_box(1350, 1800, 7050, 1900))
    if poly_short_to_vdd:
        # Contact the signal wire down to fill4's poly at x=1000+2000=3000, y=1850
        top.shapes(layers["cont"]).insert(_box(2950, 1800, 3050, 1900))

    # Top-level labels on left inv1 so rails must pass through fills to inv2.
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("VSS", kdb.Trans(200, 200)))
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("VDD", kdb.Trans(200, 3800)))
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("IN", kdb.Trans(1000, 1850)))
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("OUT", kdb.Trans(7350, 1850)))

    ly.write(str(path))
    return path


_TWO_INV_SPICE = """\
.SUBCKT INV A Y VDD VSS
MN Y A VSS VSS nfet L=0.2U W=0.6U
MP Y A VDD VDD pfet L=0.2U W=0.6U
.ENDS INV

.SUBCKT TOP IN OUT VDD VSS
X1 IN MID VDD VSS INV
X2 MID OUT VDD VSS INV
.ENDS TOP
"""


def _write_request(
    tmp_path: Path,
    gds: Path,
    *,
    ignore: object = ...,
    extra_layout: dict | None = None,
    engine: str = "klayout",
) -> Path:
    (tmp_path / ".git").mkdir(exist_ok=True)
    ref = tmp_path / "ref.spice"
    ref.write_text(_TWO_INV_SPICE)
    layout: dict = {"file": gds.name, "deck": "gf180mcu", "top": "TOP"}
    if ignore is not ...:
        layout["ignore_devices_in_cells"] = ignore
    if extra_layout:
        layout.update(extra_layout)
    req = {
        "schema": "klt.lvs.request/1",
        "engine": engine,
        "layout": layout,
        "reference": {"netlist": ref.name, "top": "TOP"},
        "options": {"flatten_reference": True},
    }
    req_path = tmp_path / "request.json"
    req_path.write_text(json.dumps(req))
    return req_path


def _run_json(capsys, argv: list[str]) -> tuple[int, dict]:
    rc = main(argv)
    out = capsys.readouterr()
    payload = out.out if out.out.strip() else out.err
    return rc, json.loads(payload)


def test_decap_fill_cells_match_when_ignored_and_keep_rail_continuity(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(tmp_path / "block.gds")
    gds_sha_before = hashlib.sha256(gds.read_bytes()).hexdigest()

    # Without the option, decap fill devices and their internal nets break LVS.
    req_plain = _write_request(tmp_path, gds)
    rc_plain, report_plain = _run_json(
        capsys, ["lvs", str(req_plain), "--format", "json"]
    )
    assert rc_plain == 3
    assert report_plain["status"] == "mismatch"
    assert "ignore_devices_in_cells" not in report_plain
    assert "ignored_device_cells" not in report_plain
    assert report_plain["counts"]["devices"]["layout"] == 8

    # With ignore_devices_in_cells, fill devices + dead nets drop while rails stay.
    req_ignored = _write_request(tmp_path, gds, ignore=["*fill*"])
    rc, report = _run_json(capsys, ["lvs", str(req_ignored), "--format", "json"])
    assert rc == 0
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["counts"]["devices"] == {"layout": 4, "reference": 4, "matched": 4}
    assert report["counts"]["nets"] == {"layout": 5, "reference": 5, "matched": 5}
    assert report["ignore_devices_in_cells"] == ["*fill*"]
    assert report["ignored_device_cells"] == [
        {"cell": "fl_sc__filltype_4", "instance_count": 1, "devices_dropped": 2},
        {"cell": "fl_sc__filltype_8", "instance_count": 1, "devices_dropped": 2},
    ]
    warnings = [
        m for m in report["mismatches"] if m["category"] == "device.ignored_in_cells"
    ]
    assert len(warnings) == 1
    assert warnings[0]["severity"] == "warning"
    assert warnings[0]["details"]["total_devices_dropped"] == 4
    assert warnings[0]["details"]["patterns"] == ["*fill*"]
    assert hashlib.sha256(gds.read_bytes()).hexdigest() == gds_sha_before


def test_signal_to_rail_short_inside_fill_cell_is_still_reported(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(
        tmp_path / "shorted_m1.gds", short_signal_to_vss=True
    )
    req = _write_request(tmp_path, gds, ignore=["*fill*"])
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 3
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert report["ignored_device_cells"] == [
        {"cell": "fl_sc__filltype_4", "instance_count": 1, "devices_dropped": 2},
        {"cell": "fl_sc__filltype_8", "instance_count": 1, "devices_dropped": 2},
    ]


def test_poly_signal_to_rail_short_inside_fill_cell_is_still_reported(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(
        tmp_path / "shorted_poly.gds", poly_short_to_vdd=True
    )
    req = _write_request(tmp_path, gds, ignore=["*fill*"])
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 3
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0


@pytest.mark.parametrize("well", ["nwell", "lvpwell"])
def test_well_overhang_from_fill_cell_does_not_drop_neighbor_device(
    tmp_path, capsys, well
):
    # The well extends left past the neighboring inverter's gate at x=1000.
    gds = _build_two_inv_with_fills_gds(
        tmp_path / "overhang.gds", **{f"{well}_overhang_left": 1200}
    )
    req = _write_request(tmp_path, gds, ignore=["*fill*"])
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 0
    assert report["status"] == "match"
    assert report["counts"]["devices"] == {"layout": 4, "reference": 4, "matched": 4}


def test_broad_pattern_reports_all_matched_cells_and_dropped_counts(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(tmp_path / "broad.gds")
    req = _write_request(tmp_path, gds, ignore=["*"])
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 3
    assert report["status"] == "mismatch"
    assert report["ignored_device_cells"] == [
        {"cell": "fl_sc__filltype_4", "instance_count": 1, "devices_dropped": 2},
        {"cell": "fl_sc__filltype_8", "instance_count": 1, "devices_dropped": 2},
        {"cell": "fl_sc__inv_1", "instance_count": 2, "devices_dropped": 4},
    ]


def test_nested_rotated_array_and_empty_fill_cell_counts(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(
        tmp_path / "nested.gds", include_empty_fill=True, nested_array_fills=True
    )
    req = _write_request(tmp_path, gds, ignore="*fill*")
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 0
    assert report["status"] == "match"
    assert report["ignore_devices_in_cells"] == ["*fill*"]
    assert report["ignored_device_cells"] == [
        {"cell": "fill_bank", "instance_count": 1, "devices_dropped": 4},
        {"cell": "fl_sc__fill_empty", "instance_count": 1, "devices_dropped": 0},
        {"cell": "fl_sc__filltype_4", "instance_count": 1, "devices_dropped": 2},
        {"cell": "fl_sc__filltype_8", "instance_count": 1, "devices_dropped": 2},
    ]


def test_non_matching_pattern_and_empty_values(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(tmp_path / "nomatch.gds")
    req = _write_request(tmp_path, gds, ignore=["*does_not_match*"])
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 3
    assert report["ignore_devices_in_cells"] == ["*does_not_match*"]
    assert report["ignored_device_cells"] == []
    assert not any(
        m["category"] == "device.ignored_in_cells" for m in report["mismatches"]
    )

    for empty_val in (None, []):
        req_empty = _write_request(tmp_path, gds, ignore=empty_val)
        _, rep_empty = _run_json(capsys, ["lvs", str(req_empty), "--format", "json"])
        assert "ignore_devices_in_cells" not in rep_empty
        assert "ignored_device_cells" not in rep_empty


def test_check_rerun_replays_ignore_devices_in_cells(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(tmp_path / "replay.gds")
    req = _write_request(tmp_path, gds, ignore=["*fill*"])
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 0
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))

    rc_rerun, rerun = _run_json(
        capsys, ["lvs", "--check", str(report_path), "--rerun", "--format", "json"]
    )
    assert rc_rerun == 0
    assert rerun["status"] == "match"


def test_text_output_shows_ignored_device_cells(tmp_path, capsys):
    gds = _build_two_inv_with_fills_gds(tmp_path / "text.gds")
    req = _write_request(tmp_path, gds, ignore=["*fill*"])
    rc = main(["lvs", str(req), "--format", "text"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "fl_sc__filltype_4" in out
    assert "fl_sc__filltype_8" in out
    assert "device.ignored_in_cells" in out


@pytest.mark.parametrize("bad_value", [123, True, [""], [42], {"a": "b"}])
def test_invalid_ignore_devices_in_cells_rejected(tmp_path, capsys, bad_value):
    gds = _build_two_inv_with_fills_gds(tmp_path / "bad.gds")
    req = _write_request(tmp_path, gds, ignore=bad_value)
    rc, err = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 1
    assert "ignore_devices_in_cells" in err["error"]["message"]


def test_ignore_devices_in_cells_rejected_on_netlist_and_runset(tmp_path, capsys):
    (tmp_path / ".git").mkdir(exist_ok=True)
    spice = tmp_path / "circuit.spice"
    spice.write_text(_TWO_INV_SPICE)
    req_nl = tmp_path / "req_nl.json"
    req_nl.write_text(
        json.dumps(
            {
                "schema": "klt.lvs.request/1",
                "engine": "klayout",
                "layout": {
                    "netlist": spice.name,
                    "top": "TOP",
                    "ignore_devices_in_cells": ["*fill*"],
                },
                "reference": {"netlist": spice.name, "top": "TOP"},
            }
        )
    )
    rc, err = _run_json(capsys, ["lvs", str(req_nl), "--format", "json"])
    assert rc == 1
    assert "ignore_devices_in_cells" in err["error"]["message"]

    gds = _build_two_inv_with_fills_gds(tmp_path / "runset.gds")
    req_rs = tmp_path / "req_rs.json"
    req_rs.write_text(
        json.dumps(
            {
                "schema": "klt.lvs.request/1",
                "engine": "klayout-runset",
                "deck_file": "dummy.lvs",
                "layout": {
                    "file": gds.name,
                    "top": "TOP",
                    "ignore_devices_in_cells": ["*fill*"],
                },
                "reference": {"netlist": spice.name, "top": "TOP"},
            }
        )
    )
    rc_rs, err_rs = _run_json(capsys, ["lvs", str(req_rs), "--format", "json"])
    assert rc_rs == 1
    assert "ignore_devices_in_cells" in err_rs["error"]["message"]


def test_fill_cell_carrying_only_block_taps_preserves_well_and_substrate_ties(
    tmp_path, capsys
):
    ly = kdb.Layout()
    ly.dbu = 0.001
    layers = _gf180_layers(ly)
    top = ly.create_cell("TOP")

    inv = ly.create_cell("fl_sc__inv_notap")
    _draw_gf180_rails_and_well(inv, layers, 2000, with_taps=False)
    inv.shapes(layers["comp"]).insert(_box(500, 700, 1500, 1300))
    inv.shapes(layers["nplus"]).insert(_box(450, 650, 1550, 1350))
    inv.shapes(layers["comp"]).insert(_box(500, 2500, 1500, 3100))
    inv.shapes(layers["pplus"]).insert(_box(450, 2450, 1550, 3150))
    inv.shapes(layers["poly"]).insert(_box(900, 500, 1100, 3300))
    inv.shapes(layers["cont"]).insert(_box(600, 900, 700, 1100))
    inv.shapes(layers["m1"]).insert(_box(550, 0, 750, 1150))
    inv.shapes(layers["cont"]).insert(_box(600, 2700, 700, 2900))
    inv.shapes(layers["m1"]).insert(_box(550, 2650, 750, 4000))
    inv.shapes(layers["cont"]).insert(_box(1300, 900, 1400, 1100))
    inv.shapes(layers["cont"]).insert(_box(1300, 2700, 1400, 2900))
    inv.shapes(layers["m1"]).insert(_box(1250, 850, 1450, 2950))
    inv.shapes(layers["cont"]).insert(_box(950, 1800, 1050, 1900))
    inv.shapes(layers["m1"]).insert(_box(900, 1750, 1100, 1950))

    fill_tap = _draw_gf180_decap_fill_cell(ly, layers, "fl_sc__filltie_4")
    _draw_gf180_rails_and_well(fill_tap, layers, 2000, with_taps=True)

    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(fill_tap.cell_index(), kdb.Trans(2000, 0)))
    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(4000, 0)))
    top.shapes(layers["m1"]).insert(_box(1350, 1800, 5050, 1900))
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("VSS", kdb.Trans(200, 200)))
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("VDD", kdb.Trans(200, 3800)))
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("IN", kdb.Trans(1000, 1850)))
    top.shapes(layers["m1_lbl"]).insert(kdb.Text("OUT", kdb.Trans(5350, 1850)))

    gds = tmp_path / "filltie.gds"
    ly.write(str(gds))
    req = _write_request(tmp_path, gds, ignore=["*fill*"])
    rc, report = _run_json(capsys, ["lvs", str(req), "--format", "json"])
    assert rc == 0
    assert report["status"] == "match"
    assert report["ignored_device_cells"] == [
        {"cell": "fl_sc__filltie_4", "instance_count": 1, "devices_dropped": 2}
    ]
