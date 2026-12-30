"""``request.register_map`` of the ``"yosys-sequential"`` engine (issue #12115):
a correspondence the request states for flip-flops no stable name pairs.

The gate side is a netlist mapped onto a small liberty, its registers named
only by generated instance names and listed in another order than gold's; one
is a ``QN``-only cell followed by an inverter. The real-Yosys tests pin the
incomplete map without the field, the proof with it, and that a changed next
state or a wrong entry never reads ``equivalent``. A missing entry leaves the
map incomplete where only the request can pair the flip-flop: with no reset
value (the two refusals here), simulation cannot (issue #12065).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools.equiv import check_equiv_report, run_equiv
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_transition_map import Sharing, duplicate_groups, plan
from klayout_tools.equiv_transition_register_map import resolve_register_map
from test_equiv_transition_inversion import _resetting
from test_equiv_transition_map import (
    _document,
    _dut,
    _flip_flop,
    _module,
    _two_registers,
)

HAVE_YOSYS = shutil.which("yosys") is not None
needs_yosys = pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed")

_FLOP = """\
  cell({name}) {{
    ff(IQ, IQN) {{ next_state : "D"; clocked_on : "CLK"; clear : "!RN"; }}
    pin(CLK) {{ direction : input; clock : true; }}
    pin(D) {{ direction : input; }}
    pin(RN) {{ direction : input; }}
    pin({output}) {{ direction : output; function : "{state}"; }}
  }}
"""


def _gate_cell(name: str, inputs: str, function: str) -> str:
    pins = "".join(f"    pin({pin}) {{ direction : input; }}\n" for pin in inputs)
    out = f'    pin(Y) {{ direction : output; function : "{function}"; }}\n'
    return f"  cell({name}) {{\n{pins}{out}  }}\n"


_LIBERTY = (
    "library(toy) {\n"
    + _FLOP.format(name="DFFQ", output="Q", state="IQ")
    + _FLOP.format(name="DFFQN", output="QN", state="IQN")
    + _gate_cell("INV", "A", "!A")
    + _gate_cell("AND2", "AB", "A&B")
    + _gate_cell("OR2", "AB", "A|B")
    + _gate_cell("XOR2", "AB", "A^B")
    + "}\n"
)

# No register is an output, so no port name lands on a flip-flop.
_GOLD = """\
module top(input clk, input rn, input a, input b, output y, output z);
  reg p, q, r;
  always @(posedge clk or negedge rn) if (!rn) p <= 1'b0; else p <= a ^ q;
  always @(posedge clk or negedge rn) if (!rn) q <= 1'b0; else q <= b & r;
  always @(posedge clk or negedge rn) if (!rn) r <= 1'b0; else r <= p | a;
  assign y = p ^ q ^ a;
  assign z = q & ~r;
endmodule
"""

# `_20_` holds r, `_21_` holds q (behind QN and an inverter), `_22_` holds p.
_GATE = """\
module top(clk, rn, a, b, y, z);
  input clk; input rn; input a; input b; output y; output z;
  wire _0_, _1_, _2_, _3_, _4_, _5_, _6_, _7_, _8_;
  XOR2 _10_ (.A(a), .B(_4_), .Y(_0_));
  AND2 _11_ (.A(b), .B(_3_), .Y(_1_));
  OR2 _12_ (.A(_5_), .B(a), .Y(_2_));
  DFFQ _20_ (.CLK(clk), .D(_2_), .RN(rn), .Q(_3_));
  DFFQN _21_ (.CLK(clk), .D(_1_), .RN(rn), .QN(_6_));
  INV _13_ (.A(_6_), .Y(_4_));
  DFFQ _22_ (.CLK(clk), .D(_0_), .RN(rn), .Q(_5_));
  XOR2 _14_ (.A(_5_), .B(_4_), .Y(_7_));
  XOR2 _15_ (.A(_7_), .B(a), .Y(y));
  INV _16_ (.A(_3_), .Y(_8_));
  AND2 _17_ (.A(_4_), .B(_8_), .Y(z));
endmodule
"""

_MAP = {"_20_": "r", "_21_": "q", "_22_": "p"}
_WHERE = "; pair them in request.register_map as {gate: gold}"


def _request(
    tmp_path: Path,
    gate: str = _GATE,
    *,
    gold: str = _GOLD,
    resettable: bool = True,
    **fields: object,
) -> str:
    liberty = _LIBERTY
    if not resettable:  # the same design on flip-flops with no reset value
        gold = re.sub(r" or negedge rn\) if \(!rn\) \w <= 1'b0; else", ")", gold)
        liberty = liberty.replace(' clear : "!RN";', "")
    (tmp_path / "cells.lib").write_text(liberty, encoding="utf-8")
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    request = {
        "engine": "yosys-sequential",
        "gold": {"sources": ["gold.v"], "top": "top"},
        "gate": {"sources": ["gate.v"], "top": "top", "liberty": "cells.lib"},
        **fields,
    }
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _refused(report: dict) -> str:
    """The reason of a report that must not certify equivalence."""

    assert report["status"] != "equivalent"
    assert report["transition_check"]["status"] == "unsupported"
    return report["transition_check"]["reason"]


@needs_yosys
def test_without_a_map_the_reason_lists_the_registers_to_pair(tmp_path):
    report = run_equiv(_request(tmp_path, resettable=False))

    assert report["status"] == "inconclusive"
    assert "register_map" not in report
    assert _refused(report) == (
        "incomplete register map: 0 of 3 gold and 3 gate registers are paired "
        "by a shared stable RTL name (3 carry no stable name at all); unpaired "
        "gold: p[0], q[0], r[0]; unpaired gate: _20_, _21_, _22_" + _WHERE
    )


@needs_yosys
@pytest.mark.parametrize(
    "register_map",
    [_MAP, {"_20_.IQ": "r[0]", "_13_.Y": "q", "_22_.Q": "p"}],
    ids=["instances", "q_nets"],
)
def test_a_stated_map_proves_the_pair(tmp_path, register_map):
    report = run_equiv(_request(tmp_path, register_map=register_map))

    assert report["status"] == "equivalent"
    keys = list(report)
    assert keys[keys.index("port_map") + 1] == "register_map"
    assert report["register_map"] == register_map
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["registers"] == {"gold": 3, "gate": 3, "mapped": 3}
    assert check["compared"] == {"output_bits": 2, "register_input_bits": 9}
    assert check["violations"] == []
    # Each gate flip-flop is listed by its instance, whatever named it.
    assert [(pair["names"], pair["gate"]) for pair in check["mapping"]] == [
        (["p[0]"], [["_22_"]]),
        (["q[0]"], [["_21_"]]),
        (["r[0]"], [["_20_"]]),
    ]
    message = report["diagnostics"][-1]["message"]
    assert "stable RTL names and request.register_map" in message


@needs_yosys
def test_a_changed_next_state_is_not_equivalent_under_the_same_map(tmp_path):
    gate = _GATE.replace("AND2 _11_", "OR2 _11_")

    report = run_equiv(_request(tmp_path, gate, register_map=_MAP))

    assert report["status"] in ("counterexample", "inconclusive")
    check = report["transition_check"]
    assert check["status"] == "not_proven"
    assert check["violations"] == ["reg.q[0].D"]


@needs_yosys
def test_a_wrong_correspondence_does_not_prove(tmp_path):
    swapped = {"_20_": "q", "_21_": "r", "_22_": "p"}

    report = run_equiv(_request(tmp_path, register_map=swapped))

    assert report["status"] == "inconclusive"
    assert report["transition_check"]["status"] == "not_proven"
    assert "reg.q[0].D" in report["transition_check"]["violations"]


@needs_yosys
def test_a_partial_map_names_what_is_left(tmp_path):
    partial = {"_20_": "r", "_21_": "q"}

    report = run_equiv(_request(tmp_path, resettable=False, register_map=partial))

    assert _refused(report) == (
        "incomplete register map: 2 of 3 gold and 3 gate registers are paired "
        "by a shared stable RTL name or request.register_map (1 carry no stable "
        "name at all); unpaired gold: p[0]; unpaired gate: _22_" + _WHERE
    )


@needs_yosys
def test_simulation_pairs_what_a_partial_map_leaves_over(tmp_path):
    report = run_equiv(_request(tmp_path, register_map={"_20_": "r"}))

    assert report["status"] == "equivalent"
    check = report["transition_check"]
    # A pair simulation guessed lists gate's stable names, of which none.
    assert [(pair["names"], pair["gate"]) for pair in check["mapping"]] == [
        (["p[0]"], [[]]),
        (["q[0]"], [[]]),
        (["r[0]"], [["_20_"]]),
    ]
    message = report["diagnostics"][-1]["message"]
    assert "1 by stable RTL names and request.register_map and 2 by sim" in message


@needs_yosys
def test_a_stated_pair_stored_inverted_is_proven_complemented(tmp_path):
    gold = _GOLD.replace("p <= 1'b0", "p <= 1'b1")
    gate = _GATE.replace(
        "DFFQ _22_ (.CLK(clk), .D(_0_), .RN(rn), .Q(_5_));",
        "INV _18_ (.A(_0_), .Y(_30_));\n"
        "  DFFQ _22_ (.CLK(clk), .D(_30_), .RN(rn), .Q(_31_));\n"
        "  INV _19_ (.A(_31_), .Y(_5_));",
    ).replace("wire _0_,", "wire _30_, _31_, _0_,")

    report = run_equiv(_request(tmp_path, gate, gold=gold, register_map=_MAP))

    assert report["status"] == "equivalent"
    assert report["transition_check"]["complemented_registers"] == ["p[0]"]


def test_a_stated_pair_of_opposite_reset_values_is_inverted_storage():
    gate = _dut({"_7_.IQ": [70]}, 70, 71, 69, "$_DFF_PP0_", reset=68)

    mapped = plan(_document(_resetting(1, 10), gate), register_map={"_7_.IQ": "state"})

    assert [(gold.type, stored.type) for gold, stored, _ in mapped.pairs] == [
        ("$_DFF_PP1_", "$_DFF_PP0_")
    ]


@needs_yosys
def test_two_flip_flops_stated_as_one_register_are_refused(tmp_path):
    register_map = {"_20_": "r", "_21_": "r", "_22_": "p"}

    report = run_equiv(_request(tmp_path, register_map=register_map))

    reason = _refused(report)
    assert reason.startswith(
        "ambiguous register map: 1 gold and 2 gate registers share a stable "
        "name or a request.register_map target"
    )
    assert "gate registers _20_, _21_ are not proven duplicates" in reason


@needs_yosys
def test_entries_that_name_no_flip_flop_are_reported(tmp_path):
    register_map = {"_99_": "r", "_21_": "nope", "_22_": "p"}

    report = run_equiv(_request(tmp_path, register_map=register_map))

    assert _refused(report) == (
        "request.register_map does not fit the design: gate '_99_' names no "
        "flip-flop, gold 'nope' names no flip-flop; a flip-flop is named by its "
        "cell instance or by a net on its Q"
    )


@needs_yosys
@pytest.mark.parametrize("separator", [".", "/"])
def test_a_nested_flip_flop_is_named_by_its_instance_path(tmp_path, separator):
    held = "DFFQ _22_ (.CLK(clk), .D(_0_), .RN(rn), .Q(_5_));"
    gate = _GATE.replace(held, "hold u_p (.clk(clk), .d(_0_), .rn(rn), .q(_5_));")
    gate = (
        "module hold(input clk, input d, input rn, output q);\n"
        "  DFFQ _7_ (.CLK(clk), .D(d), .RN(rn), .Q(q));\nendmodule\n" + gate
    )
    register_map = {"_20_": "r", "_21_": "q", f"u_p{separator}_7_": "p"}
    path = Path(_request(tmp_path, gate, register_map=register_map))
    request = json.loads(path.read_text(encoding="utf-8"))
    for side in ("gold", "gate"):
        request[side]["flatten_separator"] = separator
    path.write_text(json.dumps(request), encoding="utf-8")

    report = run_equiv(str(path))

    assert report["status"] == "equivalent"
    assert report["transition_check"]["mapping"][0]["gate"] == [[f"u_p{separator}_7_"]]


@needs_yosys
def test_check_compares_the_map_with_the_request(tmp_path):
    request = _request(tmp_path, register_map=_MAP)
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(run_equiv(request)), encoding="utf-8")

    assert check_equiv_report(str(committed), request)["status"] == "match"

    _request(tmp_path, register_map={"_20_": "r"})
    drifted = check_equiv_report(str(committed), request)

    assert drifted["status"] == "drifted"
    assert [c["field"] for c in drifted["checks"] if not c["match"]] == ["register_map"]


@pytest.mark.parametrize("value", [["_20_"], "r", {"_20_": 1}, {"_20_": ""}, {"": "r"}])
def test_a_malformed_map_is_a_request_error(tmp_path, monkeypatch, value):
    monkeypatch.setattr("klayout_tools.equiv._resolve_yosys_binary", lambda *_: "yosys")

    with pytest.raises(EquivError, match=r"request\.register_map must be"):
        run_equiv(_request(tmp_path, register_map=value))


# The map itself, on hand-written exports: no Yosys.


def test_a_stated_pair_overrides_names_that_point_the_wrong_way():
    gold = _two_registers({"a": [10], "b": [12]}, 10)
    gate = _two_registers({"a": [72], "b": [70]}, 70)
    document = _document(gold, gate)

    by_name = plan(document)
    stated = plan(document, register_map={"a[0]": "b", "b[0]": "a"})

    assert [(left.q, right.q) for left, right, _ in by_name.pairs] == [
        (10, 72),
        (12, 70),
    ]
    assert [(left.q, right.q) for left, right, _ in stated.pairs] == [
        (10, 70),
        (12, 72),
    ]
    assert by_name.stated is False and stated.stated is True


def test_registers_nameless_on_both_sides_can_be_stated():
    gold = _dut({"_1_.IQ": [10]}, 10, 11, 2)
    gate = _dut({"_7_.IQ": [70]}, 70, 71, 62)

    mapped = plan(_document(gold, gate), register_map={"_7_.IQ": "_1_.IQ"})

    assert [label for _, _, label in mapped.pairs] == ["_1_.IQ[0]"]
    assert mapped.pairs[0][1].representative.label == "_7_.IQ"


def test_one_instance_holding_two_flip_flops_names_neither():
    cells = {
        f"$flatten\\u.$auto$liberty.cc:1:create_ff${q}": _flip_flop(
            "$_DFF_P_", q, q + 1, 62
        )
        for q in (70, 72)
    }
    gold = _two_registers({"a": [10], "b": [12]}, 10)
    gate = _module(cells, {"x": [70], "y": [72]})

    reason = plan(_document(gold, gate), register_map={"u": "a"})

    assert "gate 'u' names 2 flip-flops; name one by a net on its Q" in reason
    mapped = plan(_document(gold, gate), register_map={"x": "a", "y": "b"})
    assert not isinstance(mapped, str)


def test_a_vector_is_named_bit_by_bit_and_a_near_miss_is_suggested():
    gold = _two_registers({"s": [10, 12]}, 10)
    gate = _two_registers({"_7_.IQ": [70], "_8_.IQ": [72]}, 70)

    reason = plan(_document(gold, gate), register_map={"_7_": "s"})

    assert "gate '_7_' names no flip-flop (did you mean '_7_.IQ'" in reason
    assert "gold 's' names no flip-flop (did you mean 's[0]', 's[1]'?)" in reason
    mapped = plan(
        _document(gold, gate), register_map={"_7_.IQ": "s[1]", "_8_.IQ": "s[0]"}
    )
    assert [(left.q, right.q) for left, right, _ in mapped.pairs] == [
        (10, 72),
        (12, 70),
    ]


def test_names_still_read_with_the_other_separator_beside_a_stated_pair():
    gold = _two_registers({"u.q": [10], "r": [12]}, 10)
    gate = _two_registers({"u/q": [70], "_8_.IQ": [72]}, 70)

    mapped = plan(_document(gold, gate), register_map={"_8_.IQ": "r"})

    assert mapped.separator_normalised is True
    assert [label for _, _, label in mapped.pairs] == ["r[0]", "u.q[0]"]


def test_two_stated_as_one_register_are_offered_to_the_duplicate_proof():
    gold = _dut({"a": [10]}, 10, 11, 2)
    gate = _two_registers({"x": [70], "y": [72]}, 70)

    (reading,) = duplicate_groups(
        _document(gold, gate), Sharing(), {"x": "a", "y": "a"}
    )

    assert [member.label for member in reading["gate"][0].members] == ["x[0]", "y[0]"]


def test_an_instance_name_alone_is_not_a_name_from_the_rtl():
    cell = "$flatten\\count_reg.$auto$liberty.cc:1:create_ff$1"
    gold = _dut({"count": [10]}, 10, 11, 2)
    gate = _module({cell: _flip_flop("$_DFF_P_", 70, 71, 62)}, {"count_reg.IQ": [70]})

    reason = plan(_document(gold, gate))

    assert "(0 carry no stable name at all); unpaired gold: count[0]" in reason
    assert "unpaired gate: count_reg; pair them" in reason


def test_a_long_list_of_unpaired_registers_is_cut_short():
    def bank(names: str, first: int) -> dict:
        cells = {
            f"ff{i}": _flip_flop("$_DFF_P_", first + i, 200 + i, 2) for i in range(40)
        }
        return _module(cells, {names: [first + i for i in range(40)]})

    reason = plan(_document(bank("g", 10), bank("h", 60)))

    assert reason.count("unpaired") == 0
    reason = plan(_document(bank("g", 10), bank("_9_", 60)))
    assert "unpaired gold: g[0], " in reason
    assert reason.count(" and 8 more") == 2


@pytest.mark.parametrize("value", [None, {}])
def test_an_omitted_or_empty_map_is_no_map(value):
    assert resolve_register_map({"register_map": value}, "yosys-sequential") is None


def test_the_combinational_engine_ignores_the_field():
    assert resolve_register_map({"register_map": {"a": "b"}}, "yosys") is None


_LATCH = """\
  cell(LATQ) {
    latch(IQ, IQN) { data_in : "D"; enable : "G"; }
    pin(D) { direction : input; }
    pin(G) { direction : input; }
    pin(Q) { direction : output; function : "IQ"; }
  }
"""
_LATCH_GOLD = """\
module top(input en, input a, input b, output y);
  reg p, q;
  always @* if (en) p = a ^ b;
  always @* if (en) q = a & b;
  assign y = p & ~q;
endmodule
"""
_LATCH_GATE = """\
module top(en, a, b, y);
  input en; input a; input b; output y;
  wire _0_, _1_, _2_, _3_, _4_;
  XOR2 _10_ (.A(a), .B(b), .Y(_0_));
  AND2 _11_ (.A(a), .B(b), .Y(_1_));
  LATQ _20_ (.D(_1_), .G(en), .Q(_2_));
  LATQ _21_ (.D(_0_), .G(en), .Q(_3_));
  INV _12_ (.A(_2_), .Y(_4_));
  AND2 _13_ (.A(_3_), .B(_4_), .Y(y));
endmodule
"""


@needs_yosys
def test_a_latch_no_name_pairs_is_stated_like_a_flip_flop(tmp_path):
    """Simulation never guesses a latch (issue #12095): only the map pairs it."""

    def run(**fields: object) -> dict:
        fields["transition_first"] = True  # stage 1 alone proves so small a design
        path = _request(tmp_path, _LATCH_GATE, gold=_LATCH_GOLD, **fields)
        liberty = _LIBERTY.replace("{\n", "{\n" + _LATCH, 1)
        (tmp_path / "cells.lib").write_text(liberty, encoding="utf-8")
        return run_equiv(path)

    unmapped = run()["transition_check"]
    assert unmapped["status"] == "unsupported"
    assert f"unpaired gate: _20_, _21_{_WHERE}" in unmapped["reason"]

    report = run(register_map={"_20_": "q", "_21_": "p"})
    block = report["transition_check"]
    assert (report["status"], block["status"]) == ("equivalent", "proven"), block
    assert block["register_types"] == {"$_DLATCH_": 2}
    assert block["compared"]["register_input_bits"] == 4

    swapped = run(register_map={"_20_": "p", "_21_": "q"})["transition_check"]
    assert swapped["status"] == "not_proven"
