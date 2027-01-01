"""Stream out a routed DEF against a project's own standard cells."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_place_and_route_from_def import (
    _CELL,
    _build_env,
    _fail_if_openroad_invoked,
    _run_cli,
    _run_cli_json,
    _write_cell_lef,
)

kdb = pytest.importorskip("klayout.db")

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _draw(path, master, width):
    # Different definitions of a private child in two independent GDS files.
    layout = kdb.Layout()
    layout.dbu = 0.00025
    leaf = layout.create_cell("contact")
    leaf.shapes(layout.layer(70, 3)).insert(kdb.Box(1, 2, width, 200))
    cell = layout.create_cell(master)
    cell.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    layout.write(str(path))


@pytest.fixture
def buffer_master():
    return "VIA_BUF"


@pytest.fixture
def external(tmp_path, monkeypatch, buffer_master):
    request, routed = map(Path, _build_env(tmp_path, monkeypatch))
    install = tmp_path / "install/asap7/libs.ref" / _CELL
    (install / "lef" / f"{_CELL}.lef").unlink()
    (install / "gds" / f"{_CELL}.gds").unlink()
    (install / "techlef" / f"{_CELL}__nom.tlef").rename(
        install / "techlef" / f"{_CELL}__max.tlef"
    )

    lib = tmp_path / "views"
    lib.mkdir()
    # Names are independent of the file names and may resemble DEF via cells.
    _draw(lib / "first.gds", "INV", 203)
    _draw(lib / "second.gds", buffer_master, 601)
    (lib / "first-alias.gds").symlink_to(lib / "first.gds")
    cells = lib / "cells.lef"
    _write_cell_lef(cells, "INV")
    header, macros = cells.read_text().split("MACRO ", 1)
    inv = "MACRO " + macros.removesuffix("END LIBRARY\n")
    cells.write_text(header + inv + inv.replace("INV", buffer_master) + "END LIBRARY\n")

    routed.write_text(
        routed.read_text()
        .replace(_CELL, "INV")
        .replace("COMPONENTS 1 ;", "COMPONENTS 2 ;")
        .replace(
            "END COMPONENTS",
            f"- u_buf {buffer_master} + FIXED ( 2000 100 ) N ;\nEND COMPONENTS",
        )
    )
    fields = json.loads(request.read_text())
    fields["pdk"]["interconnect_corner"] = "max"
    fields["external_cells"] = {
        "lef": "views/cells.lef",
        "gds": ["views/first.gds", str(lib / "second.gds"), "views/first-alias.gds"],
    }
    request.write_text(json.dumps(fields))
    monkeypatch.chdir(routed.parent)
    _fail_if_openroad_invoked(monkeypatch)
    return str(request), str(routed)


def test_external_cells_preserve_drawings_placement_and_routing(
    external, tmp_path, capsys
):
    report = _run_cli_json(capsys, *external, "--pdk", "asap7")
    inputs = report["from_def"]
    lib = tmp_path / "views"
    assert inputs["tech_lef"] == str(
        tmp_path / f"install/asap7/libs.ref/{_CELL}/techlef/{_CELL}__max.tlef"
    )
    assert inputs["cell_lef"] == str(lib / "cells.lef")
    assert inputs["cell_gds_files"] == [str(lib / "first.gds"), str(lib / "second.gds")]
    assert inputs["master_gds"] == {
        "INV": str(lib / "first.gds"),
        "VIA_BUF": str(lib / "second.gds"),
    }
    assert report["layer_map"] == {
        "path": str(tmp_path / "install/asap7/libs.tech/klayout/tech/asap7.map"),
        "resolution": "exact",
    }

    layout = kdb.Layout()
    layout.read(report["gds_path"])
    assert layout.dbu == pytest.approx(0.00025)
    top = layout.top_cell()
    assert sorted(
        (inst.cell.name, inst.trans.disp.x, inst.trans.disp.y)
        for inst in top.each_inst()
    ) == [("INV", 2000, 2000), ("VIA_BUF", 8000, 400)]
    for name, width in (("INV", 203), ("VIA_BUF", 601)):
        region = kdb.Region(layout.cell(name).begin_shapes_rec(layout.layer(70, 3)))
        assert (region ^ kdb.Region(kdb.Box(1, 2, width, 200))).is_empty()
    # The input views draw only on 70/3. The DEF routes M3 across this box.
    route = kdb.Region(top.shapes(layout.layer(30, 0)))
    assert (kdb.Region(kdb.Box(900, 4860, 3100, 4900)) - route).is_empty()

    assert _run_cli(*external, "--format", "text") == 0
    assert f"master_gds[VIA_BUF]: {lib / 'second.gds'}" in capsys.readouterr().out


def test_via_pad_repair_preserves_external_component_metal(external, tmp_path, capsys):
    path = tmp_path / "views/second.gds"
    view = kdb.Layout()
    view.read(str(path))
    master = view.cell("VIA_BUF")
    # A 100 × 40 nm M1 shape enclosing a 10 × 10 nm V1 cut.
    metal = kdb.Box(0, 0, 400, 160)
    master.shapes(view.layer(19, 0)).insert(metal)
    master.shapes(view.layer(21, 0)).insert(kdb.Box(180, 60, 220, 100))
    view.write(str(path))

    # An actual routed via with the same M1 and V1 dimensions is trimmable.
    routed = Path(external[1])
    routed.write_text(
        routed.read_text()
        .replace(
            "COMPONENTS 2",
            """VIAS 1 ;
- route12 + RECT M1 ( -50 -20 ) ( 50 20 )
          + RECT V1 ( -5 -5 ) ( 5 5 )
          + RECT M2 ( -10 -10 ) ( 10 10 ) ;
END VIAS
COMPONENTS 2""",
        )
        .replace("( 800 1220 ) ;", "( 800 1220 ) NEW M2 ( 3000 2000 ) route12 ;")
    )
    report = _run_cli_json(capsys, *external)
    merged = kdb.Layout()
    merged.read(report["gds_path"])
    assert merged.dbu == pytest.approx(view.dbu)
    actual = kdb.Region(merged.cell("VIA_BUF").shapes(merged.layer(19, 0)))
    assert (actual ^ kdb.Region(metal)).is_empty()
    via_pad = kdb.Region(merged.cell("VIA_route12").shapes(merged.layer(19, 0)))
    assert (via_pad ^ kdb.Region(kdb.Box(-40, -40, 40, 40))).is_empty()
    assert report["via_pad_trim"]["cells_touched"] == 1


@pytest.mark.parametrize("buffer_master", ["VIA_BUF", "BUF_DEF_FILL"])
def test_comparison_counts_components_with_routing_names(
    external, buffer_master, tmp_path, capsys
):
    report = _run_cli_json(capsys, *external)
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    top = layout.top_cell()
    # A separately produced GDS need not have DEF instance-name properties.
    for inst in top.each_inst():
        inst.clear_properties()
    committed = str(tmp_path / "committed.gds")
    layout.write(committed)
    complete = _run_cli_json(capsys, *external, "--gds", committed)["from_def"]["gds"]
    assert complete["matches_def"]
    assert complete["def_instances"] == complete["gds_instances"] == 2

    next(inst for inst in top.each_inst() if inst.cell.name == buffer_master).delete()
    layout.write(committed)
    missing = _run_cli_json(capsys, *external, "--gds", committed)["from_def"]["gds"]
    assert not missing["matches_def"]
    assert (missing["def_instances"], missing["gds_instances"]) == (2, 1)
    assert missing["def_only"] == [f"{buffer_master} r0 (8000, 400)"]


def test_declared_macro_and_external_cell_report_their_own_views(
    external, tmp_path, capsys
):
    request, routed = external
    fields = json.loads(Path(request).read_text())
    lib = tmp_path / "views"
    _write_cell_lef(lib / "cells.lef", "INV")
    _write_cell_lef(lib / "buf.lef", "VIA_BUF")
    fields["external_cells"]["gds"] = ["views/first.gds"]
    fields["macros"] = [
        dict(
            instance="u_buf",
            cell="VIA_BUF",
            lef="views/buf.lef",
            gds="views/second.gds",
            x_um=2,
            y_um=0.1,
        )
    ]
    Path(request).write_text(json.dumps(fields))
    inputs = _run_cli_json(capsys, request, routed)["from_def"]
    assert inputs["master_gds"] == {
        "INV": str(lib / "first.gds"),
        "VIA_BUF": str(lib / "second.gds"),
    }
    assert inputs["macro_gds"] == [str(lib / "second.gds")]


def _add_wrapper_macros(external, lib, names):
    """Place one macro per ``names`` entry, each drawing a box and referencing
    ``contact$1``: a name the second external view is a candidate to take. Only
    ``OTHER`` defines it, as an empty cell; ``WRAP`` leaves it unresolved."""
    for name in names:
        view = kdb.Layout()
        view.dbu = 0.00025
        master = view.create_cell(name)
        master.shapes(view.layer(70, 3)).insert(kdb.Box(0, 0, 40, 40))
        leaf = view.create_cell("contact$1")
        leaf.ghost_cell = name == "WRAP"  # GDS omits a ghost cell's definition.
        master.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
        view.write(str(lib / f"{name}.gds"))
    _place_macros(external, lib, names)


def _place_macros(external, lib, names):
    """Place a macro for each ``<name>.gds`` view already in ``lib``."""
    request, routed = map(Path, external)
    fields = json.loads(request.read_text())
    components = ""
    fields["macros"] = []
    for i, name in enumerate(names):
        _write_cell_lef(lib / f"{name}.lef", name)
        x = 2600 + 600 * i
        components += f"- u_{name} {name} + FIXED ( {x} 100 ) N ;\n"
        fields["macros"].append(
            dict(
                instance=f"u_{name}",
                lef=f"views/{name}.lef",
                gds=f"views/{name}.gds",
                x_um=x / 1000,
                y_um=0.1,
            )
        )
    request.write_text(json.dumps(fields))
    routed.write_text(
        routed.read_text()
        .replace("COMPONENTS 2 ;", f"COMPONENTS {2 + len(names)} ;")
        .replace("END COMPONENTS", components + "END COMPONENTS")
    )


def test_external_alias_cannot_satisfy_an_unresolved_macro_reference(
    external, tmp_path, capsys
):
    _add_wrapper_macros(external, tmp_path / "views", ["WRAP"])
    assert _run_cli(*external, "--format", "json") == 1
    assert "empty (unmatched) cells: contact$1" in capsys.readouterr().err
    assert not (tmp_path / "artifacts/top_from_def.gds").exists()


@pytest.mark.parametrize("names", [["WRAP", "OTHER"], ["OTHER", "WRAP"]])
def test_external_alias_leaves_a_defined_literal_name_to_its_definition(
    external, tmp_path, capsys, names
):
    _add_wrapper_macros(external, tmp_path / "views", names)
    report = _run_cli_json(capsys, *external)

    layout = kdb.Layout()
    layout.read(report["gds_path"])
    assert layout.cell("contact$1").is_empty()
    for name in names:
        metal = kdb.Region(layout.cell(name).begin_shapes_rec(layout.layer(70, 3)))
        assert (metal ^ kdb.Region(kdb.Box(0, 0, 40, 40))).is_empty()
    for name, width in (("INV", 203), ("VIA_BUF", 601)):
        metal = kdb.Region(layout.cell(name).begin_shapes_rec(layout.layer(70, 3)))
        assert (metal ^ kdb.Region(kdb.Box(1, 2, width, 200))).is_empty()


@pytest.mark.parametrize("names", [["WRAP", "TILE"], ["TILE", "WRAP"]])
def test_macro_private_cell_cannot_fill_an_external_views_empty_cell(
    external, tmp_path, capsys, names
):
    lib = tmp_path / "views"
    first = kdb.Layout()
    first.read(str(lib / "first.gds"))
    corner = first.create_cell("corner")
    first.cell("INV").insert(kdb.CellInstArray(corner.cell_index(), kdb.Trans()))
    first.write(str(lib / "first.gds"))
    # WRAP's private "corner" is empty like the external view's; TILE's is drawn.
    for name in names:
        view = kdb.Layout()
        view.dbu = 0.00025
        master = view.create_cell(name)
        master.shapes(view.layer(70, 3)).insert(kdb.Box(0, 0, 40, 40))
        leaf = view.create_cell("corner")
        if name == "TILE":
            leaf.shapes(view.layer(70, 3)).insert(kdb.Box(0, 0, 60, 40))
        master.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
        view.write(str(lib / f"{name}.gds"))
    _place_macros(external, lib, names)

    report = _run_cli_json(capsys, *external)

    layout = kdb.Layout()
    layout.read(report["gds_path"])
    children = [layout.cell(i) for i in layout.cell("INV").called_cells()]
    assert {cell.name for cell in children} == {"contact", "corner"}
    assert layout.cell("corner").is_empty()
    assert not layout.cell("corner$1").is_empty()


@pytest.mark.parametrize("problem", ["missing", "label_only", "duplicate"])
def test_external_master_errors_leave_output_unpublished(
    external, tmp_path, capsys, problem
):
    request, routed = external
    fields = json.loads(Path(request).read_text())
    lib = tmp_path / "views"
    if problem == "duplicate":
        (lib / "third.gds").write_bytes((lib / "second.gds").read_bytes())
        fields["external_cells"]["gds"].append("views/third.gds")
    elif problem == "missing":
        fields["external_cells"]["gds"] = ["views/first.gds"]
    else:
        layout = kdb.Layout()
        cell = layout.create_cell("VIA_BUF")
        cell.shapes(layout.layer(1, 0)).insert(kdb.Text("abstract", kdb.Trans()))
        layout.write(str(lib / "second.gds"))
    Path(request).write_text(json.dumps(fields))
    assert _run_cli(request, routed, "--format", "json") == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "VIA_BUF" in captured.err
    if problem == "duplicate":
        for name in ("second.gds", "third.gds"):
            assert str(lib / name) in captured.err
    else:
        assert "no drawn GDS definition" in captured.err
    assert not (tmp_path / "artifacts/top_from_def.gds").exists()


@pytest.mark.parametrize(
    ("views", "message"),
    [
        (None, "external_cells must be an object"),
        ({"leff": "cells"}, "external_cells.leff"),
        ({"gds": []}, "external_cells.gds must be a non-empty list"),
        ({"gds": ["x"]}, "external_cells.lef must be a non-empty path"),
        (
            {"lef": "views/cells.lef", "gds": ["absent"]},
            "external_cells.gds[0] file not found",
        ),
    ],
)
def test_external_view_request_errors(external, tmp_path, capsys, views, message):
    request, routed = external
    fields = json.loads(Path(request).read_text())
    fields["external_cells"] = views
    Path(request).write_text(json.dumps(fields))
    assert _run_cli(request, routed, "--format", "json") == 1
    assert message in capsys.readouterr().err
    assert not (tmp_path / "artifacts/top_from_def.gds").exists()


@pytest.mark.parametrize(
    ("asset", "message"),
    [
        ("libs.tech/klayout/tech/asap7.map", "no KLayout layer map"),
        (f"libs.ref/{_CELL}/techlef/{_CELL}__max.tlef", "tech LEF not found"),
    ],
)
def test_external_cells_require_pdk_technology(
    external, tmp_path, capsys, asset, message
):
    (tmp_path / "install/asap7" / asset).unlink()
    assert _run_cli(*external, "--format", "json") == 1
    assert message in capsys.readouterr().err
    assert not (tmp_path / "artifacts/top_from_def.gds").exists()


def test_failed_remerge_preserves_existing_output(external, capsys):
    report = _run_cli_json(capsys, *external)
    output = Path(report["gds_path"])
    previous = output.read_bytes()
    request = Path(external[0])
    fields = json.loads(request.read_text())
    for paths, message in [
        (["views/first.gds"], "VIA_BUF"),
        ([str(output)], "is the merge output"),
    ]:
        fields["external_cells"]["gds"] = paths
        request.write_text(json.dumps(fields))
        assert _run_cli(*external, "--format", "json") == 1
        assert message in capsys.readouterr().err
        assert output.read_bytes() == previous
