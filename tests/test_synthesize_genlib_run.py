"""`run_synthesize` on the `synthesis.abc_genlib` path (issue #11667).

The request plumbing (`resolve_mapping`, the `synthesis` report block and
its `--check` identity), the generated `.ys` line, the Liberty path's
improved failure message, the text report's one line, and `run_synthesize`
itself -- against a stubbed Yosys first, then live Yosys on a fabricated
install whose liberty is a real (tiny) one: the two-class refusal ABC names,
the three-class crash it does not, and the genlib mapping both get with the
option. The genlib's own generation and staging are
`test_synthesize_genlib.py`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import synthesize, synthesize_abc
from klayout_tools._yosys_error_messages import (
    abc_library_hint_if_applicable,
    synthesis_error_message,
)
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from klayout_tools.synthesize_script import _abc_pass_command, _write_script_lines
from test_synthesize import _abs_path, _stub_yosys_success, _write_request
from test_synthesize_genlib import (
    _BUF,
    _CORNER,
    _INV,
    _LIBRARY,
    _NAND2,
    _NOR2,
    _RTL,
    _XOR2,
    _liberty,
)
from test_synthesize_genlib import (
    tmp_path as tmp_path,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# --------------------------------------------------------------------------- #
# Request / report plumbing
# --------------------------------------------------------------------------- #


def test_resolve_mapping_accepts_abc_genlib_and_rejects_bad_combinations(tmp_path):
    request = tmp_path / "request.json"
    mapping = synthesize_abc.resolve_mapping(
        {"synthesis": {"abc_genlib": True, "abc_fast": True}},
        str(request),
        SynthesizeError,
    )
    assert (mapping.genlib, mapping.fast) == (True, True)
    assert synthesize_abc.DEFAULT_MAPPING.genlib is False
    assert synthesize_abc.resolve_mapping(
        {"synthesis": {}}, str(request), SynthesizeError
    ).report() == {"abc_fast": False, "abc_script": None, "reduced_passes": []}
    with pytest.raises(SynthesizeError, match="abc_genlib must be a boolean"):
        synthesize_abc.resolve_mapping(
            {"synthesis": {"abc_genlib": "yes"}}, str(request), SynthesizeError
        )
    (tmp_path / "map.abc").write_text("strash;map")
    with pytest.raises(
        SynthesizeError, match="abc_genlib and request.synthesis.abc_script"
    ):
        synthesize_abc.resolve_mapping(
            {"synthesis": {"abc_genlib": True, "abc_script": "map.abc"}},
            str(request),
            SynthesizeError,
        )


def test_mapping_check_treats_the_genlib_path_as_identity():
    staged = synthesize_abc.AbcMapping(False, None, None, genlib=True)
    recorded = {**staged.report(), "abc_genlib": {"cells": ["INV"], "sha256": "x"}}
    plain = synthesize_abc.DEFAULT_MAPPING
    assert (
        synthesize_abc.mapping_check({"synthesis": recorded}, plain)["match"] is False
    )
    assert (
        synthesize_abc.mapping_check({"synthesis": recorded}, staged)["match"] is True
    )
    assert (
        synthesize_abc.mapping_check({"synthesis": plain.report()}, staged)["match"]
        is False
    )


# --------------------------------------------------------------------------- #
# Script rendering and error hints
# --------------------------------------------------------------------------- #


def test_genlib_command_has_the_library_flag_alone():
    assert synthesize_abc.genlib_command("x.genlib", None) == "abc -genlib x.genlib"
    assert (
        synthesize_abc.genlib_command("x.genlib", "native")
        == "abc -fast -genlib x.genlib"
    )
    assert (
        synthesize_abc.genlib_command("x.genlib", "inline")
        == "abc -genlib x.genlib -script +strash;dretime;map"
    )


def test_abc_pass_command_drops_every_liberty_only_argument_on_the_genlib_path():
    common = dict(
        liberty_text="$PDK_ROOT/x.lib",
        abc_fast=None,
        abc_script_path=None,
        stats_capture=None,
        constr_text="top_abc.constr",
        abc_log_text="top_abc.log",
        delay_target_ps=1000,
        dont_use_globs=("lpflow_*",),
        repo_root=None,
    )
    liberty = _abc_pass_command(**common)
    assert liberty == (
        "tee -q -o top_abc.log abc -liberty $PDK_ROOT/x.lib -constr top_abc.constr "
        "-D 1000 -dont_use lpflow_*"
    )
    assert _abc_pass_command(**common, genlib_text="top_abc.genlib") == (
        "abc -genlib top_abc.genlib"
    )


def test_write_script_lines_reads_the_genlib_in_the_script_path_form(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "top_abc.genlib").write_text(
        "GATE INV 1 Y=!(A);\nPIN * UNKNOWN 1 999 1 0 1 0\n"
    )
    lines = dict(
        liberty_text="/pdk/x.lib",
        stats_path=str(out / "top_stats.json"),
        netlist_path=str(out / "top_synth.v"),
        constr_path=None,
        abc_log_path=None,
        abc_script_path=None,
        stats_capture=None,
        delay_target_ps=None,
        dont_use_globs=("lpflow_*",),
        tie_cells=None,
        adder_sources=(),
        adder_techmap_path=None,
        latch_techmap_path=None,
        pre_map_stats_path=None,
        macro_inputs=(),
        sources=["/abs/x.v"],
        hdl_toplevel="top",
        parameters=None,
        defines=None,
        include_dirs=None,
        abc_fast=None,
        pdk_root=None,
    )
    plain_frontend, plain_tail = _write_script_lines(repo_root=None, **lines)
    assert [line for line in plain_tail if line.startswith("abc ")] == [
        "abc -liberty /pdk/x.lib -dont_use lpflow_*"
    ]
    assert [line for line in plain_tail if line.startswith("dfflibmap")] == [
        "dfflibmap -liberty /pdk/x.lib"
    ]
    frontend, tail = _write_script_lines(
        repo_root=str(tmp_path), genlib_path=str(out / "top_abc.genlib"), **lines
    )
    assert "abc -genlib out/top_abc.genlib" in tail
    assert not any("-dont_use" in line for line in tail)
    assert [line for line in tail if line.startswith("dfflibmap")] == [
        "dfflibmap -liberty /pdk/x.lib"
    ]
    assert frontend[0] == "read_liberty -lib /pdk/x.lib"


def test_abc_library_hint_names_the_option_for_a_refusal_a_crash_or_any_abc_error():
    refusal = (
        'ABC: Library "tiny" from "/p/tiny.lib" has 2 cells\n\n'
        "Library with only 2 cell classes cannot be used.\n"
    )
    hint = abc_library_hint_if_applicable(
        refusal, "ERROR: ABC script did not complete successfully"
    )
    assert hint.startswith(
        " -- ABC refused the liberty: Library with only 2 cell classes cannot be used."
    )
    assert "request.synthesis.abc_genlib" in hint
    crash = abc_library_hint_if_applicable("", "ERROR: ABC failed with status 8B")
    assert crash.startswith(" -- ABC crashed while mapping against this liberty")
    assert "request.synthesis.abc_genlib" in crash
    other = abc_library_hint_if_applicable(
        "ABC: Error: Current library is not available.\n",
        "ERROR: ABC script did not complete successfully",
    )
    assert other == " -- ABC's own error: Current library is not available."
    assert (
        abc_library_hint_if_applicable(
            "ERROR: Module `\\x' not found", "ERROR: Module `\\x' not found"
        )
        == ""
    )


def test_synthesis_error_message_carries_the_abc_reason():
    completed = subprocess.CompletedProcess(
        ["yosys", "-s", "x.ys"],
        1,
        stdout='ABC: Library "tiny" has 2 cells\n',
        stderr=(
            "Library with only 2 cell classes cannot be used.\n"
            "ERROR: ABC script did not complete successfully\n"
        ),
    )
    message = synthesis_error_message(completed)
    assert message.startswith(
        "yosys synthesis failed: ERROR: ABC script did not complete successfully"
    )
    assert "Library with only 2 cell classes cannot be used." in message
    assert "request.synthesis.abc_genlib" in message


# --------------------------------------------------------------------------- #
# run_synthesize against a stubbed Yosys
# --------------------------------------------------------------------------- #


def _install(tmp_path, monkeypatch, *cells: str) -> Path:
    """A fabricated `tiny_sc` install whose liberty is a real (tiny) one."""
    _isolate_pdk(monkeypatch, tmp_path)
    lib_dir = tmp_path / "install" / "tinyA" / "libs.ref" / _LIBRARY / "lib"
    lib_dir.mkdir(parents=True)
    (tmp_path / "install" / "tinyA" / "libs.tech").mkdir()
    (lib_dir / f"{_LIBRARY}__{_CORNER}.lib").write_text(_liberty(*cells))
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    (tmp_path / "top.v").write_text(_RTL)
    return lib_dir


_STATS = {
    "num_wires": 4,
    "num_cells": 3,
    "area": 5.0,
    "num_cells_by_type": {"INV": 1, "NAND2": 2},
}


def _request(tmp_path, **extra) -> str:
    request = {
        "engine": "yosys",
        "sources": ["top.v"],
        "hdl_toplevel": "top",
        "pdk": {"cell_library": _LIBRARY, "corner": _CORNER},
    }
    request.update(extra)
    return _write_request(tmp_path / "request.json", request)


def test_stubbed_genlib_run_reports_the_path_and_drops_constraints(
    tmp_path, monkeypatch
):
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    # The library *has* a constraint entry: the genlib path must still skip it
    # without blaming the library, and the `abc_genlib` warning must say so.
    monkeypatch.setitem(synthesize._ABC_CONSTR_INPUTS, _LIBRARY, ("BUF", 5.0))
    _stub_yosys_success(monkeypatch, hdl_toplevel="top", module_stats=_STATS)
    report = run_synthesize(
        _request(
            tmp_path,
            synthesis={"abc_genlib": True},
            constraints={"clock_period_ns": 10.0, "dont_use": ["NAND2"]},
        )
    )
    assert report["status"] == "ok"
    assert report["warnings"]["by_category"]["abc_genlib"] == 1
    # The library has no tie-cell entry, so that half of the capability
    # warning still fires -- but never the `-constr` half it does have.
    capability = next(
        row["text"]
        for row in report["warnings"]["representatives"]
        if row["category"] == "unsupported_cell_library"
    )
    assert "ABC -constr" not in capability
    assert "hilomap" in capability
    assert report["timing"] is None
    assert report["abc_constr"] == {
        "source": None,
        "driving_cell": None,
        "load_ff": None,
    }
    assert report["clock_targets"]["delay_target_ps"] is None
    assert report["clock_targets"]["delay_target_basis"] == "clock_period_ns"
    assert report["cell_exclusions"]["effective"] == ["NAND2"]
    assert report["cell_exclusions"]["applied_via"] == "genlib_omission"
    assert report["cell_exclusions"]["engine_supports_dont_use"] is None
    block = report["synthesis"]["abc_genlib"]
    assert block["cells"] == ["INV"]
    assert block["skipped_cells"] == {"NAND2": "excluded"}
    assert block["constraints_applied"] is False
    assert block["path"]["scope"] == "repo"
    genlib_text = Path(_abs_path(block["path"], tmp_path)).read_text()
    assert "GATE INV 1 Y=!(A);" in genlib_text and "NAND2" not in genlib_text
    script = Path(_abs_path(report["script_path"], tmp_path)).read_text()
    assert f"abc -genlib {block['path']['path']}" in script.splitlines()
    assert (
        "-constr" not in script and " -D " not in script and "-dont_use" not in script
    )
    run_dir = tmp_path / ".klt" / "synthesize" / report["run_id"]
    assert not (run_dir / "top_abc.constr").exists()
    assert not (run_dir / "top_abc.log").exists()
    assert report["synthesis"]["reduced_passes"] == []


def test_stubbed_genlib_run_fails_naming_a_placeholder_gate(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    stats = {**_STATS, "num_cells_by_type": {"INV": 1, "klt_abc_buf": 1}}
    _stub_yosys_success(monkeypatch, hdl_toplevel="top", module_stats=stats)
    with pytest.raises(SynthesizeError) as info:
        run_synthesize(_request(tmp_path, synthesis={"abc_genlib": True}))
    message = str(info.value)
    assert "placeholder gate(s) in the netlist: klt_abc_buf" in message
    assert "not implementable" in message


def test_stubbed_liberty_path_report_is_unchanged(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    _stub_yosys_success(monkeypatch, hdl_toplevel="top", module_stats=_STATS)
    report = run_synthesize(_request(tmp_path))
    assert "synthesis" not in report
    assert "applied_via" not in report["cell_exclusions"]
    assert "abc_genlib" not in report["warnings"]["by_category"]
    assert not list((tmp_path / ".klt").rglob("*.genlib"))
    script = Path(_abs_path(report["script_path"], tmp_path)).read_text()
    assert "abc -liberty" in script and "-genlib" not in script


def test_genlib_with_abc_script_is_a_request_error(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    (tmp_path / "map.abc").write_text("strash;map")
    _stub_yosys_success(monkeypatch, hdl_toplevel="top", module_stats=_STATS)
    with pytest.raises(SynthesizeError, match="mutually exclusive"):
        run_synthesize(
            _request(tmp_path, synthesis={"abc_genlib": True, "abc_script": "map.abc"})
        )


def test_text_output_names_the_genlib_only_on_that_path(tmp_path, monkeypatch, capsys):
    from klayout_tools.cli import synthesize_cmd

    _install(tmp_path, monkeypatch, _INV, _NAND2)
    _stub_yosys_success(monkeypatch, hdl_toplevel="top", module_stats=_STATS)
    synthesize_cmd._print_text(run_synthesize(_request(tmp_path)))
    assert "abc_genlib:" not in capsys.readouterr().out
    report = run_synthesize(_request(tmp_path, synthesis={"abc_genlib": True}))
    synthesize_cmd._print_text(report)
    out = capsys.readouterr().out
    assert (
        f"abc_genlib: {report['synthesis']['abc_genlib']['path']['path']} "
        "(2 liberty cells; ABC constraints not applied)"
    ) in out
    assert "  abc_genlib: 1" in out  # the warnings category line


# --------------------------------------------------------------------------- #
# Live Yosys
# --------------------------------------------------------------------------- #


def _live() -> None:
    if shutil.which("yosys") is None:
        pytest.skip("yosys is not installed")


def test_live_two_class_liberty_maps_through_the_genlib(tmp_path, monkeypatch):
    _live()
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    report = run_synthesize(_request(tmp_path, synthesis={"abc_genlib": True}))
    assert report["instance_counts_by_type"] == {"INV": 1, "NAND2": 2}
    netlist = Path(_abs_path(report["netlist_path"], tmp_path)).read_text()
    assert "INV " in netlist and "NAND2 " in netlist and "klt_abc_" not in netlist
    assert report["synthesis"]["abc_genlib"]["cells"] == ["INV", "NAND2"]
    assert report["timing"] is None
    assert report["warnings"]["by_category"]["abc_genlib"] == 1
    script = Path(_abs_path(report["run_script_path"], tmp_path)).read_text()
    # The runnable sibling keeps run-directory paths repo-relative (it runs
    # from the repo root) and only rehydrates the `$PDK_ROOT` liberty.
    assert f"abc -genlib {report['synthesis']['abc_genlib']['path']['path']}" in script
    assert "stat -liberty" in script  # area/counts still come from the Liberty


def test_live_two_class_liberty_without_the_option_names_the_reason(
    tmp_path, monkeypatch
):
    _live()
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    with pytest.raises(SynthesizeError) as info:
        run_synthesize(_request(tmp_path))
    message = str(info.value)
    assert "Library with only 2 cell classes cannot be used." in message
    assert "request.synthesis.abc_genlib" in message


def test_live_three_class_liberty_crashes_with_a_named_cause_then_maps(
    tmp_path, monkeypatch
):
    _live()
    _install(tmp_path, monkeypatch, _INV, _NAND2, _NOR2)
    with pytest.raises(SynthesizeError) as info:
        run_synthesize(_request(tmp_path))
    message = str(info.value)
    assert "ABC failed with status" in message  # not a bare status
    assert "ABC crashed while mapping against this liberty" in message
    assert "request.synthesis.abc_genlib" in message
    report = run_synthesize(_request(tmp_path, synthesis={"abc_genlib": True}))
    assert set(report["instance_counts_by_type"]) <= {"INV", "NAND2", "NOR2"}
    assert report["synthesis"]["abc_genlib"]["cells"] == ["INV", "NAND2", "NOR2"]


def test_live_dont_use_is_applied_by_leaving_cells_out_of_the_genlib(
    tmp_path, monkeypatch
):
    _live()
    _install(tmp_path, monkeypatch, _INV, _NAND2, _NOR2, _BUF, _XOR2)
    (tmp_path / "top.v").write_text(
        "module top(input a, input b, output y, output z);\n"
        "  assign y = a ^ b;\n  assign z = a & b;\nendmodule\n"
    )
    report = run_synthesize(
        _request(
            tmp_path,
            synthesis={"abc_genlib": True},
            constraints={"dont_use": ["XOR2", "BUF"]},
        )
    )
    assert "XOR2" not in report["instance_counts_by_type"]
    assert "BUF" not in report["instance_counts_by_type"]
    assert set(report["instance_counts_by_type"]) <= {"INV", "NAND2", "NOR2"}
    assert report["cell_exclusions"]["effective"] == ["XOR2", "BUF"]
    assert report["synthesis"]["abc_genlib"]["skipped_cells"] == {
        "BUF": "excluded",
        "XOR2": "excluded",
    }
