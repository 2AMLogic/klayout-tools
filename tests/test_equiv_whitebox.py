"""`(* whitebox *)` in a `klt equiv` design (issue #10929).

`flatten` keeps a module that carries `whitebox`, and the passes before it
(`hierarchy`, `proc`, `memory_map`) skip the module as well. `equiv_make` then
pairs the surviving instance as a shared free source: its inputs and its body
are never compared, so two designs that differed only there reported
`"equivalent"`. Every proof script now reads each side with `read_verilog
-nowb`, so a module so marked is derived, lowered and flattened like any
other, and strips the attribute again from the placeholders a `-defer` read
leaves. A module declared through `blackbox_verilog` is read `-lib -nowb` and
stays opaque whatever attribute its stub carries.

Pure script tests first (no Yosys), then live-Yosys runs on tiny hand-written
fixtures (a Yosys binary only, no PDK).
"""

from __future__ import annotations

import shutil

import pytest

from klayout_tools import (
    equiv,
    equiv_counterexample,
    equiv_sequential,
    equiv_transition,
)
from klayout_tools.equiv_yosys import _side_prep_lines
from test_equiv_resume import _commit_record
from test_equiv_resume_inputs import _discard_diagnostic
from test_synthesize_equiv_gate import _write, _write_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

_WHITEBOX = "(* whitebox *) "
_STRIP_WHITEBOX = "setattr -mod -unset whitebox =A:whitebox"
_ENGINES = ("yosys", "yosys-sequential")


def _verilog_reads(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("read_verilog")]


# --- proof scripts (no Yosys) ------------------------------------------------


@pytest.mark.parametrize("extra_opt", [False, True])
def test_side_reads_every_verilog_input_without_whitebox(extra_opt):
    side = {
        "top": "t",
        "sources": ["/a.v", "/b.sv"],
        "liberty": None,
        "defines": {"FOO": None},
        "parameters": {"sub.W": 8},
        "blackbox_verilog": ["/bb.v"],
        "blackbox_liberty": ["/m.lib"],
    }

    lines = _side_prep_lines("gold", side, {}, extra_opt=extra_opt)

    assert _verilog_reads(lines) == [
        "read_verilog -nowb -defer -D FOO /a.v",
        "read_verilog -nowb -sv -defer -D FOO /b.sv",
        "read_verilog -lib -nowb /bb.v",
    ]
    # A `-defer` read leaves `$abstract\` placeholders that still carry the
    # attribute: cleared before `chparam` selects one of them.
    strip_at = lines.index(_STRIP_WHITEBOX)
    assert strip_at < lines.index("select -assert-any $abstract\\sub")


_FLAT_TOP = "module t(input d, output o);\n  assign o = d;\nendmodule\n"
_STUB = "(* blackbox *)\nmodule mac(input a, output y);\nendmodule\n"


def test_every_proof_script_reads_both_sides_without_whitebox(tmp_path):
    gold = {
        "top": "t",
        "sources": [_write(tmp_path / "gold.v", _FLAT_TOP)],
        "blackbox_verilog": [_write(tmp_path / "gold_bb.v", _STUB)],
    }
    gate = {
        "top": "t",
        "sources": [_write(tmp_path / "gate.v", _FLAT_TOP)],
        "blackbox_verilog": [_write(tmp_path / "gate_bb.v", _STUB)],
    }
    out = tmp_path / "out"
    out.mkdir()

    equiv._write_script(
        script_path=str(out / "comb.ys"),
        gold=gold,
        gate=gate,
        port_map={},
        netlist_path=str(out / "comb.v"),
        sat_timeout_s=60,
    )
    equiv_sequential._write_sequential_stage1_script(
        script_path=str(out / "stage1.ys"),
        gold=gold,
        gate=gate,
        port_map={},
        netlist_path=str(out / "stage1.v"),
        induction_depth=4,
    )
    equiv_counterexample._write_sequential_stage2_script(
        script_path=str(out / "stage2.ys"),
        gold=gold,
        gate=gate,
        port_map={},
        ports={"d": "input", "o": "output"},
        bmc_depth=4,
        sat_timeout_s=60,
    )
    equiv_transition._write_analysis_script(
        str(out / "transition.ys"),
        gold=gold,
        gate=gate,
        port_map={},
        json_path=str(out / "transition.json"),
    )

    scripts = sorted(out.glob("*.ys"))
    assert [script.name for script in scripts] == [
        "comb.ys",
        "stage1.ys",
        "stage2.ys",
        "transition.ys",
    ]
    for script in scripts:
        lines = script.read_text(encoding="utf-8").splitlines()
        assert _verilog_reads(lines) == [
            f"read_verilog -nowb {tmp_path / 'gold.v'}",
            f"read_verilog -lib -nowb {tmp_path / 'gold_bb.v'}",
            f"read_verilog -nowb {tmp_path / 'gate.v'}",
            f"read_verilog -lib -nowb {tmp_path / 'gate_bb.v'}",
        ], script.name
        # With the attribute gone at read time a plain `flatten` inlines the
        # module; nothing is left for `-wb` to force through.
        assert lines.count("flatten") == 2, script.name


# --- live Yosys --------------------------------------------------------------


def _side_rtl(*, body: str, feed: str, nested: bool, attr: str = _WHITEBOX) -> str:
    """One side of a pair: `sub` under top `t`, directly or through `mid`.
    `attr` is the attribute on `sub`, `body` is `sub`'s logic and `feed` is
    what its `d` input is wired to."""
    sub = (
        f"{attr}module sub(input [3:0] d, output [3:0] q);\n"
        f"  assign q = {body};\n"
        "endmodule\n"
    )
    inner = f"  sub u_s(.d({feed}), .q(q));\n"
    if nested:
        return sub + (
            "module mid(input [3:0] d, output [3:0] q);\n"
            f"{inner}"
            "endmodule\n"
            "module t(input [3:0] d, output [3:0] o);\n"
            "  wire [3:0] q;\n"
            "  mid u_m(.d(d), .q(q));\n"
            "  assign o = q;\n"
            "endmodule\n"
        )
    return sub + (
        "module t(input [3:0] d, output [3:0] o);\n"
        "  wire [3:0] q;\n"
        f"{inner}"
        "  assign o = q;\n"
        "endmodule\n"
    )


def _side(directory, label: str, rtl: str, parameters: dict | None) -> dict:
    side = {"sources": [_write(directory / f"{label}.v", rtl)], "top": "t"}
    if parameters is not None:
        side["parameters"] = parameters
    return side


def _request(
    directory,
    gold_rtl: str,
    gate_rtl: str,
    engine: str,
    gold_parameters: dict | None = None,
    gate_parameters: dict | None = None,
) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    return _write_request(
        directory / "equiv.json",
        {
            "engine": engine,
            "gold": _side(directory, "gold", gold_rtl, gold_parameters),
            "gate": _side(directory, "gate", gate_rtl, gate_parameters),
        },
    )


#: How the gate side differs inside `sub`: `(body, feed)`. `d ^ 1` differs from
#: `d` at bit 0 for every input, so the divergence shows at an output bit the
#: `"yosys-sequential"` replay observes.
_DIFFS = {"body": ("d + 2", "d"), "input": ("d + 1", "d ^ 4'h1")}


@needs_yosys
@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("gate", _DIFFS.values(), ids=list(_DIFFS))
@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
def test_differing_whitebox_logic_ends_in_a_counterexample(
    tmp_path, nested, gate, engine
):
    gate_body, gate_feed = gate

    report = equiv.run_equiv(
        _request(
            tmp_path,
            _side_rtl(body="d + 1", feed="d", nested=nested),
            _side_rtl(body=gate_body, feed=gate_feed, nested=nested),
            engine,
        )
    )

    assert report["status"] == "counterexample"
    assert report["counterexample"] is not None


@needs_yosys
def test_resume_rechecks_an_all_proven_record_from_before_nowb(tmp_path, monkeypatch):
    request = _request(
        tmp_path,
        _side_rtl(body="d + 1", feed="d", nested=False),
        _side_rtl(body="d + 2", feed="d", nested=False),
        "yosys-sequential",
    )
    # 4bb12079 committed this fingerprint and a successful proof log for
    # this pair. Pin the version probe so the recipe alone invalidates it.
    monkeypatch.setattr(equiv_sequential, "yosys_version", lambda _: "0.67+post")
    _commit_record(
        tmp_path,
        fingerprint="a24c2c1acfc8d6c92b9262dbef2f43f8784e2b8da594f1a5eb81739bc227e77a",
    )

    upgraded = equiv.run_equiv(request, resume=True)
    assert upgraded["status"] == "counterexample"
    assert upgraded["resume"]["resumed_stage"] == 0
    assert "fingerprint mismatch" in _discard_diagnostic(upgraded)["message"]

    resumed = equiv.run_equiv(request, resume=True)
    assert resumed["status"] == "counterexample"
    assert resumed["resume"]["resumed_stage"] == 1


@needs_yosys
@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
def test_identical_whitebox_design_still_proves_equivalent(tmp_path, nested, engine):
    rtl = _side_rtl(body="d + 1", feed="d", nested=nested)

    report = equiv.run_equiv(_request(tmp_path, rtl, rtl, engine))

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
@pytest.mark.parametrize("engine", _ENGINES)
def test_whitebox_top_module_is_compared(tmp_path, engine):
    def top(increment: int) -> str:
        return (
            f"{_WHITEBOX}module t(input [3:0] d, output [3:0] o);\n"
            f"  assign o = d + {increment};\n"
            "endmodule\n"
        )

    differing = equiv.run_equiv(
        _request(tmp_path / "differing", top(1), top(2), engine)
    )
    assert differing["status"] == "counterexample"

    identical = equiv.run_equiv(
        _request(tmp_path / "identical", top(1), top(1), engine)
    )
    assert identical["status"] == "equivalent"


#: A module-qualified override reads the sources with `-defer`.
_PARAMETERIZED = """\
(* whitebox *)
module sub #(parameter INV = 0)(input [3:0] d, output [3:0] q);
  assign q = (d + 1) ^ {4{INV}};
endmodule
module t(input [3:0] d, output [3:0] o);
  wire [3:0] q;
  sub u_s(.d(d), .q(q));
  assign o = q;
endmodule
"""


@needs_yosys
@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize(
    ("gate_inv", "status"), [(1, "equivalent"), (0, "counterexample")]
)
def test_whitebox_module_with_a_qualified_override_is_compared(
    tmp_path, engine, gate_inv, status
):
    report = equiv.run_equiv(
        _request(
            tmp_path,
            _PARAMETERIZED,
            _PARAMETERIZED,
            engine,
            gold_parameters={"sub.INV": 1},
            gate_parameters={"sub.INV": gate_inv},
        )
    )

    assert report["status"] == status


#: The `klt synthesize` replicated-driver idiom (`docs/cli/synthesize.md`,
#: "Fan-out control"): one flop per whitebox slice instance. `SECOND_D` is
#: what the second copy's flop takes. One-bit ports, and `y` follows `q`
#: whatever `a` is, so a differing flop always shows at an output the replay
#: observes.
_FLOP_SLICES = """\
(* whitebox *)
module slice(input clk, input d, input a, output y);
  reg q;
  always @(posedge clk) q <= d;
  assign y = a ^ q;
endmodule
module t(input clk, input d, input a, output y0, output y1);
  slice u0(.clk(clk), .d(d), .a(a), .y(y0));
  slice u1(.clk(clk), .d(SECOND_D), .a(a), .y(y1));
endmodule
"""


@needs_yosys
@pytest.mark.parametrize(
    ("second_d", "status"), [("d", "equivalent"), ("~d", "counterexample")]
)
def test_whitebox_flop_slices_are_compared_on_their_own(tmp_path, second_d, status):
    report = equiv.run_equiv(
        _request(
            tmp_path,
            _FLOP_SLICES.replace("SECOND_D", "d"),
            _FLOP_SLICES.replace("SECOND_D", second_d),
            "yosys-sequential",
        )
    )

    assert report["status"] == status


@needs_yosys
def test_flops_inside_a_whitebox_module_reach_the_sequential_scope_guard(tmp_path):
    """A register inlined from a whitebox module reaches the combinational
    engine's `$dff` guard as a real cell. Inlined before `proc` had lowered
    it, the register would vanish and the miter would prove a vacuous
    `"equivalent"` for this pair, which differs."""
    with pytest.raises(equiv.EquivError, match="combinational-only"):
        equiv.run_equiv(
            _request(
                tmp_path,
                _FLOP_SLICES.replace("SECOND_D", "d"),
                _FLOP_SLICES.replace("SECOND_D", "~d"),
                "yosys",
            )
        )


#: A hard macro's stub whose body `read_verilog -lib` would keep. The body
#: says `y = ~a`.
_STUB_WITH_BODY = """\
(* {attr} *)
module mac (input [3:0] a, output [3:0] y);
  assign y = ~a;
endmodule
"""
_USES_MAC = (
    "module t(input [3:0] d, output [3:0] o);\n"
    "  wire [3:0] q;\n"
    "  mac u_m(.a(d), .y(q));\n"
    "  assign o = q;\n"
    "endmodule\n"
)
#: What the stub's body computes, and a design that differs from it.
_BODY_LOGIC = "module t(input [3:0] d, output [3:0] o);\n  assign o = ~d;\nendmodule\n"
_OTHER_LOGIC = "module t(input [3:0] d, output [3:0] o);\n  assign o = d;\nendmodule\n"


@needs_yosys
@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("attr", ["whitebox", "lib_whitebox"])
@pytest.mark.parametrize(
    ("gate_rtl", "forbidden"),
    [(_BODY_LOGIC, "equivalent"), (_OTHER_LOGIC, "counterexample")],
    ids=["body-logic", "other-logic"],
)
def test_declared_stub_body_is_never_used_as_the_macro_logic(
    tmp_path, attr, gate_rtl, forbidden, engine
):
    """Inlined, the stub's body would prove the gold (an instance of `mac`)
    equivalent to `_BODY_LOGIC` and refute it against `_OTHER_LOGIC`. It must
    do neither: the module is declared opaque, so the proof stops at the
    instance."""
    stub = _write(tmp_path / "stub.v", _STUB_WITH_BODY.format(attr=attr))
    gold = {
        "sources": [_write(tmp_path / "gold.v", _USES_MAC)],
        "top": "t",
        "blackbox_verilog": [stub],
    }
    request = _write_request(
        tmp_path / "equiv.json",
        {
            "engine": engine,
            "gold": gold,
            "gate": {"sources": [_write(tmp_path / "gate.v", gate_rtl)], "top": "t"},
        },
    )

    report = equiv.run_equiv(request)

    assert report["status"] != forbidden
    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    [diagnostic] = [
        d for d in report["diagnostics"] if d["code"] == "opaque_cell_unprovable"
    ]
    assert "'mac'" in diagnostic["message"]
