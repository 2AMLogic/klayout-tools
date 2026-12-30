"""Issue #12081 through the CLI paths: ``klt place-and-route --from-def`` on
a replayed routed DEF, the route stage with OpenROAD stubbed, and the
in-repo routed ASAP7 DEF (``tests/fixtures/place_and_route_drcfill``)
replayed against an install assembled from the pinned lambdapdk -- all on
the fixture ``tests/test_place_and_route_asap7_stream_dbu.py`` builds
(split for the per-file size ratchet, issue #2766). With no
``request.output_dbu_um``, every one of them reports ``gds_dbu_um`` at the
packaged FinFET deck's 0.00025 um and writes ``gds_path`` there.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.extract_finfet import CODE_DBU_MISMATCH, FinFETGeometryError
from test_place_and_route import (
    _base_request,
    _stub_openroad_success,
    _write,
    _write_request,
    run_place_and_route,
)
from test_place_and_route_asap7_stream_dbu import (
    _DECK_DBU,
    _LEF_DBU,
    _LIBRARY,
    _ROUTED_DEF,
    _build_install,
    _devices,
    _errors,
    _lvs,
    _read,
)

_PINNED = Path(__file__).resolve().parent.parent / "pdks/lambdapdk/lambdapdk/asap7"
_ROUTED_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures/place_and_route_drcfill/routed.def"
)

_needs_pinned = pytest.mark.skipif(
    not (_PINNED / "base/apr/asap7_tech.lef").is_file(),
    reason="pinned lambdapdk ASAP7 libraries not found under pdks/lambdapdk -- "
    "run scripts/fetch-pdks.sh to enable this test",
)


# --------------------------------------------------------------------------- #
# `--from-def`: the merge through the CLI, on a replayed routed DEF
# --------------------------------------------------------------------------- #


def _from_def_report(
    capsys, tmp_path, def_path: Path, name: str, **request_fields
) -> dict:
    request_path = tmp_path / f"{name}.json"
    request_path.write_text(
        json.dumps(
            {
                "hdl_toplevel": "top",
                "pdk": {"cell_library": _LIBRARY},
                "outputs": {"dir": name},
                **request_fields,
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "place-and-route",
                str(request_path),
                "--from-def",
                str(def_path),
                "--format",
                "json",
            ]
        )
        == 0
    )
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("request_fields", "expected_dbu"),
    [
        ({}, _DECK_DBU),
        ({"output_dbu_um": _DECK_DBU}, _DECK_DBU),
        ({"output_dbu_um": _LEF_DBU}, _LEF_DBU),
    ],
    ids=["default", "explicit-deck-grid", "explicit-lef-grid"],
)
def test_from_def_reports_the_written_dbu(
    tmp_path, monkeypatch, capsys, request_fields, expected_dbu
):
    """``--from-def`` on a replayed routed DEF with no override reports
    ``gds_dbu_um`` 0.00025 and its ``gds_path`` reads back there; the two
    explicit selections still win."""
    _isolate_pdk(monkeypatch, tmp_path)
    kwargs = _build_install(tmp_path)
    monkeypatch.setenv("PDK_ROOT", kwargs["pdk_info"]["root"])

    report = _from_def_report(
        capsys, tmp_path, Path(kwargs["def_path"]), "replayed", **request_fields
    )

    assert report["stage_reached"] == "merge"
    assert report["gds_dbu_um"] == pytest.approx(expected_dbu)
    assert _read(report["gds_path"]).dbu == pytest.approx(expected_dbu)


# --------------------------------------------------------------------------- #
# The route stage: OpenROAD stubbed, the routed DEF through the real merge
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(
    ("request_fields", "expected_dbu"),
    [({}, _DECK_DBU), ({"output_dbu_um": _LEF_DBU}, _LEF_DBU)],
    ids=["default", "explicit-lef-grid"],
)
def test_full_flow_reports_the_written_dbu(
    tmp_path, monkeypatch, request_fields, expected_dbu
):
    """The route stage's ``gds_dbu_um`` is asap7's required 0.00025 with no
    ``output_dbu_um`` in the request, and ``gds_path`` is written there; a
    request ``output_dbu_um`` still wins."""
    _isolate_pdk(monkeypatch, tmp_path)
    kwargs = _build_install(tmp_path, with_lib=True)
    monkeypatch.setenv("PDK_ROOT", kwargs["pdk_info"]["root"])
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        hdl_toplevel="top",
        pdk={"cell_library": _LIBRARY, "corner": "TT"},
        io={"layer_h": "M4", "layer_v": "M5"},
        outputs={"dir": "artifacts"},
        **request_fields,
    )
    request["floorplan"]["site"] = "asap7sc7p5t"
    request["library"] = {
        "cts_buffer": "nfin3cell",
        "route_layers": {"low": "M2", "high": "M5"},
    }
    request_path = _write_request(tmp_path / "request.json", request)
    _stub_openroad_success(monkeypatch, def_text=_ROUTED_DEF)

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "route"
    assert report["gds_dbu_um"] == pytest.approx(expected_dbu)
    assert _read(report["gds_path"]).dbu == pytest.approx(expected_dbu)


# --------------------------------------------------------------------------- #
# Pinned lambdapdk: the in-repo routed ASAP7 DEF through the real install
# --------------------------------------------------------------------------- #


def _pinned_merge_kwargs(tmp_path: Path) -> dict[str, object]:
    """``_merge_def_to_gds`` over ``routed.def`` against an ``asap7A`` variant
    assembled from the pinned lambdapdk (the shape
    ``test_place_and_route_asap7_spef_sdf`` builds), with no override."""
    import test_place_and_route_asap7_spef_sdf as asap7

    pdk_root = tmp_path / "pdkroot"
    asap7._make_asap7_install(pdk_root, descriptor=False)
    lib = pdk_root / "asap7A/libs.ref" / asap7._CELL_LIBRARY
    header = place_and_route.read_lef_header(str(asap7._TECH_LEF))
    assert header["database_microns"] == 1000
    return {
        "def_path": str(_ROUTED_FIXTURE),
        "tech_lef": str(lib / "techlef" / f"{asap7._CELL_LIBRARY}__nom.tlef"),
        "cell_lef": str(lib / "lef" / f"{asap7._CELL_LIBRARY}.lef"),
        "pdk_info": {
            "schema_version": 1,
            "root": str(pdk_root),
            "variant": "asap7A",
            "version": None,
            "resolved_via": "test",
            "assets": {
                "libs_ref": str(pdk_root / "asap7A/libs.ref"),
                "klayout": str(pdk_root / "asap7A/libs.tech/klayout"),
            },
        },
        "cell_library": asap7._CELL_LIBRARY,
        "hdl_toplevel": "top",
        "macros": [],
        "out_path": str(tmp_path / "default.gds"),
    }


@_needs_pinned
def test_pinned_routed_def_defaults_to_the_deck_grid_and_extracts(tmp_path):
    """The 97-inverter block captured in ``routed.def`` replayed through the
    merge against the pinned install: the default stream is the deck's
    0.00025, byte-identical to the explicit workaround, and extracts every
    inverter as two 3-fin 20 nm devices whose master matches its CDL --
    where the LEF-native 0.001 is refused."""
    import test_place_and_route_asap7_spef_sdf as asap7

    kwargs = _pinned_merge_kwargs(tmp_path)
    info = place_and_route._merge_def_to_gds(**kwargs)
    explicit_kwargs = {**kwargs, "out_path": str(tmp_path / "explicit.gds")}
    explicit_info = place_and_route._merge_def_to_gds(
        **explicit_kwargs, output_dbu_um=_DECK_DBU
    )

    assert info["output_dbu_um"] == pytest.approx(_DECK_DBU)
    assert explicit_info["output_dbu_um"] == pytest.approx(_DECK_DBU)
    assert (tmp_path / "default.gds").read_bytes() == (
        tmp_path / "explicit.gds"
    ).read_bytes()
    layout = _read(kwargs["out_path"])
    assert layout.dbu == pytest.approx(_DECK_DBU)
    die = layout.top_cell().bbox()
    assert (die.left, die.bottom, die.right, die.top) == (0, 0, 26420, 26420)

    report = run_extract(
        kwargs["out_path"], "asap7", output=str(tmp_path / "top.spice"), top="top"
    )
    assert report["instantiated_device_counts"] == {"nmos_rvt": 97, "pmos_rvt": 97}
    inverter = run_extract(
        kwargs["out_path"],
        "asap7",
        output=str(tmp_path / "inv.spice"),
        top="INVx1_ASAP7_75t_R",
    )
    assert _devices(inverter) == [("nmos_rvt", 3, 0.02), ("pmos_rvt", 3, 0.02)]

    # The inverter master inside the merged stream matches its pinned CDL
    # block (the library draws no substrate tie: the corpus tests' policy).
    cdl = asap7._RVT / "netlist/asap7sc7p5t_28_R.cdl"
    block = re.search(
        r"^\.SUBCKT INVx1_ASAP7_75t_R .*?^\.ENDS", cdl.read_text(), re.S | re.M
    )
    assert block
    reference = tmp_path / "inv.cdl"
    reference.write_text(block.group(0) + "\n", encoding="utf-8")
    lvs = _lvs(
        kwargs["out_path"],
        reference,
        "INVx1_ASAP7_75t_R",
        options={"finfet_bulk": {"nmos": "VSS", "pmos": "VDD"}},
    )
    assert lvs["status"] == "match"
    assert _errors(lvs) == []

    lef_kwargs = {**kwargs, "out_path": str(tmp_path / "lef.gds")}
    lef_info = place_and_route._merge_def_to_gds(**lef_kwargs, output_dbu_um=_LEF_DBU)
    assert lef_info["output_dbu_um"] == pytest.approx(_LEF_DBU)
    with pytest.raises(FinFETGeometryError) as excinfo:
        run_extract(lef_kwargs["out_path"], "asap7", output=str(tmp_path / "x.spice"))
    assert excinfo.value.code == CODE_DBU_MISMATCH


@_needs_pinned
def test_pinned_routed_def_through_from_def_reports_the_deck_grid(
    tmp_path, monkeypatch, capsys
):
    """The same replay through ``klt place-and-route --from-def`` with the
    real ``asap7A`` install on ``PDK_ROOT``: ``gds_dbu_um`` is the deck's
    0.00025 with no override, and the explicit LEF-native stream still
    writes when asked for."""
    import test_place_and_route_asap7_spef_sdf as asap7

    _isolate_pdk(monkeypatch, tmp_path)
    pdk_root = tmp_path / "pdkroot"
    asap7._make_asap7_install(pdk_root, descriptor=False)
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))

    report = _from_def_report(capsys, tmp_path, _ROUTED_FIXTURE, "default")
    assert report["gds_dbu_um"] == pytest.approx(_DECK_DBU)
    assert _read(report["gds_path"]).dbu == pytest.approx(_DECK_DBU)

    report = _from_def_report(
        capsys, tmp_path, _ROUTED_FIXTURE, "lef", output_dbu_um=_LEF_DBU
    )
    assert report["gds_dbu_um"] == pytest.approx(_LEF_DBU)
    assert _read(report["gds_path"]).dbu == pytest.approx(_LEF_DBU)
