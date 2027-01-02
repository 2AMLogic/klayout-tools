"""A via on a LEF pin survives the merge even without macro metal (#12594)."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _stub_openroad_success,
    _write_request,
)
from test_place_and_route_def_drcfill import _write_def
from test_place_and_route_from_def import _build_install

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _install_with_via(tmp_path, monkeypatch):
    """Extend the merge-only fixture with a Liberty corner and a V3 landing."""
    root = _build_install(tmp_path, monkeypatch)
    variant = _make_pdk_install(
        root,
        "asap7",
        cell_library="testcell",
        corner="tt_025C_0v70",
        with_lef=False,
        with_gds=False,
    )
    tech = variant / "libs.ref/testcell/techlef/testcell__nom.tlef"
    tech.write_text(
        tech.read_text().replace(
            "END LIBRARY",
            """LAYER V3
  TYPE CUT ;
END V3
LAYER M4
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  WIDTH 0.024 ;
END M4
VIA VIA34 DEFAULT
  LAYER M3 ; RECT -0.009 -0.017 0.009 0.017 ;
  LAYER V3 ; RECT -0.009 -0.012 0.009 0.012 ;
  LAYER M4 ; RECT -0.017 -0.012 0.017 0.012 ;
END VIA34
END LIBRARY""",
        )
    )
    with (variant / "libs.tech/klayout/tech/asap7.map").open("a") as layer_map:
        layer_map.write("V3 VIA 35 0\nM4 NET,SPNET,VIA 40 0\n")


def _draw_blockx(path):
    """Add a ``BLOCKX`` whose M3 matches the LEF pin to the GDS at ``path``."""
    layout = kdb.Layout()
    if path.exists():
        layout.read(str(path))
    cell = layout.create_cell("BLOCKX")
    pin = kdb.DBox(0.036, 0, 0.054, 0.576)
    cell.shapes(layout.layer(30, 0)).insert(pin.to_itype(layout.dbu))
    layout.write(str(path))


def _macro_request(tmp_path, monkeypatch, view):
    """``view`` names the GDS that draws ``BLOCKX``: ``macro``, ``library`` or none."""
    _install_with_via(tmp_path, monkeypatch)
    (tmp_path / "block.lef").write_text(
        """VERSION 5.7 ;
MACRO BLOCKX
  CLASS BLOCK ;
  SIZE 0.54 BY 0.576 ;
  PIN A
    DIRECTION INPUT ;
    PORT
      LAYER M3 ; RECT 0.036 0 0.054 0.576 ;
    END
  END A
END BLOCKX
END LIBRARY
"""
    )
    (tmp_path / "gcd_synth.v").write_text(
        "module top(input n); BLOCKX u_macro(.A(n)), u_other(.A(n)); endmodule\n"
    )
    macros = [
        {"instance": name, "lef": "block.lef", "x_um": x, "y_um": 3}
        for name, x in (("u_macro", 1.5), ("u_other", 2.5))
    ]
    if view == "macro":
        # Only the placement away from the via supplies the shared view.
        _draw_blockx(tmp_path / "block.gds")
        macros[1]["gds"] = "block.gds"
    elif view == "library":
        library = tmp_path / "install/asap7/libs.ref/testcell/gds/testcell.gds"
        assert library.exists()
        _draw_blockx(library)
    request = _base_request(
        hdl_toplevel="top",
        pdk={"cell_library": "testcell", "corner": "tt_025C_0v70"},
        io={"layer_h": "M2", "layer_v": "M3"},
        library={
            "cts_buffer": "testcell",
            "wire_rc": {"resistance_ohm_per_um": 0.01, "capacitance_pf_per_um": 0.0002},
            "route_layers": {"low": "M1", "high": "M4"},
            "antenna_diode": None,
        },
        macros=macros,
    )
    request["floorplan"]["site"] = "asap7sc7p5t"
    return _write_request(tmp_path / "request.json", request)


def _run(capsys, request_path, *extra):
    status = main(["place-and-route", request_path, "--format", "json", *extra])
    captured = capsys.readouterr()
    assert status == 0, captured.err
    report = json.loads(captured.out)
    assert report["status"] == "ok"
    for warning in report["warnings"]:
        if "GDS view" not in warning:
            continue
        assert warning in captured.err
    return report


@pytest.mark.parametrize(
    "view",
    [None, "macro", "library"],
    ids=["lef-only", "shared-gds", "library-gds"],
)
@pytest.mark.parametrize("passing_wire", [True, False], ids=["passing", "wire-end"])
def test_macro_pin_metal_in_route_and_from_def(
    tmp_path, monkeypatch, capsys, view, passing_wire
):
    request_path = _macro_request(tmp_path, monkeypatch, view)
    drawn = view is not None
    wire_x, wire_end = (1509, 3050) if passing_wire else (1581, 3014)
    _stub_openroad_success(
        monkeypatch,
        def_text=f"""VERSION 5.8 ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 4000 4000 ) ;
COMPONENTS 2 ;
- u_macro BLOCKX + PLACED ( 1500 3000 ) N ;
- u_other BLOCKX + PLACED ( 2500 3000 ) N ;
END COMPONENTS
NETS 2 ;
- n ( u_macro A ) + ROUTED M3 ( 1545 3036 ) VIA34 ;
- other + ROUTED M3 ( {wire_x} 200 0 ) ( * {wire_end} 0 ) ;
END NETS
END DESIGN
""",
    )
    route = _run(capsys, request_path)
    replay = _run(capsys, request_path, "--from-def", route["def_path"])
    assert Path(route["gds_path"]).read_bytes() == Path(replay["gds_path"]).read_bytes()

    layout = kdb.Layout()
    layout.read(replay["gds_path"])
    assert layout.cell("BLOCKX").is_empty() == (not drawn)
    m3 = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(30, 0)))
    landing = (
        kdb.DBox(1.536, 3, 1.554, 3.576)
        if drawn
        else kdb.DBox(1.536, 3.019, 1.554, 3.053)
    )
    assert kdb.Polygon(landing.to_itype(layout.dbu)) in list(m3.each_merged())

    # The wire-end case trips only M3.S.6, outside tip_check's S.2-S.5 scope.
    tip = replay["via_pad_trim"]["tip_check"]
    assert tip == route["via_pad_trim"]["tip_check"]
    if not drawn and passing_wire:
        assert tip["violations"] == tip["via_pad_violations"] == 1
        assert [row["rule"] for row in tip["rules"]] == ["M3.S.2"]
    else:
        assert tip["status"] == "clean"

    for report in (route, replay):
        warnings = [w for w in report["warnings"] if "GDS view" in w]
        if drawn:
            assert warnings == []
        else:
            assert len(warnings) == 1, report["warnings"]
            warning = warnings[0]
            assert "BLOCKX" in warning and "missing" in warning
            assert "vias" in warning and "pin metal" in warning


def test_from_def_does_not_warn_for_an_unplaced_macro(tmp_path, monkeypatch, capsys):
    request = _macro_request(tmp_path, monkeypatch, view=None)
    routed = tmp_path / "top.def"
    _write_def(routed, "testcell")

    report = _run(capsys, request, "--from-def", str(routed))

    assert not any("BLOCKX" in w for w in report["warnings"])
