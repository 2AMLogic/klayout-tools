"""`(* keep_hierarchy *)` in a `klt equiv` design (issue #10919).

`flatten` keeps a module or an instance that carries `keep_hierarchy`, and
`equiv_make` then pairs the surviving instance as a shared free source: its
inputs and its body are never compared, so two designs that differed only
there reported `"equivalent"`. Every proof script now clears the attribute on
modules and on cells before `flatten`, so each side is fully inlined.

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
from test_synthesize_equiv_gate import _write, _write_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

_KEEP_CLEAR = [
    "setattr -mod -unset keep_hierarchy",
    "setattr -unset keep_hierarchy */*",
]

_ENGINES = ("yosys", "yosys-sequential")


def _side_rtl(*, attr_on: str, body: str, feed: str, nested: bool) -> str:
    """One side of a pair: `sub` under top `t`, directly or through `mid`.
    `attr_on` puts the attribute on `sub` itself or on its instance, `body`
    is `sub`'s logic and `feed` is what its `d` input is wired to."""
    module_attr = "(* keep_hierarchy *) " if attr_on == "module" else ""
    instance_attr = "(* keep_hierarchy *) " if attr_on == "instance" else ""
    sub = (
        f"{module_attr}module sub(input clk, input [3:0] d, output [3:0] q);\n"
        f"  assign q = {body};\n"
        "endmodule\n"
    )
    inner = f"  {instance_attr}sub u_s(.clk(clk), .d({feed}), .q(q));\n"
    if nested:
        return sub + (
            "module mid(input clk, input [3:0] d, output [3:0] q);\n"
            f"{inner}"
            "endmodule\n"
            "module t(input clk, input [3:0] d, output [3:0] o);\n"
            "  wire [3:0] q;\n"
            "  mid u_m(.clk(clk), .d(d), .q(q));\n"
            "  assign o = q;\n"
            "endmodule\n"
        )
    return sub + (
        "module t(input clk, input [3:0] d, output [3:0] o);\n"
        "  wire [3:0] q;\n"
        f"{inner}"
        "  assign o = q;\n"
        "endmodule\n"
    )


def _request(tmp_path, gold_rtl: str, gate_rtl: str, engine: str) -> str:
    return _write_request(
        tmp_path / "equiv.json",
        {
            "engine": engine,
            "gold": {"sources": [_write(tmp_path / "gold.v", gold_rtl)], "top": "t"},
            "gate": {"sources": [_write(tmp_path / "gate.v", gate_rtl)], "top": "t"},
        },
    )


# --- proof scripts (no Yosys) ------------------------------------------------

_FLAT_TOP = "module t(input d, output o);\n  assign o = d;\nendmodule\n"


@pytest.mark.parametrize("sequential_script", [None, "/run/stage1.ys"])
def test_side_prep_clears_keep_hierarchy_on_modules_and_cells(sequential_script):
    lines = _side_prep_lines(
        "gold",
        {"top": "t", "sources": ["/a.v"]},
        {},
        sequential_script=sequential_script,
    )

    flatten_at = lines.index("flatten")
    assert lines[flatten_at - 2 : flatten_at] == _KEEP_CLEAR
    # Cleared only once the design is elaborated, and before it is flattened.
    assert lines.index("hierarchy -check -top t") < flatten_at - 2
    assert lines.index("proc") < flatten_at - 2


def test_every_proof_script_clears_keep_hierarchy_on_both_sides(tmp_path):
    gold = {"top": "t", "sources": [_write(tmp_path / "gold.v", _FLAT_TOP)]}
    gate = {"top": "t", "sources": [_write(tmp_path / "gate.v", _FLAT_TOP)]}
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
        flatten_at = [i for i, line in enumerate(lines) if line == "flatten"]
        assert len(flatten_at) == 2, script.name  # once per gold/gate side
        for i in flatten_at:
            assert lines[i - 2 : i] == _KEEP_CLEAR, script.name


# --- live Yosys --------------------------------------------------------------

#: How the gate side differs inside `sub`: `(body, feed)`.
_DIFFS = {"body": ("d + 2", "d"), "input": ("d + 1", "~d")}


@needs_yosys
@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("gate", _DIFFS.values(), ids=list(_DIFFS))
@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
@pytest.mark.parametrize("attr_on", ["module", "instance"])
def test_differing_kept_logic_ends_in_a_counterexample(
    tmp_path, attr_on, nested, gate, engine
):
    gate_body, gate_feed = gate
    report = equiv.run_equiv(
        _request(
            tmp_path,
            _side_rtl(attr_on=attr_on, body="d + 1", feed="d", nested=nested),
            _side_rtl(attr_on=attr_on, body=gate_body, feed=gate_feed, nested=nested),
            engine,
        )
    )

    assert report["status"] == "counterexample"
    assert report["counterexample"] is not None


@needs_yosys
@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
@pytest.mark.parametrize("attr_on", ["module", "instance"])
def test_identical_kept_design_still_proves_equivalent(
    tmp_path, attr_on, nested, engine
):
    rtl = _side_rtl(attr_on=attr_on, body="d + 1", feed="d", nested=nested)

    report = equiv.run_equiv(_request(tmp_path, rtl, rtl, engine))

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


#: The `klt synthesize` replicated-driver idiom (`docs/cli/synthesize.md`,
#: "Fan-out control"): one flop per kept slice instance. `SECOND_D` is what
#: the second copy's flop takes. One-bit ports, and `y` follows `q` whatever
#: `a` is, so a differing flop always shows at an output the replay observes.
_FLOP_SLICES = """\
(* keep_hierarchy *)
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
def test_replicated_flop_slices_are_compared_on_their_own(tmp_path, second_d, status):
    report = equiv.run_equiv(
        _request(
            tmp_path,
            _FLOP_SLICES.replace("SECOND_D", "d"),
            _FLOP_SLICES.replace("SECOND_D", second_d),
            "yosys-sequential",
        )
    )

    assert report["status"] == status
