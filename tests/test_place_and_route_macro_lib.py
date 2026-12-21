"""The macro-Liberty pre-flight of `klt place-and-route`: a `macros[].lib`
output arc that states a delay table and no matching transition table is a
request error naming the file, cell, pin, related pin and missing table(s),
raised before any OpenROAD stage starts (issue #10204).

Such an arc reads without complaint and floorplan passes; the `place` stage
then ends in OpenROAD exit 139 (timing-driven placement asks the arc for a
drive resistance), whose only hint is `sta::GateTableModel::driveResistance`
in a stack trace.

Two tiers:

- **Direct tests** on `check_output_transition_tables`: which arcs are
  refused, what the error names, and what is left alone (complete arcs,
  input-pin arcs, files the shared reader cannot parse, repeated paths).
- **Stubbed-engine runs** through `run_place_and_route` and the CLI: the
  refusal arrives before any stage script reaches the engine, at every
  `target_stage`, for the run's corner and for every swept corner; a
  complete arc runs as before.

The engine is stubbed exactly as in `tests/test_place_and_route.py`.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from klayout_tools import place_and_route_macro_lib as macro_lib
from klayout_tools.cli import main
from klayout_tools.liberty_cells import TIMING_FIELDS
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import (
    _make_pdk_install,
    _script_lines,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write_macro_lef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TT, _SS = "tt_025C_1v80", "ss_100C_1v60"
_ALL = ("cell_rise", "cell_fall", "rise_transition", "fall_transition")


def _table(kind: str) -> str:
    return (
        f"        {kind}() {{\n"
        '          index_1("0.01, 0.10");\n'
        '          index_2("0.01, 0.10");\n'
        '          values("0.01, 0.02", "0.03, 0.04");\n'
        "        }\n"
    )


def _timing(tables, *, related: str = "A", timing_type: str = "combinational") -> str:
    return (
        "      timing () {\n"
        f'        related_pin : "{related}";\n'
        f"        timing_type : {timing_type};\n"
        + "".join(_table(kind) for kind in tables)
        + "      }\n"
    )


def _pin(name: str, direction: str, *groups: str) -> str:
    return (
        f"    pin ({name}) {{\n      direction : {direction};\n"
        + "".join(groups)
        + "    }\n"
    )


def _lib(path: Path, *pins: str, cell: str = "analog_block") -> Path:
    path.write_text(
        f"library ({cell}) {{\n"
        "  delay_model : table_lookup;\n"
        '  time_unit : "1ns";\n'
        f"  cell ({cell}) {{\n"
        "    area : 25.0;\n" + "".join(pins) + "  }\n"
        "}\n",
        encoding="utf-8",
    )
    return path


def _one_arc_lib(path: Path, tables, cell: str = "analog_block") -> Path:
    """A macro with one input `A` and one output `Z` whose `A -> Z` arc
    states exactly ``tables``."""
    return _lib(
        path,
        _pin("A", "input"),
        _pin("Z", "output", _timing(tables)),
        cell=cell,
    )


def _check(*paths) -> None:
    macro_lib.check_output_transition_tables([str(path) for path in paths])


# -- direct: which arcs are refused ----------------------------------------- #


def test_delay_only_output_arc_is_refused_naming_file_cell_pin_and_related_pin(
    tmp_path,
):
    """The reported shape: `cell_rise`/`cell_fall` and no transition tables
    is the one arc the pre-flight refuses, named by every coordinate a
    caller needs to find it."""
    lib = _one_arc_lib(tmp_path / "analog_tt.lib", ("cell_rise", "cell_fall"))

    with pytest.raises(PlaceAndRouteError) as caught:
        _check(lib)

    message = str(caught.value)
    assert str(lib) in message
    assert "cell 'analog_block'" in message
    assert "output pin 'Z'" in message
    assert "arc 'A -> Z'" in message
    assert "cell_rise, cell_fall stated; rise_transition, fall_transition missing" in (
        message
    )
    assert "docs/cli/place-and-route.md" in message


def test_fall_transition_alone_missing_names_only_that_table(tmp_path):
    """Rise present, fall transition missing: the error names the one table
    the arc lacks, and only it."""
    lib = _one_arc_lib(
        tmp_path / "analog.lib", ("cell_rise", "cell_fall", "rise_transition")
    )

    with pytest.raises(PlaceAndRouteError) as caught:
        _check(lib)

    line = str(caught.value).splitlines()[1]
    assert "cell_rise, cell_fall stated; fall_transition missing" in line
    assert "rise_transition missing" not in line


@pytest.mark.parametrize(
    "tables",
    [
        _ALL,
        ("cell_rise", "rise_transition"),
        ("cell_fall", "fall_transition"),
        ("cell_fall", "fall_transition", "cell_rise", "rise_transition"),
        ("rise_transition", "fall_transition"),
        (),
    ],
)
def test_arc_whose_every_delay_table_has_its_transition_passes(tmp_path, tables):
    """All four tables, a rise-only or fall-only arc, an arc with transitions
    and no delay at all, and no table: nothing to refuse."""
    _check(_one_arc_lib(tmp_path / "analog.lib", tables))


def test_every_delay_only_arc_is_listed_once_in_file_order(tmp_path):
    """Across cells, pins and files: one line per offending arc, and nothing
    for the complete arcs and the input pin between them."""
    first = _lib(
        tmp_path / "a.lib",
        _pin("A", "input"),
        _pin("Z", "output", _timing(("cell_rise", "cell_fall"))),
        cell="a_top",
    )
    second = _lib(
        tmp_path / "b.lib",
        _pin("Z", "output", _timing(_ALL), _timing(("cell_fall",), related="B")),
        _pin("Q[1]", "output", _timing(("cell_rise", "cell_fall"), related="CLK")),
        _pin("D", "input", _timing(("cell_rise", "cell_fall"))),
        cell="b_top",
    )

    with pytest.raises(PlaceAndRouteError) as caught:
        _check(first, second)

    lines = str(caught.value).splitlines()[1:-1]
    assert [line.strip() for line in lines] == [
        f"'{first}' cell 'a_top' output pin 'Z', arc 'A -> Z': cell_rise, "
        "cell_fall stated; rise_transition, fall_transition missing",
        f"'{second}' cell 'b_top' output pin 'Z', arc 'B -> Z': cell_fall "
        "stated; fall_transition missing",
        f"'{second}' cell 'b_top' output pin 'Q[1]', arc 'CLK -> Q[1]': "
        "cell_rise, cell_fall stated; rise_transition, fall_transition missing",
    ]


def test_input_pin_timing_groups_are_ignored(tmp_path):
    """Setup/hold/recovery checks live on input pins and carry constraint
    tables, never transition tables; neither they nor a delay table stated
    on an input pin is refused."""
    lib = _lib(
        tmp_path / "analog.lib",
        _pin(
            "D",
            "input",
            _timing(
                ("rise_constraint", "fall_constraint"),
                related="CLK",
                timing_type="setup_rising",
            ),
            _timing(
                ("cell_rise", "cell_fall"), related="CLK", timing_type="hold_rising"
            ),
        ),
        _pin("Z", "output", _timing(_ALL)),
    )

    _check(lib)


def test_output_timing_group_without_a_delay_table_is_ignored(tmp_path):
    """An output-pin `timing()` group that states no delay table (a
    `timing_sense`-only group, or one carrying constraints alone) is not an
    arc the resizer asks a drive resistance of."""
    lib = _lib(
        tmp_path / "analog.lib",
        _pin(
            "Z",
            "output",
            "      timing () {\n        timing_sense : negative_unate;\n      }\n",
        ),
    )

    _check(lib)


def test_scalar_tables_count_as_stated(tmp_path):
    """Liberty lets a timing attribute be a scalar rather than a table; the
    pairing rule reads either form."""
    good = _lib(
        tmp_path / "good.lib",
        _pin(
            "Z",
            "output",
            "      timing () {\n"
            '        related_pin : "A";\n'
            "        cell_rise : 0.5;\n"
            "        cell_fall : 0.6;\n"
            "        rise_transition : 0.2;\n"
            "        fall_transition : 0.3;\n"
            "      }\n",
        ),
    )
    bad = _lib(
        tmp_path / "bad.lib",
        _pin(
            "Z",
            "output",
            "      timing () {\n"
            '        related_pin : "A";\n'
            "        cell_rise : 0.5;\n"
            "        cell_fall : 0.6;\n"
            "        rise_transition : 0.2;\n"
            "      }\n",
        ),
    )

    _check(good)
    with pytest.raises(PlaceAndRouteError, match="fall_transition missing"):
        _check(bad)


def test_no_paths_passes():
    """A request with no `macros`, or none declaring a `lib`, resolves no
    file: nothing to read, nothing to refuse."""
    macro_lib.check_output_transition_tables([])


@pytest.mark.parametrize(
    "text",
    [
        "/* generated by a vendor tool */\n",
        "library (analog_block) {\n  cell (analog_block) {\n    pin (Z) {\n"
        '      direction : output;\n      timing () {\n        related_pin : "A";\n'
        '        cell_rise() { values("0.1"); }\n',
    ],
)
def test_a_lib_the_shared_reader_cannot_parse_is_left_to_the_engine(tmp_path, text):
    """No `library()` group, or an unclosed one: the reader raises, and the
    pre-flight stays silent so the engine reports the file exactly as it did
    before this check existed."""
    lib = tmp_path / "broken.lib"
    lib.write_text(text, encoding="utf-8")

    _check(lib)


def test_a_nameless_cell_or_pin_group_is_skipped(tmp_path):
    """A ``cell () {`` or ``pin () {`` with no name cannot be named in an
    error; the engine rejects the file itself, and the pre-flight reads past
    it without failing."""
    lib = tmp_path / "anon.lib"
    lib.write_text(
        "library (x) {\n"
        "  cell () {\n"
        '    pin (Z) { direction : output; timing () { related_pin : "A"; '
        'cell_rise() { values("0.1"); } } }\n'
        "  }\n"
        "  cell (named) {\n"
        '    pin () { direction : output; timing () { related_pin : "A"; '
        'cell_fall() { values("0.1"); } } }\n'
        "  }\n"
        "}\n",
        encoding="utf-8",
    )

    _check(lib)


def test_each_distinct_path_is_read_once_in_order(tmp_path, monkeypatch):
    """The run's corner and every swept corner resolve the same macro list,
    so one file can arrive several times: it is parsed once."""
    parsed: list[str] = []
    inner = macro_lib.parse_liberty

    def recording(path: str):
        parsed.append(os.path.basename(path))
        return inner(path)

    monkeypatch.setattr(macro_lib, "parse_liberty", recording)
    tt = _one_arc_lib(tmp_path / "tt.lib", _ALL)
    ss = _one_arc_lib(tmp_path / "ss.lib", _ALL)

    _check(tt, ss, tt, ss, tt)

    assert parsed == ["tt.lib", "ss.lib"]


def test_transition_pairing_is_the_rise_fall_pairing_of_timing_fields():
    """The module states its own copy of the pairing (it does not import the
    characterize group's table list); this keeps the two in step: the delay
    tables and the transition tables they need are, between them, exactly the
    four names `klt characterize --compare-to` reads."""
    delays = set(macro_lib._TRANSITION_FOR)
    transitions = set(macro_lib._TRANSITION_FOR.values())
    assert delays.isdisjoint(transitions)
    assert delays | transitions == set(TIMING_FIELDS)
    assert all(
        transition == f"{delay.removeprefix('cell_')}_transition"
        for delay, transition in macro_lib._TRANSITION_FOR.items()
    )


# -- stubbed-engine runs ---------------------------------------------------- #


def _output_dir(request_path: str) -> Path:
    return Path(os.path.dirname(request_path)) / ".klt" / "place-and-route"


def _request_macro(cell: str, lib: dict | None, *, y: float = 20.0) -> dict:
    return {
        "instance": f"u_{cell}",
        "lef": f"{cell}.lef",
        "x_um": 10.0,
        "y_um": y,
        "lib": lib,
    }


def _record_launched_scripts(monkeypatch) -> list[str]:
    """Wrap the stubbed engine so every script it is asked to run is kept."""
    inner = subprocess.run
    launched: list[str] = []

    def recording(cmd, **kwargs):
        launched.append(os.path.basename(cmd[-1]))
        return inner(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    return launched


@pytest.mark.parametrize("target_stage", ["floorplan", "place", "route"])
def test_stubbed_delay_only_macro_lib_fails_before_any_stage_launches(
    tmp_path, monkeypatch, target_stage
):
    """The reported shape, end to end: one macro whose liberty has the two
    delay tables, `target_stage: place`. The run stops at the named request
    error -- whatever the target stage -- and no stage script is written or
    handed to the engine."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    lib = _one_arc_lib(tmp_path / "analog_tt.lib", ("cell_rise", "cell_fall"))
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage=target_stage,
        macros=[_request_macro("analog_block", {_TT: "analog_tt.lib"})],
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    launched = _record_launched_scripts(monkeypatch)

    with pytest.raises(PlaceAndRouteError) as caught:
        run_place_and_route(request_path)

    message = str(caught.value)
    assert str(lib) in message
    assert "cell 'analog_block' output pin 'Z', arc 'A -> Z'" in message
    assert "rise_transition, fall_transition missing" in message
    assert [name for name in launched if name.endswith(".tcl")] == []
    assert not list(_output_dir(request_path).glob("*.tcl"))


def test_stubbed_complete_macro_lib_runs_as_before(tmp_path, monkeypatch):
    """The A/B control: the same request with the two transition tables
    added reaches its target stage and reads the macro liberty as before."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    lib = _one_arc_lib(tmp_path / "analog_tt.lib", _ALL)
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[_request_macro("analog_block", {_TT: "analog_tt.lib"})],
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert f"read_liberty {lib}" in _script_lines(
        str(_output_dir(request_path) / "pnr_gcd_floorplan.tcl")
    )


def test_stubbed_swept_corner_lib_is_checked_in_its_own_corner_file(
    tmp_path, monkeypatch
):
    """A `lib` keyed per corner: the run's corner is complete and only the
    swept corner's file is delay-only. That file -- and so that corner --
    is the one named."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _one_arc_lib(tmp_path / "analog_tt.lib", _ALL)
    bad = _one_arc_lib(tmp_path / "analog_ss.lib", ("cell_rise", "cell_fall"))
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            _request_macro("analog_block", {_TT: "analog_tt.lib", _SS: "analog_ss.lib"})
        ],
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    with pytest.raises(PlaceAndRouteError) as caught:
        run_place_and_route(request_path)

    message = str(caught.value)
    assert str(bad) in message
    assert "analog_tt.lib" not in message
    assert not list(_output_dir(request_path).glob("*.tcl"))


def test_stubbed_default_keyed_lib_is_parsed_once_across_every_corner(
    tmp_path, monkeypatch
):
    """The run's corner and both swept corners all resolve the one
    `default` entry, and the combined sweep reads it too: parsed once, and
    the complete arc passes everywhere."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _one_arc_lib(tmp_path / "analog_any.lib", _ALL)
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[_request_macro("analog_block", {"default": "analog_any.lib"})],
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    parsed: list[str] = []
    inner = macro_lib.parse_liberty
    monkeypatch.setattr(
        macro_lib,
        "parse_liberty",
        lambda path: (parsed.append(os.path.basename(path)), inner(path))[1],
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert parsed == ["analog_any.lib"]


def test_cli_exits_one_with_the_error_envelope(tmp_path, monkeypatch, capsys):
    """Through the CLI: the refusal is the verb's documented request error
    (exit 1, the error envelope on stderr, nothing on stdout)."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _one_arc_lib(tmp_path / "analog_tt.lib", ("cell_rise", "cell_fall"))
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[_request_macro("analog_block", {_TT: "analog_tt.lib"})],
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    assert main(["place-and-route", request_path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == "place-and-route"
    assert (
        "cell 'analog_block' output pin 'Z', arc 'A -> Z'"
        in (envelope["error"]["message"])
    )
    assert captured.out == ""
