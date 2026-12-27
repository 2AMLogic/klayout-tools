"""`klt synthesize`'s opt-in elaborated (pre-mapping) design (issue #11250).

Offline unit tests of `klayout_tools.synthesize_elaborated` and its wiring
into `run_synthesize` with Yosys stubbed: request validation, the script's
pass order, path spelling, the side invocation's working directory, its
failure posture, `--rerun` bookkeeping and text output. The real-Yosys
tests live in `tests/test_synthesize_elaborated_live.py`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from helpers.subprocess_fakes import fake_completed
from klayout_tools import synthesize
from klayout_tools import synthesize_elaborated as se
from klayout_tools._report_verify import strip_keys
from klayout_tools.cli import synthesize_cmd
from klayout_tools.synthesize import (
    SynthesizeError,
    load_request,
    run_synthesize,
)
from test_synthesize import (
    _base_request,
    _make_pdk_install,
    _stub_yosys_success,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ADDER_RTL = """\
module adder #(parameter WIDTH = 8) (
    input  wire [WIDTH-1:0] a,
    input  wire [WIDTH-1:0] b,
    output wire [WIDTH-1:0] sum
);
    assign sum = a + b;
endmodule
"""

_TOP_RTL = """\
`include "defs.vh"
module top #(parameter WIDTH = 8) (
    input  wire [WIDTH-1:0] a,
    input  wire [WIDTH-1:0] b,
    output wire [WIDTH-1:0] sum,
    output wire [WIDTH-1:0] doubled
);
`ifdef EXTRA
    assign doubled = {a[WIDTH-2:0], 1'b0};
`else
    assign doubled = a << 1;
`endif
    adder #(.WIDTH(WIDTH)) u_adder (.a(a), .b(b), .sum(sum));
endmodule
"""

_DOCUMENT = {"creator": "Yosys fake", "modules": {"top": {"cells": {}}}}


def _checkout(root: Path, **request) -> str:
    """A git-marked directory holding the two-module design and a request."""
    (root / ".git").mkdir()
    (root / "rtl").mkdir()
    (root / "rtl" / "defs.vh").write_text("`define DEFS_INCLUDED 1\n")
    (root / "rtl" / "adder.v").write_text(_ADDER_RTL)
    (root / "rtl" / "top.v").write_text(_TOP_RTL)
    return _write_request(
        root / "request.json",
        _base_request(
            sources=["rtl/adder.v", "rtl/top.v"], hdl_toplevel="top", **request
        ),
    )


def _stubbed_env(tmp_path: Path, monkeypatch, **request) -> str:
    isolate_pdk_search_space(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    return _checkout(tmp_path, **request)


def _write_design(script: str, document, cwd: str | None) -> None:
    """What a real Yosys does with the side script: write ``document`` (a
    string verbatim, anything else as JSON) to its ``write_json`` path,
    resolved against the ``cwd`` it ran in."""
    with open(script, encoding="utf-8") as handle:
        target = next(
            line.split()[1] for line in handle if line.startswith("write_json ")
        )
    if not os.path.isabs(target):
        target = os.path.join(cwd or os.getcwd(), target)
    text = document if isinstance(document, str) else json.dumps(document)
    Path(target).write_text(text, encoding="utf-8")


def _stub_elaborated(monkeypatch, document=_DOCUMENT) -> list:
    """Answer the side ``<top>_elaborated[.run].ys`` invocation and record
    every ``(script, cwd)`` Yosys is invoked with. Install after
    ``_stub_yosys_success``; ``document=None`` leaves the file unwritten."""
    scripts: list[tuple[str, str | None]] = []
    inner = synthesize.run_in_group

    def spawn(cmd, **kwargs):
        if cmd[:2] == ["yosys", "-s"]:
            scripts.append((cmd[2], kwargs.get("cwd")))
            if "top_elaborated" in os.path.basename(cmd[2]):
                if document is not None:
                    _write_design(cmd[2], document, kwargs.get("cwd"))
                return fake_completed()
        return inner(cmd, **kwargs)

    monkeypatch.setattr(synthesize, "run_in_group", spawn)
    return scripts


def _lines(path) -> list[str]:
    with open(path, encoding="utf-8") as handle:
        return [line for line in handle.read().splitlines() if not line.startswith("#")]


# ---------------------------------------------------------------------------
# Offline unit tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["yes", 1, 0, None, [], {}])
def test_non_boolean_is_rejected_before_any_engine_work(tmp_path, monkeypatch, value):
    request = _stubbed_env(tmp_path, monkeypatch, outputs={"elaborated_design": value})
    with pytest.raises(SynthesizeError, match="elaborated_design must be a boolean"):
        load_request(request)
    _stub_yosys_success(monkeypatch, hdl_toplevel="top")
    with pytest.raises(SynthesizeError, match="elaborated_design must be a boolean"):
        run_synthesize(request)
    assert not (tmp_path / ".klt").exists()


@pytest.mark.parametrize("outputs", [{}, {"elaborated_design": False}])
def test_absent_or_false_adds_no_invocation_and_no_field(
    tmp_path, monkeypatch, outputs
):
    request = _stubbed_env(tmp_path, monkeypatch)
    _stub_yosys_success(monkeypatch, hdl_toplevel="top")
    baseline = run_synthesize(request)
    data = json.loads(Path(request).read_text())
    data["outputs"] = outputs
    Path(request).write_text(json.dumps(data))
    scripts = _stub_elaborated(monkeypatch)

    report = run_synthesize(request)

    bookkeeping = synthesize.RERUN_BOOKKEEPING_KEYS
    assert strip_keys(report, bookkeeping) == strip_keys(baseline, bookkeeping)
    assert list(report) == list(baseline)
    assert not [key for key in report if key.startswith("elaborated_design_")]
    assert not any(
        "top_elaborated" in os.path.basename(script) for script, _ in scripts
    )
    assert not list((tmp_path / ".klt" / "synthesize").rglob("top_elaborated.*"))


def test_field_writes_design_next_to_netlist_with_path_and_digest(
    tmp_path, monkeypatch
):
    request = _stubbed_env(
        tmp_path,
        monkeypatch,
        outputs={"elaborated_design": True},
        defines={"EXTRA": None},
        parameters={"WIDTH": 8},
    )
    _stub_yosys_success(monkeypatch, hdl_toplevel="top")
    scripts = _stub_elaborated(monkeypatch)

    report = run_synthesize(request)

    run_id = report["run_id"]
    assert report["elaborated_design_path"] == {
        "path": f".klt/synthesize/{run_id}/top_elaborated.json",
        "scope": "repo",
    }
    assert report["elaborated_design_script_path"] == {
        "path": f".klt/synthesize/{run_id}/top_elaborated.ys",
        "scope": "repo",
    }
    run_dir = tmp_path / ".klt" / "synthesize" / run_id
    design = run_dir / "top_elaborated.json"
    assert design.read_bytes() == json.dumps(_DOCUMENT).encode()
    assert (
        report["elaborated_design_sha256"]
        == hashlib.sha256(design.read_bytes()).hexdigest()
    )
    assert (run_dir / "top_synth.v").is_file()  # next to the netlist
    # The commit-safe script repeats the production front end and stops.
    lines = _lines(run_dir / "top_elaborated.ys")
    assert lines[0].startswith("read_liberty -lib $PDK_ROOT/")
    assert lines[1:] == [
        "read_verilog -nowb -D EXTRA rtl/adder.v",
        "read_verilog -nowb -D EXTRA rtl/top.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "chparam -set WIDTH 8 top",
        "hierarchy -check -top top",
        "proc",
        f"write_json .klt/synthesize/{run_id}/top_elaborated.json",
    ]
    # Yosys ran the rehydrated sibling, from the repository root as production does.
    side = [(script, cwd) for script, cwd in scripts if "top_elaborated" in script]
    assert [os.path.basename(script) for script, _ in side] == ["top_elaborated.run.ys"]
    assert side[0][1] == str(tmp_path)
    assert _lines(side[0][0])[0].startswith(f"read_liberty -lib {tmp_path}/install/")


@pytest.mark.parametrize(
    "document, match",
    [
        (None, "did not produce"),
        ({"creator": "x"}, "without modules"),
        ("{", "could not read elaborated design"),
    ],
)
def test_a_design_that_cannot_be_read_fails_the_run(
    tmp_path, monkeypatch, document, match
):
    request = _stubbed_env(tmp_path, monkeypatch, outputs={"elaborated_design": True})
    _stub_yosys_success(monkeypatch, hdl_toplevel="top")
    _stub_elaborated(monkeypatch, document)

    with pytest.raises(SynthesizeError, match=match):
        run_synthesize(request)
    # The production artifacts of the failed run are retained.
    assert list((tmp_path / ".klt" / "synthesize").rglob("top_synth.v"))


def test_side_invocation_engine_error_fails_the_run(tmp_path, monkeypatch):
    request = _stubbed_env(tmp_path, monkeypatch, outputs={"elaborated_design": True})
    _stub_yosys_success(monkeypatch, hdl_toplevel="top")
    inner = synthesize.run_in_group

    def failing(cmd, **kwargs):
        if cmd[:2] == ["yosys", "-s"] and "top_elaborated" in cmd[2]:
            return fake_completed(returncode=1, stderr="ERROR: nope\n")
        return inner(cmd, **kwargs)

    monkeypatch.setattr(synthesize, "run_in_group", failing)
    with pytest.raises(SynthesizeError, match="nope"):
        run_synthesize(request)


def test_script_mirrors_production_front_end_and_stops_before_mapping():
    lines = se.elaborated_script_lines(
        sources=["/repo/rtl/top.sv", "/ext/other.v"],
        hdl_toplevel="top",
        liberty_path="/pdk/cells.lib",
        elaborated_path="/repo/.klt/run/top_elaborated.json",
        macro_inputs=(
            {"cell": "sram", "source": "liberty", "path": "/pdk/sram.lib"},
            {"cell": "rom", "source": "verilog_blackbox", "path": "/repo/rom.v"},
            {"cell": "pll", "source": "lef", "path": "/repo/.klt/run/pll_blackbox.v"},
        ),
        parameters={"WIDTH": 8, "rom.INIT": "init.hex"},
        defines={"B": "2", "A": None},
        include_dirs={"/repo/rtl/top.sv": ("/inc",)},
        repo_root="/repo",
        pdk_root="/pdk",
        cwd="/repo",
    )
    assert lines == [
        "read_liberty -lib $PDK_ROOT/cells.lib",
        "read_verilog -nowb -sv -defer -D A -D B=2 -I/inc rtl/top.sv",
        "read_verilog -nowb -defer -D A -D B=2 /ext/other.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "read_liberty -lib $PDK_ROOT/sram.lib",
        "read_verilog -lib rom.v",
        "read_verilog -lib .klt/run/pll_blackbox.v",
        "chparam -set WIDTH 8 top",
        "select -assert-any $abstract\\rom",
        'chparam -set INIT "init.hex" rom',
        "hierarchy -check -top top",
        "proc",
        "write_json .klt/run/top_elaborated.json",
    ]


def test_script_without_repository_keeps_every_path_absolute():
    lines = se.elaborated_script_lines(
        sources=["/repo/rtl/top.v"],
        hdl_toplevel="top",
        liberty_path="/pdk/cells.lib",
        elaborated_path="/repo/.klt/run/top_elaborated.json",
        pdk_root="/pdk",
    )
    assert lines == [
        "read_liberty -lib $PDK_ROOT/cells.lib",
        "read_verilog -nowb /repo/rtl/top.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "hierarchy -check -top top",
        "proc",
        "write_json /repo/.klt/run/top_elaborated.json",
    ]


def test_script_run_from_the_run_directory_names_generated_inputs_bare():
    lines = se.elaborated_script_lines(
        sources=["/repo/.klt/run/top_sv2v.v", "/ext/other.v"],
        hdl_toplevel="top",
        liberty_path="/pdk/cells.lib",
        elaborated_path="/repo/.klt/run/top_elaborated.json",
        macro_inputs=(
            {"cell": "sram", "source": "lef", "path": "/repo/.klt/run/s_blackbox.v"},
        ),
        repo_root="/repo",
        pdk_root="/pdk",
        cwd="/repo/.klt/run",
    )
    assert lines == [
        "read_liberty -lib $PDK_ROOT/cells.lib",
        "read_verilog -nowb top_sv2v.v",
        "read_verilog -nowb /ext/other.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "read_verilog -lib s_blackbox.v",
        "hierarchy -check -top top",
        "proc",
        "write_json top_elaborated.json",
    ]


@pytest.mark.parametrize("kind", ["sources", "sv2v", "lef-stub"])
def test_side_run_cwd_is_the_run_directory_only_for_generated_inputs(
    tmp_path, monkeypatch, kind
):
    run_dir = tmp_path / ".klt" / "run"
    run_dir.mkdir(parents=True)
    generated = {
        "sv2v": {"converted_source": str(run_dir / "top_sv2v.v")},
        "lef-stub": {
            "macro_inputs": (
                {
                    "cell": "pll",
                    "source": "lef",
                    "path": str(run_dir / "pll_blackbox.v"),
                },
            )
        },
    }
    seen = {}

    def spy(script_path, *, cwd=None, **_):
        seen.update(script=script_path, cwd=cwd)
        Path(script_path).with_suffix(".json").write_text(json.dumps(_DOCUMENT))
        return ""

    monkeypatch.setattr(synthesize, "_run_yosys", spy)
    arguments = dict(
        request={"outputs": {"elaborated_design": True}},
        output_dir=str(run_dir),
        sources=[str(tmp_path / "rtl" / "top.v")],
        converted_source=None,
        hdl_toplevel="top",
        liberty_path=str(tmp_path / "install" / "cells.lib"),
        pdk_root=None,
        parameters=None,
        defines=None,
        macro_inputs=(),
        repo_root=str(tmp_path),
        out_root=str(tmp_path),
    )
    fields = se.capture_elaborated_design(**{**arguments, **generated.get(kind, {})})

    assert seen["cwd"] == (str(run_dir) if kind in generated else str(tmp_path))
    assert Path(seen["script"]) == run_dir / "top_elaborated.ys"
    assert fields["elaborated_design_path"] == {
        "path": ".klt/run/top_elaborated.json",
        "scope": "repo",
    }
    assert re.fullmatch(r"[0-9a-f]{64}", fields["elaborated_design_sha256"])
    assert fields["elaborated_design_script_path"] == {
        "path": ".klt/run/top_elaborated.ys",
        "scope": "repo",
    }


def test_not_requested_makes_no_run(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        synthesize, "_run_yosys", lambda *args, **kwargs: seen.append(args)
    )
    fields = se.capture_elaborated_design(
        request={"outputs": {"elaborated_design": False}},
        output_dir=str(tmp_path),
        sources=[],
        converted_source=None,
        hdl_toplevel="top",
        liberty_path="/pdk/cells.lib",
        pdk_root=None,
        parameters=None,
        defines=None,
        macro_inputs=(),
        repo_root=None,
        out_root=None,
    )
    assert fields == {}
    assert seen == []


def test_rerun_drops_the_paths_and_keeps_the_digest():
    report = {
        "elaborated_design_path": {"path": "a", "scope": "repo"},
        "elaborated_design_script_path": {"path": "b", "scope": "repo"},
        "elaborated_design_sha256": "0" * 64,
        "instance_count": 3,
    }
    view = synthesize._canonicalize_synthesize_report_for_rerun_diff(report)
    assert view == {"elaborated_design_sha256": "0" * 64, "instance_count": 3}


def test_text_output_names_the_design_only_when_requested(capsys):
    report = {
        "elaborated_design_path": {
            "path": ".klt/x/top_elaborated.json",
            "scope": "repo",
        },
        "elaborated_design_sha256": "f" * 64,
    }
    synthesize_cmd._print_elaborated_design(report)
    assert capsys.readouterr().out == (
        "elaborated_design_path: .klt/x/top_elaborated.json (sha256 " + "f" * 64 + ")\n"
    )
    synthesize_cmd._print_elaborated_design({"instance_count": 3})
    assert capsys.readouterr().out == ""
