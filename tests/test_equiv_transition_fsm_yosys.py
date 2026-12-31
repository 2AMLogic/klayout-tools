"""``request.fsm_encoding`` together with ``request.register_map`` on a flat
standard-cell netlist with generated names (issue #12355), with real Yosys and
no PDK.

Gold is a three-state machine beside two other registers; the gate netlist
holds it one-hot in three flip-flops of a small liberty, under the map
``synth -encfile`` writes for that recoding (wildcard patterns, codes in
another order than gold's). No net is called ``state``, so only the request
says which flip-flop is which. The correct netlist proves, reset base case
included, under an asynchronous and a synchronous reset; a netlist leaving the
listed codes, a wrong statement and a pair with no reset start never do.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from klayout_tools.equiv import check_equiv_report, run_equiv

HAVE_YOSYS = shutil.which("yosys") is not None

pytestmark = pytest.mark.skipif(
    not HAVE_YOSYS, reason="yosys is not installed on this machine"
)

_FLOP = """\
  cell({name}) {{
    ff(IQ, IQN) {{ next_state : "D"; clocked_on : "CLK"; {control} }}
    pin(CLK) {{ direction : input; clock : true; }}
    pin(D) {{ direction : input; }}
{pin}    pin(Q) {{ direction : output; function : "IQ"; }}
  }}
"""


def _flop(name: str, pin: str = "", kind: str = "") -> str:
    control = f'{kind} : "!{pin}";' if pin else ""
    declared = f"    pin({pin}) {{ direction : input; }}\n" if pin else ""
    return _FLOP.format(name=name, control=control, pin=declared)


def _cell(name: str, inputs: str, function: str) -> str:
    pins = "".join(f"    pin({pin}) {{ direction : input; }}\n" for pin in inputs)
    out = f'    pin(Y) {{ direction : output; function : "{function}"; }}\n'
    return f"  cell({name}) {{\n{pins}{out}  }}\n"


_LIBERTY = (
    "library(toy) {\n"
    + _flop("DFF")
    + _flop("DFFR", "RN", "clear")
    + _flop("DFFS", "SN", "preset")
    + _cell("INV", "A", "!A")
    + _cell("AND2", "AB", "A&B")
    + _cell("OR2", "AB", "A|B")
    + _cell("MUX2", "ABS", "(A&!S)|(B&S)")
    + "}\n"
)

_PORTS = "input clk, input rst_n, input go, input d,\n" + " " * 11
_GOLD = f"""\
module top({_PORTS}output busy, output y, output z);
  reg [1:0] state;
  reg hold, seen;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) state <= 2'd0;
    else case (state)
      2'd0: if (go) state <= 2'd1;
      2'd1: state <= 2'd2;
      2'd2: if (!go) state <= 2'd0;
      default: state <= 2'd0;
    endcase
  always @(posedge clk or negedge rst_n)
    if (!rst_n) hold <= 1'b0; else if (state == 2'd1) hold <= d;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) seen <= 1'b0; else seen <= seen | go;
  assign busy = state != 2'd0;
  assign y = hold;
  assign z = seen;
endmodule
"""
_ASYNC = " or negedge rst_n"

# `_20_` holds gold state 0, `_21_` state 2, `_22_` state 1 (the map's bits 0,
# 1 and 2); `_23_` holds `hold` and `_24_` `seen`.
_GATE = """\
module top(clk, rst_n, go, d, busy, y, z);
  input clk; input rst_n; input go; input d; output busy; output y; output z;
  wire _00_, _01_, _02_, _03_, _04_, _05_, _06_, _07_, _08_, _09_, _10_, _11_;
  wire _12_;
  INV _30_ (.A(go), .Y(_00_));
  OR2 _31_ (.A(_04_), .B(_05_), .Y(_01_));
  AND2 _32_ (.A(_01_), .B(_00_), .Y(_02_));
  AND2 _33_ (.A(_05_), .B(go), .Y(_03_));
  OR2 _34_ (.A(_06_), .B(_03_), .Y(_07_));
  AND2 _35_ (.A(_04_), .B(go), .Y(_08_));
  MUX2 _36_ (.A(_09_), .B(d), .S(_06_), .Y(_10_));
  OR2 _37_ (.A(_11_), .B(go), .Y(_12_));
  DFFS _20_ (.CLK(clk), .D(_02_), .SN(rst_n), .Q(_04_));
  DFFR _21_ (.CLK(clk), .D(_07_), .RN(rst_n), .Q(_05_));
  DFFR _22_ (.CLK(clk), .D(_08_), .RN(rst_n), .Q(_06_));
  DFFR _23_ (.CLK(clk), .D(_10_), .RN(rst_n), .Q(_09_));
  DFFR _24_ (.CLK(clk), .D(_12_), .RN(rst_n), .Q(_11_));
  OR2 _38_ (.A(_05_), .B(_06_), .Y(busy));
  assign y = _09_;
  assign z = _11_;
endmodule
"""

_ENCODING = ".fsm top state\n.map 00 --1\n.map 10 -1-\n.map 01 1--\n"
_MAP = {
    "_20_": "state[0]",
    "_21_": "state[1]",
    "_22_": "state[2]",
    "_23_": "hold",
    "_24_": "seen",
}


def _synchronous(gate: str = _GATE) -> str:
    """``gate`` with the reset in its next-state logic: ``_20_`` sets and
    every other flip-flop clears on a clock edge while ``rst_n`` is low."""

    logic = """\
  wire _40_, _41_, _42_, _43_, _44_, _45_;
  INV _39_ (.A(rst_n), .Y(_40_));
  OR2 _50_ (.A(_02_), .B(_40_), .Y(_41_));
  AND2 _51_ (.A(_07_), .B(rst_n), .Y(_42_));
  AND2 _52_ (.A(_08_), .B(rst_n), .Y(_43_));
  AND2 _53_ (.A(_10_), .B(rst_n), .Y(_44_));
  AND2 _54_ (.A(_12_), .B(rst_n), .Y(_45_));
"""
    gate = gate.replace("  INV _30_", logic + "  INV _30_")
    gate = gate.replace("DFFS _20_", "DFF _20_")
    gate = gate.replace("DFFR", "DFF")
    gate = gate.replace(".SN(rst_n), ", "").replace(".RN(rst_n), ", "")
    for plain, reset in zip(("02", "07", "08", "10", "12"), range(41, 46), strict=True):
        gate = gate.replace(f".CLK(clk), .D(_{plain}_)", f".CLK(clk), .D(_{reset}_)")
    return gate


def _request(
    tmp_path: Path,
    gate: str = _GATE,
    *,
    gold: str = _GOLD,
    encoding: str | None = _ENCODING,
    register_map: dict[str, str] | None = _MAP,
    **fields: object,
) -> str:
    (tmp_path / "cells.lib").write_text(_LIBERTY, encoding="utf-8")
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    request: dict = {
        "engine": "yosys-sequential",
        "gold": {"sources": ["gold.v"], "top": "top"},
        "gate": {"sources": ["gate.v"], "top": "top", "liberty": "cells.lib"},
        **fields,
    }
    if encoding is not None:
        (tmp_path / "map.enc").write_text(encoding, encoding="utf-8")
        request["fsm_encoding"] = "map.enc"
    if register_map is not None:
        request["register_map"] = register_map
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _fixture(synchronous: bool) -> tuple[str, str]:
    """``(gold, gate)`` under an asynchronous or a synchronous reset."""

    if synchronous:
        return _GOLD.replace(_ASYNC, ""), _synchronous()
    return _GOLD, _GATE


@pytest.mark.parametrize(
    ("synchronous", "extra"),
    [(False, {}), (True, {}), (False, {"transition_first": True})],
    ids=["asynchronous", "synchronous", "transition_first"],
)
def test_a_stated_one_hot_netlist_is_equivalent(tmp_path, synchronous, extra):
    gold, gate = _fixture(synchronous)

    report = run_equiv(_request(tmp_path, gate, gold=gold, **extra))

    assert report["status"] == "equivalent"
    assert report["reset_check"]["status"] == "proven"
    assert report["reset_check"]["signals"] == ["state"]
    assert report["reset_check"]["resets"] == {"rst_n": "0"}
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["recoded_registers"] == ["state"]
    assert check["registers"] == {"gold": 5, "gate": 5, "mapped": 5}
    assert check["violations"] == []
    # `y` and `z` are aliases of `hold` and `seen`, listed beside them.
    assert [(pair["names"][0], pair["gate"]) for pair in check["mapping"]] == [
        ("hold[0]", [["_23_"]]),
        ("seen[0]", [["_24_"]]),
        ("state[0]", [["_20_"]]),
        ("state[1]", [["_21_"]]),
        ("state[2]", [["_22_"]]),
    ]
    message = [
        d["message"]
        for d in report["diagnostics"]
        if d["code"] == "equiv_transition_proven"
    ]
    assert message and "re-encoded gold state register(s) state" in message[0]
    # Both checks of the base case ran over the proof's own pairing.
    script = Path(report["artifacts"]["reset_script_path"]).read_text()
    assert "-prove-x klt_encoded_0 klt_gate_0" in script
    analysis = Path(report["artifacts"]["reset_script_path"]).with_name(
        "equiv_seq_reset_analysis.ys"
    )
    assert "equiv_seq_transition_named.json" in analysis.read_text()


def _shows_the_state() -> tuple[str, str]:
    """``(gold, gate)`` with two more outputs, after which the outputs show
    the whole state."""

    shows = "  assign one = state == 2'd1;\n  assign two = state == 2'd2;\n"
    gold = _GOLD.replace("output z);", "output z, output one, output two);")
    gold = gold.replace("  assign z = seen;\n", "  assign z = seen;\n" + shows)
    gate = _GATE.replace("y, z);", "y, z, one, two);")
    gate = gate.replace("output z;", "output z; output one; output two;")
    gate = gate.replace(
        "  assign z = _11_;\n",
        "  assign z = _11_;\n  assign one = _06_;\n  assign two = _05_;\n",
    )
    return gold, gate


def test_stage_one_alone_still_takes_the_pairing_from_the_check(tmp_path):
    """Outputs that show the whole state can let ``equiv_induct`` finish
    without any state pairing; the base case still needs one."""

    gold, gate = _shows_the_state()

    report = run_equiv(_request(tmp_path, gate, gold=gold))

    assert report["status"] == "equivalent"
    assert report["reset_check"]["status"] == "proven"
    assert report["transition_check"]["status"] == "proven"


def test_a_register_stored_inverted_is_compared_inverted_at_the_start(tmp_path):
    gate = _GATE.replace(
        "DFFR _23_ (.CLK(clk), .D(_10_), .RN(rst_n), .Q(_09_));",
        "INV _60_ (.A(_10_), .Y(_13_));\n"
        "  DFFS _23_ (.CLK(clk), .D(_13_), .SN(rst_n), .Q(_14_));\n"
        "  INV _61_ (.A(_14_), .Y(_09_));",
    ).replace("wire _12_;", "wire _12_, _13_, _14_;")

    report = run_equiv(_request(tmp_path, gate))

    assert report["status"] == "equivalent"
    assert report["transition_check"]["complemented_registers"] == ["hold[0]"]
    assert report["reset_check"]["status"] == "proven"


def test_kept_state_nets_need_only_the_other_registers_stated(tmp_path):
    """A netlist that still has ``state`` nets: the map applies to stage 1
    too, and the request states only what has no name."""

    gate = _GATE.replace("wire _12_;", "wire _12_;\n  wire [2:0] state;")
    for bit, net in enumerate(("_04_", "_05_", "_06_")):
        gate = gate.replace(f"({net})", f"(state[{bit}])")
    others = {"_23_": "hold", "_24_": "seen"}

    report = run_equiv(_request(tmp_path, gate, register_map=others))

    assert report["status"] == "equivalent"
    assert report["reset_check"]["status"] == "proven"
    # Nothing was left out of the map, so no extra check ran after stage 1.
    directory = Path(report["artifacts"]["attempt_dir"])
    assert not list(directory.glob("equiv_seq_fsm_encoding_paired-*"))
    assert (
        (directory / "equiv_seq_reset_analysis.ys")
        .read_text()
        .startswith('read_rtlil "')
    )


#: Each reaches a code the map does not list: two bits set, then none.
_LEAVES_THE_CODES = {
    "two_hot": _GATE.replace("AND2 _35_", "OR2 _35_"),
    "zero_hot": _GATE.replace("OR2 _34_", "AND2 _34_"),
}


@pytest.mark.parametrize("synchronous", [False, True], ids=["async", "sync"])
@pytest.mark.parametrize("fault", sorted(_LEAVES_THE_CODES))
def test_a_next_state_outside_the_map_is_never_equivalent(tmp_path, fault, synchronous):
    gate = _LEAVES_THE_CODES[fault]
    gold = _GOLD
    if synchronous:
        gold, gate = _GOLD.replace(_ASYNC, ""), _synchronous(gate)

    report = run_equiv(_request(tmp_path, gate, gold=gold))

    assert report["status"] == "inconclusive"
    check = report["transition_check"]
    assert check["status"] == "not_proven"
    assert any(label.startswith("reg.state[") for label in check["violations"])


@pytest.mark.parametrize(
    "register_map",
    [
        {**_MAP, "_21_": "state[2]", "_22_": "state[1]"},
        {**_MAP, "_23_": "seen", "_24_": "hold"},
    ],
    ids=["swapped_state_bits", "wrong_other_pair"],
)
def test_a_wrong_statement_is_never_equivalent(tmp_path, register_map):
    report = run_equiv(_request(tmp_path, register_map=register_map))

    assert report["status"] == "inconclusive"
    assert report["transition_check"]["status"] == "not_proven"
    assert report["transition_check"]["violations"]


def _without_reset() -> tuple[str, str]:
    """``(gold, gate)`` with no reset at all."""

    gold = _GOLD.replace(_ASYNC, "")
    gold = gold.replace("if (!rst_n) state <= 2'd0;\n    else ", "")
    gold = gold.replace("if (!rst_n) hold <= 1'b0; else ", "")
    gold = gold.replace("if (!rst_n) seen <= 1'b0; else ", "")
    gate = _GATE.replace("DFFS _20_", "DFF _20_").replace("DFFR", "DFF")
    gate = gate.replace(".SN(rst_n), ", "").replace(".RN(rst_n), ", "")
    return gold, gate


@pytest.mark.parametrize("second", ["0", "1"], ids=["agreeing", "two_hot"])
def test_declared_initial_values_are_a_start_only_when_they_agree(tmp_path, second):
    gold, gate = _without_reset()
    gold = gold.replace("reg [1:0] state;", "reg [1:0] state = 2'd0;")
    gold = gold.replace("reg hold, seen;", "reg hold = 1'b0, seen = 1'b0;")
    starts = {"_04_": "1", "_05_": second, "_06_": "0", "_09_": "0", "_11_": "0"}
    for net in starts:
        gate = gate.replace(f" {net},", "", 1).replace(f", {net};", ";", 1)
    declared = "".join(
        f"  (* init = 1'b{value} *) wire {net};\n" for net, value in starts.items()
    )
    gate = gate.replace("  INV _30_", declared + "  INV _30_")

    report = run_equiv(_request(tmp_path, gate, gold=gold))

    if second == "0":
        assert report["status"] == "equivalent"
        assert report["reset_check"]["status"] == "proven"
        assert report["reset_check"]["resets"] == {}
    else:
        assert report["status"] == "inconclusive"
        assert "initial value" in report["transition_check"]["reason"]


def test_no_reset_start_is_never_equivalent(tmp_path):
    """The step proves, but neither side can be put in a corresponding
    state: no reset and no initial value."""

    gold, gate = _without_reset()

    report = run_equiv(_request(tmp_path, gate, gold=gold))

    assert report["status"] == "inconclusive"
    assert report["transition_check"]["status"] == "proven"
    assert report["reset_check"]["status"] == "inconclusive"
    assert "no corresponding start" in report["reset_check"]["reason"]


def test_a_reset_that_leaves_a_state_bit_alone_is_never_equivalent(tmp_path):
    gate = _GATE.replace("DFFR _21_", "DFF _21_").replace(
        ".D(_07_), .RN(rst_n), ", ".D(_07_), "
    )

    report = run_equiv(_request(tmp_path, gate))

    assert report["status"] == "inconclusive"
    assert report["transition_check"]["status"] == "unsupported"
    assert "state[1]" in report["transition_check"]["reason"]


@pytest.mark.parametrize(
    ("register_map", "named"),
    [
        (
            {k: v for k, v in _MAP.items() if k not in ("_21_", "_22_")},
            ["unpaired gold: state[1], state[2]", "unpaired gate: _21_, _22_"],
        ),
        ({**_MAP, "_22_": "state[3]"}, ["gold 'state[3]' names no flip-flop"]),
        ({**_MAP, "_99_": "state[2]"}, ["gate '_99_' names no flip-flop"]),
    ],
    ids=["incomplete", "no_such_bit", "no_such_cell"],
)
def test_a_statement_that_does_not_fit_names_the_flip_flops(
    tmp_path, register_map, named
):
    # On the synchronous design: with a reset value, simulation could pair a
    # flip-flop the statement leaves out.
    gold, gate = _fixture(True)

    report = run_equiv(_request(tmp_path, gate, gold=gold, register_map=register_map))

    assert report["status"] == "inconclusive"
    check = report["transition_check"]
    assert check["status"] == "unsupported"
    for part in named:
        assert part in check["reason"]


@pytest.mark.parametrize(
    ("encoding", "why"),
    [
        (".fsm top state\n.map 000 --1\n.map 010 -1-\n.map 001 1--\n", "has 2 bit"),
        (_ENCODING.replace("10 -1-", "10 --1"), "matched by that row alone"),
        (_ENCODING.replace("00 --1", "11 --1"), "resets to 00"),
        (_ENCODING.replace("10 -1-", "1- -1-"), "gold code with a wildcard"),
        (_ENCODING.replace("10 -1-", "00 -1-"), "one gold code twice"),
    ],
    ids=["wrong_width", "shared_code", "reset_unlisted", "wildcard", "repeated"],
)
def test_a_map_that_cannot_re_encode_the_register_says_why(tmp_path, encoding, why):
    report = run_equiv(_request(tmp_path, encoding=encoding))

    assert report["status"] == "inconclusive"
    check = report["transition_check"]
    assert check["status"] == "unsupported"
    assert "cannot re-encode state register 'state'" in check["reason"]
    assert why in check["reason"]


def test_a_register_map_alone_behaves_as_before(tmp_path):
    report = run_equiv(_request(tmp_path, encoding=None))

    # Without the map the encoded bits are not there to be named, and stage 2
    # decides from its own start, as for any pair.
    assert report["status"] != "equivalent"
    check = report["transition_check"]
    assert check["status"] == "unsupported"
    assert "gold 'state[2]' names no flip-flop" in check["reason"]
    assert "recoded_registers" not in check
    directory = Path(report["artifacts"]["attempt_dir"])
    assert not (directory / "equiv_seq_transition_recoded.json").exists()


def test_check_reports_a_changed_statement_or_map_as_drifted(tmp_path):
    request = _request(tmp_path)
    report = run_equiv(request)
    assert report["status"] == "equivalent"
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")

    def status() -> str:
        return check_equiv_report(str(committed), request)["status"]

    assert status() == "match"
    for changed in (
        {**_MAP, "_21_": "state[2]"},
        {k: v for k, v in _MAP.items() if k != "_24_"},
        {**_MAP, "_30_": "seen"},
        None,
    ):
        _request(tmp_path, register_map=changed)
        assert status() == "drifted"
    _request(tmp_path, encoding=None)
    assert status() == "drifted"
    _request(tmp_path, encoding=_ENCODING + "# edited\n")
    assert status() == "drifted"


def test_a_resumed_run_repeats_the_check_and_the_base_case(tmp_path):
    gold, gate = _shows_the_state()
    request = _request(tmp_path, gate, gold=gold)

    first = run_equiv(request, resume=True)
    resumed = run_equiv(request, resume=True)

    assert first["status"] == resumed["status"] == "equivalent"
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["reset_check"]["status"] == "proven"
    assert os.path.isfile(resumed["artifacts"]["reset_log_path"])
