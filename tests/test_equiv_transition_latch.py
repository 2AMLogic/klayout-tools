"""Level-sensitive latches in the ``"yosys-sequential"`` engine's
register-transition check (issue #12095): the rewrite of a latch into a stored
value and a next value, as a pure function over the analysis export, and the
verdicts it gives with real Yosys. ``tests/test_equiv_transition_latch_sky130.py``
runs the same against ``latch_map`` netlists.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_transition import ANALYSIS_SCRIPT
from klayout_tools.equiv_transition_latch import input_kind, model_latches
from klayout_tools.equiv_transition_map import plan
from klayout_tools.equiv_transition_miter import LATCH_TYPE, build_miter
from test_equiv_opaque_cut_two_state import _request as _cut_request
from test_equiv_opaque_cut_two_state import _top as _cut_top
from test_equiv_transition import _request
from test_equiv_transition_first import _options
from test_equiv_transition_groups import _run
from test_equiv_transition_inversion import _SHIFT, _SHIFT_MAPPED
from test_equiv_transition_inversion import _run as _run_mapped

needs_yosys = pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")

_PORTS = {
    "d": {"direction": "input", "bits": [2]},
    "en": {"direction": "input", "bits": [3]},
    "y": {"direction": "output", "bits": [4]},
}


def _cell(kind: str, output: str, **pins: int) -> dict:
    directions = {name: "output" if name == output else "input" for name in pins}
    connections = {name: [bit] for name, bit in pins.items()}
    return {"type": kind, "port_directions": directions, "connections": connections}


def _latch(q: int, d: int, e: int, kind: str = "$_DLATCH_P_") -> dict:
    return _cell(kind, "Q", D=d, E=e, Q=q)


def _module(cells: dict, names: dict, ports: dict = _PORTS) -> dict:
    netnames = {name: {"hide_name": 0, "bits": bits} for name, bits in names.items()}
    return {"ports": copy.deepcopy(ports), "cells": cells, "netnames": netnames}


def _one_latch(kind: str) -> dict:
    """``y = latch(d, en) & d``, the latch being ``l`` on bit 5."""

    cells = {
        "latch": _latch(5, 2, 3, kind),
        "and": _cell("$_AND_", "Y", A=5, B=2, Y=4),
    }
    return _module(cells, {"l": [5]})


def _document(gold: dict, gate: dict) -> dict:
    return {"modules": {"gold": gold, "gate": gate}}


@pytest.mark.parametrize("kind", ["$_DLATCH_P_", "$_DLATCH_N_"])
def test_a_latch_becomes_a_stored_value_and_a_next_value(kind):
    module = _one_latch(kind)

    assert model_latches(_document(module, _one_latch(kind))) is None

    cells = module["cells"]
    mux = cells["$klt_latch_output.latch"]
    output = mux["connections"]["Y"][0]
    assert output != 5
    # Readers move to the next value; the names stay with the stored one.
    assert cells["and"]["connections"]["A"] == [output]
    assert module["netnames"]["l"]["bits"] == [5]
    state = cells["latch"]
    assert state["type"] == LATCH_TYPE
    assert state["connections"]["Q"] == [5]
    enable = state["connections"]["E"]
    assert mux["connections"] == {"A": [5], "B": [2], "S": enable, "Y": [output]}
    inverter = cells.get("$klt_latch_enable.latch")
    if kind == "$_DLATCH_P_":
        assert inverter is None and enable == [3]
    else:
        assert inverter["type"] == "$_NOT_"
        assert inverter["connections"] == {"A": [3], "Y": enable}


def test_an_output_port_on_a_latch_reads_its_next_value():
    module = _module({"latch": _latch(4, 2, 3)}, {"y": [4]})

    assert model_latches(_document(module, copy.deepcopy(module))) is None

    mux = module["cells"]["$klt_latch_output.latch"]
    assert module["ports"]["y"]["bits"] == mux["connections"]["Y"]
    assert module["cells"]["latch"]["connections"]["Q"] == [4]


def test_opposite_enable_polarities_pair_and_compare_both_latch_inputs():
    document = _document(_one_latch("$_DLATCH_N_"), _one_latch("$_DLATCH_P_"))
    assert model_latches(document) is None

    mapped = plan(document)

    assert not isinstance(mapped, str)
    miter, comparisons = build_miter(mapped.gold, mapped.gate, mapped.pairs)
    assert [c.label for c in comparisons] == [
        "out.y[0]",
        "reg.l[0].D",
        "reg.l[0].E",
    ]
    assert "state_0" in miter["equiv_transition"]["ports"]
    assert input_kind(mapped.pairs) == "flip-flop and latch"
    assert input_kind([]) == "flip-flop"


@pytest.mark.parametrize(
    "cells, names",
    [
        ({"a": _latch(5, 5, 3)}, {"a": [5]}),
        (
            {"a": _latch(5, 2, 6), "g": _cell("$_AND_", "Y", A=5, B=3, Y=6)},
            {"a": [5]},
        ),
        (
            {"a": _latch(5, 6, 3), "b": _latch(6, 5, 2, "$_DLATCH_N_")},
            {"a": [5], "b": [6]},
        ),
    ],
    ids=["data", "enable", "two-latches"],
)
def test_a_combinational_loop_through_a_latch_is_refused(cells, names):
    module = _module(cells, names)

    reason = model_latches(_document(module, _one_latch("$_DLATCH_P_")))

    through = ", ".join(f"{name}[0]" for name in names)
    assert reason == (
        f"a combinational loop runs through transparent latch {through} in gold, "
        "so a latch output is not a function of the stored state"
    )


def test_a_loop_without_a_latch_in_it_is_refused_as_logic():
    cells = {
        "a": _latch(5, 2, 3),
        "g": _cell("$_AND_", "Y", A=7, B=2, Y=6),
        "h": _cell("$_NOT_", "Y", A=6, Y=7),
    }
    reason = model_latches(
        _document(_module(cells, {"a": [5]}), _one_latch("$_DLATCH_P_"))
    )

    assert reason.startswith("a combinational loop runs through logic in gold")


def test_a_flip_flop_between_latches_breaks_the_loop():
    cells = {
        "a": _latch(5, 6, 3),
        "f": _cell("$_DFF_P_", "Q", C=3, D=5, Q=6),
    }
    module = _module(cells, {"a": [5], "f": [6]})

    assert model_latches(_document(module, copy.deepcopy(module))) is None


@pytest.mark.parametrize("kind", ["$_DLATCH_PP0_", "$_DLATCHSR_PPP_", "$_SR_PP_"])
def test_latches_with_set_or_reset_are_left_for_the_map_to_refuse(kind):
    module = _module({"a": _latch(5, 2, 3, kind)}, {"a": [5]})
    document = _document(module, copy.deepcopy(module))
    before = copy.deepcopy(document)

    assert model_latches(document) is None

    assert document == before
    assert plan(document) == f"cell 'a' of type {kind} is not modelled"


@pytest.mark.parametrize(
    "document", [{}, {"modules": []}, {"modules": {"gold": {"cells": {"a": 1}}}}]
)
def test_a_malformed_export_is_left_for_the_map_to_report(document):
    assert model_latches(document) is None


# --- Verdicts with real Yosys -------------------------------------------------


def _top(body: str) -> str:
    return (
        "module top(input clk, input rst, input en, input d, output y);\n"
        f"{body}\nendmodule\n"
    )


def _check(tmp_path, gold: str, gate: str, **options) -> dict:
    request = _request(tmp_path, gold, gate)
    return run_equiv(_options(request, transition_first=True, **options))


_GATED = _top(
    "  reg en_l, q;\n"
    "  always @* if (!clk) en_l = en;\n"
    "  wire gclk = clk & en_l;\n"
    "  always @(posedge gclk) q <= d;\n"
    "  assign y = q;"
)

#: The same latch opening, written through an inverted enable.
_INVERTED = _GATED.replace("if (!clk)", "if (nclk)").replace(
    "reg en_l, q;", "reg en_l, q; wire nclk = ~clk;"
)
_BUFFERED = _GATED.replace(
    "wire gclk = clk & en_l;",
    "wire en_b; buf(en_b, en_l); wire gclk = clk & en_b;",
)
#: With the latch also at a port: without it a fault can be unobservable (a
#: bypassed latch keeps no reader; a flip-flop gates the clock as the latch
#: does).
_OBSERVED = _GATED.replace("output y);", "output y, output lo);").replace(
    "assign y = q;", "assign y = q; assign lo = en_l;"
)


@needs_yosys
@pytest.mark.parametrize(
    "gold, gate",
    [
        (_GATED, _GATED),
        (_GATED.replace("!clk", "clk"), _GATED.replace("!clk", "clk")),
        (_GATED, _INVERTED),
        (_GATED, _BUFFERED),
    ],
    ids=["low", "high", "inverted-enable", "buffered"],
)
def test_a_latch_clock_gate_is_proven(tmp_path, gold, gate):
    report = _check(tmp_path, gold, gate)

    assert report["status"] == "equivalent"
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["registers"] == {"gold": 2, "gate": 2, "mapped": 2}
    assert check["register_types"] == {"$_DFF_P_": 1, "$_DLATCH_": 1}
    assert check["compared"] == {"output_bits": 1, "register_input_bits": 4}
    assert "flip-flop and latch input bit(s)" in report["diagnostics"][-1]["message"]


@needs_yosys
def test_logic_is_compared_with_the_latch_transparent(tmp_path):
    body = "  reg q;\n  always @* if (en) q = d;\n  (* keep *) wire k = q;\n"
    gold = _top(body + "  assign y = en & q;")

    # Open, `q` follows `d`; closed, the AND is low either way.
    (tmp_path / "same").mkdir()
    report = _check(tmp_path / "same", gold, _top(body + "  assign y = en & d;"))
    assert report["transition_check"]["status"] == "proven"

    (tmp_path / "differs").mkdir()
    report = _check(tmp_path / "differs", gold, _top(body + "  assign y = d;"))
    assert report["status"] != "equivalent"
    assert report["transition_check"]["violations"] == ["out.y[0]"]


@needs_yosys
@pytest.mark.parametrize(
    "pattern, replacement, violation",
    [
        ("if (!clk)", "if (clk)", "reg.en_l[0].E"),
        ("en_l = en;", "en_l = d;", "reg.en_l[0].D"),
        ("if (!clk)", "if (!clk & d)", "reg.en_l[0].E"),
        ("wire gclk = clk & en_l;", "wire gclk = clk & en;", "reg.q[0].C"),
    ],
    ids=["polarity", "data", "enable-logic", "bypassed"],
)
def test_a_latch_fault_is_not_proven(tmp_path, pattern, replacement, violation):
    assert pattern in _OBSERVED

    report = _check(tmp_path, _OBSERVED, _OBSERVED.replace(pattern, replacement))

    assert report["status"] != "equivalent"
    assert report["transition_check"]["status"] == "not_proven"
    assert violation in report["transition_check"]["violations"]


@needs_yosys
@pytest.mark.parametrize(
    "pattern, replacement",
    [
        ("always @* if (!clk) en_l = en;", "always @(posedge clk) en_l <= en;"),
        ("always @(posedge gclk) q <= d;", "always @* if (gclk) q = d;"),
    ],
    ids=["latch-to-flip-flop", "flip-flop-to-latch"],
)
def test_a_latch_is_not_a_flip_flop(tmp_path, pattern, replacement):
    assert pattern in _OBSERVED

    report = _check(tmp_path, _OBSERVED, _OBSERVED.replace(pattern, replacement))

    assert report["status"] != "equivalent"
    check = report["transition_check"]
    assert check["status"] == "unsupported"
    assert "$_DLATCH_ " in check["reason"]


@needs_yosys
@pytest.mark.parametrize(
    "latch, fault",
    [
        # Differs only while the latch is open -- where the loop has no
        # solution, so the solver alone would report this proven.
        ("always @* if (en) q = ~q;", "q ^ en"),
        ("always @* if (en & ~q) q = d;", "~q"),
        ("reg a; always @* if (!clk) a = ~q; always @* if (clk) q = a;", "~q"),
    ],
    ids=["data", "enable", "opposite-phases"],
)
def test_a_loop_through_a_latch_is_unsupported(tmp_path, latch, fault):
    gold = _top(f"  reg q;\n  {latch}\n  assign y = q;")

    report = _check(tmp_path, gold, gold.replace("y = q;", f"y = {fault};"))

    check = report["transition_check"]
    assert check["status"] == "unsupported"
    assert "combinational loop runs through transparent latch" in check["reason"]


@needs_yosys
@pytest.mark.parametrize(
    "gold, gate, fragment",
    [
        (
            "reg q; always @* if (rst) q = 0; else if (en) q = d;",
            None,
            "of type $_DLATCH_PP0_ is not modelled",
        ),
        (
            "reg q = 0; always @* if (en) q = d;",
            ("q = 0;", "q = 1;"),
            "initial value ['0'] in gold but ['1'] in gate",
        ),
        (
            "reg lat; always @* if (en) lat = d; wire q = lat & d;",
            ("lat", "other"),
            "incomplete register map",
        ),
    ],
    ids=["set-reset", "init", "no-shared-name"],
)
def test_what_stays_unsupported_for_a_latch(tmp_path, gold, gate, fragment):
    gold = _top(f"  {gold}\n  assign y = q;")
    edited = gold.replace(*gate) if gate else gold

    report = _check(tmp_path, gold, edited)

    assert report["transition_check"]["status"] == "unsupported"
    assert fragment in report["transition_check"]["reason"]


@needs_yosys
@pytest.mark.parametrize("init", ["1'b0", None], ids=["init", "uninitialized"])
def test_latches_merged_on_one_side_join_only_from_one_initial_value(tmp_path, init):
    """Two gold latches ``opt -noff`` cannot see are equal, one gate latch."""

    value = f" = {init}" if init else ""
    gold = (
        "module top(input en, input d, input x, output y, output z);\n"
        f"  reg a{value}, b{value};\n"
        "  always @* if (en) a = d ^ x;\n"
        "  always @* if (en) b = (d & ~x) | (~d & x);\n"
        "  assign y = a; assign z = b;\nendmodule\n"
    )
    gate = gold.replace(f"reg a{value}, b{value};", f"reg a{value}; wire b;").replace(
        "always @* if (en) b = (d & ~x) | (~d & x);", "assign b = a;"
    )

    report = _check(tmp_path, gold, gate)

    check = report["transition_check"]
    if init:
        assert check["status"] == "proven"
        assert check["registers"] == {"gold": 2, "gate": 1, "mapped": 1}
    else:
        assert check["status"] == "unsupported"
        assert "can start independently" in check["reason"]


@needs_yosys
def test_the_check_decides_a_latch_pair_stage_one_cannot(tmp_path):
    """A netlist flattened with ``/``: stage 1 pairs none of the state."""

    gold = _top(
        "  reg \\u.en_l ;\n"
        "  always @* if (!clk) \\u.en_l = en;\n"
        "  wire gclk = clk & \\u.en_l ;\n"
        "  reg \\u.s0 , q;\n"
        "  always @(posedge gclk) \\u.s0 <= d;\n"
        "  always @(posedge gclk) q <= \\u.s0 ^ d;\n"
        "  assign y = q;"
    )
    request = _request(tmp_path, gold, gold.replace("\\u.", "\\u/"))

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["coverage"]["equiv_cells"]["unproven"] > 0
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["hierarchy_separator_normalised"] is True
    assert check["register_types"] == {"$_DFF_P_": 2, "$_DLATCH_": 1}


def test_an_unfinished_latch_proof_names_latch_inputs(tmp_path):
    """The partial-proof summary (issue #12078) words latches as the proven
    message does."""

    design = _document(_one_latch("$_DLATCH_P_"), _one_latch("$_DLATCH_P_"))

    def run_yosys(script_path, timeout_s, binary="yosys"):
        if Path(script_path).name != ANALYSIS_SCRIPT:
            return equiv._YosysRunResult(True, None, "", "", timeout_s)
        for line in Path(script_path).read_text().splitlines():
            if line.startswith("write_json "):
                Path(line[11:]).write_text(json.dumps(design))
        return equiv._YosysRunResult(False, 0, "", "", 0.5)

    outcome = _run(tmp_path, run_yosys)

    assert outcome.status == "inconclusive"
    assert "flip-flop and latch input bit(s); not proven" in outcome.block["reason"]


@needs_yosys
@pytest.mark.parametrize("enable, proven", [("q", True), ("~q", False)])
def test_a_latch_clock_gate_reading_a_cut_macro(tmp_path, enable, proven):
    """An opaque cut (issue #12039) over a latch whose data a macro drives."""

    def top(data: str) -> str:
        return _cut_top(
            f"reg en_l; always @* if (!clk) en_l = {data}; "
            "AND2X g0 (.A(clk), .B(en_l), .X(g)); "
            "DFFX f0 (.CLK(g), .D(d), .Q(y)); DFFX f1 (.CLK(clk), .D(a), .Q(z));"
        )

    report = run_equiv(_cut_request(tmp_path, top("q"), top(enable)))

    check = report["transition_check"]
    assert check["register_types"] == {"$_DFF_P_": 2, "$_DLATCH_": 1}
    assert (report["status"] == "equivalent") is proven
    assert check["status"] == ("proven" if proven else "not_proven")


#: A latch beside the inverted-storage shift register. ``lo`` is inverted so
#: that the port is not a second name of the latch's Q net.
_PORTS_LINE = "module top(input clk, input rst_n, input d, output y);"
_LATCH_PORTS = (
    "module top(input clk, input rst_n, input d, input en, output y, output lo);"
)


def _with_latch(netlist: str) -> str:
    assert netlist.count(_PORTS_LINE) == 1
    body = "  reg l; always @* if (en) l = d;\n  assign lo = ~l;\nendmodule"
    return netlist.replace(_PORTS_LINE, _LATCH_PORTS).replace("endmodule", body)


@needs_yosys
def test_a_named_latch_beside_bits_stored_inverted_is_proven(tmp_path):
    report = _run_mapped(tmp_path, _with_latch(_SHIFT), _with_latch(_SHIFT_MAPPED))

    assert report["status"] == "equivalent"
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["register_types"]["$_DLATCH_"] == 1
    assert check["complemented_registers"] == ["q[0]", "q[1]"]
    message = report["diagnostics"][-1]["message"]
    assert "2 stored complemented" in message
    assert "flip-flop and latch input bit(s)" in message


@needs_yosys
def test_a_latch_without_a_name_is_not_paired_by_simulation(tmp_path):
    gate = _with_latch(_SHIFT_MAPPED).replace("reg l;", "reg other;")
    gate = gate.replace("l = d;", "other = d;").replace("lo = ~l;", "lo = ~other;")

    report = _run_mapped(tmp_path, _with_latch(_SHIFT), gate)

    check = report["transition_check"]
    assert check["status"] == "unsupported"
    assert "incomplete register map" in check["reason"]
