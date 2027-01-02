"""Issue #12086: ``module <name>`` or ``endmodule`` inside a comment or a string
literal is not Verilog code, so it must not change what the SDF passes read
from the sources: the module index behind ``INSTANCE`` path resolution, the
module a ``options.sdf.scope`` names, and the declarations pins are checked
against. Skipping that text must not rewrite the code around it either: a
string can be an operand of an expression a parser has to read.

Most cases compare a source set carrying such text with the same set without
it. The live tests repeat the reported symptoms under Icarus.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import functional_verification_sdf_internal_bus as internal_bus
from klayout_tools._verilog_text import mask_verilog_comments_and_strings
from klayout_tools.functional_verification_hdl_units import _verilog_time_units
from klayout_tools.functional_verification_sdf import (
    _find_gate_level_instances,
    _find_toplevel_header,
    _module_body,
    _resolve_sdf_scope_module,
)
from klayout_tools.functional_verification_sdf_input_race import prepare_sdf_monitors
from klayout_tools.functional_verification_sdf_instance import _find_gate_level_module
from klayout_tools.functional_verification_sdf_module_index import _ModuleSources
from klayout_tools.functional_verification_sdf_timing_monitors import (
    _module_ports,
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

#: A display string continued over a backslash-newline, naming a module.
_CONTINUED = 'initial $display("message \\\n   module dfxr(input WRONG);");'

#: Testbench text naming a module, in a comment and in a string literal.
_BENCH_TEXT = [
    "// this module drives the flops of module dfxr\n",
    "/* module top; endmodule */\n",
    'module msg; initial $display("module top under test"); endmodule\n',
    'module msg; initial $display("module dfxr(x);"); endmodule\n',
    'module msg; initial $display("/* module"); endmodule\n',
    f"module msg; {_CONTINUED} endmodule\n",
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
    checks: str = _PIN_CHECKS,
) -> list[tuple[str | None, tuple[str, ...]]]:
    """``(reason, refs)`` of each declared check, for ``sources`` in order."""
    paths = [_write(directory / name, text) for name, text in sources.items()]
    sdf_path = _write(directory / "t.sdf", _SDF % ("1ns", checks))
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


def test_the_mask_blanks_comments_and_strings_and_keeps_every_offset() -> None:
    text = 'a // b\n/* c\n */ "d\\\n e" \\f//g endmodule'
    mask = mask_verilog_comments_and_strings(text)
    assert len(mask) == len(text)
    assert mask.split() == ["a", "\\f//g", "endmodule"]
    assert mask.index("endmodule") == text.index("endmodule")


def test_a_continued_string_does_not_make_a_definition_ambiguous() -> None:
    source = f"module msg; {_CONTINUED} endmodule\nmodule dfxr(input D);\nendmodule\n"
    definition = internal_bus._unambiguous_module_definitions([source]).get("dfxr")
    assert definition is not None
    assert definition.startswith("module dfxr(input D);")


#: ``dst.A`` reads the bit of ``bus`` that ``%s`` selects; ``src.Y`` drives
#: ``bus[0]``.
_INDEXED = """\
// module dut(x); endmodule
module dut(a, y);
  input a;
  output y;
  wire [127:0] bus;
  buf_cell src(.A(a), .Y(bus[0]));
  buf_cell dst(.A(bus[%s]), .Y(y));
endmodule
"""


@pytest.mark.parametrize(
    ("index", "dropped"),
    [
        ("0", 1),
        # Bit 65, outside the parser's grammar: with the string erased it
        # would read as ``+0``, the bit ``src.Y`` drives.
        ('"A"+0', 0),
    ],
)
def test_a_string_operand_is_not_erased_before_the_nets_are_compared(
    tmp_path: Path, index: str, dropped: int
) -> None:
    dut = _write(tmp_path / "dut.v", _INDEXED % index)
    arc = "(INTERCONNECT src.Y dst.A (0:0:0))"
    cell = f'  (CELL (CELLTYPE "dut") (INSTANCE)\n    (DELAY (ABSOLUTE {arc})))'
    sdf_path = _write(tmp_path / "t.sdf", _SDF % ("1ns", cell))
    pins = internal_bus._collect_sdf_internal_bus_net_pins([dut], "dut")
    assert pins == ({"src.Y": "bus[0]", "dst.A": "bus[0]"} if dropped else {})
    result = internal_bus._drop_sdf_zero_delay_internal_bus_net_interconnects(
        sdf_path, pins
    )
    assert (0 if result is None else result[1]) == dropped


#: Comments that may sit between ``module`` and the name, and lines above the
#: declaration that do or do not spell ``module <name>``: the latter used to
#: decide whether the former was found.
_GAPS = ["/* cell model */ ", "// cell model\n", "/* a * b **/ // c\n"]
_BANNERS = ["", "// module dfxr : a flop\n", "/* module dfxr : a flop */\n"]


@pytest.mark.parametrize("banner", _BANNERS)
@pytest.mark.parametrize("gap", _GAPS)
def test_a_comment_before_the_name_is_found_with_or_without_a_banner(
    tmp_path: Path, gap: str, banner: str
) -> None:
    body = "\n  input a; output y;\n  cell u1(.A(a), .X(y));\nendmodule"
    source = f"{banner}module {gap}dfxr (a, y);{body}\n"
    path = _write(tmp_path / "dfxr.v", source)
    assert _find_toplevel_header([path], "dfxr")[1] == ("", "a, y")
    assert _module_body([source], "dfxr") == body
    assert [i["name"] for i in _find_gate_level_instances([source], "dfxr")] == ["u1"]


def test_a_string_in_a_body_is_emptied_not_read_as_code() -> None:
    source = 'module tb;\n  initial $display("a; bar dut(");\n  top dut();\nendmodule\n'
    assert _module_body([source], "tb") == (
        '\n  initial $display("");\n  top dut();\nendmodule'
    )
    assert _resolve_sdf_scope_module([source], "tb", "dut") == "top"


#: A non-ANSI cell with a string operand in the range of ``D``. Icarus reads it
#: as ``[64:3]``; with the string erased it would read as ``[-1:3]``.
_STRING_RANGE = """\
module dfxr(CLK, D);
  input CLK;
  input ["A"-1:3] D;
endmodule
"""


def test_a_string_operand_leaves_a_port_range_unknown(tmp_path: Path) -> None:
    path = _write(tmp_path / "dfxr.v", _STRING_RANGE)
    ports = _module_ports([path], [_STRING_RANGE], "dfxr")
    assert ports == {"CLK": ("CLK", None), "D": ("D", None)}
    top = "module top(input CLK, input D);\n  dfxr u1(.CLK(CLK), .D(D));\nendmodule\n"
    check = (
        '  (CELL (CELLTYPE "dfxr") (INSTANCE u1)\n'
        "    (TIMINGCHECK (HOLD (posedge D\\[2\\]) (posedge CLK) (0.5))))\n"
    )
    sources = {"dfxr.v": _STRING_RANGE, "top.v": top}
    assert _resolved(tmp_path, sources, checks=check) == [("unresolved", ())]


@SKIP_NO_ICARUS
@pytest.mark.parametrize("banner", _BANNERS)
def test_live_run_reports_the_violation_of_a_cell_commented_before_its_name(
    tmp_path: Path, banner: str
) -> None:
    request = _stage(tmp_path, path_delay="0.4", stimulus="#2.2 D = 1;")
    flop = _FLOP.replace("module dfxr", f"{banner}module /* cell model */ dfxr")
    _write(tmp_path / "dfxr.v", flop)
    report = _run(request, timing_checks=True)
    block = _timing(report)
    assert report["status"] == "fail"
    assert (block["evaluated"], block["violation_count"]) == (1, 1)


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


@pytest.mark.parametrize(
    "banner", ["// module name : foo\n", '/* package p; */ `pragma x "module a"\n']
)
def test_a_commented_module_does_not_end_the_compilation_unit(banner: str) -> None:
    text = f"{banner}timeunit 1ns;\ntimeprecision 1ps;\nmodule top; endmodule\n"
    top = _verilog_time_units([text], None).top["top"]
    assert (top.unit, top.compilation_precision) == ("1ns", "1ps")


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


@SKIP_NO_ICARUS
@pytest.mark.parametrize("continued", ["more text", "module dfxr(input WRONG);"])
def test_live_run_reports_the_violation_past_a_continued_string(
    tmp_path: Path, continued: str
) -> None:
    request = _stage(tmp_path, path_delay="0.4", stimulus="#2.2 D = 1;")
    bench = tmp_path / "tb.v"
    display = f'  initial $display("message \\\n   {continued}");\n'
    bench.write_text(
        bench.read_text().replace("module tb;\n", f"module tb;\n{display}")
    )
    document = json.loads(request.read_text())
    # The testbench first, so its text is searched for the cell before the cell.
    document["sources"].insert(0, document["sources"].pop())
    assert document["sources"][0] == "tb.v"
    request.write_text(json.dumps(document))
    report = _run(request, timing_checks=True)
    block = _timing(report)
    assert report["status"] == "fail"
    assert (block["evaluated"], block["violation_count"]) == (1, 1)


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        pytest.param(["module m (a); // 1\nendmodule"], 0, id="plain"),
        pytest.param(["module n; endmodule", "module m; endmodule"], 1, id="second"),
        pytest.param(
            ["module m; endmodule", "module m; wire w; endmodule"], 0, id="2x"
        ),
        pytest.param(["// module m;\nendmodule", "module m; endmodule"], 1, id="line"),
        pytest.param(['"module m; endmodule"', "module m; endmodule"], 1, id="string"),
        pytest.param(["/* module // x */ module m; endmodule"], 0, id="after-comment"),
        pytest.param(["module /* m */ // n\n m; endmodule"], 0, id="in-the-gap"),
        pytest.param(["module m; /* endmodule */ wire w; endmodule"], 0, id="end"),
        pytest.param(
            ["macromodule m; endmodule", "module mm; endmodule"], None, id="no"
        ),
        pytest.param(["module m;", "module m; endmodule"], 1, id="never-closed"),
        pytest.param(["module m$0; endmodule module m; endmodule"], 0, id="m$0-first"),
        pytest.param(["module m$0; endmodule", "module m; endmodule"], 1, id="m$0"),
        pytest.param(["module m$0; endmodule"], None, id="only-m$0"),
        pytest.param([], None, id="no-source"),
    ],
)
def test_declaration_lookup_agrees_with_the_single_module_one(texts, expected):
    """``_ModuleSources`` finds what ``_find_gate_level_module`` does, for many
    modules (issue #12559): the first declaration that is code, as written."""
    read: list[str] = []
    _find_gate_level_module(
        texts, "m", parse_module=lambda chunk: read.append(chunk) or []
    )
    found = _ModuleSources(texts).declaration("m")

    assert [found] == (read or [None])
    if expected is None:
        assert found is None
    else:
        assert found is not None
        assert found in texts[expected]
        assert found.startswith("module") and found.endswith("endmodule")
