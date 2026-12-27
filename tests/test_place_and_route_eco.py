"""``klt place-and-route --eco`` (issue #11364): the edit-set document and
the generated sessions, without OpenROAD.

The document tests validate the ECO document (inputs, edit shapes, the names
a Tcl brace word cannot carry). The session tests read the generated Tcl as
text: the edits sit inside the incremental bracket, no stage command of the
full flow appears, and the route stage now writes its as-built guides.

The parsed response, the stubbed-engine run and the CLI are
``tests/test_place_and_route_eco_run.py``; the real-engine tier is
``tests/test_place_and_route_eco_live.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.place_and_route import _stage_script_lines
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_eco_edits import (
    BufferEdit,
    ResizeEdit,
    parse_eco_request,
)
from klayout_tools.place_and_route_eco_script import (
    check_markers,
    repair_script_lines,
)
from klayout_tools.place_and_route_stage_root import route_guides_path
from test_place_and_route import _setup_success_env

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# --------------------------------------------------------------------------- #
def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


# The ECO document
# --------------------------------------------------------------------------- #


def _document(tmp_path: Path, **overrides) -> dict:
    """An ECO document; ``def_file`` and ``def_path`` stand in for the
    reserved-word key ``def``."""
    odb = tmp_path / "top_route.odb"
    odb.write_bytes(b"odb")
    overrides["def"] = overrides.pop("def_file", None)
    document = {
        "odb": "top_route.odb",
        "edits": [
            {"op": "resize", "instance": "_149_", "cell": "lib__nor2b_4"},
            {
                "op": "insert_buffer",
                "cell": "lib__buf_2",
                "net": "_126_",
                "load_pins": ["_173_/B", "_241_/B"],
                "location": [30.0, 12.0],
            },
        ],
    }
    document.update(overrides)
    for key, value in list(document.items()):
        if value is None:
            del document[key]
    return document


def _parse(tmp_path: Path, **overrides):
    return parse_eco_request(_document(tmp_path, **overrides), str(tmp_path))


def test_document_resolves_paths_and_edits(tmp_path):
    eco = _parse(tmp_path, spef=_write(tmp_path / "top.spef", "*D_NET"))
    assert eco.odb_path == str(tmp_path / "top_route.odb")
    assert eco.spef_path == str(tmp_path / "top.spef")
    assert eco.def_path is None and eco.guides_path is None
    resize, buffer = eco.edits
    assert (resize, buffer) == (
        ResizeEdit(0, "_149_", "lib__nor2b_4"),
        BufferEdit(
            1, "lib__buf_2", "_126_", ("_173_/B", "_241_/B"), (30.0, 12.0), None
        ),
    )
    assert eco.targeted_nets() == frozenset({"_126_"})


def test_document_requires_exactly_one_database(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="one of 'odb' or 'def'"):
        _parse(tmp_path, odb=None)
    _write(tmp_path / "top.def", "DEF")
    with pytest.raises(PlaceAndRouteError, match="both 'odb' and 'def'"):
        _parse(tmp_path, def_file="top.def")


def test_document_def_requires_its_guides(tmp_path):
    _write(tmp_path / "top.def", "DEF")
    with pytest.raises(PlaceAndRouteError, match="'def' requires 'guides'"):
        _parse(tmp_path, odb=None, def_file="top.def")
    guides = _write(tmp_path / "top_route.guide", "net\n(\n)\n")
    eco = _parse(tmp_path, odb=None, def_file="top.def", guides=guides)
    assert (eco.def_path, eco.guides_path) == (
        str(tmp_path / "top.def"),
        str(tmp_path / "top_route.guide"),
    )
    assert eco.input_path == eco.def_path


def test_document_refuses_guides_with_an_odb(tmp_path):
    _write(tmp_path / "top_route.guide", "net\n(\n)\n")
    with pytest.raises(PlaceAndRouteError, match="is read only with 'def'"):
        _parse(tmp_path, guides="top_route.guide")


def test_document_refuses_a_missing_file(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="eco odb file not found"):
        _parse(tmp_path, odb="nowhere.odb")


@pytest.mark.parametrize(
    "edits, message",
    [
        ([], "at least one edit"),
        ({"op": "resize"}, "'edits' must be a list"),
        ([{}], "edits\\[0\\].op must be one of"),
        ([{"op": "resize", "instance": "_1_"}], "edits\\[0\\] is missing .*cell"),
        ([{"op": "resize", "instance": "", "cell": "c"}], "edits\\[0\\].instance"),
        (
            [{"op": "resize", "instance": "a{b", "cell": "c"}],
            "must not contain a brace",
        ),
        ([{"op": "resize", "instance": "a", "cell": "c", "net": "n"}], "unknown field"),
        ([{"op": "insert_buffer", "cell": "c"}], "edits\\[0\\] is missing .*net"),
        (
            [{"op": "insert_buffer", "cell": "c", "net": "n", "load_pins": "p"}],
            "load_pins must be a list",
        ),
        (
            [
                {
                    "op": "insert_buffer",
                    "cell": "c",
                    "net": "n",
                    "load_pins": ["p", "p"],
                }
            ],
            "names a pin twice",
        ),
        (
            [{"op": "insert_buffer", "cell": "c", "net": "n", "location": [1]}],
            "location must be a list of two",
        ),
        (
            [{"op": "insert_buffer", "cell": "c", "net": "n", "name": ""}],
            "edits\\[0\\].name must be a non-empty",
        ),
        (
            [
                {"op": "resize", "instance": "a", "cell": "c"},
                {"op": "resize", "instance": "a", "cell": "d"},
            ],
            "resizes one instance twice",
        ),
    ],
)
def test_document_rejects_malformed_edits(tmp_path, edits, message):
    with pytest.raises(PlaceAndRouteError, match=message):
        _parse(tmp_path, edits=edits)


def test_document_rejects_unknown_keys(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="unknown field"):
        _parse(tmp_path, def_path="x")
    with pytest.raises(PlaceAndRouteError, match="must contain a JSON object"):
        parse_eco_request([], str(tmp_path))


def test_apply_order_puts_buffers_before_resizes(tmp_path):
    eco = _parse(tmp_path)
    assert [edit.op for edit in eco.apply_order] == ["insert_buffer", "resize"]


# --------------------------------------------------------------------------- #
# The generated sessions
# --------------------------------------------------------------------------- #


def _session(tmp_path: Path, monkeypatch, **document):
    request_path = _setup_success_env(tmp_path, monkeypatch, hdl_toplevel="top")
    eco = _parse(tmp_path, **document)
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    from klayout_tools.place_and_route_eco_request import (
        build_session,
        resolve_fields,
        resolve_liberty,
    )

    fields = resolve_fields(
        request, str(tmp_path), pdk_variant=None, pdk_root=str(tmp_path / "install")
    )
    liberty, corner, pdk = resolve_liberty(
        fields, pdk_variant=None, pdk_root=str(tmp_path / "install")
    )
    return build_session(
        eco,
        fields,
        liberty_path=liberty,
        corner=corner,
        pdk_info=pdk,
        tech_lef="tech.lef",
        cell_lef="cell.lef",
        output_dir=str(tmp_path / "artifacts"),
    )


def test_repair_script_sequence(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch)
    lines = repair_script_lines(session)
    text = "\n".join(lines)

    assert lines[0] == f"read_db {session.eco.odb_path}"
    for stage_command in (
        "initialize_floorplan",
        "global_placement",
        "clock_tree_synthesis",
        "repair_design",
        "repair_timing",
        "place_pins",
        "tapcell",
        "pdngen",
    ):
        assert not any(line.startswith(stage_command) for line in lines), stage_command
    # The one plain `global_route` call is never made: only the bracket.
    assert [line for line in lines if line.startswith("global_route")] == [
        "global_route -start_incremental",
        "global_route -end_incremental",
    ]
    # ... and the edits sit inside the bracket, with every step the issue
    # names after them in order (detailed_placement twice: the placer
    # pre-pass `insert_buffer` needs, then the post-edit legalization).
    order = [
        "estimate_parasitics -global_routing",
        "write_guides",
        "detailed_placement",
        "global_route -start_incremental",
        "klt_eco_validate 0 resize",
        "klt_eco_validate 1 insert_buffer",
        "klt_eco_buffer 1",
        "klt_eco_resize 0",
        "remove_fillers",
        "detailed_placement",
        "check_placement",
        "global_route -end_incremental",
        "write_guides",
        "detailed_route ",
        "design_is_routed",
        "filler_placement",
        "write_def ",
        "write_verilog ",
        "write_db ",
        "KLT_ECO_COMPLETE",
    ]
    cursor = -1
    for command in order:
        found = text.index(command, cursor + 1)
        cursor = found + len(command)
    for check in ("MAX_TRANSITION", "MAX_CAPACITANCE"):
        begin, end = check_markers("BEFORE_EST", check)
        assert f'puts "{begin}"' in lines and f'puts "{end}"' in lines
    assert not any("BEFORE_SPEF" in line for line in lines)
    assert "read_spef" not in text
    # Nothing it writes can be a stage artifact of the original run.
    assert session.odb_path.endswith("top_eco.odb")
    assert session.def_path.endswith("top_eco.def")
    assert session.verilog_path.endswith("top_eco.v")
    assert "KLT_ECO_CHECK_UNSUPPORTED" in text


def test_repair_script_with_spef_and_def_input(tmp_path, monkeypatch):
    _write(tmp_path / "top.def", "DEF")
    guides = _write(tmp_path / "top_route.guide", "n\n(\n)\n")
    spef = _write(tmp_path / "top.spef", "*D_NET")
    session = _session(
        tmp_path, monkeypatch, odb=None, def_file="top.def", guides=guides, spef=spef
    )
    lines = repair_script_lines(session)
    assert lines[:4] == [
        "read_lef tech.lef",
        "read_lef cell.lef",
        f"read_def {tmp_path / 'top.def'}",
        f"read_guides {tmp_path / 'top_route.guide'}",
    ]
    spef_read = lines.index(f"read_spef {tmp_path / 'top.spef'}")
    spef_check = lines.index(
        f'puts "{check_markers("BEFORE_SPEF", "MAX_TRANSITION")[0]}"'
    )
    estimate = lines.index("estimate_parasitics -global_routing")
    assert spef_read < spef_check < estimate


def test_resize_only_session_skips_the_placer_pre_pass(tmp_path, monkeypatch):
    resize = {"op": "resize", "instance": "a", "cell": "c"}
    session = _session(tmp_path, monkeypatch, edits=[resize])
    lines = repair_script_lines(session)
    start = lines.index("global_route -start_incremental")
    assert "detailed_placement" not in lines[:start]


def test_route_stage_writes_its_guides_after_the_last_detailed_route():
    lines = _route_stage_lines()
    guides = route_guides_path("/out", "top")
    assert lines.count(f"write_guides {guides}") == 1
    detailed = [i for i, line in enumerate(lines) if line.startswith("detailed_route")]
    antenna = next(
        i for i, line in enumerate(lines) if line.startswith("check_antennas -report")
    )
    assert max(detailed) < lines.index(f"write_guides {guides}") < antenna


def _route_stage_lines() -> list[str]:
    from klayout_tools.place_and_route_clock import ClockConstraints
    from klayout_tools.place_and_route_layers import RouteLayerSettings

    return _stage_script_lines(
        stage="route",
        checkpoint_in="/out/top_cts.odb",
        checkpoint_out="/out/top_route.odb",
        tech_lef="tech.lef",
        cell_lef="cell.lef",
        liberty_path="lib.lib",
        netlist_path="top.v",
        hdl_toplevel="top",
        floorplan={"method": "utilization", "utilization_pct": 38, "site": "unithd"},
        io_spec={"layer_h": "met3", "layer_v": "met2"},
        macros=[],
        power=None,
        clocks=ClockConstraints("clk", 1.1),
        max_transition_ns=None,
        max_capacitance_pf=None,
        max_fanout=None,
        input_delay_ns=None,
        output_delay_ns=None,
        cell_library="sky130_fd_sc_hd",
        seed=1,
        output_dir="/out",
        route_critical_nets_percentage=0,
        max_antenna_repair_iterations=1,
        route_layers=RouteLayerSettings(),
    )
