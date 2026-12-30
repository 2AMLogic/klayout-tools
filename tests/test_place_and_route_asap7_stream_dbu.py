"""The dbu an asap7 route stream is written at (issue #12081).

The pinned ``asap7_tech.lef`` declares ``DATABASE MICRONS 1000`` (0.001 um),
but the packaged FinFET extraction deck measures gate length and fin pitch
at 0.00025 um and refuses any other dbu (``finfet_dbu_mismatch``). Until
the family declared its required stream dbu, a route with no
``request.output_dbu_um`` wrote 0.001 and could be read by neither ``klt
extract`` nor ``klt lvs``; users had to set ``output_dbu_um: 0.00025``.

This module covers ``_merge_def_to_gds`` itself on an asap7-shaped install
whose one library cell is a 3-fin nFET drawn at the deck's 0.00025 on a 1 nm
grid (the LEF's 0.001 divides it, so the merge is exact and the finished
refinement is lossless), placed and routed by a DEF. The CLI paths
(``--from-def``, the stubbed-OpenROAD route stage) and the pinned-lambdapdk
replay of the in-repo routed DEF live in
``tests/test_place_and_route_asap7_stream_dbu_flow.py``, which reuses the
fixture builders here (split for the per-file size ratchet, issue #2766).
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from klayout_tools import build_identity, place_and_route
from klayout_tools.extract import run_extract
from klayout_tools.extract_finfet import CODE_DBU_MISMATCH, FinFETGeometryError
from klayout_tools.lvs import run_lvs
from klayout_tools.place_and_route_base import PlaceAndRouteError
from test_place_and_route import _make_pdk_install

_DECK_DBU = 0.00025
_LEF_DBU = 0.001
_VARIANT = "asap7A"
_LIBRARY = "asap7sc7p5t_rvt"
_CELL = "nfin3cell"
_FIN, _GATE, _ACTIVE, _NSEL, _LIG, _LISD, _V0, _M1, _SDT = (
    (2, 0),
    (7, 0),
    (11, 0),
    (12, 0),
    (16, 0),
    (17, 0),
    (18, 0),
    (19, 0),
    (88, 0),
)
_M1_PIN = (19, 251)

#: The layer-map lines of the pinned ``base/apr/asap7.layermap`` this
#: one-metal fixture needs, verbatim: M1 routing, its pin text layer, and
#: the ``NAME`` entries that turn DEF ``PINS`` into labels.
_LAYER_MAP = (
    "V0\t\tPIN\t\t18\t\t251\n"
    "M1\t\tNET\t\t19\t\t0\n"
    "M1\t\tSPNET\t\t19\t\t0\n"
    "M1\t\tPIN\t\t19\t\t251\n"
    "M1\t\tLEFPIN\t\t19\t\t0\n"
    "M2\t\tNET\t\t20\t\t0\n"
    "M2\t\tPIN\t\t20\t\t251\n"
    "M2\t\tLEFPIN\t\t20\t\t0\n"
    "V1\t\tVIA\t\t21\t\t0\n"
    "NAME\t\tM1/PIN\t19\t\t251\n"
    "NAME\t\tM1/LEFPIN\t19\t\t251\n"
)

_ROUTES = (
    ("M1", "HORIZONTAL"),
    ("M2", "VERTICAL"),
    ("M3", "HORIZONTAL"),
    ("M4", "VERTICAL"),
    ("M5", "HORIZONTAL"),
)

#: The routed DEF OpenROAD would hand the merge at `stage_reached: "route"`:
#: one placement of ``_CELL`` at (1, 1) um and three M1 nets to top pins.
_ROUTED_DEF = (
    "VERSION 5.8 ;\n"
    'DIVIDERCHAR "/" ;\n'
    'BUSBITCHARS "[]" ;\n'
    "DESIGN top ;\n"
    "UNITS DISTANCE MICRONS 1000 ;\n"
    "DIEAREA ( 0 0 ) ( 4000 4000 ) ;\n"
    "ROW ROW_0 asap7sc7p5t 0 0 N DO 10 BY 1 STEP 216 0 ;\n"
    "COMPONENTS 1 ;\n"
    f"- inst1 {_CELL} + PLACED ( 1000 1000 ) N ;\n"
    "END COMPONENTS\n"
    "PINS 3 ;\n"
    "- a + NET a + DIRECTION INPUT + USE SIGNAL\n  + PORT\n"
    "    + LAYER M1 ( -9 -9 ) ( 9 9 )\n    + PLACED ( 500 900 ) N ;\n"
    "- b + NET b + DIRECTION INPUT + USE SIGNAL\n  + PORT\n"
    "    + LAYER M1 ( -9 -9 ) ( 9 9 )\n    + PLACED ( 500 1300 ) N ;\n"
    "- y + NET y + DIRECTION OUTPUT + USE SIGNAL\n  + PORT\n"
    "    + LAYER M1 ( -9 -9 ) ( 9 9 )\n    + PLACED ( 3500 1200 ) N ;\n"
    "END PINS\n"
    "NETS 3 ;\n"
    "- a ( PIN a ) ( inst1 S ) + USE SIGNAL\n"
    "  + ROUTED M1 ( 500 900 ) ( 1054 900 ) ( 1054 969 ) ;\n"
    "- b ( PIN b ) ( inst1 G ) + USE SIGNAL\n"
    "  + ROUTED M1 ( 500 1300 ) ( 1080 1300 ) ( 1080 1138 ) ;\n"
    "- y ( PIN y ) ( inst1 D ) + USE SIGNAL\n"
    "  + ROUTED M1 ( 1108 1148 ) ( 1108 1300 ) ( 3500 1300 ) ( 3500 1200 ) ;\n"
    "END NETS\n"
    "END DESIGN\n"
)

#: The reference CDL the default stream matches: the extracted block has no
#: substrate tie, so both circuits carry the deck's synthesized ``vsubs``
#: as a pin.
_REFERENCE_CDL = (
    f".SUBCKT {_CELL} S G D vsubs\n"
    "M0 D G S vsubs nmos_rvt w=81n l=20n nfin=3\n"
    f".ENDS {_CELL}\n"
    ".SUBCKT top a b y vsubs\n"
    f"X1 a b y vsubs {_CELL}\n"
    ".ENDS top\n"
)


@pytest.fixture(autouse=True)
def _static_build_identity(monkeypatch):
    """`klt lvs` provenance probes git; irrelevant to every assertion here."""
    monkeypatch.setattr(
        build_identity,
        "_checkout_identity",
        lambda *a, **k: {
            "git_commit": None,
            "git_tag": None,
            "dirty": None,
            "is_release": False,
        },
    )


# --------------------------------------------------------------------------- #
# Fixture: a 3-fin nFET cell at the deck's grid, placed and routed by a DEF
# --------------------------------------------------------------------------- #


def _write_finfet_cell(path: Path) -> None:
    """One 3-fin nFET in ``_CELL`` at 0.00025 um, every coordinate a multiple
    of 4 (the tech LEF's 0.001 grid), with S/G/D landed on M1 and labelled
    on the layer map's pin-text layer: fins across the row at the 27 nm
    pitch, one 20 nm gate, SDT/LISD source and drain, LIG/V0 gate contact.
    The device ``tests/test_asap7_finfet.py`` extracts as ``nfin=3``."""
    layout = kdb.Layout()
    layout.dbu = _DECK_DBU
    cell = layout.create_cell(_CELL)

    def box(layer, left, bottom, right, top):
        cell.shapes(layout.layer(*layer)).insert(kdb.Box(left, bottom, right, top))

    def text(layer, string, x, y):
        cell.shapes(layout.layer(*layer)).insert(kdb.Text(string, kdb.Trans(x, y)))

    for k in range(5):
        box(_FIN, 0, 40 + k * 108, 764, 68 + k * 108)
    box(_ACTIVE, 184, 108, 464, 432)
    box(_NSEL, 0, -300, 764, 932)
    box(_GATE, 284, -20, 364, 592)
    box(_LIG, 284, 512, 364, 592)
    box(_SDT, 168, 108, 264, 432)
    box(_LISD, 168, -152, 264, 432)
    box(_SDT, 384, 108, 480, 432)
    box(_LISD, 384, 108, 480, 432)
    box(_V0, 396, 352, 468, 424)
    box(_M1, 396, 352, 468, 832)
    text(_M1_PIN, "D", 432, 792)
    box(_LISD, 168, -152, 480, -100)
    box(_V0, 180, -152, 252, -100)
    box(_M1, 168, -160, 264, -88)
    text(_M1_PIN, "S", 216, -120)
    box(_V0, 300, 520, 348, 560)
    box(_M1, 284, 508, 364, 596)
    text(_M1_PIN, "G", 324, 552)
    layout.write(str(path))


def _write_lefs(tech_lef: Path, cell_lef: Path) -> None:
    """A tech LEF declaring ``DATABASE MICRONS 1000`` (the pinned
    ``asap7_tech.lef``'s own value) and a one-macro cell LEF whose M1 pin
    rects are the FinFET cell's S/G/D landings."""
    tech_lef.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 1000 ;\n"
        "END UNITS\n"
        "MANUFACTURINGGRID 0.001 ;\n"
        "SITE asap7sc7p5t\n"
        "  SYMMETRY Y ;\n"
        "  CLASS CORE ;\n"
        "  SIZE 0.216 BY 0.27 ;\n"
        "END asap7sc7p5t\n"
        + "".join(
            f"LAYER {name}\n  TYPE ROUTING ;\n  DIRECTION {direction} ;\n"
            "  WIDTH 0.018 ;\n"
            f"END {name}\n"
            for name, direction in _ROUTES
        )
        + "LAYER V1\n  TYPE CUT ;\nEND V1\nEND LIBRARY\n",
        encoding="utf-8",
    )
    cell_lef.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 1000 ;\n"
        "END UNITS\n"
        f"MACRO {_CELL}\n"
        "  CLASS CORE ;\n"
        "  SITE asap7sc7p5t ;\n"
        "  SIZE 0.216 BY 0.27 ;\n"
        "  PIN S\n    DIRECTION INPUT ;\n    PORT\n"
        "      LAYER M1 ; RECT 0.042 -0.04 0.066 -0.022 ;\n    END\n  END S\n"
        "  PIN G\n    DIRECTION INPUT ;\n    PORT\n"
        "      LAYER M1 ; RECT 0.071 0.127 0.091 0.149 ;\n    END\n  END G\n"
        "  PIN D\n    DIRECTION OUTPUT ;\n    PORT\n"
        "      LAYER M1 ; RECT 0.099 0.088 0.117 0.208 ;\n    END\n  END D\n"
        f"END {_CELL}\nEND LIBRARY\n",
        encoding="utf-8",
    )


def _build_install(tmp_path: Path, *, with_lib: bool = False) -> dict[str, object]:
    """An open_pdks-shaped ``asap7A`` variant (LEF/DEF at 1000 units/um, the
    cell GDS at the deck's 0.00025) and ``_merge_def_to_gds``'s kwargs.
    ``with_lib`` adds the liberty view ``run_place_and_route`` resolves."""
    work = tmp_path / "work"
    root = work / "install"
    if with_lib:
        _make_pdk_install(root, _VARIANT, cell_library=_LIBRARY, corner="TT")
    else:
        make_install(root, _VARIANT, assets=("libs_ref",))
    lib = root / _VARIANT / "libs.ref" / _LIBRARY
    for view in ("lef", "techlef", "gds"):
        (lib / view).mkdir(parents=True, exist_ok=True)
    _write_finfet_cell(lib / "gds" / f"{_LIBRARY}.gds")
    tech_lef = lib / "techlef" / f"{_LIBRARY}__nom.tlef"
    cell_lef = lib / "lef" / f"{_LIBRARY}.lef"
    _write_lefs(tech_lef, cell_lef)
    klayout_dir = root / _VARIANT / "libs.tech" / "klayout"
    (klayout_dir / "tech").mkdir(parents=True)
    (klayout_dir / "tech" / "asap7.map").write_text(_LAYER_MAP, encoding="utf-8")
    def_path = work / "design.def"
    def_path.write_text(_ROUTED_DEF, encoding="utf-8")
    pdk_info = {
        "schema_version": 1,
        "root": str(root),
        "variant": _VARIANT,
        "version": None,
        "resolved_via": "test",
        "assets": {
            "libs_ref": str(root / _VARIANT / "libs.ref"),
            "klayout": str(klayout_dir),
        },
    }
    return {
        "def_path": str(def_path),
        "tech_lef": str(tech_lef),
        "cell_lef": str(cell_lef),
        "pdk_info": pdk_info,
        "cell_library": _LIBRARY,
        "hdl_toplevel": "top",
        "macros": [],
        "out_path": str(work / "out.gds"),
    }


def _read(path: str | Path) -> kdb.Layout:
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _devices(report: dict) -> list[tuple[str, int, float]]:
    """``(class, nfin, l_um)`` per device drawn in the selected circuit."""
    return [
        (d["class"], d["params"]["nfin"], round(d["params"]["l_um"], 9))
        for d in report["devices"]
    ]


def _placement_and_routing_um(layout: kdb.Layout) -> tuple:
    """The top cell's placement (instance origins) and routed M1 extents, in
    micrometres -- what must not move between two runs of one DEF."""
    top = layout.top_cell()
    dbu = layout.dbu
    origins = sorted(
        (round(inst.trans.disp.x * dbu, 9), round(inst.trans.disp.y * dbu, 9))
        for inst in top.each_inst()
    )
    m1 = kdb.Region(top.begin_shapes_rec(layout.find_layer(*_M1))).merged()
    wires = sorted(
        (
            round(box.left * dbu, 9),
            round(box.bottom * dbu, 9),
            round(box.right * dbu, 9),
            round(box.top * dbu, 9),
        )
        for box in (polygon.bbox() for polygon in m1.each())
    )
    return origins, wires


def _lvs(layout_path: str, reference: Path, top: str, **extra) -> dict:
    request = {
        "layout": {"file": layout_path, "deck": "asap7", "top": top},
        "reference": {"netlist": str(reference), "top": top},
        **extra,
    }
    return run_lvs(json.dumps(request))


def _errors(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["severity"] == "error"]


# --------------------------------------------------------------------------- #
# The merge, with no output override
# --------------------------------------------------------------------------- #


def test_merge_defaults_to_the_deck_grid_and_extracts(tmp_path):
    """No ``output_dbu_um``: the merged GDS is written at the packaged deck's
    0.00025 (not the tech LEF's 0.001 it was read and repaired at), reads
    back there, and the deck extracts the FinFET with its true fin count and
    gate length -- the ``finfet_dbu_mismatch`` the 0.001 default raised."""
    kwargs = _build_install(tmp_path)
    header = place_and_route.read_lef_header(kwargs["tech_lef"])
    assert header["database_microns"] == 1000

    info = place_and_route._merge_def_to_gds(**kwargs)

    assert info["output_dbu_um"] == pytest.approx(_DECK_DBU)
    assert _read(kwargs["out_path"]).dbu == pytest.approx(_DECK_DBU)
    cell_report = run_extract(
        kwargs["out_path"], "asap7", output=str(tmp_path / "cell.spice"), top=_CELL
    )
    assert _devices(cell_report) == [("nmos_rvt", 3, 0.02)]
    top_report = run_extract(
        kwargs["out_path"], "asap7", output=str(tmp_path / "top.spice"), top="top"
    )
    assert top_report["instantiated_device_count"] == 1
    assert top_report["instantiated_device_counts"] == {"nmos_rvt": 1}


def test_default_stream_reaches_lvs_comparison_and_matches(tmp_path):
    """``klt lvs`` on the default stream extracts the layout and compares it
    against a valid reference: a match with no error."""
    kwargs = _build_install(tmp_path)
    place_and_route._merge_def_to_gds(**kwargs)
    reference = tmp_path / "ref.cdl"
    reference.write_text(_REFERENCE_CDL, encoding="utf-8")

    report = _lvs(kwargs["out_path"], reference, "top")

    assert report["status"] == "match"
    assert _errors(report) == []


def test_default_is_the_explicit_workaround_byte_for_byte(tmp_path):
    """The explicit ``output_dbu_um: 0.00025`` users had to set writes the
    same stream the default now does: byte-identical GDS, so placement and
    routing dimensions and the extracted devices cannot differ."""
    kwargs_of = {
        "default": _build_install(tmp_path / "default"),
        "explicit": _build_install(tmp_path / "explicit"),
    }
    place_and_route._merge_def_to_gds(**kwargs_of["default"])
    explicit_info = place_and_route._merge_def_to_gds(
        **kwargs_of["explicit"], output_dbu_um=_DECK_DBU
    )

    assert explicit_info["output_dbu_um"] == pytest.approx(_DECK_DBU)
    assert (
        Path(kwargs_of["explicit"]["out_path"]).read_bytes()
        == Path(kwargs_of["default"]["out_path"]).read_bytes()
    )
    default = _read(kwargs_of["default"]["out_path"])
    explicit = _read(kwargs_of["explicit"]["out_path"])
    assert _placement_and_routing_um(default) == _placement_and_routing_um(explicit)
    origins, wires = _placement_and_routing_um(default)
    assert origins == [(1.0, 1.0)]
    assert len(wires) == 3  # the three routed nets reached the merged top cell
    box = default.top_cell().bbox()
    assert (box.left, box.bottom, box.right, box.top) == (1964, 3564, 14036, 5236)
    for kwargs in kwargs_of.values():
        report = run_extract(
            kwargs["out_path"], "asap7", output=str(tmp_path / "d.spice"), top=_CELL
        )
        assert _devices(report) == [("nmos_rvt", 3, 0.02)]


def test_lef_native_override_is_kept_and_refused_by_the_deck(tmp_path):
    """Explicit selection is preserved: ``output_dbu_um: 0.001`` still writes
    the LEF-native stream, and the deck still refuses it rather than
    rescaling -- the mismatch regression, now on the value that used to be
    the default."""
    kwargs = _build_install(tmp_path)
    info = place_and_route._merge_def_to_gds(**kwargs, output_dbu_um=_LEF_DBU)

    assert info["output_dbu_um"] == pytest.approx(_LEF_DBU)
    assert _read(kwargs["out_path"]).dbu == pytest.approx(_LEF_DBU)
    with pytest.raises(FinFETGeometryError) as excinfo:
        run_extract(kwargs["out_path"], "asap7", output=str(tmp_path / "x.spice"))
    assert excinfo.value.code == CODE_DBU_MISMATCH
    assert not (tmp_path / "x.spice").exists()


def test_unsupported_conversion_is_still_refused(tmp_path):
    """A ratio that is not a whole number is refused before any repair pass,
    exactly as for every other family."""
    kwargs = _build_install(tmp_path)
    with pytest.raises(PlaceAndRouteError, match="whole number"):
        place_and_route._merge_def_to_gds(**kwargs, output_dbu_um=0.0003)
    assert not Path(kwargs["out_path"]).exists()
