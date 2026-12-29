"""Several named instances in one ``klt equiv`` opaque cut (issue #11639).

Live Yosys runs on a sequential design with two instances of one declared
macro, and of two: a list ``request.opaque_cut`` cuts every name, each with
the single cut's validation, so the logic before and after each instance
gets a verdict. A name that is missing or incompatible is an error before any
proof is built, a path between two cut macros is refused unless it is a
direct wire both sides draw from the same bit, and the report, ``--check``
and ``--resume`` cover the whole selection. A string keeps its one-instance
meaning (``tests/test_equiv_opaque_cut*.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque
from klayout_tools.cli import main
from klayout_tools.equiv_opaque_multi import (
    INSTANCES_FIELD,
    LIST,
    STRING,
    normalize_selection,
    request_key,
    selection_key,
)
from klayout_tools.equiv_stage import stage_fingerprint
from test_equiv_opaque_cut import (
    _CUT_PORTS,
    _ROM_BLACKBOX,
    _commit,
    _plan,
    _request,
    needs_yosys,
)
from test_synthesize_equiv_gate import _write

#: Two instances of ``sram_256x32`` with different logic before and after each.
_TWO = """\
module seq (input wire clk, input wire [3:0] d, input wire [3:0] e,
            output reg [3:0] y, output reg [3:0] z);
  reg [3:0] ra, rb;
  wire [3:0] qa, qb;
  sram_256x32 u_mem_a (.A(ra), .clk(clk), .Q(qa));
  sram_256x32 u_mem_b (.A(rb), .clk(clk), .Q(qb));
  always @(posedge clk) begin
    ra <= d;
    rb <= e ^ 4'h3;
    y <= qa;
    z <= qb ^ {4{d[1]}};
  end
endmodule
"""
_BOTH = ["u_mem_a", "u_mem_b"]

#: The gate's RTL with one change and the compared port that shows it.
_MUTATIONS = {
    "before-a": (_TWO.replace("ra <= d;", "ra <= d ^ 4'hf;"), "u_mem_a.A"),
    "after-a": (_TWO.replace("y <= qa;", "y <= qa ^ {4{e[0]}};"), "y"),
    "before-b": (_TWO.replace("rb <= e ^ 4'h3;", "rb <= e ^ 4'hc;"), "u_mem_b.A"),
    "after-b": (_TWO.replace("z <= qb ^ {4{d[1]}};", "z <= qb ^ {4{d[2]}};"), "z"),
    "swapped": (
        _TWO.replace("u_mem_a (.A(ra)", "u_mem_a (.A(rb)").replace(
            "u_mem_b (.A(rb)", "u_mem_b (.A(ra)"
        ),
        "u_mem_a.A",
    ),
}


def _entry(instance: str, module: str = "sram_256x32", ports=None) -> dict:
    return {"instance": instance, "module": module, "ports": ports or _CUT_PORTS}


_TWO_ECHO = {
    "instances": [_entry("u_mem_a"), _entry("u_mem_b")],
    "assumes_same_macro": True,
}

_ROM_PORTS = {
    "addr": {"direction": "input", "width": 8},
    "data": {"direction": "output", "width": 8},
}

_TWO_MODULES = """\
module seq (input wire clk, input wire [3:0] d, input wire [7:0] a,
            output reg [3:0] y, output reg [7:0] w);
  reg [3:0] r;
  wire [3:0] q;
  wire [7:0] rom_q;
  sram_256x32 u_sram (.A(r), .clk(clk), .Q(q));
  rom_256x8 u_rom (.addr(a), .data(rom_q));
  always @(posedge clk) begin
    r <= d;
    y <= q;
    w <= rom_q;
  end
endmodule
"""

#: ``u_mem_b`` reads ``u_mem_a``'s output: macro to macro.
_CHAIN = """\
module seq (input wire clk, input wire [3:0] d, output reg [3:0] y);
  reg [3:0] r;
  wire [3:0] qa, qb;
  sram_256x32 u_mem_a (.A(r), .clk(clk), .Q(qa));
  sram_256x32 u_mem_b (.A(qa), .clk(clk), .Q(qb));
  always @(posedge clk) begin
    r <= d;
    y <= qb;
  end
endmodule
"""
_CHAIN_THROUGH_LOGIC = _CHAIN.replace(".A(qa), .clk", ".A(qa ^ 4'h1), .clk")
_CHAIN_THROUGH_REGISTER = (
    _CHAIN.replace("  reg [3:0] r;\n", "  reg [3:0] r, t;\n")
    .replace(".A(qa), .clk", ".A(t), .clk")
    .replace("    r <= d;\n", "    r <= d;\n    t <= qa;\n")
)
_CHAIN_OTHER_BIT = _CHAIN.replace(".A(qa), .clk", ".A({qa[2:0], qa[0]}), .clk")

_TWO_B = "sram_256x32 u_mem_b (.A(rb), .clk(clk), .Q(qb));"
#: The gate's ``u_mem_b`` as the other declared macro, wired to fit.
_TWO_B_AS_ROM = "rom_256x8 u_mem_b (.addr({rb, rb}), .data(qb));"
_OTHER_MODULE = (
    "'u_mem_b': gold instantiates 'sram_256x32' but gate instantiates 'rom_256x8'"
)


def _two(
    tmp_path: Path, rtl: str, *, gate: str | None = None, name: str = "eq.json", **extra
) -> str:
    """A cut request over ``rtl`` on both sides (``gate`` for the gate),
    declaring ``sram_256x32`` and ``rom_256x8``; ``extra`` carries top-level
    fields."""
    return _request(
        tmp_path,
        rtl=rtl,
        gate_rtl=gate,
        extra_blackboxes=_ROM_BLACKBOX,
        name=name,
        **extra,
    )


def _stage1_script(tmp_path: Path) -> Path:
    return tmp_path / ".klt" / "equiv" / "equiv_seq_stage1.ys"


# --- the selection value (no Yosys) ---------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("u_sram", (STRING, ["u_sram"])),
        (["u_mem_b", "u_mem_a"], (LIST, ["u_mem_a", "u_mem_b"])),
        (["u_mem_a"], (LIST, ["u_mem_a"])),
    ],
)
def test_normalize_selection_keeps_the_string_shape_and_sorts_a_list(value, expected):
    assert normalize_selection(value) == expected
    assert request_key(value) == (value if isinstance(value, str) else expected[1])


@pytest.mark.parametrize(
    "value", [[], ["a", "a"], ["a", "b", "a"], [1], ["a", 1], {}, None, True]
)
def test_normalize_selection_refuses_what_a_run_would(value):
    with pytest.raises(equiv.EquivError, match="request.opaque_cut"):
        normalize_selection(value)


def test_selection_keys_compare_the_whole_selection():
    echo = _TWO_ECHO
    assert selection_key(echo) == _BOTH
    assert selection_key({"instance": "u_sram"}) == "u_sram"
    assert selection_key({}) is None
    assert selection_key({"instances": "nope"}) is None
    assert request_key(["b", "a"]) == ["a", "b"]
    assert request_key([3]) == [3]


def test_fingerprint_follows_every_instance_and_ignores_the_order(tmp_path):
    source = _write(tmp_path / "a.v", "module a; endmodule\n")
    plain = {"top": "t", "sources": [source], "liberty": None}

    def fingerprint(gold_cut):
        return stage_fingerprint(
            gold={**plain, "opaque_cut": gold_cut},
            gate=plain,
            port_map={},
            effective_timeout_s=1,
            engine="yosys-sequential",
            engine_version=None,
            induction_depth=1,
            sim_backend="iverilog",
        )

    both = fingerprint(_plan(_TWO_ECHO))
    assert both == fingerprint(
        _plan({**_TWO_ECHO, INSTANCES_FIELD: _TWO_ECHO[INSTANCES_FIELD][::-1]})
    )
    for other in (
        [_entry("u_mem_a")],
        [
            _entry("u_mem_a"),
            _entry("u_mem_b"),
            _entry("u_rom", "rom_256x8", _ROM_PORTS),
        ],
    ):
        assert both != fingerprint(_plan({**_TWO_ECHO, INSTANCES_FIELD: other}))


def test_check_compares_list_selections_by_name():
    committed = {label: {"opaque_cut": _TWO_ECHO} for label in ("gold", "gate")}
    [gold_check, gate_check] = equiv_opaque.opaque_cut_checks(
        committed, {"opaque_cut": ["u_mem_b", "u_mem_a"]}
    )
    assert gold_check == {
        "field": "gold.opaque_cut",
        "expected": _BOTH,
        "actual": _BOTH,
        "match": True,
    }
    assert gate_check == {**gold_check, "field": "gate.opaque_cut"}
    for selected in (["u_mem_a"], "u_mem_a", ["u_mem_a", "u_mem_c"], []):
        assert all(
            c["match"] is False
            for c in equiv_opaque.opaque_cut_checks(committed, {"opaque_cut": selected})
        )
    # A request whose list no run would accept can only mismatch.
    uncut = equiv_opaque.opaque_cut_checks({}, {"opaque_cut": ["u_mem_a"]})
    assert all(c["match"] is False and c["expected"] is None for c in uncut)


# --- proofs (live Yosys) ---------------------------------------------------------


@needs_yosys
def test_two_instances_of_one_macro_are_cut_in_one_proof(tmp_path):
    report = equiv.run_equiv(_two(tmp_path, _TWO, opaque_cut=_BOTH))

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []
    assert report["counterexample"] is None
    assert report["gold"]["opaque_cut"] == _TWO_ECHO
    assert report["gate"]["opaque_cut"] == _TWO_ECHO
    assert "instance" not in report["gold"]["opaque_cut"]


@needs_yosys
def test_instances_of_two_modules_are_cut_in_one_proof(tmp_path):
    report = equiv.run_equiv(
        _two(tmp_path, _TWO_MODULES, opaque_cut=["u_rom", "u_sram"])
    )

    assert report["status"] == "equivalent"
    assert report["gold"]["opaque_cut"] == {
        INSTANCES_FIELD: [_entry("u_rom", "rom_256x8", _ROM_PORTS), _entry("u_sram")],
        "assumes_same_macro": True,
    }


@needs_yosys
def test_the_list_is_read_in_name_order_and_a_text_report_names_each(tmp_path, capsys):
    request = _two(
        tmp_path, _TWO, name="reordered.json", opaque_cut=["u_mem_b", "u_mem_a"]
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["gold"]["opaque_cut"] == _TWO_ECHO
    assert main(["equiv", request, "--format", "text"]) == 0
    line = capsys.readouterr().out.splitlines()
    assert line[line.index("status: equivalent") + 1] == (
        "opaque_cut: instances=u_mem_a (sram_256x32), u_mem_b (sram_256x32)  "
        "(verdict assumes both sides instantiate the same macros)"
    )


@needs_yosys
@pytest.mark.parametrize("mutation", sorted(_MUTATIONS))
def test_a_mutation_before_or_after_either_instance_is_not_equivalent(
    tmp_path, mutation
):
    gate, diverging = _MUTATIONS[mutation]

    report = equiv.run_equiv(_two(tmp_path, _TWO, gate=gate, opaque_cut=_BOTH))

    assert report["status"] == "counterexample"
    assert diverging in report["counterexample"]["diverging_outputs"]
    assert report["counterexample"]["confirmed_by_simulation"] is True
    assert diverging in report["counterexample"]["simulation"]["diverging_outputs"]


@needs_yosys
def test_an_empty_selection_a_repeated_name_and_a_non_string_are_request_errors(
    tmp_path,
):
    """Each is refused before any proof is built, so none can end
    ``"equivalent"`` around an instance that was not cut."""
    for selected, message in (
        ([], "must name at least one instance"),
        (["u_mem_a", "u_mem_a"], "names 'u_mem_a' more than once"),
        (["u_mem_a", 3], "must be the flattened instance name"),
    ):
        request = _two(tmp_path, _TWO, opaque_cut=selected)
        with pytest.raises(equiv.EquivError, match=message):
            equiv.run_equiv(request)
        assert main(["equiv", request, "--format", "json"]) == 1
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_one_bad_name_in_a_valid_list_is_an_error_naming_it(tmp_path):
    with pytest.raises(
        equiv.EquivError,
        match="no instance named 'u_mem_c' in gold .*'u_mem_a', 'u_mem_b'",
    ):
        equiv.run_equiv(_two(tmp_path, _TWO, opaque_cut=["u_mem_a", "u_mem_c"]))
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_one_incompatible_instance_in_a_valid_list_is_an_error(tmp_path):
    """The gate's ``u_mem_b`` is another macro: the second instance fails the
    single cut's module check, and no proof is built for the first."""
    gate = _TWO.replace(_TWO_B, _TWO_B_AS_ROM)
    gate = gate.replace("z <= qb ^ {4{d[1]}};", "z <= qb[3:0] ^ {4{d[1]}};")
    with pytest.raises(equiv.EquivError, match=_OTHER_MODULE):
        equiv.run_equiv(_two(tmp_path, _TWO, gate=gate, opaque_cut=_BOTH))
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_an_instance_left_out_of_the_list_still_stops_the_proof(tmp_path):
    report = equiv.run_equiv(_two(tmp_path, _TWO, opaque_cut=["u_mem_b"]))

    assert report["status"] == "inconclusive"
    assert report["gold"]["opaque_cut"] == {
        INSTANCES_FIELD: [_entry("u_mem_b")],
        "assumes_same_macro": True,
    }
    gold, gate = report["diagnostics"]
    for side, diagnostic in (("gold", gold), ("gate", gate)):
        assert diagnostic["code"] == "opaque_cell_unprovable"
        assert f"cell '{side}.u_mem_a' instantiates" in diagnostic["message"]
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
@pytest.mark.parametrize(
    "chain", [_CHAIN_THROUGH_LOGIC, _CHAIN_THROUGH_REGISTER], ids=["logic", "register"]
)
@pytest.mark.parametrize("where", ["gate", "both"])
def test_a_macro_output_reaching_another_cut_macro_through_logic_is_refused(
    tmp_path, chain, where
):
    """Refused on either side before any proof, as the same instance's own
    feedback through logic is: the two-state proof cannot compare what
    ``u_mem_b`` would observe there."""
    gold, gate = (_CHAIN, chain) if where == "gate" else (chain, None)
    with pytest.raises(
        equiv.EquivError,
        match=f"'u_mem_b': on {'gate' if where == 'gate' else 'gold'}, an output of "
        "a cut macro reaches input 'A' bit 0 through logic or a register",
    ):
        equiv.run_equiv(_two(tmp_path, gold, gate=gate, opaque_cut=_BOTH))
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
@pytest.mark.parametrize(
    "alias",
    [
        "",
        "assign b = qa;",
        "wire [3:0] b = qa;",
        # A gate with two inputs stays a cell, so it hides no wire.
        "wire t; and g(t, d[0], d[1]); wire [3:0] b = qa;",
    ],
)
def test_a_direct_macro_to_macro_wire_is_cut_when_both_sides_draw_the_same_bit(
    tmp_path, alias
):
    gate = _CHAIN
    if alias:
        declaration = alias if alias.startswith("wire") else "wire [3:0] b; " + alias
        gate = gate.replace("wire [3:0] qa, qb;", f"wire [3:0] qa, qb; {declaration}")
        gate = gate.replace(".A(qa)", ".A(b)")
    report = equiv.run_equiv(_two(tmp_path, _CHAIN, gate=gate, opaque_cut=_BOTH))

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
@pytest.mark.parametrize(
    "primitive",
    [
        "buf g(b[0], qa[0]);",
        "`KLT_BUF g(b[0], qa[0]);",
        "and g(b[0], qa[0]);",
        "or (b[0], qa[0]);",
        "xor g(b[0], qa[0]);",
        "bufif1 g(b[0], qa[0], 1'b1);",
        "bufif0 g(b[0], qa[0], 1'b0);",
        "function f(input x); f = x; endfunction and g(b[0], f(qa[0]));",
    ],
)
def test_a_primitive_lowered_to_a_wire_is_refused(tmp_path, primitive):
    # With qa released to Z, each primitive drives X. The sink macro can
    # distinguish these states even though the cut's binary proof cannot.
    gate = _CHAIN.replace("wire [3:0] qa, qb;", "wire [3:0] qa, qb, b;")
    gate = gate.replace(".A(qa)", ".A(b)").replace(
        "  sram_256x32 u_mem_b",
        f"  {primitive}\n  assign b[3:1] = qa[3:1];\n  sram_256x32 u_mem_b",
    )
    if primitive.startswith("`"):
        gate = "`define KLT_BUF buf\n" + gate
    with pytest.raises(equiv.EquivError, match="gate contains a Verilog .* primitive"):
        equiv.run_equiv(_two(tmp_path, _CHAIN, gate=gate, opaque_cut=_BOTH))
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_a_direct_macro_to_macro_wire_to_another_bit_is_refused(tmp_path):
    """The proof would share ``u_mem_a.Q`` and compare ``u_mem_b.A``, so the
    swapped bits would pass unexamined: the real ``u_mem_b`` reads another
    value on the gate."""
    with pytest.raises(
        equiv.EquivError,
        match=r"'u_mem_b': input 'A' bit 1 is wired to output 'Q' bit 1 of "
        r"'u_mem_a' on gold but output 'Q' bit 0 of 'u_mem_a' on gate",
    ):
        equiv.run_equiv(_two(tmp_path, _CHAIN, gate=_CHAIN_OTHER_BIT, opaque_cut=_BOTH))
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_check_reports_an_instance_added_to_or_removed_from_the_selection(tmp_path):
    committed = _commit(
        tmp_path,
        equiv.run_equiv(_two(tmp_path, _TWO, name="both.json", opaque_cut=_BOTH)),
    )
    reordered = _two(
        tmp_path, _TWO, name="reordered.json", opaque_cut=["u_mem_b", "u_mem_a"]
    )
    assert equiv.check_equiv_report(committed, reordered)["status"] == "match"

    for name, selected, actual in (
        ("removed.json", ["u_mem_a"], ["u_mem_a"]),
        ("string.json", "u_mem_a", "u_mem_a"),
    ):
        drifted = equiv.check_equiv_report(
            committed, _two(tmp_path, _TWO, name=name, opaque_cut=selected)
        )
        assert drifted["status"] == "drifted"
        failed = [c for c in drifted["checks"] if not c["match"]]
        assert [c["field"] for c in failed] == ["gold.opaque_cut", "gate.opaque_cut"]
        assert [(c["expected"], c["actual"]) for c in failed] == [(_BOTH, actual)] * 2

    one = _two(tmp_path, _TWO, name="one.json", opaque_cut=["u_mem_a"])
    committed_one = _write(
        tmp_path / "one.json.report", json.dumps(equiv.run_equiv(one))
    )
    added = equiv.check_equiv_report(
        committed_one, _two(tmp_path, _TWO, name="added.json", opaque_cut=_BOTH)
    )
    assert added["status"] == "drifted"
    [[gold_check]] = [
        [
            c
            for c in added["checks"]
            if not c["match"] and c["field"] == "gold.opaque_cut"
        ]
    ]
    assert (gold_check["expected"], gold_check["actual"]) == (["u_mem_a"], _BOTH)


@needs_yosys
def test_resume_does_not_adopt_a_record_made_with_another_selection(tmp_path):
    both = equiv.run_equiv(
        _two(tmp_path, _TWO, name="both.json", opaque_cut=_BOTH), resume=True
    )
    assert both["status"] == "equivalent"
    record = json.loads(Path(both["resume"]["record_path"]).read_text(encoding="utf-8"))
    assert record["classification"] == "all_proven"

    removed = equiv.run_equiv(
        _two(tmp_path, _TWO, name="removed.json", opaque_cut=["u_mem_a"]), resume=True
    )

    assert removed["resume"]["resumed_stage"] == 0
    assert removed["status"] == "inconclusive"
