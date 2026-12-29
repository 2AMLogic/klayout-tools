"""`arithmetic` together with `request.macros` (issue #11766).

The arithmetic probe and each `auto` trial re-elaborate the sources on their
own. Before this issue neither read the declared hard macros' blackbox
declarations, so `hierarchy -check` rejected the macro instance: an explicit
architecture failed before any arithmetic ran, and in `auto` mode every
candidate was disqualified -- both with a remedy text that told the caller to
declare a macro the request already declared.

Two tiers, matching `tests/test_synthesize_arithmetic.py`'s convention:

- **Script-content unit tests** (always run, no Yosys): the probe and trial
  scripts read each macro's declaration where the mapping script does, and
  a request without `macros` keeps its byte-identical scripts.
- **Real-Yosys + real-liberty integration** (`@pytest.mark.skipif`): the
  issue's own reproduction end to end, for each `blackbox_source`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import (
    _patch_yosys_run,
    fake_completed,
    write_yosys_stats,
)
from klayout_tools import synthesize
from klayout_tools.synthesize import (
    _EngineOptions,
    _measure_candidate,
    _probe_add_widths,
    run_synthesize,
)
from test_synthesize_arithmetic import (
    _ANY_CELL_LIBRARY,
    DEFAULT_ADDER_LABEL,
    _synth_script_path,
    requires_engine,
)

# --------------------------------------------------------------------------- #
# Script content: the probe
# --------------------------------------------------------------------------- #

#: One entry per `blackbox_source` disposition `_macro_blackbox_inputs` emits.
_MACRO_INPUTS = (
    {"cell": "sram", "source": "liberty", "path": "/m/sram.lib"},
    {"cell": "rom", "source": "verilog_blackbox", "path": "/m/rom.v"},
    {"cell": "pll", "source": "lef", "path": "/o/pll_blackbox.v"},
)
_MACRO_LINES = [
    "read_liberty -lib /m/sram.lib",
    "read_verilog -lib /m/rom.v",
    "read_verilog -lib /o/pll_blackbox.v",
]


def _write_probe_json(script_path: str, widths: list[int]) -> None:
    """Write the `write_json` document the probe script at `script_path`
    names, holding one `$add` cell per width -- the whole of what
    `_probe_add_widths` reads back from a real Yosys."""
    with open(script_path, encoding="utf-8") as handle:
        json_path = next(
            line.split()[-1] for line in handle if line.startswith("write_json ")
        )
    cells = {
        f"$add${width}": {"type": "$add", "parameters": {"Y_WIDTH": width}}
        for width in widths
    }
    Path(json_path).write_text(
        json.dumps({"modules": {"\\top": {"cells": cells}}}), encoding="utf-8"
    )


def _probe_stub_yosys(monkeypatch, widths):
    """Answer every `yosys -s` as the probe's own successful run."""

    def fake_run(cmd, **kwargs):
        assert cmd[:2] == ["yosys", "-s"], cmd
        _write_probe_json(cmd[2], widths)
        return fake_completed(returncode=0)

    _patch_yosys_run(monkeypatch, fake_run)


def _probe(tmp_path, monkeypatch, **kwargs) -> str:
    _probe_stub_yosys(monkeypatch, [16])
    widths = _probe_add_widths(
        resolved_sources=["/abs/design.v"],
        hdl_toplevel="top",
        output_dir=str(tmp_path / "arith"),
        min_width=8,
        **kwargs,
    )
    assert widths == [16]
    return (tmp_path / "arith" / "probe_top.ys").read_text(encoding="utf-8")


def test_probe_script_declares_macros_after_rtl_before_hierarchy(tmp_path, monkeypatch):
    """The probe must read each declared macro's `-lib` declaration exactly
    where the mapping script does -- after the RTL, before `hierarchy
    -check`, the pass that rejects an instance of a module never read."""
    lines = _probe(tmp_path, monkeypatch, macro_inputs=_MACRO_INPUTS).splitlines()
    assert lines[:6] == [
        "read_verilog -nowb /abs/design.v",
        "setattr -mod -unset whitebox =A:whitebox",
        *_MACRO_LINES,
        "hierarchy -check -top top",
    ]


def test_probe_script_without_macros_is_unchanged(tmp_path, monkeypatch):
    """Every request without `macros` gets byte-for-byte the probe it always
    had: no `-lib` line at all."""
    text = _probe(tmp_path, monkeypatch)
    assert "-lib" not in text
    assert text == (
        "read_verilog -nowb /abs/design.v\n"
        "setattr -mod -unset whitebox =A:whitebox\n"
        "hierarchy -check -top top\n"
        "proc\n"
        "opt_expr\n"
        "opt_clean\n"
        f"write_json {tmp_path / 'arith' / 'probe_top.json'}\n"
    )


# --------------------------------------------------------------------------- #
# Script content: a trial
# --------------------------------------------------------------------------- #

_TRIAL_MODULE_STATS = {
    "num_wires": 4,
    "num_cells": 3,
    "area": 30.0,
    "sequential_area": 10.0,
    "num_cells_by_type": {"sram": 1, "sky130_fd_sc_hd__inv_1": 2},
}


def _trial_stub_yosys(monkeypatch):
    """A successful trial synthesis: the `stat` file the script `tee`s and
    the netlist it `write_verilog`s, with whole-netlist STA absent (the stub
    netlist gives the native extension nothing to time)."""

    def fake_run(cmd, **kwargs):
        assert cmd[:2] == ["yosys", "-s"], cmd
        write_yosys_stats(
            cmd[2], {"modules": {"\\top": _TRIAL_MODULE_STATS}}, cwd=kwargs.get("cwd")
        )
        with open(cmd[2], encoding="utf-8") as handle:
            netlist_path = next(
                line.split()[-1] for line in handle if line.startswith("write_verilog ")
            )
        Path(netlist_path).write_text("// fake mapped netlist\n", encoding="utf-8")
        return fake_completed(returncode=0)

    _patch_yosys_run(monkeypatch, fake_run)
    monkeypatch.setattr(synthesize, "_read_sta_timing", lambda *args: (None, "absent"))


def _measure_trial(tmp_path, monkeypatch, **kwargs) -> str:
    _trial_stub_yosys(monkeypatch)
    measured = _measure_candidate(
        label="kogge-stone",
        trial_dir=str(tmp_path / "trial"),
        resolved_sources=["/abs/design.v"],
        hdl_toplevel="top",
        engine_options=_EngineOptions(
            liberty_path="/abs/lib.lib",
            cell_library="sky130_fd_sc_hd",
            delay_target_ps=None,
            dont_use_globs=(),
            tie_cells=None,
            constr_inputs=None,
        ),
        adder_sources=(),
        adder_techmap_path=None,
        **kwargs,
    )
    assert measured is not None
    script_path = tmp_path / "trial" / "synth_top.ys"
    assert measured["script_path"]["path"] is None
    assert measured["script_path"]["scope"] == "external"
    return script_path.read_text(encoding="utf-8")


def test_trial_script_declares_macros_before_hierarchy(tmp_path, monkeypatch):
    """A trial must not fail `hierarchy -check` on a declared macro: in `auto`
    mode `_measure_candidate` turns that failure into a disqualified
    candidate, so every candidate would be dropped. The trial script is an
    absolute-path artifact, so each macro is spelled like its other inputs."""
    lines = _measure_trial(
        tmp_path, monkeypatch, macro_inputs=_MACRO_INPUTS
    ).splitlines()
    assert lines[:7] == [
        "read_liberty -lib /abs/lib.lib",
        "read_verilog -nowb /abs/design.v",
        "setattr -mod -unset whitebox =A:whitebox",
        *_MACRO_LINES,
        "hierarchy -check -top top",
    ]


def test_trial_script_without_macros_is_unchanged(tmp_path, monkeypatch):
    lines = _measure_trial(tmp_path, monkeypatch).splitlines()
    assert lines[:5] == [
        "read_liberty -lib /abs/lib.lib",
        "read_verilog -nowb /abs/design.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "hierarchy -check -top top",
        "proc",
    ]
    # Only the standard-cell liberty is read `-lib`.
    assert [line for line in lines if "-lib " in line] == [
        "read_liberty -lib /abs/lib.lib"
    ]


# --------------------------------------------------------------------------- #
# Wiring: run_synthesize -> selection -> probe and every trial
# --------------------------------------------------------------------------- #


def test_auto_sweep_hands_declared_macros_to_the_probe_and_every_trial(
    tmp_path, monkeypatch
):
    """The wiring, without an engine: `run_synthesize` resolves
    `request.macros` before the arithmetic selection and the declarations
    reach the probe and each `auto` trial -- here the LEF-generated stub,
    whose path only the run knows."""
    from test_synthesize import (
        _MACRO_MODULE_STATS,
        _macro_success_env,
        _stub_yosys_success,
    )

    request_path = _macro_success_env(
        tmp_path, monkeypatch, macros=[{"lef": "sram_8x8.lef"}]
    )
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["arithmetic"] = {
        "adders": "auto",
        "candidates": ["ripple", "kogge-stone"],
        "verify_adders": False,
    }
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    _stub_yosys_success(monkeypatch, module_stats=_MACRO_MODULE_STATS)
    inner = synthesize.subprocess.run
    probes: list[str] = []

    def fake_run(cmd, *args, **kwargs):
        # The main-script stub knows no probe script; answer it here.
        if cmd[:2] == ["yosys", "-s"] and os.path.basename(cmd[2]).startswith("probe_"):
            probes.append(cmd[2])
            _write_probe_json(cmd[2], [16])
            return fake_completed(returncode=0)
        return inner(cmd, *args, **kwargs)

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)

    report = run_synthesize(request_path)

    arithmetic = report["arithmetic"]
    assert arithmetic["status"] == "ok"
    assert arithmetic["adder_widths"] == [16]
    rows = {row["architecture"]: row for row in arithmetic["candidates"]}
    assert set(rows) == {DEFAULT_ADDER_LABEL, "ripple", "kogge-stone"}
    for name, row in rows.items():
        assert row["disqualified_reason"] is None, name
        assert row["measured"] is not None, name
    assert report["macro_instance_count"] == 1

    arith_dir = (
        Path(_synth_script_path(tmp_path, report, hdl_toplevel="gcd")).parent / "arith"
    )
    blackbox_line = f"read_verilog -lib {arith_dir.parent / 'sram_8x8_blackbox.v'}"
    assert len(probes) == 1
    probe = Path(probes[0]).read_text(encoding="utf-8").splitlines()
    assert probe[probe.index("hierarchy -check -top gcd") - 1] == blackbox_line
    for name in rows:
        trial = (arith_dir / name / "synth_gcd.ys").read_text(encoding="utf-8")
        lines = trial.splitlines()
        assert lines[lines.index("hierarchy -check -top gcd") - 1] == blackbox_line, (
            name
        )
        # Same path form as the trial's other inputs: absolute.
        assert str(arith_dir) in trial and "$PDK_ROOT" not in trial


# --------------------------------------------------------------------------- #
# Integration: real Yosys + a real, host-resolved standard-cell liberty
# --------------------------------------------------------------------------- #

#: A 16-bit registered add beside one instance of the hard macro.
_MACRO_ADDER_RTL = """
module addmac (
    input  wire        clk,
    input  wire [15:0] a,
    input  wire [15:0] b,
    input  wire [7:0]  d,
    output reg  [15:0] y,
    output wire [7:0]  q
);
  always @(posedge clk) y <= a + b;
  mymac u_mac (.D(d), .Q(q));
endmodule
"""

_MACRO_BLACKBOX = """
(* blackbox *)
module mymac (D, Q);
  input  [7:0] D;
  output [7:0] Q;
endmodule
"""

_MACRO_LEF = """\
VERSION 5.7 ;
MACRO mymac
  CLASS BLOCK ;
  SIZE 20.0 BY 10.0 ;
  PIN D
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER met2 ;
        RECT 1.0 1.0 1.5 1.5 ;
    END
  END D
  PIN Q
    DIRECTION OUTPUT ;
    USE SIGNAL ;
    PORT
      LAYER met2 ;
        RECT 2.0 1.0 2.5 1.5 ;
    END
  END Q
END mymac
END LIBRARY
"""

#: One `request.macros` entry per `blackbox_source` disposition
#: `_macro_blackbox_inputs` emits (the `lib` corner is filled in per host).
_MACRO_DISPOSITIONS = {
    "verilog_blackbox": lambda corner: {
        "cell": "mymac",
        "verilog_blackbox": "mymac.v",
    },
    "lef": lambda corner: {"lef": "mymac.lef"},
    "liberty": lambda corner: {"lef": "mymac.lef", "lib": {corner: "mymac.lib"}},
}


def _host_corner() -> str:
    """A corner the host's standard-cell liberty ships, read from its own
    file name -- the `liberty` disposition's `lib` map must name the very
    corner the run resolves, or it would silently fall through to `lef`."""
    root, variant, library = _ANY_CELL_LIBRARY
    lib_dir = os.path.join(root, variant, "libs.ref", library, "lib")
    (name,) = sorted(
        entry
        for entry in os.listdir(lib_dir)
        if entry.endswith(".lib") and "_ccsnoise" not in entry
    )[:1]
    return name[len(library) + 2 : -len(".lib")]


def _write_macro_request(tmp_path, arithmetic, disposition) -> str:
    corner = _host_corner()
    (tmp_path / "addmac.v").write_text(_MACRO_ADDER_RTL)
    (tmp_path / "mymac.v").write_text(_MACRO_BLACKBOX)
    (tmp_path / "mymac.lef").write_text(_MACRO_LEF)
    (tmp_path / "mymac.lib").write_text(
        "library (mymac) {\n"
        "  cell (mymac) {\n"
        "    area : 400.0 ;\n"
        "    pin (D) { direction : input; }\n"
        "    pin (Q) { direction : output; }\n"
        "  }\n"
        "}\n"
    )
    request = {
        "schema": "klt.synthesize.request/1",
        "sources": ["addmac.v"],
        "hdl_toplevel": "addmac",
        "pdk": {"cell_library": _ANY_CELL_LIBRARY[2], "corner": corner},
        "macros": [_MACRO_DISPOSITIONS[disposition](corner)],
        "arithmetic": arithmetic,
    }
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request, indent=2))
    return str(request_path)


def _macro_line(disposition, tmp_path, run_dir) -> str:
    """The `-lib` line that reads the macro's declaration in `run_dir`'s
    scripts, absolute as every other input the probe and the trials name."""
    reader, path = {
        "liberty": ("read_liberty -lib", tmp_path / "mymac.lib"),
        "verilog_blackbox": ("read_verilog -lib", tmp_path / "mymac.v"),
        "lef": ("read_verilog -lib", run_dir / "mymac_blackbox.v"),
    }[disposition]
    return f"{reader} {path}"


def _macro_instance(netlist_text: str) -> bool:
    return re.search(r"^\s*mymac\s+\S+\s*\(", netlist_text, re.M) is not None


@requires_engine
@pytest.mark.parametrize("disposition", sorted(_MACRO_DISPOSITIONS))
def test_integration_explicit_architecture_keeps_a_declared_macro(
    tmp_path, disposition
):
    """The issue's own reproduction: with `arithmetic` set and the macro
    declared only in `request.macros`, the run exits 0, reports the probed
    adder width, and the mapped netlist keeps the macro instance -- for each
    of the three ways a macro can be made visible to Yosys."""
    report = run_synthesize(
        _write_macro_request(tmp_path, {"adders": "kogge-stone"}, disposition),
        pdk_variant=_ANY_CELL_LIBRARY[1],
        pdk_root=_ANY_CELL_LIBRARY[0],
    )
    assert report["status"] == "ok"
    assert report["macro_instance_counts_by_type"] == {"mymac": 1}
    assert report["macro_instance_count"] == 1
    assert report["macros"][0]["blackbox_source"] == disposition
    arithmetic = report["arithmetic"]
    assert arithmetic["status"] == "ok"
    assert arithmetic["adder_widths"] == [16]
    assert arithmetic["selected_architecture"] == "kogge-stone"

    run_dir = Path(_synth_script_path(tmp_path, report, hdl_toplevel="addmac")).parent
    probe = (run_dir / "arith" / "probe_addmac.ys").read_text(encoding="utf-8")
    lines = probe.splitlines()
    assert lines[lines.index("hierarchy -check -top addmac") - 1] == _macro_line(
        disposition, tmp_path, run_dir
    )
    netlist = Path(_synth_script_path(tmp_path, report, hdl_toplevel="addmac"))
    assert _macro_instance(
        netlist.with_name("addmac_synth.v").read_text(encoding="utf-8")
    )


@requires_engine
def test_integration_auto_sweep_keeps_a_declared_macro_in_every_trial(tmp_path):
    """`auto` mode: no candidate is disqualified by the undeclared macro,
    every trial script reads the declaration, and every trial netlist keeps
    the macro instance -- so the sweep's table is a real comparison."""
    report = run_synthesize(
        _write_macro_request(
            tmp_path,
            {"adders": "auto", "candidates": ["ripple", "kogge-stone"]},
            "verilog_blackbox",
        ),
        pdk_variant=_ANY_CELL_LIBRARY[1],
        pdk_root=_ANY_CELL_LIBRARY[0],
    )
    assert report["status"] == "ok"
    assert report["macro_instance_count"] == 1
    arithmetic = report["arithmetic"]
    assert arithmetic["status"] == "ok"
    assert arithmetic["adder_widths"] == [16]
    rows = {row["architecture"]: row for row in arithmetic["candidates"]}
    assert set(rows) == {DEFAULT_ADDER_LABEL, "ripple", "kogge-stone"}
    run_dir = Path(_synth_script_path(tmp_path, report, hdl_toplevel="addmac")).parent
    macro_line = _macro_line("verilog_blackbox", tmp_path, run_dir)
    for name, row in rows.items():
        assert row["disqualified_reason"] is None, name
        assert row["measured"] is not None, name
        assert row["measured"]["instance_count"] > 0, name
        trial_dir = run_dir / "arith" / name
        lines = (trial_dir / "synth_addmac.ys").read_text(encoding="utf-8").splitlines()
        assert lines[lines.index("hierarchy -check -top addmac") - 1] == macro_line
        trial_netlist = (trial_dir / "addmac_synth.v").read_text(encoding="utf-8")
        assert _macro_instance(trial_netlist), name
