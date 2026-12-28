"""Issue #11246: carry an instance's COND-wrapped SDF delays through a
generated ``specify`` wrapper, where Icarus applies no ``COND`` entry.

A cell whose every path on an arc is state-dependent -- the shape the
public ASAP7 ``XOR2xp5_ASAP7_75t_R`` has, and the synthetic ``cellx`` here
-- gets only ``COND``-wrapped ``IOPATH`` entries from OpenSTA's
``write_sdf`` at some corners, and the #9513 refusal stops the run. The
wrapper pass retypes the instance in a build copy of the netlist to a module
holding one ``if`` module path per entry with that entry's delays, drops the
entries from the annotation copy of the SDF, and records what it carried.
Every shape it cannot carry *exactly* is left to that refusal, with the
reason named. These tests read the pass through
``functional_verification_sdf_cond_wrapper`` and the pipeline, and hold the
fixtures its siblings import: the SDF side
(``test_functional_verification_sdf_cond_entries.py``), every uncovered
shape (``test_functional_verification_sdf_cond_uncovered.py``) and the live
Icarus runs (``test_functional_verification_sdf_cond_wrapper_live.py``).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from klayout_tools import functional_verification_sdf_cond_wrapper as wrapper
from klayout_tools.env_provenance import find_checkout_root
from klayout_tools.functional_verification_sdf_pipeline import prepare_sdf_annotation
from klayout_tools.functional_verification_sdf_units import _sdf_annotation_report
from test_sim_relocated_checkout import _repo

_TS = "`timescale 1ns/1ps\n"
#: A two-input cell in the OpenROAD non-ANSI shape whose every path is
#: conditional, like the library XOR; the model's own delays are zero.
_CELL = """\
module cellx (Y, A, B);
  output Y;
  input A, B;
  assign Y = A ^ B;
  specify
    if (~B) (A => Y) = 0;
    if (B) (A => Y) = 0;
    if (~A) (B => Y) = 0;
    if (A) (B => Y) = 0;
  endspecify
endmodule
"""
_TOP = """\
module top (a, b, y);
  input a;
  input b;
  output y;
  cellx u (.A(a), .B(b), .Y(y));
endmodule
"""
#: The issue's four entries: A -> Y under ~B/B, B -> Y under ~A/A, each
#: rise and fall as min:typ:max in ns.
_ENTRIES = {
    "~B": ("A", "0.030:0.032:0.034", "0.026:0.027:0.028"),
    "B": ("A", "0.020:0.022:0.024", "0.016:0.018:0.020"),
    "~A": ("B", "0.028:0.029:0.030", "0.025:0.026:0.027"),
    "A": ("B", "0.020:0.021:0.022", "0.018:0.019:0.020"),
}
#: `a` toggles at 20, 40, 80 and 100 ns, `b` at 60 and 120 ns. `y` falls
#: at 80 and rises at 100 (`a ^ b` with `b` high), so its six edges take the
#: ~B rise, ~B fall, ~A rise, B fall, B rise and ~A fall delays -- their
#: absolute times in ps, per corner.
_EDGES = {
    "min": [20030, 40026, 60028, 80016, 100020, 120025],
    "typ": [20032, 40027, 60029, 80018, 100022, 120026],
    "max": [20034, 40028, 60030, 80020, 100024, 120027],
}


def _entry_text(condition: str, shift: float = 0.0) -> str:
    source, rise, fall = _ENTRIES[condition]
    values = [
        "(" + ":".join(_member(member, shift) for member in text.split(":")) + ")"
        for text in (rise, fall)
    ]
    return f"(COND {condition} (IOPATH {source} Y {' '.join(values)}))"


def _member(member: str, shift: float) -> str:
    return member if shift == 0 else f"{float(member) + shift:g}"


def _four(instance: str = "u", shift: float = 0.0) -> str:
    return _cell(instance, "\n      ".join(_entry_text(c, shift) for c in _ENTRIES))


def _cell(
    instance: str, body: str, celltype: str = "cellx", kind: str = "ABSOLUTE"
) -> str:
    return (
        f'  (CELL (CELLTYPE "{celltype}") (INSTANCE {instance})\n'
        f"    (DELAY ({kind}\n      {body}\n    )))\n"
    )


def _sdf(*cells: str, timescale: str = "1ns") -> str:
    return (
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "top") (DIVIDER .) '
        f"(TIMESCALE {timescale})\n" + "".join(cells) + ")\n"
    )


def _four_entries_text() -> str:
    return "\n      ".join(_entry_text(c) for c in _ENTRIES)


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _sources(tmp_path: Path, top: str = _TOP, cell: str = _CELL) -> list[str]:
    return [
        _write(tmp_path / "cellx.v", _TS + cell),
        _write(tmp_path / "top.v", _TS + top),
    ]


def _apply(tmp_path: Path, sdf: str, sources: list[str], **kwargs):
    return wrapper._apply_sdf_cond_wrapper(
        _write(tmp_path / "route.sdf", sdf),
        sources,
        kwargs.pop("scope", "top"),
        str(tmp_path / "out"),
        top=kwargs.pop("top", "top"),
        nested=kwargs.pop("nested", False),
        build_args=[],
    )


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def test_a_cond_only_instance_is_wrapped_in_build_copies(tmp_path):
    sources = _sources(tmp_path)
    step = _apply(tmp_path, _sdf(_four()), sources)

    assert step.uncovered == [] and len(step.carried) == 1
    record = step.carried[0]
    assert (record["instance"], record["celltype"]) == ("u", "cellx")
    assert record["wrapper"] == "klt_cond_wrap_cellx_u"
    assert record["arcs"] == [
        {"from": "A", "to": "Y", "paths": 2},
        {"from": "B", "to": "Y", "paths": 2},
    ]
    # The caller's files are untouched; the scope module's copy retypes the
    # instance in place and the wrapper module file is appended.
    assert _read(sources[1]) == _TS + _TOP
    assert step.sources[0] == sources[0] and step.sources[1:] == [
        record["netlist"],
        record["file"],
    ]
    netlist = _read(record["netlist"])
    assert "klt_cond_wrap_cellx_u u (.A(a), .B(b), .Y(y));" in netlist
    assert netlist.replace("klt_cond_wrap_cellx_u u (", "cellx u (") == _TS + _TOP
    assert _read(record["file"]) == (
        "// Generated by klt functional-verification -- do not edit.\n"
        "// Conditional-path wrapper (issue #11246) for cellx instance u:\n"
        "// Icarus applies no COND-wrapped IOPATH, so the instance's SDF delays\n"
        "// are carried by the `if` module paths below, around the cell model.\n"
        "module klt_cond_wrap_cellx_u (output Y, input A, input B);\n"
        "  timeunit 1ns;\n"
        "  timeprecision 1ps;\n"
        "  cellx klt_cond_inner (.Y(Y), .A(A), .B(B));\n"
        "  specify\n"
        "    if (~B) (A => Y) = (0.030:0.032:0.034, 0.026:0.027:0.028);\n"
        "    if (B) (A => Y) = (0.020:0.022:0.024, 0.016:0.018:0.020);\n"
        "    if (~A) (B => Y) = (0.028:0.029:0.030, 0.025:0.026:0.027);\n"
        "    if (A) (B => Y) = (0.020:0.021:0.022, 0.018:0.019:0.020);\n"
        "  endspecify\n"
        "endmodule\n\n"
    )
    # The annotation copy loses the entries and names the wrapper instead.
    assert _read(step.sdf_path) == (
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "top") (DIVIDER .) (TIMESCALE 1ns)\n'
        '  (CELL (CELLTYPE "klt_cond_wrap_cellx_u") (INSTANCE u)\n'
        "    )\n)\n"
    )


def test_the_wrapper_takes_the_sdf_timescale_unit(tmp_path):
    step = _apply(tmp_path, _sdf(_four(), timescale="100ps"), _sources(tmp_path))
    text = _read(step.carried[0]["file"])
    assert "  timeunit 100ps;\n  timeprecision 100fs;\n" in text


#: The shapes a flattened netlist gives a leaf cell (issue #11653; the
#: curator's table): the Verilog declaration, the SDF spelling, the wrapper.
_ESCAPED = [
    ("\\u_blk/_1_ ", "u_blk\\/_1_", "u_blk__1_"),
    ("\\q_reg[0] ", "q_reg\\[0\\]", "q_reg_0_"),
    ("u$1", "u\\$1", "u$1"),
    ("\\u ", "\\u", "u"),
    ("u", "\\u", "u"),
    ("\\u$1 ", "u\\$1", "u$1"),
]


def _top_declaring(instance: str) -> str:
    """``_TOP`` with its instance declared as written ``instance``."""
    return _TOP.replace("cellx u (", f"cellx {instance}(")


@pytest.mark.parametrize(("declared", "spelled", "suffix"), _ESCAPED)
def test_an_escaped_instance_name_is_wrapped_in_place(
    tmp_path, declared, spelled, suffix
):
    top = _top_declaring(declared)
    sources = _sources(tmp_path, top=top)
    step = _apply(tmp_path, _sdf(_four(spelled)), sources)

    assert step.uncovered == [] and len(step.carried) == 1
    record = step.carried[0]
    # The report names the SDF's spelling; the wrapper's name is plain.
    assert (record["instance"], record["wrapper"]) == (
        spelled,
        f"klt_cond_wrap_cellx_{suffix}",
    )
    assert record["arcs"] == [
        {"from": "A", "to": "Y", "paths": 2},
        {"from": "B", "to": "Y", "paths": 2},
    ]
    # Only the module-type token changes: the instance keeps the name it
    # was declared by, and the caller's file is untouched.
    netlist = _read(record["netlist"])
    assert f"klt_cond_wrap_cellx_{suffix} {declared}(" in netlist
    assert (
        netlist.replace(
            f"klt_cond_wrap_cellx_{suffix} {declared}(", f"cellx {declared}("
        )
        == _TS + top
    )
    assert _read(sources[1]) == _TS + top
    assert (
        f"module klt_cond_wrap_cellx_{suffix} (output Y, input A, input B);"
        in _read(record["file"])
    )
    copied = _read(step.sdf_path)
    assert f'(CELLTYPE "klt_cond_wrap_cellx_{suffix}") (INSTANCE {spelled})' in copied
    assert "COND" not in copied


@pytest.mark.parametrize(
    ("spelled", "declared"),
    [
        ("q_reg\\[0\\]", "\\q_reg[1] "),
        ("u\\$1", "u_1"),
        ("u_blk\\/_1_", "\\u_blk/_1_ [0] "),
        # One escaped identifier the scope simply does not declare.
        ("sub\\/u", "u"),
    ],
    ids=["another-name", "plain-other-name", "instance-array", "undeclared"],
)
def test_an_escaped_instance_the_scope_does_not_declare_stays(
    tmp_path, spelled, declared
):
    step = _apply(
        tmp_path, _sdf(_four(spelled)), _sources(tmp_path, top=_top_declaring(declared))
    )
    assert step.carried == []
    assert step.uncovered == [
        {
            "instance": spelled,
            "celltype": "cellx",
            "reason": f"cellx {spelled} is not declared once as a plain single "
            "instance in module 'top'",
        }
    ]


def test_two_escaped_instances_whose_names_fold_to_one_wrapper_are_not_both_wrapped(
    tmp_path,
):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "  cellx \\u_blk/_1_ (.A(a), .B(b), .Y(y));\n"
        "  cellx u_blk__1_ (.A(a), .B(b), .Y(y));",
    )
    step = _apply(
        tmp_path,
        _sdf(_four("u_blk\\/_1_"), _four("u_blk__1_")),
        _sources(tmp_path, top=top),
    )
    assert [record["instance"] for record in step.carried] == ["u_blk\\/_1_"]
    assert step.uncovered == [
        {
            "instance": "u_blk__1_",
            "celltype": "cellx",
            "reason": "the wrapper module name 'klt_cond_wrap_cellx_u_blk__1_' is "
            "already taken",
        }
    ]


def test_two_instances_of_one_cell_keep_their_own_delays(tmp_path):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "  cellx u1 (.A(a), .B(b), .Y(y));\n  cellx u2 (.A(a), .B(b), .Y(y));",
    )
    sources = _sources(tmp_path, top=top)
    step = _apply(tmp_path, _sdf(_four("u1"), _four("u2", 0.1)), sources)

    assert [record["wrapper"] for record in step.carried] == [
        "klt_cond_wrap_cellx_u1",
        "klt_cond_wrap_cellx_u2",
    ]
    text = _read(step.carried[0]["file"])
    assert "if (~B) (A => Y) = (0.030:0.032:0.034, 0.026:0.027:0.028);" in text
    assert "if (~B) (A => Y) = (0.13:0.132:0.134, 0.126:0.127:0.128);" in text
    netlist = _read(step.carried[0]["netlist"])
    assert "klt_cond_wrap_cellx_u1 u1 (" in netlist
    assert "klt_cond_wrap_cellx_u2 u2 (" in netlist
    copied = _read(step.sdf_path)
    assert '(CELLTYPE "klt_cond_wrap_cellx_u1") (INSTANCE u1)' in copied
    assert '(CELLTYPE "klt_cond_wrap_cellx_u2") (INSTANCE u2)' in copied
    assert "COND" not in copied


def test_single_value_operands_become_one_path_delay(tmp_path):
    body = "(COND B (IOPATH A Y (0.022:0.022:0.022)))\n(COND ~B (IOPATH A Y 0.032))"
    step = _apply(tmp_path, _sdf(_cell("u", body)), _sources(tmp_path))
    text = _read(step.carried[0]["file"])
    assert "if (B) (A => Y) = (0.022:0.022:0.022);" in text
    assert "if (~B) (A => Y) = (0.032);" in text
    assert step.carried[0]["arcs"] == [{"from": "A", "to": "Y", "paths": 2}]


def test_equivalent_condition_spellings_match(tmp_path):
    body = "(COND B==1'b1 (IOPATH A Y (1) (1)))\n(COND !B (IOPATH A Y (1) (1)))"
    body += "\n(COND (~A) (IOPATH B Y (1) (1)))\n(COND A==1'b1 (IOPATH B Y (1) (1)))"
    step = _apply(tmp_path, _sdf(_cell("u", body)), _sources(tmp_path))
    assert step.uncovered == []
    assert _read(step.carried[0]["file"]).count("=> Y) = (1, 1);") == 4


@pytest.mark.parametrize(
    "sdf",
    [
        _sdf(_cell("u", "(IOPATH A Y (1) (1))")),  # no COND at all
        _sdf(
            _cell("u", "(COND B (IOPATH A Y (1) (1)))\n(IOPATH A Y (1) (1))")
        ),  # twinned
        _sdf(_cell("u", "(COND B (IOPATH A Y))")),  # carries no delay
    ],
)
def test_nothing_is_read_or_written_when_no_cell_needs_a_wrapper(tmp_path, sdf):
    sources = _sources(tmp_path)
    path = _write(tmp_path / "route.sdf", sdf)
    step = wrapper._apply_sdf_cond_wrapper(
        path,
        sources,
        "top",
        str(tmp_path / "out"),
        top="top",
        nested=False,
        build_args=["-g2005"],
    )
    assert step == wrapper._Step(path, sources, [], [])
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "build_args,wrapped",
    [
        (["-gno-specify"], False),
        (["-g", "no-specify"], False),
        (["-gspecify", "-gno-specify"], False),
        (["-gno-specify", "-gspecify"], True),
        (["-I", "-gno-specify"], True),
    ],
)
def test_no_wrapper_is_written_when_specify_paths_are_compiled_out(
    tmp_path, build_args, wrapped
):
    """A wrapper's delays are specify paths (#11246), so under the
    ``-gno-specify`` switch ``options.sdf`` accepts (#11383) they would be
    reported as carried and never applied: the cell is left to the refusal."""
    step = wrapper._apply_sdf_cond_wrapper(
        _write(tmp_path / "route.sdf", _sdf(_four())),
        _sources(tmp_path),
        "top",
        str(tmp_path / "out"),
        top="top",
        nested=False,
        build_args=build_args,
    )
    assert bool(step.carried) is wrapped
    assert (tmp_path / "out").exists() is wrapped
    reasons = [record["reason"] for record in step.uncovered]
    assert [("-gno-specify" in reason) for reason in reasons] == (
        [] if wrapped else [True]
    )


def test_an_unreadable_sdf_is_a_no_op(tmp_path):
    sources = _sources(tmp_path)
    step = wrapper._apply_sdf_cond_wrapper(
        str(tmp_path / "missing.sdf"),
        sources,
        "top",
        str(tmp_path / "out"),
        top="top",
        nested=False,
        build_args=[],
    )
    assert step.sdf_path.endswith("missing.sdf") and step.sources == sources


def test_the_verilog_bench_scope_may_instantiate_the_dut_once(tmp_path):
    sources = _sources(tmp_path)
    bench = _write(
        tmp_path / "tb.v",
        "module tb; reg a, b; wire y; top dut(.a(a), .b(b), .y(y)); endmodule",
    )
    step = _apply(tmp_path, _sdf(_four()), [*sources, bench], nested=True)
    assert step.uncovered == [] and len(step.carried) == 1


def test_the_cocotb_root_scope_may_not_be_instantiated_in_the_sources(tmp_path):
    sources = _sources(tmp_path)
    other = _write(
        tmp_path / "other.v",
        "module other; reg a, b; wire y; top t(.a(a), .b(b), .y(y)); endmodule",
    )
    step = _apply(tmp_path, _sdf(_four()), [*sources, other])
    assert step.carried == []
    assert step.uncovered[0]["reason"] == (
        "module 'top' is instantiated 1 time(s), so its body cannot be rewritten "
        "for one instance"
    )


def test_a_scoped_submodule_instantiated_once_is_wrapped(tmp_path):
    inner = _TOP.replace("top (a, b, y)", "inner (a, b, y)")
    outer = (
        "module top (a, b, y);\n  input a;\n  input b;\n  output y;\n"
        "  inner i (.a(a), .b(b), .y(y));\nendmodule\n"
    )
    sources = [
        _write(tmp_path / "cellx.v", _TS + _CELL),
        _write(tmp_path / "top.v", _TS + inner + outer),
    ]
    step = _apply(tmp_path, _sdf(_four()), sources, scope="inner", top="top")
    assert step.uncovered == [] and step.carried[0]["instance"] == "u"


def test_an_unreadable_source_is_skipped(tmp_path):
    sources = _sources(tmp_path)
    step = _apply(tmp_path, _sdf(_four()), [*sources, str(tmp_path / "absent.v")])
    assert step.uncovered == [] and len(step.sources) == 4


def test_the_report_lists_the_wrappers_only_when_there_are_any(tmp_path):
    assert wrapper._cond_wrapper_report([], None) == {}
    report = wrapper._cond_wrapper_report(
        [
            {
                "instance": "u",
                "celltype": "cellx",
                "wrapper": "w",
                "arcs": [{"from": "A", "to": "Y", "paths": 2}],
                "netlist": _write(tmp_path / "top.v", _TOP),
                "file": _write(tmp_path / "w.v", _CELL),
            }
        ],
        None,
    )["cond_path_wrappers"][0]
    assert (report["instance"], report["celltype"], report["wrapper"]) == (
        "u",
        "cellx",
        "w",
    )
    assert report["arcs"] == [{"from": "A", "to": "Y", "paths": 2}]
    assert (
        report["netlist"]["path"] is None and report["netlist"]["scope"] == "external"
    )
    assert report["netlist"]["sha256"].startswith("sha256:")
    assert report["file"]["sha256"].startswith("sha256:")


def test_the_annotation_report_carries_the_wrappers_and_their_unit(tmp_path):
    sdf = {
        "file": "x",
        "file_sha256": "0" * 64,
        "corner": "typ",
        "entries": "all",
        "timescale": "1ns",
        "time_unit": None,
    }
    plain = _sdf_annotation_report(sdf, None, {}, {}, [])
    assert "cond_path_wrappers" not in plain and plain["time_unit"] is None
    records = [
        {
            "instance": "u",
            "celltype": "cellx",
            "wrapper": "w",
            "arcs": [],
            "netlist": _write(tmp_path / "top.v", _TOP),
            "file": _write(tmp_path / "w.v", _CELL),
        }
    ]
    sdf["cond_wrappers"] = records
    wrapped = _sdf_annotation_report(sdf, None, {}, {}, [])
    assert [entry["instance"] for entry in wrapped["cond_path_wrappers"]] == ["u"]
    assert wrapped["time_unit"] == "1ns"
    sdf["time_unit"] = "1ps"
    assert _sdf_annotation_report(sdf, None, {}, {}, [])["time_unit"] == "1ps"


def test_annotation_report_locates_generated_files_under_an_ignored_anchor(tmp_path):
    repo = _repo(tmp_path / "repo", gitignore="scratch/\n.klt/\n")
    anchor = repo / "scratch"
    out = anchor / ".klt" / "functional-verification"
    out.mkdir(parents=True)
    sdf = {
        "file": _write(anchor / "route.sdf", _sdf(_four())),
        "file_sha256": hashlib.sha256((anchor / "route.sdf").read_bytes()).hexdigest(),
        "corner": "typ",
        "entries": "all",
        "interconnect_delays": {"total": 1, "non_zero": 1, "unclassified": 0},
        "cond_wrappers": [
            {
                "instance": "u",
                "celltype": "cellx",
                "wrapper": "w",
                "arcs": [],
                "netlist": _write(out / "top.v", _TOP),
                "file": _write(out / "w.v", _CELL),
            }
        ],
    }
    rewrites = [{"port": "y", "bits": 2, "file": _write(out / "concat.v", _TOP)}]

    report = _sdf_annotation_report(
        sdf, find_checkout_root(anchor), {}, {}, [], rewrites
    )

    assert report["interconnect_delays"] == {
        "total": 1,
        "non_zero": 1,
        "unclassified": 0,
    }
    assert report["model_path_delays_in_force"] is None
    wrapped = report["cond_path_wrappers"][0]
    concat = report["output_assign_rewritten"][0]["file"]
    for envelope, name in zip(
        (wrapped["netlist"], wrapped["file"], concat),
        ("top.v", "w.v", "concat.v"),
        strict=True,
    ):
        assert envelope == {
            "path": None,
            "scope": "external",
            "sha256": "sha256:" + hashlib.sha256((out / name).read_bytes()).hexdigest(),
            "request_dir_path": (out / name).relative_to(anchor).as_posix(),
        }
    assert report["file"]["scope"] == "external"
    assert "request_dir_path" not in report["file"]


# -- the pipeline -------------------------------------------------------------


def test_prepare_sdf_annotation_hands_back_the_wrappers(tmp_path):
    sources = _sources(tmp_path)
    path = _write(tmp_path / "route.sdf", _sdf(_four()))
    sdf = {"file": path, "entries": "all", "corner": "typ"}
    prepared = prepare_sdf_annotation(
        sdf,
        engine_version="13.0",
        sources=sources,
        hdl_toplevel="top",
        verilog_tb=None,
        parameters={},
        user_build_args=[],
        output_dir=str(tmp_path / "out"),
        pre_dropped_counts={},
        pre_dropped_arcs={},
    )
    assert [record["wrapper"] for record in sdf["cond_wrappers"]] == [
        "klt_cond_wrap_cellx_u"
    ]
    # The DUT wrapper and the annotation shim still follow the sources.
    assert [Path(source).name for source in prepared.sources[-3:]] == [
        "klt_sdf_cond_wrappers.v",
        "klt_sdf_dut_wrapper.v",
        "klt_sdf_annotate.v",
    ]
    assert "COND" not in _read(prepared.sdf_paths[0])
    assert prepared.vvp_args == []
