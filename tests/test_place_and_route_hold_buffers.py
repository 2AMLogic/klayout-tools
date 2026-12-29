"""ASAP7 hold-buffer (``HB*``) policy of ``klt place-and-route`` (issue #11927).

The dedicated delay cells are excluded from general resizer buffering and
sizing and allowed while hold is repaired. The state at each resizer command
is read by replaying the generated ``set_dont_use``/``unset_dont_use`` lines
the way OpenROAD applies them: to the matched cells, not to the pattern.

The engine behaviour behind this was checked by hand on OpenROAD
``26Q3-1510-g6cb3f2b704`` with the ORFS ASAP7 views: hold repair still
inserts ``HB4xp67`` under the default, and ``library.dont_use: ["HB*"]`` moves
it to ``BUFx2``.
"""

import dataclasses
import json
import os
import re
import shutil
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from klayout_tools import place_and_route as pnr
from klayout_tools._dont_use import cell_exclusion_fields
from klayout_tools.place_and_route_eco_script import (
    after_script_lines,
    repair_script_lines,
)
from klayout_tools.place_and_route_request import _validate_library
from klayout_tools.place_and_route_tap_gap import tap_gap_risk
from klayout_tools.place_and_route_timing_repair import TimingRepairMargins
from test_place_and_route_eco import _parse
from test_place_and_route_library import _stage_lines
from test_place_and_route_verilog import _LEF, _LIBERTY, _openroad

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NAMES = ("asap7sc7p5t_28", "asap7sc7p5t_rvt", "asap7sc7p5t_28_R")
_PATTERN = "HB*xp*_ASAP7*"
_DEFAULT_LINE = "set_dont_use {HB*xp*_ASAP7*}"
_ALL = frozenset(f"HB{size}xp67_ASAP7_75t_R" for size in (1, 2, 3, 4))
_NONE = frozenset()
_HB1 = frozenset({"HB1xp67_ASAP7_75t_R"})
_FIXTURE = Path(__file__).parent / "fixtures/place_and_route_drcfill/request.json"


def _library(name, **extra):
    fixture = json.loads(_FIXTURE.read_text())["library"]
    return _validate_library({**fixture, **extra}, name)


def _lines(name, stage, *, library=None, clock_period_ns=10.0, margins=None):
    constrained = clock_period_ns is not None
    return pnr._stage_script_lines(
        stage=stage,
        checkpoint_in="/tmp/in.odb",
        checkpoint_out="/tmp/out.odb",
        tech_lef="t.lef",
        cell_lef="c.lef",
        liberty_path="c.lib",
        netlist_path="n.v",
        hdl_toplevel="top",
        floorplan={"method": "def", "def_path": "/tmp/f.def"},
        io_spec={"layer_h": "M4", "layer_v": "M5"},
        macros=[],
        power=None,
        clock_port="clk" if constrained else None,
        clock_period_ns=clock_period_ns,
        max_transition_ns=None,
        max_capacitance_pf=None,
        max_fanout=None,
        input_delay_ns=None,
        output_delay_ns=None,
        cell_library=name,
        seed=1,
        output_dir="/tmp",
        route_critical_nets_percentage=0,
        max_antenna_repair_iterations=0,
        library=library if library is not None else _library(name),
        timing_margins=margins,
    )


def _replay(lines):
    """``([(step, excluded HB cells)], excluded HB cells at the end)``. A
    ``repair_timing`` with neither ``-setup`` nor ``-hold`` does both."""
    excluded = _NONE
    steps = []
    for words in filter(None, (line.split() for line in lines)):
        command = words[0]
        if command in ("set_dont_use", "unset_dont_use"):
            matched = {c for c in _ALL if fnmatchcase(c, words[1].strip("{}"))}
            excluded = (
                excluded | matched if command == "set_dont_use" else excluded - matched
            )
        elif command == "repair_timing":
            setup, hold = "-setup" in words, "-hold" in words
            both = not setup and not hold
            steps += [("setup", excluded)] if setup or both else []
            steps += [("hold", excluded)] if hold or both else []
        elif command in ("global_placement", "repair_design", "clock_tree_synthesis"):
            steps.append((command, excluded))
    return steps, excluded


def _expected(stage, hold_state):
    general = {
        "place": ["global_placement", "repair_design", "setup"],
        "cts": ["clock_tree_synthesis", "setup"],
    }[stage]
    holds = {"place": 1, "cts": 2}[stage]
    return [(step, _ALL) for step in general] + [("hold", hold_state)] * holds


@pytest.mark.parametrize("name", _NAMES)
def test_library_default_names_the_hold_buffers(name):
    assert pnr._dont_use_lines(name) == [_DEFAULT_LINE]


@pytest.mark.parametrize(
    "margins", [None, TimingRepairMargins(setup_ns=0.5, hold_ns=0.1)]
)
@pytest.mark.parametrize("stage", ["place", "cts"])
@pytest.mark.parametrize("name", _NAMES)
def test_hold_buffers_are_allowed_only_during_hold_repair(name, stage, margins):
    lines = _lines(name, stage, margins=margins)
    steps, at_end = _replay(lines)
    assert steps == _expected(stage, _NONE)
    # Excluded again afterwards, for whatever a later step in the session does.
    assert at_end == _ALL
    flags = "" if margins is None else " -setup_margin 0.5 -hold_margin 0.1"
    expected = ["repair_timing -setup", "repair_timing -hold"]
    if stage == "cts":
        expected.append("repair_timing -hold")
    assert [line for line in lines if line.startswith("repair_timing")] == [
        line + flags for line in expected
    ]


@pytest.mark.parametrize(
    ("pattern", "kept"),
    [
        (_PATTERN, _ALL),
        ("HB*", _ALL),
        ("HB1xp67_ASAP7_75t_R", _HB1),
        ("AND*", _NONE),
    ],
)
@pytest.mark.parametrize("stage", ["place", "cts"])
@pytest.mark.parametrize("name", _NAMES)
def test_caller_exclusion_stays_in_force_during_hold_repair(name, stage, pattern, kept):
    library = _library(name, dont_use=[pattern])
    steps, at_end = _replay(_lines(name, stage, library=library))
    assert {state for step, state in steps if step == "hold"} == {kept}
    assert {state for step, state in steps if step != "hold"} == {_ALL}
    assert at_end == _ALL


@pytest.mark.parametrize(
    "cell_library",
    ["sky130_fd_sc_hd", "gf180mcu_fd_sc_mcu9t5v0", "sg13g2_stdcell"],
)
@pytest.mark.parametrize("stage", ["place", "cts", "route"])
def test_other_libraries_emit_caller_patterns_as_written(cell_library, stage):
    patterns = ["sky130_fd_sc_hd__inv_[12]", "sky130*__inv_*?", "INV**"]
    library = _validate_library({"dont_use": patterns})
    lines = _stage_lines(cell_library, stage, library=library)
    emitted = [line for line in lines if line.startswith("set_dont_use ")]
    assert emitted[-3:] == [f"set_dont_use {{{p}}}" for p in patterns]
    assert not [line for line in lines if "get_lib_cells -regexp" in line]


def test_asap7_character_classes_do_not_depend_on_the_python_version():
    """``fnmatch.translate`` emits named groups for this pattern on 3.10,
    which Tcl cannot compile."""
    name = "asap7sc7p5t_rvt"
    library = _library(name, dont_use=["*HB[1-2]*xp*_ASAP7*"])
    assert pnr._dont_use_lines(name, library)[-1] == (
        r"set_dont_use [get_lib_cells -regexp "
        r"{\A(?:.*HB[12].*xp.*_ASAP7.*)\Z}]"
    )


@pytest.mark.parametrize(
    "pattern",
    [
        "*HB[1-2]*xp*_ASAP7*",
        "HB[!234]*",
        "HB?xp67_*",
        "HB**",
        "*[.!-]?",
        "x[*?]",
        "x[[]",
        "x[]a]",
        "x[!]a]",
        "x[!!]",
        "x[-a]",
        "x[a-]",
        "x[0-z]",
        "x[z-a]",
        "x[!z-a]",
        "x[",
        "x[]",
        "x[!]",
    ],
)
def test_asap7_tcl_regex_matches_what_validation_matches(pattern):
    tcl = pytest.importorskip("tkinter").Tcl()
    names = (
        *sorted(_ALL),
        "BUFx2_ASAP7_75t_R",
        *("xa", "xz", "x0", "x:", "x-", "x.", "x!", "x*", "x?"),
        *("x[", "x]", "x[]", "x[!]", "x{", "x}", "x\\", "x$"),
    )
    tcl.setvar("names", names)
    tcl.eval(
        "proc get_lib_cells {flag re} "
        "{global names; lsearch -all -inline -regexp $names $re}"
    )
    name = "asap7sc7p5t_rvt"
    line = pnr._dont_use_lines(name, _library(name, dont_use=[pattern]))[-1]
    argument = line.removeprefix("set_dont_use ")
    selected = tcl.splitlist(tcl.eval(f"set selected {argument}"))
    assert list(selected) == [cell for cell in names if fnmatchcase(cell, pattern)]


@pytest.mark.live_openroad
@pytest.mark.skipif(
    not shutil.which("openroad") or os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1",
    reason="requires OpenROAD",
)
@pytest.mark.parametrize("stage", ["place", "cts"])
@pytest.mark.parametrize(
    ("pattern", "kept"),
    [
        ("HB[1234]*", _ALL),
        ("*HB[1-2]*xp*_ASAP7*", frozenset(sorted(_ALL)[:2])),
        ("HB[!234]*", _HB1),
    ],
)
def test_openroad_applies_caller_character_classes_at_each_hold(
    tmp_path, stage, pattern, kept
):
    # A linked design with physical masters also lets OpenROAD load a Liberty
    # that KLT cannot decode. The engine must still enforce the exclusions.
    macro = _LEF[_LEF.index("MACRO INV") : _LEF.index("END LIBRARY")]
    cells_lef = "".join(macro.replace("INV", cell) for cell in sorted(_ALL))
    (tmp_path / "cells.lef").write_text(
        _LEF.replace("END LIBRARY", cells_lef + "END LIBRARY")
    )
    header, cell_body = _LIBERTY.removesuffix("}").split("  cell (INV)", 1)
    cells_lib = "".join(
        f"  cell ({cell}){cell_body}" for cell in ["INV", *sorted(_ALL)]
    )
    (tmp_path / "cells.lib").write_text(
        header + "  /* 90° */\n" + cells_lib + "}", encoding="latin-1"
    )
    (tmp_path / "top.v").write_text(
        "module top(input a, output y); INV u(.A(a), .Y(y)); endmodule\n"
    )
    name = "asap7sc7p5t_rvt"
    lines = _lines(name, stage, library=_library(name, dont_use=[pattern]))
    # Ask OpenROAD about the exclusion state at each generated repair call
    # and once more after the last default is restored.
    commands = [
        "report_dont_use" if line.startswith("repair_timing") else line
        for line in lines
        if line.startswith(("set_dont_use", "unset_dont_use", "repair_timing"))
    ]
    log = _openroad(tmp_path, "top.v", "\n".join([*commands, "report_dont_use"]))
    states = [
        frozenset(section.split()) - {"none"}
        for section in re.findall(r"Don't Use Cells:\n((?:  [^\n]+\n)+)", log)
    ]
    assert states == [_ALL, *([kept] * (2 if stage == "cts" else 1)), _ALL], log


@pytest.mark.parametrize("stage", ["place", "cts"])
@pytest.mark.parametrize("name", _NAMES)
def test_unconstrained_stages_repair_no_timing(name, stage):
    lines = _lines(name, stage, clock_period_ns=None)
    assert not [line for line in lines if line.startswith("repair_timing")]
    assert not [line for line in lines if line.startswith("unset_dont_use")]
    steps, at_end = _replay(lines)
    assert all(state == _ALL for _step, state in steps) and at_end == _ALL


@pytest.mark.parametrize("name", _NAMES)
def test_route_stage_runs_no_resizer_step_with_hold_buffers_excluded(name):
    assert _replay(_lines(name, "route")) == ([], _ALL)


@pytest.mark.parametrize(
    "cell_library",
    ["sky130_fd_sc_hd", "gf180mcu_fd_sc_mcu9t5v0", "sg13g2_stdcell"],
)
def test_other_libraries_keep_the_bare_repair_calls(cell_library):
    for stage, expected in (
        ("place", ["repair_design", "repair_timing"]),
        ("cts", ["repair_timing", "repair_timing -hold"]),
    ):
        lines = _stage_lines(cell_library, stage)
        assert [
            line for line in lines if line.startswith(("repair_", "unset_dont_use"))
        ] == expected


@pytest.mark.parametrize("name", _NAMES)
def test_eco_sessions_exclude_hold_buffers_and_repair_nothing(
    tmp_path, monkeypatch, name
):
    """``--eco`` applies only the caller's listed edits, so the default never
    needs lifting there."""
    from klayout_tools.place_and_route_eco_request import (
        build_session,
        resolve_fields,
        resolve_liberty,
    )
    from test_place_and_route import _setup_success_env

    request = json.loads(
        Path(_setup_success_env(tmp_path, monkeypatch, hdl_toplevel="top")).read_text()
    )
    root = str(tmp_path / "install")
    fields = resolve_fields(request, str(tmp_path), pdk_variant=None, pdk_root=root)
    liberty, corner, pdk = resolve_liberty(fields, pdk_variant=None, pdk_root=root)
    session = build_session(
        _parse(tmp_path),
        dataclasses.replace(fields, cell_library=name, library=_library(name)),
        liberty_path=liberty,
        corner=corner,
        pdk_info=pdk,
        tech_lef="tech.lef",
        cell_lef="cell.lef",
        output_dir=str(tmp_path / "artifacts"),
    )
    for lines in (repair_script_lines(session), after_script_lines(session)):
        assert _replay(lines) == ([], _ALL)


@pytest.mark.parametrize("name", _NAMES)
def test_tap_gap_still_counts_an_over_wide_hold_buffer(tmp_path, name):
    """Hold repair can still insert one, so the default does not hide it."""
    tech_lef = tmp_path / "t.lef"
    tech_lef.write_text(
        "VERSION 5.7 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\nEND LIBRARY\n"
    )
    cell_lef = tmp_path / "c.lef"
    cell_lef.write_text(
        "VERSION 5.7 ;\n"
        "MACRO TAPCELL_ASAP7_75t_R\n  SIZE 0.108 BY 0.27 ;\n"
        "END TAPCELL_ASAP7_75t_R\n"
        "MACRO HB4xp67_ASAP7_75t_R\n  SIZE 60 BY 0.27 ;\n"
        "  PIN A\n    DIRECTION INPUT ;\n  END A\n"
        "END HB4xp67_ASAP7_75t_R\nEND LIBRARY\n"
    )

    def risk(library, **netlist):
        power = pnr._validate_power({"preset": "asap7sc7p5t"}, name, library)
        lefs = str(cell_lef), str(tech_lef)
        return tap_gap_risk(name, library, power, *lefs, **netlist)

    assert [master for master, _width in risk(_library(name)).masters] == [
        "HB4xp67_ASAP7_75t_R"
    ]
    assert risk(_library(name, dont_use=["HB*"])) is None

    # An existing instance counts whether or not the master is still selectable.
    netlist = tmp_path / "top.v"
    netlist.write_text(
        "module top (a);\n  input a;\n  HB4xp67_ASAP7_75t_R u0 (.A(a));\nendmodule\n"
    )
    existing = {"netlist_path": str(netlist), "hdl_toplevel": "top"}
    instantiated = (("HB4xp67_ASAP7_75t_R", 60.0, 1),)
    default = risk(_library(name), **existing)
    assert [master for master, _width in default.masters] == ["HB4xp67_ASAP7_75t_R"]
    assert default.instantiated_masters == instantiated
    excluded = risk(_library(name, dont_use=["HB*"]), **existing)
    assert excluded.masters == ()
    assert excluded.instantiated_masters == instantiated


@pytest.mark.parametrize("name", _NAMES)
def test_explicit_hold_buffer_as_clock_buffer_overrides_the_default(tmp_path, name):
    """CTS builds the tree from the master it is given, excluded or not."""
    buffer = "HB4xp67_ASAP7_75t_R"
    library = _library(name, cts_buffer=buffer)
    lines = _lines(name, "cts", library=library)
    [cts] = [line for line in lines if line.startswith("clock_tree_synthesis ")]
    assert f"-root_buf {buffer} -buf_list {buffer} " in cts
    # The default is still in force where CTS runs.
    assert _replay(lines[: lines.index(cts) + 1])[1] == _ALL

    liberty = tmp_path / "cells.lib"
    liberty.write_text(
        'library (test) {\n  cell ("BUFx2_ASAP7_75t_R") { }\n'
        f'  cell ("{buffer}") {{ }}\n}}\n'
    )

    def fields(**extra):
        return cell_exclusion_fields(
            name,
            {**library, **extra},
            str(liberty),
            error_cls=pnr.PlaceAndRouteError,
        )

    assert fields() == {}
    block = fields(dont_use=["BUFx2_*"])["cell_exclusions"]
    assert block["effective"] == [_PATTERN, "BUFx2_*"]
    # The caller's own list, unlike the default, may not cover the buffer.
    with pytest.raises(pnr.PlaceAndRouteError, match="excludes the active CTS buffer"):
        fields(dont_use=["HB*"])


@pytest.mark.parametrize(
    ("requested", "effective", "lifted"),
    [
        (["BUFx2_*"], [_PATTERN, "BUFx2_*"], [_PATTERN]),
        ([_PATTERN], [_PATTERN], []),
        # A broader pattern leaves the lift with no cell to allow.
        (["HB*"], [_PATTERN, "HB*"], []),
        (["HB[1234]*"], [_PATTERN, "HB[1234]*"], []),
        (["HB[12]*"], [_PATTERN, "HB[12]*"], [_PATTERN]),
    ],
)
@pytest.mark.parametrize("name", _NAMES)
def test_cell_exclusions_reports_what_hold_repair_lifts(
    tmp_path, name, requested, effective, lifted
):
    liberty = tmp_path / "cells.lib"
    liberty.write_text(
        'library (test) {\n  cell ("BUFx2_ASAP7_75t_R") { }\n'
        '  cell ("HB1xp67_ASAP7_75t_R") { }\n'
        '  cell ("HB3xp67_ASAP7_75t_R") { }\n}\n'
    )
    fields = cell_exclusion_fields(
        name,
        {"dont_use": requested},
        str(liberty),
        error_cls=pnr.PlaceAndRouteError,
    )
    assert fields["cell_exclusions"] == {
        "requested": requested,
        "library_defaults": [_PATTERN],
        "effective": effective,
        "validated": True,
        "lifted_for_hold_repair": lifted,
    }


@pytest.mark.parametrize(
    ("requested", "lifted"),
    [
        (_PATTERN, []),
        ("HB*", []),
        ("H*", []),
        # Every name the default matches also matches these.
        ("HB*xp*", []),
        ("*ASAP7*", []),
        ("HB1*", None),
        ("HB*xp*_ASAP7", None),
        # Not taken as proof, though the first of these two does cover it.
        ("HB?*", None),
        ("HB[1234]*", None),
    ],
)
def test_cell_exclusions_with_unreadable_liberty_cell_list(tmp_path, requested, lifted):
    liberty = tmp_path / "cells.lib"
    liberty.write_bytes(
        b"library (test) { /* 90\xb0 */ cell (HB1xp67_ASAP7_75t_R) {} }"
    )
    block = cell_exclusion_fields(
        "asap7sc7p5t_rvt",
        {"dont_use": [requested]},
        str(liberty),
        error_cls=pnr.PlaceAndRouteError,
    )["cell_exclusions"]
    assert block["validated"] is None
    assert block["lifted_for_hold_repair"] == lifted


def test_cell_exclusions_lift_ignores_the_libertys_own_dont_use(tmp_path):
    """The field compares klt's pattern lists with cell names; it does not
    promise that the resizer can use a cell."""
    liberty = tmp_path / "cells.lib"
    liberty.write_text(
        'library (test) {\n  cell ("BUFx2_ASAP7_75t_R") { }\n'
        '  cell ("HB1xp67_ASAP7_75t_R") { dont_use : true; }\n}\n'
    )
    block = cell_exclusion_fields(
        "asap7sc7p5t_rvt",
        {"dont_use": ["BUFx2_*"]},
        str(liberty),
        error_cls=pnr.PlaceAndRouteError,
    )["cell_exclusions"]
    assert block["validated"] is True
    assert block["lifted_for_hold_repair"] == [_PATTERN]
