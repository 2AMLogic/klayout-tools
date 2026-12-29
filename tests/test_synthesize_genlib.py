"""Genlib generation from a Liberty for `synthesis.abc_genlib` (issue #11667).

`synthesize_genlib.py` turns the resolved liberty's `area` and pin
`function` attributes into the SIS-style gate library `abc -genlib` maps
through -- the path for a library ABC's own Liberty reader refuses (fewer
than three cell classes, or no buffer). Pure unit tests on hand-written
liberty fragments: the Liberty-function-to-formula translation, which cells
become gates and why every other one is skipped, the placeholder gates ABC's
mapper needs, the written file's disclosure, the constraint staging the path
reduces to nothing, and the exclusion list it applies by omission.
`run_synthesize` on this path is `test_synthesize_genlib_run.py`; what fails
a finished run is `test_synthesize_genlib_checks.py`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from klayout_tools import synthesize_abc
from klayout_tools import synthesize_cell_exclusions as cell_exclusions
from klayout_tools import synthesize_genlib as genlib
from klayout_tools.liberty_parse import parse_liberty_text
from klayout_tools.synthesize import SynthesizeError

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LIBRARY = "tiny_sc"
_CORNER = "tt"
_RTL = """\
module top(input a, input b, input c, output y);
  assign y = (a & b) | c;
endmodule
"""


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


def _cell(name, area, function, inputs=("A",), output="Y", extra="") -> str:
    pins = "".join(
        f" pin ({pin}) {{ direction : input; capacitance : 0.001; }}" for pin in inputs
    )
    area_text = "" if area is None else f" area : {area};"
    return (
        f"  cell ({name}) {{{area_text}{extra}"
        f' pin ({output}) {{ direction : output; function : "{function}"; }}{pins} }}\n'
    )


_INV = _cell("INV", 1.0, "A'")
_NAND2 = _cell("NAND2", 2.0, "(A&B)'", ("A", "B"))
_NOR2 = _cell("NOR2", 2.0, "(A+B)'", ("A", "B"))
_BUF = _cell("BUF", 1.0, "A")
_XOR2 = _cell("XOR2", 3.0, "(A^B)", ("A", "B"))


def _liberty(*cells: str) -> str:
    return (
        'library (tiny) {\n  delay_model : table_lookup;\n  time_unit : "1ns";\n'
        "  capacitive_load_unit (1.0, pf);\n" + "".join(cells) + "}\n"
    )


def _parsed(*cells: str):
    return parse_liberty_text(_liberty(*cells))


# --------------------------------------------------------------------------- #
# Liberty function -> genlib formula
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("function", "inputs", "expected"),
    [
        ("A'", ("A",), "!(A)"),
        ("(A&B)'", ("A", "B"), "!((A*B))"),
        ("(A+B)'", ("A", "B"), "!((A+B))"),
        ("(A^B)", ("A", "B"), "(A^B)"),
        ("!(A&B|C)", ("A", "B", "C"), "!(((A*B)+C))"),
        ("((A&B)+(C&D))'", ("A", "B", "C", "D"), "!(((A*B)+(C*D)))"),
        ("!A", ("A",), "!(A)"),
        ("~A", ("A",), "!(A)"),
        ("A'&B'", ("A", "B"), "(!(A)*!(B))"),
        ("A*B", ("A", "B"), "(A*B)"),
        ("0", (), "CONST0"),
        ("1", (), "CONST1"),
    ],
)
def test_liberty_function_becomes_a_genlib_formula(function, inputs, expected):
    assert genlib.genlib_formula(function, frozenset(inputs)) == expected


@pytest.mark.parametrize(
    ("function", "inputs"),
    [
        ("IQ", ("D",)),  # a sequential cell's state node: not an input
        ("A[0]'", ("A",)),  # bus bit-select
        ("(A&1)'", ("A",)),  # a constant nested in a larger expression
        ("A B", ("A", "B")),  # juxtaposition-as-AND
        ("A'", ("A", "B")),  # an input the function never references
        ("A $ B", ("A", "B")),  # unknown operator
        ("(A'", ("A",)),  # unbalanced
        ("A'", ()),  # references a pin the cell does not declare
    ],
)
def test_unexpressible_function_is_skipped(function, inputs):
    assert genlib.genlib_formula(function, frozenset(inputs)) is None


# --------------------------------------------------------------------------- #
# Liberty -> genlib
# --------------------------------------------------------------------------- #


def test_genlib_text_emits_placeholders_then_every_usable_cell():
    text, report = genlib.genlib_text(_parsed(_INV, _NAND2, _NOR2))
    assert text == (
        "GATE klt_abc_const0 1000000 Y=CONST0;\n"
        "GATE klt_abc_const1 1000000 Y=CONST1;\n"
        "GATE klt_abc_buf 1000000 Y=A;\n"
        "PIN * UNKNOWN 1 999 1 0 1 0\n"
        "GATE INV 1 Y=!(A);\n"
        "PIN * UNKNOWN 1 999 1 0 1 0\n"
        "GATE NAND2 2 Y=!((A*B));\n"
        "PIN * UNKNOWN 1 999 1 0 1 0\n"
        "GATE NOR2 2 Y=!((A+B));\n"
        "PIN * UNKNOWN 1 999 1 0 1 0\n"
    )
    assert report == {"cells": ["INV", "NAND2", "NOR2"], "skipped_cells": {}}


#: The issue's library shape: no cell's output is named `Y` (sky130's are
#: mostly `X`, 181 of its 324 gates).
_INV_ZN = _cell("INV", 1.0, "A'", output="ZN")
_AND2_X = _cell("AND2", 2.0, "(A&B)", ("A", "B"), output="X")
_NOR2_LO = _cell("NOR2", 2.0, "(A+B)'", ("A", "B"), output="LO")


def test_gate_output_pin_is_the_liberty_cells_own_pin_name():
    text, report = genlib.genlib_text(_parsed(_INV_ZN, _AND2_X, _NOR2_LO))
    assert "GATE INV 1 ZN=!(A);\n" in text
    assert "GATE AND2 2 X=(A*B);\n" in text
    assert "GATE NOR2 2 LO=!((A+B));\n" in text
    assert report == {"cells": ["INV", "AND2", "NOR2"], "skipped_cells": {}}
    # Only the three placeholders, which are not Liberty cells, keep `Y=`.
    assert [line for line in text.splitlines() if " Y=" in line] == [
        "GATE klt_abc_const0 1000000 Y=CONST0;",
        "GATE klt_abc_const1 1000000 Y=CONST1;",
        "GATE klt_abc_buf 1000000 Y=A;",
    ]


@pytest.mark.parametrize("output", ["Q[0]", "1Q", "A.B"])
def test_output_pin_a_genlib_cannot_spell_skips_the_cell(output):
    _, report = genlib.genlib_text(
        _parsed(_INV, _cell("ODD", 1.0, "A'", output=output), _AND2_X)
    )
    assert report["cells"] == ["INV", "AND2"]
    assert report["skipped_cells"] == {"ODD": "unexpressible_output_pin"}


def test_tie_cell_is_a_constant_gate_with_no_pin_line():
    tie = _cell("TIELO", 0.5, "0", ())
    text, report = genlib.genlib_text(_parsed(_INV, tie))
    assert "GATE TIELO 0.5 Y=CONST0;\n" in text
    # one PIN line each for the buffer placeholder and INV: none for the constant
    assert text.count("PIN *") == 2
    assert report["cells"] == ["INV", "TIELO"]


def test_every_unusable_cell_is_skipped_with_its_reason():
    dff = _cell("DFF", 4.0, "IQ", ("D", "CK"), output="Q", extra=" ff (IQ, IQN) { }")
    latch = _cell(
        "LAT", 4.0, "IQ", ("D", "EN"), output="Q", extra=" latch (IQ, IQN) { }"
    )
    multi = (
        '  cell (CONB) { area : 0.5; pin (HI) { direction : output; function : "1"; }'
        ' pin (LO) { direction : output; function : "0"; } }\n'
    )
    physical = "  cell (FILL) { area : 1.0; }\n"
    unreferenced = _cell("UNUSED", 1.0, "A'", ("A", "B"))
    _, report = genlib.genlib_text(
        _parsed(
            _INV,
            _cell("NOAREA", None, "A'"),
            _cell("ZEROAREA", 0, "A'"),
            _cell("NEGAREA", -1, "A'"),
            _cell("BADAREA", "many", "A'"),
            dff,
            latch,
            multi,
            physical,
            _cell("BUS", 1.0, "A[0]'"),
            unreferenced,
            _cell("klt_abc_buf", 1.0, "A"),
            _NAND2,
        )
    )
    assert report["cells"] == ["INV", "NAND2"]
    assert report["skipped_cells"] == {
        "NOAREA": "no_usable_area",
        "ZEROAREA": "no_usable_area",
        "NEGAREA": "no_usable_area",
        "BADAREA": "no_usable_area",
        "DFF": "sequential",
        "LAT": "sequential",
        "CONB": "no_single_output_function",
        "FILL": "no_single_output_function",
        "BUS": "unexpressible_function",
        "UNUSED": "unexpressible_function",
        "klt_abc_buf": "placeholder_name",
    }


def test_exclude_globs_leave_cells_out_of_the_genlib():
    text, report = genlib.genlib_text(
        _parsed(_INV, _NAND2, _NOR2, _XOR2), exclude=("NOR2", "X*")
    )
    assert report["cells"] == ["INV", "NAND2"]
    assert report["skipped_cells"] == {"NOR2": "excluded", "XOR2": "excluded"}
    assert "NOR2" not in text and "XOR2" not in text


def test_write_genlib_writes_the_text_and_discloses_its_digest(tmp_path):
    liberty = tmp_path / "tiny.lib"
    liberty.write_text(_liberty(_INV, _NAND2))
    target = tmp_path / "top_abc.genlib"
    report = genlib.write_genlib(str(liberty), str(target))
    text = target.read_text()
    assert text.startswith("GATE klt_abc_const0 1000000 Y=CONST0;\n")
    assert report == {
        "cells": ["INV", "NAND2"],
        "skipped_cells": {},
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "placeholders": ["klt_abc_buf", "klt_abc_const0", "klt_abc_const1"],
        "constraints_applied": False,
    }


def test_write_genlib_refuses_a_liberty_with_no_usable_cell(tmp_path):
    liberty = tmp_path / "tiny.lib"
    liberty.write_text(_liberty("  cell (FILL) { area : 1.0; }\n"))
    with pytest.raises(SynthesizeError, match="abc_genlib.*no combinational cell"):
        genlib.write_genlib(str(liberty), str(tmp_path / "x.genlib"))


def test_write_genlib_reports_an_unparseable_liberty(tmp_path):
    broken = tmp_path / "broken.lib"
    broken.write_text("library (x) {\n  cell (A) {\n")
    with pytest.raises(SynthesizeError, match=r"abc_genlib: .*broken\.lib"):
        genlib.write_genlib(str(broken), str(tmp_path / "x.genlib"))


def test_write_genlib_reports_a_write_failure(tmp_path):
    liberty = tmp_path / "tiny.lib"
    liberty.write_text(_liberty(_INV))
    with pytest.raises(SynthesizeError, match="could not write genlib"):
        genlib.write_genlib(
            str(liberty), str(tmp_path / "no" / "such" / "dir" / "x.genlib")
        )


# --------------------------------------------------------------------------- #
# Staging
# --------------------------------------------------------------------------- #


def test_report_carries_the_genlib_block_only_on_the_genlib_path():
    mapping = synthesize_abc.AbcMapping(False, None, None, genlib=True)
    assert mapping.report()["abc_genlib"] == {}
    staged = genlib.with_report(mapping, {"cells": ["INV"], "sha256": "abc"})
    assert staged.report()["abc_genlib"] == {"cells": ["INV"], "sha256": "abc"}
    plain = synthesize_abc.AbcMapping(False, None, None)
    assert "abc_genlib" not in plain.report()
    assert genlib.with_report(None, {"cells": []}) is None
    assert genlib.with_report(plain, None) is plain


def test_constraint_warning_is_absent_on_the_liberty_path():
    assert genlib.constraint_warning(None) == {}
    warning = genlib.constraint_warning({"cells": ["INV"]})
    assert list(warning) == [genlib.GENLIB_WARNING_CATEGORY]
    assert "timing is null" in warning["abc_genlib"]
    assert "request.synthesis.abc_genlib" in warning["abc_genlib"]


def test_stage_writes_the_genlib_beside_the_script_only_when_requested(tmp_path):
    liberty = tmp_path / "tiny.lib"
    liberty.write_text(_liberty(_INV, _NAND2))
    assert genlib.stage(
        synthesize_abc.DEFAULT_MAPPING, str(liberty), (), str(tmp_path), "top", None
    ) == (None, None)
    assert not list(tmp_path.glob("*.genlib"))

    path, report = genlib.stage(
        synthesize_abc.AbcMapping(False, None, None, genlib=True),
        str(liberty),
        ("NAND2",),
        str(tmp_path),
        "top",
        str(tmp_path),
    )
    assert path == str(tmp_path / "top_abc.genlib")
    assert Path(path).read_text().startswith("GATE klt_abc_const0 1000000 Y=CONST0;\n")
    assert report["cells"] == ["INV"]
    assert report["skipped_cells"] == {"NAND2": "excluded"}
    assert report["path"] == {"path": "top_abc.genlib", "scope": "repo"}
    assert report["constraints_applied"] is False


# --------------------------------------------------------------------------- #
# Constraint staging and the exclusion list on the genlib path
# --------------------------------------------------------------------------- #


def test_stage_constraints_writes_the_liberty_path_files_and_nothing_on_genlib(
    tmp_path,
):
    written = {}

    def write_constr(path, driving_cell, load_ff):
        written[path] = (driving_cell, load_ff)

    liberty = genlib.stage_constraints(
        genlib=False,
        requested=None,
        builtin=("buf_1", 5.0),
        delay_target_ps=1000,
        output_dir=str(tmp_path),
        hdl_toplevel="top",
        write_constr=write_constr,
    )
    assert (liberty.inputs, liberty.source, liberty.available) == (
        ("buf_1", 5.0),
        "builtin",
        True,
    )
    assert liberty.delay_target_ps == 1000
    assert liberty.path == str(tmp_path / "top_abc.constr")
    assert liberty.log_path == str(tmp_path / "top_abc.log")
    assert written == {liberty.path: ("buf_1", 5.0)}

    via_genlib = genlib.stage_constraints(
        genlib=True,
        requested=("req_buf", 2.0),
        builtin=None,
        delay_target_ps=1000,
        output_dir=str(tmp_path),
        hdl_toplevel="top",
        write_constr=write_constr,
    )
    assert via_genlib == genlib.MappingConstraints(None, None, None, None, None, True)
    assert via_genlib.source is None and via_genlib.delay_target_ps is None
    assert len(written) == 1  # the genlib path wrote no constraint file

    nothing = genlib.stage_constraints(
        genlib=False,
        requested=None,
        builtin=None,
        delay_target_ps=None,
        output_dir=str(tmp_path),
        hdl_toplevel="top",
        write_constr=write_constr,
    )
    assert (nothing.inputs, nothing.source, nothing.path, nothing.available) == (
        None,
        None,
        None,
        False,
    )
    assert (
        genlib.stage_constraints(
            genlib=True,
            requested=None,
            builtin=None,
            delay_target_ps=None,
            output_dir=str(tmp_path),
            hdl_toplevel="top",
            write_constr=write_constr,
        ).available
        is False
    )


def test_cell_exclusions_applied_via_genlib_omission_skip_the_engine_probe():
    probes = []
    kwargs = dict(
        requested=("X*",),
        mode="additive",
        validated=True,
        library_defaults=("lpflow_*",),
        resolved=("lpflow_*", "X*"),
    )
    effective, report = cell_exclusions.resolve_cell_exclusions(
        supports_dont_use=lambda: probes.append(1) or False, **kwargs
    )
    assert (effective, probes, report["engine_supports_dont_use"]) == ((), [1], False)
    assert "applied_via" not in report

    effective, report = cell_exclusions.resolve_cell_exclusions(
        supports_dont_use=lambda: probes.append(1) or False, genlib=True, **kwargs
    )
    assert effective == ("lpflow_*", "X*")
    assert probes == [1]  # no probe on the genlib path
    assert report["engine_supports_dont_use"] is None
    assert report["applied_via"] == "genlib_omission"
    assert cell_exclusions.dont_use_unsupported_warning(report) == {}
