"""Tests for the ``cap_vpp_array`` generator (issue #3100).

The PDK is **fabricated** under ``tmp_path`` (a tiny ``sky130_fd_pr.gds`` with
two ``cap_vpp_*`` cells) -- CI never downloads a real PDK.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.stream_reader_warnings import OFF_GRID_AREF_WARNING, write_warning_stream
from klayout_tools import gen, gen_cap_vpp, pdk
from klayout_tools.cli import main
from klayout_tools.gen import GenError, generate, list_generators

LABELLED = "sky130_fd_pr__cap_vpp_02p4x04p6_m1m2_noshield"
UNLABELLED = "sky130_fd_pr__cap_vpp_11p5x11p7_pol1m1m2m3m4m5_noshield"


pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_pr" / "gds"
    gds_dir.mkdir(parents=True)
    layout = kdb.Layout()
    layout.dbu = 0.001
    met2 = layout.layer(69, 20)
    met2_label = layout.layer(69, 5)
    # Cell bbox deliberately starts off-origin to exercise the origin shift.
    cell = layout.create_cell(LABELLED)
    cell.shapes(met2).insert(kdb.DBox(-0.44, 0.0, 1.98, 4.59))
    cell.shapes(met2).insert(kdb.DBox(1.0, 0.3, 1.14, 4.1))
    cell.shapes(met2_label).insert(kdb.DText("C0", 1.07, 1.0))
    bare = layout.create_cell(UNLABELLED)
    bare.shapes(met2).insert(kdb.DBox(0.0, 0.0, 11.5, 11.7))
    layout.write(str(gds_dir / "sky130_fd_pr.gds"))
    return root


def _req(pdk_root, tmp_path, **params):
    return {
        "generator": "cap_vpp_array",
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "params": params,
        "options": {"output": str(tmp_path / "out.gds")},
    }


def test_listed_with_params():
    report = list_generators()
    gen = next(g for g in report["generators"] if g["name"] == "cap_vpp_array")
    assert {p["name"] for p in gen["params"]} == {"pdk_cell", "num", "pitch_um"}


def test_array_instances_and_bbox(pdk_root, tmp_path):
    resp = generate(_req(pdk_root, tmp_path, pdk_cell=LABELLED, num=3, pitch_um=3.0))
    assert resp["device_count"] == 3
    bbox = resp["bbox_um"]
    assert (bbox["x0"], bbox["y0"]) == (0.0, 0.0)
    assert bbox["x1"] == pytest.approx(2 * 3.0 + 2.42)
    assert bbox["y1"] == pytest.approx(4.59)
    layout = kdb.Layout()
    layout.read(str(tmp_path / "out.gds"))
    top = layout.cell("cap_vpp_array_0")
    count = sum(1 for _ in top.begin_shapes_rec(layout.layer(69, 20)))
    assert count == 3 * 2


def test_default_pitch_abuts(pdk_root, tmp_path):
    resp = generate(_req(pdk_root, tmp_path, pdk_cell=LABELLED, num=2))
    assert resp["bbox_um"]["x1"] == pytest.approx(2 * 2.42)


def test_ports_from_cell_labels(pdk_root, tmp_path):
    resp = generate(_req(pdk_root, tmp_path, pdk_cell=LABELLED, num=2, pitch_um=3.0))
    ports = {p["name"]: p for p in resp["ports"]}
    assert set(ports) == {"U0_C0", "U1_C0"}
    p0, p1 = ports["U0_C0"], ports["U1_C0"]
    assert p0["layer"]["layer"] == 69 and p0["layer"]["datatype"] == 5
    assert p0["x_um"] == pytest.approx(1.07 + 0.44)
    assert p1["x_um"] - p0["x_um"] == pytest.approx(3.0)
    # the smallest drawing shape under the label, not the whole cell plane
    assert p0["bbox_um"]["x1"] - p0["bbox_um"]["x0"] == pytest.approx(0.14)


def test_cell_without_pins_states_so(pdk_root, tmp_path):
    resp = generate(_req(pdk_root, tmp_path, pdk_cell=UNLABELLED, num=2))
    assert resp["ports"] == []
    assert any("no pin labels" in n for n in resp["drc_hints"]["notes"])


def test_unknown_cell_lists_available(pdk_root, tmp_path):
    with pytest.raises(GenError) as exc:
        generate(_req(pdk_root, tmp_path, pdk_cell="nope"))
    assert str(exc.value) == (
        "generator 'cap_vpp_array': unknown params.pdk_cell 'nope' -- available: "
        f"{LABELLED}, {UNLABELLED}"
    )


def test_layer_params_resolves_gds_path_once(pdk_root, monkeypatch):
    calls = []
    real = gen_cap_vpp._gds_path

    def counting(pdk_info):
        calls.append(pdk_info["variant"])
        return real(pdk_info)

    monkeypatch.setattr(gen_cap_vpp, "_gds_path", counting)
    pdk_info = pdk.find_pdk(variant="sky130A", root=str(pdk_root))
    params = {"pdk_cell": LABELLED, "num": 2, "pitch_um": 3.0}
    expected = real(pdk_info)
    assert gen_cap_vpp._cap_vpp_array_layer_params(pdk_info, params) == {
        "vpp_gds_path": expected
    }
    assert calls == ["sky130A"]


def test_single_instance(pdk_root, tmp_path):
    resp = generate(_req(pdk_root, tmp_path, pdk_cell=LABELLED, num=1))
    assert resp["device_count"] == 1
    assert resp["bbox_um"]["x1"] == pytest.approx(2.42)


def test_pitch_below_cell_width_rejected(pdk_root, tmp_path):
    with pytest.raises(GenError, match="overlap"):
        generate(_req(pdk_root, tmp_path, pdk_cell=LABELLED, num=2, pitch_um=1.0))


def test_num_must_be_positive(pdk_root, tmp_path):
    with pytest.raises(GenError, match="num"):
        generate(_req(pdk_root, tmp_path, pdk_cell=LABELLED, num=0))


def test_cli_error_envelope_no_traceback(pdk_root, tmp_path, capsys):
    req = tmp_path / "req.json"
    req.write_text(json.dumps(_req(pdk_root, tmp_path, pdk_cell="nope")))
    code = main(["gen", str(req), "--format", "json"])
    captured = capsys.readouterr()
    assert code != 0
    assert "Traceback" not in captured.out + captured.err
    assert json.loads(captured.err or captured.out)["error"]["command"] == "gen"


def test_pcell_read_keeps_reader_warnings_off_stdout(tmp_path, capfd):
    """The PCell's own GDS read warns on stderr only (issue #9539): a library
    the GDS reader warns about used to put its ``Warning:`` lines on stdout,
    ahead of the ``--format json`` envelope. ``produce_impl`` is driven the way
    ``gen._produce`` drives it (the PCell library, then a variant), which
    keeps the request path's other reads of the same stream out of the
    capture; the two resulting instances of ``CHILD``'s box show the PCell
    produced from the stream."""
    path = write_warning_stream(tmp_path / "off_grid.gds")
    library = gen._pcell_library()
    declaration = library.layout().pcell_declaration("cap_vpp_array")
    layout = kdb.Layout()
    layout.dbu = 0.001
    values = {
        "pdk_cell": "CHILD",
        "num": 2,
        "pitch_um": 0.0,
        "vpp_gds_path": str(path),
    }
    variant = layout.add_pcell_variant(library, declaration.id(), values)
    top = layout.create_cell("cap_vpp_array_0")
    top.insert(kdb.CellInstArray(variant, kdb.Trans()))

    assert sum(1 for _ in top.begin_shapes_rec(layout.layer(10, 0))) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert f"Warning: {OFF_GRID_AREF_WARNING}" in captured.err
