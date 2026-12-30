"""Per-CELL IOPATH overwrite accounting and opt-in bounds (issue #12090)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_sdf import _resolve_sdf_option
from klayout_tools.functional_verification_sdf_bounds import prepare_iopath_bounds
from klayout_tools.signoff_sdf_delay import sdf_delay_refusal
from test_functional_verification_sdf_ifnone_edge import _CELL_MODELS_V, _NETLIST_V

_BUF = {"celltype": "klt_buf", "from": "A", "to": "Z"}
_XOR = {"celltype": "klt_xor2", "from": "A1", "to": "Z"}
_DUPLICATES = "(IOPATH A Z (5.0) (6.0)) (IOPATH A Z (2.0) (3.0))"


def _cell(name, instance, entries):
    return (
        f'(CELL (CELLTYPE "{name}") (INSTANCE {instance}) (DELAY (ABSOLUTE {entries})))'
    )


def _sdf(*cells):
    return (
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "edge_top") (TIMESCALE 1ns)\n'
        + "\n".join(cells)
        + ")"
    )


def _prepare(tmp_path, text, *, models=_CELL_MODELS_V, enabled=True, corner="typ"):
    source = tmp_path / "cells.v"
    source.write_text(models)
    original = tmp_path / "in.sdf"
    original.write_text(text)
    options = {"entries": "all", "corner": corner, "bound_iopaths": enabled}
    counts, arcs = {}, {}
    path, sources = prepare_iopath_bounds(
        options, str(original), [str(source)], str(tmp_path), counts, arcs
    )
    assert source.read_text() == models
    assert original.read_text() == text
    return Path(path).read_text(), Path(sources[0]).read_text(), counts, arcs, options


def test_validation_requires_boolean(tmp_path):
    (tmp_path / "in.sdf").touch()
    for value in ("false", 1, None):
        with pytest.raises(FunctionalVerificationError, match="bound_iopaths"):
            _resolve_sdf_option(
                {"file": "in.sdf", "bound_iopaths": value}, "icarus", str(tmp_path)
            )


def test_default_reports_overwrite_once_per_affected_cell_arc(tmp_path):
    data = _sdf(*[_cell("klt_buf", i, _DUPLICATES) for i in ("u1", "u2")])
    text, model, counts, arcs, _ = _prepare(tmp_path, data, enabled=False)
    assert (text, model) == (data, _CELL_MODELS_V)
    assert counts == {"iopath_overwritten": 2}
    assert arcs == {"iopath_overwritten": [_BUF]}


@pytest.mark.parametrize("enabled", [False, True])
def test_separate_cells_and_equivalent_repeats_have_no_overwrite(tmp_path, enabled):
    data = _sdf(
        _cell("klt_buf", "one", "(IOPATH A Z (2)) (IOPATH A Z (2.00:2:2) (2e0))"),
        _cell("klt_buf", "two", "(IOPATH A Z (7.0))"),
    )
    text, model, counts, arcs, _ = _prepare(tmp_path, data, enabled=enabled)
    assert (text, model, counts, arcs) == (data, _CELL_MODELS_V, {}, {})


def test_selected_corner_and_instance_are_independent(tmp_path):
    data = _sdf(
        _cell("klt_buf", "one", _DUPLICATES),
        _cell("klt_buf", "two", "(IOPATH A Z (1:9:15)) (IOPATH A Z (1:3:16))"),
    )
    text, model, counts, arcs, _ = _prepare(tmp_path, data)
    assert text == _sdf(
        _cell("klt_buf", "one", "(IOPATH A Z (5.0) (6.0)) "),
        _cell("klt_buf", "two", "(IOPATH A Z (9) (9)) "),
    )
    assert model == _CELL_MODELS_V
    assert counts == {"iopath_bounded": 2}
    assert arcs == {"iopath_bounded": [_BUF]}


@pytest.mark.parametrize("enabled", [False, True])
def test_distinct_supported_input_edges_do_not_compete(tmp_path, enabled):
    data = _sdf(
        _cell(
            "klt_xor2", "one", "(IOPATH (posedge A1) Z (2)) (IOPATH (negedge A1) Z (5))"
        )
    )
    models = _CELL_MODELS_V.replace("ifnone", "")
    assert _prepare(tmp_path, data, models=models, enabled=enabled)[:4] == (
        data,
        models,
        {},
        {},
    )


def test_unknown_cells_pins_and_ambiguous_specify_paths_are_left_alone(tmp_path):
    data = _sdf(
        _cell("unknown", "one", _DUPLICATES),
        _cell("klt_buf", "two", _DUPLICATES.replace(" A ", " B ")),
        _cell("klt_xor2", "three", "(IOPATH A1 Z (9))"),
    )
    models = _CELL_MODELS_V.replace(
        "// specify_block_begin", "(unknown+term => Z) = 1;"
    )
    assert _prepare(tmp_path, data, models=models)[:4] == (data, models, {}, {})


def test_unhandled_instance_prevents_a_shared_model_edit(tmp_path):
    data = _sdf(
        _cell("klt_xor2", "one", "(IOPATH A1 Z (3))"),
        _cell("klt_xor2", "two", "(IOPATH A1 Z (1::3))"),
    )
    assert _prepare(tmp_path, data)[:4] == (data, _CELL_MODELS_V, {}, {})


def test_conditional_bound_includes_condelse_and_each_output_transition(tmp_path):
    entries = (
        "(COND ~A2 (IOPATH (posedge A1) Z (9) (1))) "
        "(CONDELSE (IOPATH (negedge A1) Z (3) (8)))"
    )
    text, model, counts, arcs, opt = _prepare(
        tmp_path, _sdf(_cell("klt_xor2", "x", entries))
    )
    assert "(IOPATH A1 Z (9) (8))" in text
    assert text.count("IOPATH") == 1
    assert "(A1 => Z) = 0;" in model
    assert "negedge A2 =>" in model
    assert (counts, arcs) == ({"iopath_bounded": 1}, {"iopath_bounded": [_XOR]})
    assert opt["iopath_bound_report"] == {
        "bound": "max",
        "merged_arcs": [_XOR],
        "rewritten_arcs": [_XOR],
    }


_BENCH = """\
`timescale 1ns/1ps
module tb;
    reg a, b, s;
    wire y, m, w;
    edge_top dut(.a(a), .b(b), .s(s), .y(y), .m(m), .w(w));
    always @(y) if ($time >= 20) $display("xor %b %0d", y, $time);
    always @(w) if ($time >= 20) $display("buf %b %0d", w, $time);
    initial begin
        a = 0; b = 0; s = 0;
        #20 a = 1;
        #40 a = 0;
        #40 $display("DONE"); $finish;
    end
endmodule
"""


def _live(tmp_path, entries, sdf_options):
    sources = {"cells.v": _CELL_MODELS_V, "edge_top.v": _NETLIST_V, "tb.v": _BENCH}
    for name, raw in sources.items():
        (tmp_path / name).write_text("`timescale 1ns/1ps\n" + raw)
    text = _sdf(
        _cell("klt_buf", "u_buf", entries),
        _cell("klt_xor2", "u_xor", entries.replace(" A ", " A1 ")),
    )
    (tmp_path / "route.sdf").write_text(text)
    request = tmp_path / "req.json"
    request.write_text(
        json.dumps(
            {
                "engine": "icarus",
                "sources": list(sources),
                "hdl_toplevel": "edge_top",
                "testbench": {
                    "verilog_top": "tb",
                    "dut_instance": "tb.dut",
                    "pass_marker": "DONE",
                },
                "options": {"sdf": {"file": "route.sdf", **sdf_options}},
            }
        )
    )
    report = run_functional_verification(str(request))
    assert report["status"] == "pass"
    assert (tmp_path / "route.sdf").read_text() == text
    for name, raw in sources.items():
        assert (tmp_path / name).read_text() == "`timescale 1ns/1ps\n" + raw
    return report, Path(report.local_paths["test_log"]).read_text().splitlines()


@SKIP_NO_ICARUS
def test_live_default_keeps_last_entry_and_dropped_xor(tmp_path):
    report, log = _live(tmp_path, _DUPLICATES, {})
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] and sdf["partial"]
    assert "bound_iopaths" not in sdf
    assert sdf["dropped"]["iopath_overwritten"]["arcs"] == [_BUF]
    assert sdf["dropped"]["iopath_ifnone_edge_modpath"]["arcs"] == [_XOR]
    assert {"xor 1 20", "xor 0 60", "buf 1 22", "buf 0 63"} <= set(log)


@SKIP_NO_ICARUS
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("corner", "rise", "fall"), [("min", 2, 1), ("typ", 5, 7), ("max", 9, 11)]
)
def test_live_bound_times_rise_and_fall_on_both_models(
    tmp_path, reverse, corner, rise, fall
):
    entries = ["(IOPATH A Z (4:5:9) (1:3:8))", "(IOPATH A Z (2:3:7) (4:7:11))"]
    report, log = _live(
        tmp_path,
        " ".join(entries[::-1] if reverse else entries),
        {
            "corner": corner,
            "bound_iopaths": True,
        },
    )
    assert {
        f"{name} {level} {time}"
        for name in ("buf", "xor")
        for level, time in ((1, 20 + rise), (0, 60 + fall))
    } <= set(log)
    sdf = report["environment"]["sdf"]
    assert sdf["bound_iopaths"] == {
        "bound": "min" if corner == "min" else "max",
        "merged_arcs": [_BUF, _XOR],
        "rewritten_arcs": [_XOR],
    }
    assert sdf["partial"] and sdf["dropped"].keys() == {"iopath_bounded"}
    assert sdf_delay_refusal("functional-verification", {}, report) is None
    refusal = sdf_delay_refusal(
        "functional-verification", {"require_sdf_delay_complete": True}, report
    )
    assert refusal[3]["sdf_delay_dropped"] == [{"class": "iopath_bounded", "count": 2}]


def test_partially_populated_entries_only_overwrite_shared_transitions(tmp_path):
    rise = "(IOPATH A Z (4) ())"
    fall = "(IOPATH A Z () (7))"
    data = _sdf(_cell("klt_buf", "one", rise + fall))
    assert _prepare(tmp_path, data, enabled=False)[2] == {}
    data = _sdf(_cell("klt_buf", "one", rise + fall + "(IOPATH A Z () (2))"))
    assert _prepare(tmp_path, data, enabled=False)[2] == {"iopath_overwritten": 1}
    text, _, counts, _, _ = _prepare(tmp_path, data)
    assert counts == {"iopath_bounded": 1}
    assert text.count("IOPATH") == 1
    assert "(IOPATH A Z (4) (7))" in text


def test_full_connection_compares_the_matching_terminals(tmp_path):
    models = _CELL_MODELS_V.replace("(A => Z)", "(A, B *> Z)").replace(
        "input A;", "input A, B;"
    )
    data = _sdf(_cell("klt_buf", "one", _DUPLICATES + "(IOPATH B Z (1))"))
    assert _prepare(tmp_path, data, enabled=False, models=models)[3] == {
        "iopath_overwritten": [_BUF]
    }
    text, _, _, arcs, _ = _prepare(tmp_path, data, models=models)
    assert arcs == {"iopath_bounded": [_BUF]}
    assert text.count("IOPATH") == 2 and "(IOPATH B Z (1))" in text


@pytest.mark.parametrize(
    "unsupported",
    [
        "(COND INVALID_PIN (IOPATH A1 Z (19)))",
        "(IOPATH A1 Z (1) (2) (3) (4))",  # invalid transition layout
        "(IOPATH (01 A1) Z (8))",  # unknown edge syntax
        "(IOPATH A1[0] Z (3))",
    ],
)
def test_one_unsupported_sibling_keeps_the_original_model(tmp_path, unsupported):
    data = _sdf(_cell("klt_xor2", "one", "(IOPATH A1 Z (3))" + unsupported))
    assert _prepare(tmp_path, data)[:4] == (data, _CELL_MODELS_V, {}, {})


@pytest.mark.parametrize("instance", ["one", "*"])
def test_overlapping_cell_blocks_keep_the_model_and_sdf(tmp_path, instance):
    data = _sdf(
        _cell("klt_xor2", "one", "(IOPATH A1 Z (3))"),
        _cell("klt_xor2", instance, "(IOPATH A1 Z (9))"),
    )
    assert _prepare(tmp_path, data)[:4] == (data, _CELL_MODELS_V, {}, {})


def test_include_dependent_source_stays_in_its_original_directory(tmp_path):
    models = '`include "cell_config.vh"\n' + _CELL_MODELS_V
    data = _sdf(_cell("klt_xor2", "u", "(IOPATH A1 Z (9))"))
    assert _prepare(tmp_path, data, models=models)[:4] == (data, models, {}, {})


def test_request_can_reuse_a_generated_filename(tmp_path):
    source = tmp_path / "cells.v"
    source.write_text(_CELL_MODELS_V)
    original = tmp_path / "klt_sdf_bounded.sdf"
    data = _sdf(_cell("klt_buf", "u", _DUPLICATES))
    original.write_text(data)
    options = {
        "file": str(original),
        "entries": "all",
        "corner": "typ",
        "bound_iopaths": True,
    }
    output, _ = prepare_iopath_bounds(
        options, str(original), [str(source)], str(tmp_path), {}, {}
    )
    assert original.read_text() == data
    assert Path(output).read_text().count("IOPATH") == 1


@SKIP_NO_ICARUS
def test_twinless_condition_keeps_refusal_by_default_and_times_the_opt_in(tmp_path):
    entries = "(COND A (IOPATH A Z (9) (2))) (CONDELSE (IOPATH A Z (1) (7)))"
    with pytest.raises(FunctionalVerificationError, match="unconditional"):
        _live(tmp_path, entries, {})
    report, log = _live(tmp_path, entries, {"bound_iopaths": True})
    assert {"xor 1 29", "xor 0 67", "buf 1 29", "buf 0 67"} <= set(log)
    assert report["environment"]["sdf"]["dropped"].keys() == {"iopath_bounded"}


def test_merge_across_absolute_groups_preserves_other_entries_and_cleans_empty_wrappers(
    tmp_path,
):
    data = _sdf("""(CELL (CELLTYPE "klt_buf") (INSTANCE one)
      (DELAY (ABSOLUTE (IOPATH A Z (4) (2)))
             (ABSOLUTE /* only this arc */ (IOPATH A Z (1) (3))))
      (DELAY (ABSOLUTE (IOPATH A Z (5) (7))))
      (DELAY (ABSOLUTE (IOPATH A Z (7) (6)) (INTERCONNECT B Z (1)))))""")
    text, _, counts, _, _ = _prepare(tmp_path, data)
    assert "(IOPATH A Z (7) (7))" in text
    assert "(INTERCONNECT B Z (1))" in text
    assert text.count("ABSOLUTE") == 2 and text.count("(DELAY ") == 2
    assert counts == {"iopath_bounded": 1}


def test_mixed_transition_layouts_compare_turnoff_and_unknown_transitions(tmp_path):
    short = "(IOPATH A Z (7) (3))"
    six = "(IOPATH A Z (7) (3) (4) (7) (4) (3))"
    twelve = "(IOPATH A Z (7) (3) (7) (7) (3) (3) (7) (7) (3) (3) (7) (3))"
    equivalent = _sdf(_cell("klt_buf", "one", short + twelve))
    assert _prepare(tmp_path, equivalent, enabled=False)[2] == {}
    data = _sdf(_cell("klt_buf", "one", short + six + twelve))
    assert _prepare(tmp_path, data, enabled=False)[2] == {"iopath_overwritten": 1}
    text, _, counts, _, _ = _prepare(tmp_path, data)
    assert "(IOPATH A Z (7) (3) (7) (7) (4) (3) (7) (7) (3) (3) (7) (3))" in text
    assert text.count("IOPATH") == 1
    assert counts == {"iopath_bounded": 1}
