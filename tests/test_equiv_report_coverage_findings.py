"""Cases where the ``klt equiv`` coverage evidence could misstate a run
(issue #11252): registers compared through an alias or a bit selection, a
netlist cut short, a failed stage 1, a source replaced mid-hash, and an
explicit ``null`` under ``--rerun``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import (
    _provenance,
    equiv,
    equiv_aux,
    equiv_coverage,
    equiv_sequential,
    equiv_transition_miter,
)
from klayout_tools._digest import content_hash_bytes, sha256_file
from klayout_tools.equiv import rerun_equiv_report, run_equiv
from klayout_tools.equiv_rerun import tolerated_absent_paths
from test_equiv_resume import _commit_record

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)


def _request(tmp_path: Path, gold_rtl: str, gate_rtl: str, **extra) -> str:
    (tmp_path / "gold.v").write_text(gold_rtl, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate_rtl, encoding="utf-8")
    request = {
        "engine": "yosys-sequential",
        "gold": {"top": "top", "sources": ["gold.v"]},
        "gate": {"top": "top", "sources": ["gate.v"]},
        **extra,
    }
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _flop(register: str, assign: str, width: str = "") -> str:
    return (
        f"module top(input clk, input {width} d, output {width} y);\n"
        f"  reg {width} {register};\n"
        f"  always @(posedge clk) {register} <= d;\n"
        f"  assign y = {assign};\n"
        "endmodule\n"
    )


# --------------------------------------------------------------------------- #
# Registers are compared through whatever paired signal carries their bits
# --------------------------------------------------------------------------- #


@needs_yosys
def test_register_behind_an_output_alias_is_compared(tmp_path):
    report = run_equiv(_request(tmp_path, _flop("r", "r"), _flop("s", "s")))

    assert report["status"] == "equivalent"
    assert report["transition_check"] is None
    assert report["coverage"]["registers"] == {
        "gold": 1,
        "gate": 1,
        "compared": 1,
        "names": ["r"],
    }


@needs_yosys
def test_mux_function_argument_cannot_narrow_the_compared_register(tmp_path):
    rtl = """\
module top(input clk, input [3:0] d, input [1:0] sel, output y, output reg z);
  (* keep *) reg [3:0] state_reg;
  always @(posedge clk) state_reg <= d;
  assign y = state_reg[0];
  always @* case (sel)
    0: z = d[1];
    1: z = d[2];
    2: z = d[3];
    default: z = 0;
  endcase
endmodule
"""
    report = run_equiv(
        _request(
            tmp_path, rtl.replace("state_reg", "a"), rtl.replace("state_reg", "other")
        )
    )

    assert report["status"] == "equivalent"
    assert report["coverage"]["output_bits"]["count"] == 2
    assert report["coverage"]["registers"] == {
        "gold": 1,
        "gate": 1,
        "compared": 0,
        "names": [],
    }


def _log(*pairings: str, q: str = r"\r_gold") -> str:
    return "\n".join(
        (
            "1. Executing EQUIV_MAKE pass (creating equiv checking module).",
            *pairings,
            "2. Executing CLK2FFLOGIC pass (convert clocked FFs).",
            rf"Replacing equiv.$procdff$1_gold ($dff): CLK=\clk_gold, D=\d_gold, "
            f"Q={q}",
        )
    )


def _pair(name: str, signal: str) -> str:
    return (
        f"Presumably equivalent wires: {name}_gold ({signal}), "
        rf"{name}_gate (\x_gate) -> {name}"
    )


_HIGH = _pair("hi", r"\r_gold [3:2]")
_LOW = _pair("lo", r"{ \r_gold [1] \r_gold [0] }")
_SKIPPED = "  Skipping signal bit w_gate [1]: undriven on gate side."


@pytest.mark.parametrize(
    ("log", "widths", "names"),
    [
        (_log(_HIGH), {"r": 4}, []),
        (_log(_HIGH, _LOW), {"r": 4}, ["r"]),
        (_log(_pair("y", r"\r_gold [2]"), q=r"\r_gold [2]"), {}, ["r"]),
        (_log(_HIGH, q=r"\r_gold [3:1]"), {}, []),
        (_log(_pair("r", r"\r_gold"), _SKIPPED), {"r": 2}, []),
        (_log(_pair("w", r"\r_gold"), _SKIPPED), {"r": 2, "w": 2}, []),
        (_log(_pair("w", r"{ 1'0 \r_gold }"), _SKIPPED), {"r": 1, "w": 2}, ["r"]),
    ],
    ids=[
        "half",
        "both-halves",
        "one-bit-flop",
        "partial-flop",
        "skipped-own-bit",
        "skipped-alias-bit",
        "skipped-constant-bit",
    ],
)
def test_a_register_is_compared_only_when_every_flip_flop_bit_is(log, widths, names):
    registers = equiv_coverage.stage1_coverage(log, set(), widths)["registers"]

    assert registers["names"] == names
    assert registers["compared"] == len(names)


@pytest.mark.parametrize(
    "log",
    [
        _log(_HIGH),
        _log(_pair("w", r"{ \r_gold $auto$1_gold }"), _SKIPPED),
    ],
    ids=["unknown-register-width", "unplaceable-skipped-bit"],
)
def test_unplaceable_register_bits_make_registers_null(log):
    assert equiv_coverage.stage1_coverage(log, set())["registers"] is None


# --------------------------------------------------------------------------- #
# A netlist cut short establishes no interface
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text",
    [
        "",
        "module gate(y);\n",
        "module gold(",
        "module gold(y);\n  output y;\n",
        "module gold(y);\n  output y;\n\nmodule gate(y);\nendmodul",
        "module gold(y);\n  output y;\nmodule gate(y);\nendmodule\n",
    ],
    ids=[
        "empty",
        "gate-only",
        "header-cut",
        "no-endmodule",
        "cut-in-next",
        "next-module-ended",
    ],
)
def test_partial_netlist_gives_no_output_bits(tmp_path, text):
    netlist = tmp_path / "netlist.v"
    netlist.write_text(text, encoding="utf-8")

    assert equiv_coverage.output_bits(str(netlist)) is None


def test_transition_proof_supplies_the_outputs_a_cut_netlist_lacks(tmp_path):
    miter = tmp_path / "miter.json"
    netnames = {"klt_cmp.out.y[0]": {}, "klt_cmp.out.y[1]": {}, "klt_cmp.reg.q.D": {}}
    module = equiv_transition_miter.MODULE
    miter.write_text(json.dumps({"modules": {module: {"netnames": netnames}}}))

    class Proven:
        status, miter_path = "proven", str(miter)

    block = equiv_coverage.committed_stage1_coverage(
        None, None, str(tmp_path / "absent.v"), Proven()
    )
    assert block["output_bits"] == {"count": 2, "ports": [{"name": "y", "width": 2}]}

    Proven.miter_path = str(tmp_path / "gone.json")
    block = equiv_coverage.committed_stage1_coverage(
        None, None, str(tmp_path / "absent.v"), Proven()
    )
    assert block["output_bits"] is None


@needs_yosys
def test_timed_out_stage_one_takes_outputs_from_the_proof(tmp_path, monkeypatch):
    """Stage 1 is killed leaving an empty netlist and a log that already holds
    pairing lines; the transition check runs on real Yosys and proves."""
    from klayout_tools.equiv_yosys import _YosysRunResult

    real = equiv_sequential._run_yosys_subprocess

    def killed_stage1(script, *args, **kwargs):
        if Path(script).name != "equiv_seq_stage1.ys":
            return real(script, *args, **kwargs)
        Path(script).with_name("equiv_seq_netlist.v").write_text("")
        return _YosysRunResult(
            returncode=-9,
            stdout=_log(_pair("r", r"\r_gold")),
            stderr="",
            timed_out=True,
            elapsed_s=0.1,
        )

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", killed_stage1)
    report = run_equiv(_request(tmp_path, _flop("r", "r"), _flop("r", "r")))

    assert report["status"] == "equivalent"
    assert report["coverage"] == {
        "output_bits": {"count": 1, "ports": [{"name": "y", "width": 1}]},
        "equiv_cells": None,
        "registers": None,
    }


# --------------------------------------------------------------------------- #
# A failed stage 1 publishes nothing of stage 1's
# --------------------------------------------------------------------------- #


@needs_yosys
def test_opaque_stop_publishes_no_proof_coverage(tmp_path):
    """The pre-proof check stops before Yosys pairs registers or proves cells."""
    (tmp_path / "bb.v").write_text(
        "(* blackbox *)\nmodule mac(input [3:0] A, output [3:0] Q);\nendmodule\n"
    )
    rtl = (
        "module top(input clk, input [3:0] d, output reg [3:0] y);\n"
        "  reg [3:0] r;\n  wire [3:0] q;\n  mac u(.A(r), .Q(q));\n"
        "  always @(posedge clk) begin r <= d; y <= q; end\nendmodule\n"
    )
    side = {"sources": ["rtl.v"], "top": "top", "blackbox_verilog": ["bb.v"]}
    (tmp_path / "rtl.v").write_text(rtl)
    report = run_equiv(_request(tmp_path, rtl, rtl, gold=side, gate=side))

    assert report["status"] == "inconclusive"
    assert "opaque_cell_unprovable" in [d["code"] for d in report["diagnostics"]]
    log = Path(report["artifacts"]["log_path"]).read_text()
    assert "Executing JSON backend" in log
    assert "Executing EQUIV_MAKE pass" not in log
    assert report["coverage"]["equiv_cells"] is None
    assert report["coverage"]["registers"] is None


# --------------------------------------------------------------------------- #
# content_hash and source_hashes come from one read
# --------------------------------------------------------------------------- #


def test_content_hash_is_derived_from_the_recorded_source_hashes(tmp_path, monkeypatch):
    gold, gate = tmp_path / "gold.v", tmp_path / "gate.v"
    gold.write_text("gold")
    gate.write_text("gate")
    reads: list[str] = []

    def replaced_after_read(path):
        digest = sha256_file(path)
        reads.append(path)
        Path(path).write_text(f"replaced {len(reads)}")
        return digest

    # Every module that could read a source to hash it.
    for module in (_provenance, equiv_coverage):
        monkeypatch.setattr(module, "sha256_file", replaced_after_read)
    block = equiv_aux._equiv_input_provenance(
        {"sources": [str(gold)]}, {"sources": [str(gate)]}
    )

    recorded = [e["sha256"] for side in block["source_hashes"].values() for e in side]
    combined = content_hash_bytes("".join(sorted(recorded)).encode())
    assert block["content_hash"] == combined
    assert reads == [str(gold), str(gate)]


@needs_yosys
@pytest.mark.parametrize(
    "engine, driver", [("yosys", equiv), ("yosys-sequential", equiv_sequential)]
)
def test_source_replaced_after_yosys_cannot_claim_the_verdict(
    tmp_path, monkeypatch, engine, driver
):
    rtl = "module top(input a, output y); assign y = a; endmodule\n"
    request = _request(tmp_path, rtl, rtl, engine=engine)
    replacement = tmp_path / "new.v"
    replacement.write_text(rtl.replace("= a", "= ~a"))
    run = driver._run_yosys_subprocess

    def replace_after_proof(*args):
        result = run(*args)
        assert result.returncode == 0
        replacement.replace(tmp_path / "gate.v")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(driver, "_run_yosys_subprocess", replace_after_proof)
        with pytest.raises(equiv.EquivError, match=r"gate\.v.*changed during"):
            run_equiv(request)

    assert run_equiv(request, resume=True)["status"] == "counterexample"


@needs_yosys
def test_source_restored_after_stage_one_cannot_seed_a_checkpoint(
    tmp_path, monkeypatch
):
    rtl = "module top(input a, output y); assign y = a; endmodule\n"
    request = _request(tmp_path, rtl, rtl.replace("= a", "= ~a"))
    link = tmp_path / "selected"
    original = tmp_path / "original"
    temporary = tmp_path / "temporary"
    original.mkdir()
    temporary.mkdir()
    (tmp_path / "gate.v").rename(original / "rtl.v")
    (temporary / "rtl.v").write_text(rtl)
    link.symlink_to(original, target_is_directory=True)
    (tmp_path / "gate.v").symlink_to(link / "rtl.v")
    launch = equiv_sequential._run_yosys_subprocess

    def retarget_during_proof(*args):
        # Only the symlink changes. Both targets and the final bytes of gate.v
        # are identical to their state before this call. The proof reads the
        # private copy, so the temporary gate is never seen.
        link.unlink()
        link.symlink_to(temporary, target_is_directory=True)
        try:
            result = launch(*args)
            assert "Equivalence successfully proven!" not in result.stdout
            return result
        finally:
            link.unlink()
            link.symlink_to(original, target_is_directory=True)

    with monkeypatch.context() as patch:
        patch.setattr(equiv_sequential, "_run_yosys_subprocess", retarget_during_proof)
        with pytest.raises(equiv.EquivError, match=r"gate\.v.*changed during"):
            run_equiv(request)

    resumed = run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 0
    assert resumed["status"] == "counterexample"


@needs_yosys
def test_resume_rechecks_a_proof_from_before_the_input_guard(tmp_path, monkeypatch):
    rtl = "module top(input a, output y); assign y = a; endmodule\n"
    request = _request(tmp_path, rtl, rtl.replace("= a", "= ~a"))
    monkeypatch.setattr(equiv_sequential, "yosys_version", lambda _: "0.67+post")
    # The reviewed recipe could commit all_proven for these unequal inputs
    # when the gate was temporarily replaced between fingerprinting and Yosys.
    _commit_record(
        tmp_path,
        fingerprint="94b89a036604656de0c5de082bb21b39361d14f448a322a83d7dcb6ede148970",
    )
    resumed = run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 0
    assert resumed["status"] == "counterexample"
    assert any("fingerprint mismatch" in d["message"] for d in resumed["diagnostics"])


# --------------------------------------------------------------------------- #
# An explicit null is not a legacy omission
# --------------------------------------------------------------------------- #


def test_an_explicit_null_is_carried():
    pins = {"source_hashes": None, "aux_hashes": None}
    report = {"coverage": None, "provenance": {"input": pins}}

    assert tolerated_absent_paths(report) == frozenset()


@needs_yosys
@pytest.mark.parametrize(
    "path",
    [("coverage",), ("provenance", "input", "source_hashes")],
    ids=["coverage", "source-hashes"],
)
def test_rerun_reports_drift_on_explicitly_null_evidence(tmp_path, path):
    request = _request(tmp_path, _flop("r", "r"), _flop("r", "r"))
    report = run_equiv(request)
    node = report
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = None
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(report))

    result = rerun_equiv_report(str(committed), request)

    assert result["status"] == "drifted"
    assert any(e["field"].startswith(".".join(path)) for e in result["drift"])
