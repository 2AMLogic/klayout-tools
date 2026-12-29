"""Issue #12086: ``module <name>`` or ``endmodule`` inside a comment or a string
literal is not Verilog code, so it must not change what the SDF passes read
from the sources: the module index behind ``INSTANCE`` path resolution, the
module a ``options.sdf.scope`` names, and the declarations pins are checked
against.

Each case compares a source set carrying such text with the same set without
it. The last test repeats the reported symptom under a live Icarus.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools.functional_verification_hdl_units import _verilog_time_units
from klayout_tools.functional_verification_sdf import (
    _find_gate_level_instances,
    _find_toplevel_header,
    _module_body,
    _resolve_sdf_scope_module,
)
from klayout_tools.functional_verification_sdf_input_race import prepare_sdf_monitors
from klayout_tools.functional_verification_sdf_timing_monitors import (
    prepare_timing_checks,
)
from test_functional_verification_sdf_input_race import (
    _DUT,
    _MODELS,
    _RESET_BENCH,
)
from test_functional_verification_sdf_input_race import _SDF as _RACE_SDF
from test_functional_verification_sdf_timing_monitors import (
    _BENCH,
    _FLOP,
    _SDF,
    _TOP,
    _run,
    _stage,
    _timing,
)

#: Comment lines that name a module, as a cell library's per-cell header does.
_HEADERS = [
    "// module name : foo",
    "/* module name : foo */",
    "//   module name : dfxr",
    "// module dfxr(input WRONG);",
    "// see module dfxr;",
    "/*\nmodule dfxr(input WRONG); endmodule\n*/",
]

#: Testbench text naming a module, in a comment and in a string literal.
_BENCH_TEXT = [
    "// this module drives the flops of module dfxr\n",
    "/* module top; endmodule */\n",
    'module msg; initial $display("module top under test"); endmodule\n',
    'module msg; initial $display("module dfxr(x);"); endmodule\n',
    'module msg; initial $display("/* module"); endmodule\n',
]

_PIN_CHECKS = """\
  (CELL (CELLTYPE "dfxr") (INSTANCE u1)
    (TIMINGCHECK (HOLD (posedge D) (posedge CLK) (0.5))))
  (CELL (CELLTYPE "dfxr") (INSTANCE u2)
    (TIMINGCHECK (HOLD (posedge D) (posedge CLK) (0.5))))
"""


def _write(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def _resolved(
    directory: Path,
    sources: dict[str, str],
    *,
    hdl_toplevel: str = "top",
    scope: str | None = None,
) -> list[tuple[str | None, tuple[str, ...]]]:
    """``(reason, refs)`` of each declared check, for ``sources`` in order."""
    paths = [_write(directory / name, text) for name, text in sources.items()]
    sdf_path = _write(directory / "t.sdf", _SDF % ("1ns", _PIN_CHECKS))
    sdf = {
        "timing_checks": True,
        "corner": "typ",
        "annotate_paths": [sdf_path],
        "scope": scope,
    }
    prepare_timing_checks(
        sdf,
        paths,
        [],
        hdl_toplevel,
        {"dut_instance": "tb.dut"},
        str(directory / "out"),
    )
    checks, _ = sdf["timing_checks_plan"]
    return [(check.reason, check.refs) for check in checks]


_RESOLVED = [
    (None, ("tb.dut.u1.D", "tb.dut.u1.CLK")),
    (None, ("tb.dut.u2.D", "tb.dut.u2.CLK")),
]


@pytest.mark.parametrize("header", _HEADERS)
def test_a_comment_above_a_cell_does_not_change_the_checks(
    tmp_path: Path, header: str
) -> None:
    flop = _FLOP.replace("module dfxr", f"{header}\nmodule dfxr")
    assert _resolved(tmp_path, {"dfxr.v": flop, "top.v": _TOP}) == _RESOLVED


@pytest.mark.parametrize("text", _BENCH_TEXT)
def test_testbench_text_listed_first_does_not_change_the_checks(
    tmp_path: Path, text: str
) -> None:
    sources = {"tb.v": text, "dfxr.v": _FLOP, "top.v": _TOP}
    assert _resolved(tmp_path, sources) == _RESOLVED


@pytest.mark.parametrize("comment", ["// endmodule", "/* endmodule */"])
def test_a_commented_endmodule_does_not_hide_the_instances_after_it(
    tmp_path: Path, comment: str
) -> None:
    top = _TOP.replace("  wire n1;", f"  wire n1;\n  {comment}")
    assert _resolved(tmp_path, {"dfxr.v": _FLOP, "top.v": top}) == _RESOLVED


@pytest.mark.parametrize(
    "block",
    [
        "/* module tb; other dut(); endmodule */\n",
        "// module tb; other dut(); endmodule\n",
        'module msg; initial $display("module tb; other dut(); endmodule");'
        " endmodule\n",
    ],
)
def test_a_commented_block_does_not_change_the_scope_module(
    tmp_path: Path, block: str
) -> None:
    sources = {
        "models.v": block,
        "dfxr.v": _FLOP,
        "top.v": _TOP,
        "tb.v": _BENCH % "",
    }
    assert _resolve_sdf_scope_module(list(sources.values()), "tb", "dut") == "top"
    checks = _resolved(tmp_path, sources, hdl_toplevel="tb", scope="dut")
    assert checks == _RESOLVED


def test_a_comment_naming_the_module_does_not_move_its_body(tmp_path: Path) -> None:
    source = "// see module foo;\nmodule foo;\n  bar u1();\nendmodule\n"
    assert _module_body([source], "foo") == "\n  bar u1();\nendmodule"


def test_top_header_and_gate_instances_skip_commented_declarations(
    tmp_path: Path,
) -> None:
    source = (
        "/* module dut(x); buf wrong(x); endmodule */\n"
        "module dut(a, y); // module name : dut\n"
        "  input a; output y;\n"
        "  buf u1(y, a);\n"
        "endmodule\n"
    )
    path = _write(tmp_path / "dut.v", source)
    _, header = _find_toplevel_header([path], "dut")
    assert header == ("", "a, y")
    netlist = source.replace("buf u1(y, a)", "cell u1(.A(a), .X(y))").replace(
        "buf wrong(x)", "cell wrong(.A(x))"
    )
    assert [i["name"] for i in _find_gate_level_instances([netlist], "dut")] == ["u1"]


@pytest.mark.parametrize("name", [r"\a//b ", r"\a/*b ", r"\module "])
def test_escaped_identifiers_are_not_read_as_comments(name: str) -> None:
    text = (
        f"module leaf; endmodule\nmodule {name}; leaf u1(); endmodule\n"
        f"module top; {name} {name}(); leaf u2(); endmodule\n"
    )
    units = _verilog_time_units([text], None)
    top = units.top["top"]
    assert units.follow(top, [name.strip(), "u1"]).name == "leaf"
    assert units.follow(top, ["u2"]).name == "leaf"


def test_an_unclosed_block_comment_does_not_run_into_the_next_source() -> None:
    texts = ["/* unclosed\n", "module foo; endmodule // */\n"]
    assert list(_verilog_time_units(texts, None).top) == ["foo"]


def _race_plan(directory: Path, models: str, dut: str, bench: str):
    paths = [
        _write(directory / "tb.v", bench),
        _write(directory / "models.v", models),
        _write(directory / "dut.v", dut),
    ]
    sdf_path = _write(directory / "t.sdf", _RACE_SDF % {"tree": "0.3", "net": "0.0"})
    sdf = {
        "file": sdf_path,
        "corner": "typ",
        "entries": "all",
        "annotate_paths": [sdf_path],
    }
    out = directory / "out"
    out.mkdir()
    sources, _ = prepare_sdf_monitors(
        sdf, paths, [], "dut", {"dut_instance": "tb.u_dut"}, str(out)
    )
    samples, _ = sdf["input_race_plan"]
    monitor = Path(sources[-1]).read_text(encoding="utf-8")
    inputs = next(line for line in monitor.splitlines() if "data_time =" in line)
    return [dataclasses.asdict(sample) for sample in samples], inputs


@pytest.mark.parametrize(
    "comment",
    ["// module name : foo", "/* module name : foo */", "// endmodule"],
)
def test_the_input_race_watch_keeps_its_pins(tmp_path: Path, comment: str) -> None:
    plain = _race_plan(tmp_path / "plain", _MODELS, _DUT, _RESET_BENCH)
    assert plain[0]
    commented = _race_plan(
        tmp_path / "commented",
        _MODELS.replace("module ", f"{comment}\nmodule "),
        # After the header too: a commented ``endmodule`` inside the body.
        _DUT.replace("module ", f"{comment}\nmodule ").replace(
            ");\n", f");\n{comment}\n", 1
        ),
        f"// the bench of module dut\n{_RESET_BENCH}",
    )
    assert commented == plain


@SKIP_NO_ICARUS
@pytest.mark.parametrize("comment", ["// module name : foo", "/* module name : f */"])
def test_live_run_evaluates_the_same_checks_with_the_comment(
    tmp_path: Path, comment: str
) -> None:
    reports = []
    for label, header in (("plain", ""), ("commented", f"{comment}\n")):
        request = _stage(tmp_path / label, path_delay="0.4")
        for name in ("dfxr.v", "top.v", "tb.v"):
            source = request.parent / name
            # Above the directive and above every declaration.
            text = source.read_text().replace("\nmodule ", f"\n{header}module ")
            source.write_text(header + text)
        reports.append(_timing(_run(request, timing_checks=True)))
    plain, commented = reports
    assert plain["evaluated"] == 1
    for key in ("evaluated", "unevaluated", "unresolved", "violation_count"):
        assert commented.get(key) == plain.get(key), key
