"""The ``klt equiv`` coverage parsers, against verbatim stage-1 log excerpts
(issue #11252).

An ``status: "equivalent"`` envelope used to record neither the ``$equiv``
obligations stage 1 proved nor a hash per source file. The report now
carries an additive ``coverage`` block, read off the run's own artifacts by
``klayout_tools.equiv_coverage``; the envelope itself -- each route to
``"equivalent"``, a resumed run, ``--check`` and ``--rerun`` -- is
``tests/test_equiv_report_coverage_envelope.py``. These tests pin the
parsers against real Yosys 0.67+post output (proven and unproven shapes,
every flip-flop family, a register the blacklist dropped) and the ``null``
rule: a value a run did not establish is ``null``, never ``0`` or a guess.
"""

from __future__ import annotations

import pytest

from klayout_tools import equiv_coverage as coverage

#: Verbatim top-level pass excerpts of a real stage-1 log (Yosys 0.67+post):
#: two four-bit registers and two combinational outputs, all paired and
#: proven. The ``D=`` private names and the ``[3:0]`` bit-selects are the
#: shapes the Q parser must not trip on.
_PROVEN_LOG = (
    "18. Executing EQUIV_MAKE pass (creating equiv checking module).\n"
    "Presumably equivalent wires: a_gold (\\a_gold), a_gate (\\a_gate) -> a\n"
    "Presumably equivalent wires: cnt_gold (\\cnt_gold), cnt_gate (\\cnt_gate) -> "
    "cnt\n"
    "Presumably equivalent wires: q_gold (\\q_gold), q_gate (\\q_gate) -> q\n"
    "Presumably equivalent wires: y_gold (\\y_gold), y_gate (\\y_gate) -> y\n"
    "Changing input A of cell $xor$gold.v:6$3_gold ($xor): \\q_gold [1] -> \\q [1]\n"
    "\n"
    "20. Executing CLK2FFLOGIC pass (convert clocked FFs to generic $ff cells).\n"
    "20.1. Executing PEEPOPT pass (run peephole optimizers).\n"
    "Replacing equiv.$procdff$29_gate ($dff): CLK=\\clk_gate, D=$0\\cnt[3:0]_gate, "
    "Q=\\cnt_gate\n"
    "Replacing equiv.$procdff$30_gate ($dff): CLK=\\clk_gate, D=$0\\q[1:0]_gate, "
    "Q=\\q_gate\n"
    "Replacing equiv.$procdff$13_gold ($dff): CLK=\\clk_gold, D=$0\\cnt[3:0]_gold, "
    "Q=\\cnt_gold\n"
    "Replacing equiv.$procdff$14_gold ($dff): CLK=\\clk_gold, D=$0\\q[1:0]_gold, "
    "Q=\\q_gold\n"
    "\n"
    "21. Executing EQUIV_SIMPLE pass.\n"
    "Found 8 unproven $equiv cells (4 groups) in equiv:\n"
    "Proved 2 previously unproven $equiv cells.\n"
    "\n"
    "22. Executing EQUIV_INDUCT pass.\n"
    "Found 6 unproven $equiv cells in module equiv:\n"
    "Proved 6 previously unproven $equiv cells.\n"
    "\n"
    "23. Executing EQUIV_STATUS pass.\n"
    "Found 8 $equiv cells in equiv:\n"
    "Of those cells 8 are proven and 0 are unproven.\n"
    "Equivalence successfully proven!\n"
    "\n"
)

#: The GCD pre/post-route shape (``tests/test_equiv.py`` keeps the same
#: excerpt for the unproven-signal parser): counts read off ``equiv_status``
#: even though most cells were proven by earlier passes' own tallies.
_UNPROVEN_LOG = (
    "24. Executing EQUIV_STATUS pass.\n"
    "Found 1521 $equiv cells in equiv:\n"
    "Of those cells 1428 are proven and 93 are unproven.\n"
    "Unproven $equiv $auto$equiv_make.cc:295:find_same_wires$10212: \\_560_.B_gold "
    "\\_560_.B_gate\n"
    "Unproven $equiv $auto$equiv_make.cc:258:find_same_wires$29: \\result_gold [3] "
    "\\result_gate [3]\n"
    "Found a total of 93 unproven $equiv cells.\n"
    "\n"
)

#: Every flip-flop family ``proc`` leaves plus a latch, on both sides, with a
#: gate-only register nothing on gold pairs with.
_FAMILIES_LOG = (
    "17. Executing EQUIV_MAKE pass (creating equiv checking module).\n"
    "Presumably equivalent wires: q1_gold (\\q1_gold), q1_gate (\\q1_gate) -> q1\n"
    "Presumably equivalent wires: q2_gold (\\q2_gold), q2_gate (\\q2_gate) -> q2\n"
    "Presumably equivalent wires: q3_gold (\\q3_gold), q3_gate (\\q3_gate) -> q3\n"
    "Presumably equivalent wires: q4_gold (\\q4_gold), q4_gate (\\q4_gate) -> q4\n"
    "Presumably equivalent wires: q5_gold (\\q5_gold), q5_gate (\\q5_gate) -> q5\n"
    "Presumably equivalent wires: latch_o_gold (\\latch_o_gold), latch_o_gate "
    "(\\latch_o_gate) -> latch_o\n"
    "\n"
    "19. Executing CLK2FFLOGIC pass (convert clocked FFs to generic $ff cells).\n"
    "19.1. Executing PEEPOPT pass (run peephole optimizers).\n"
    "Replacing equiv.$procdff$76_gate ($dff): CLK=\\clk_gate, D=$0\\q5[1:0]_gate, "
    "Q=\\q5_gate\n"
    "Replacing equiv.$auto$proc_dlatch.cc:547:proc_dlatch$75_gate ($dlatch): "
    "EN=\\en_gate, D=\\a_gate, Q=\\latch_o_gate\n"
    "Replacing equiv.$procdff$94_gate ($adff): CLK=\\clk_gate, D=\\a_gate, "
    "Q=\\q1_gate\n"
    "Replacing equiv.$procdff$89_gate ($dffsr): CLK=\\clk_gate, D={ \\a_gate "
    "\\b_gate }, Q=\\q4_gate\n"
    "Replacing equiv.$procdff$91_gate ($dff): CLK=\\clk_gate, D=$0\\q2[0:0]_gate, "
    "Q=\\q2_gate\n"
    "Replacing equiv.$procdff$90_gate ($dff): CLK=\\clk_gate, D=$0\\q3[1:0]_gate, "
    "Q=\\q3_gate\n"
    "Replacing equiv.$procdff$77_gate ($dff): CLK=\\clk_gate, D=\\a_gate, "
    "Q=\\q6_gate\n"
    "Replacing equiv.$procdff$29_gold ($dff): CLK=\\clk_gold, D=$0\\q5[1:0]_gold, "
    "Q=\\q5_gold\n"
    "Replacing equiv.$auto$proc_dlatch.cc:547:proc_dlatch$28_gold ($dlatch): "
    "EN=\\en_gold, D=\\a_gold, Q=\\latch_o_gold\n"
    "Replacing equiv.$procdff$47_gold ($adff): CLK=\\clk_gold, D=\\a_gold, "
    "Q=\\q1_gold\n"
    "Replacing equiv.$procdff$42_gold ($dffsr): CLK=\\clk_gold, D={ \\a_gold "
    "\\b_gold }, Q=\\q4_gold\n"
    "Replacing equiv.$procdff$44_gold ($dff): CLK=\\clk_gold, D=$0\\q2[0:0]_gold, "
    "Q=\\q2_gold\n"
    "Replacing equiv.$procdff$43_gold ($dff): CLK=\\clk_gold, D=$0\\q3[1:0]_gold, "
    "Q=\\q3_gold\n"
    "\n"
    "20. Executing EQUIV_STATUS pass.\n"
    "Found 9 $equiv cells in equiv:\n"
    "Of those cells 9 are proven and 0 are unproven.\n"
    "\n"
)

_NETLIST = """\
module gold(a, b, y, z, bus);
  input a;
  input b;
  output y;
  output z;
  output [3:0] bus;
  wire _00_;
endmodule

module gate(a, b, y, z, bus);
  input a;
  input b;
  output y;
  output z;
  output [3:0] bus;
endmodule
"""


# --------------------------------------------------------------------------- #
# The parsers, against verbatim log excerpts
# --------------------------------------------------------------------------- #


def test_proven_stage_one_log_gives_cell_counts_and_paired_registers():
    stage1 = coverage.stage1_coverage(_PROVEN_LOG, set())

    assert stage1 == {
        "equiv_cells": {"total": 8, "proven": 8, "unproven": 0},
        "registers": {"gold": 2, "gate": 2, "compared": 2, "names": ["cnt", "q"]},
    }


def test_cell_counts_come_from_equiv_status_not_the_passes_before_it():
    """``equiv_simple`` and ``equiv_induct`` print their own ``Found N
    unproven $equiv cells`` tallies; only ``equiv_status`` counts every
    cell, proven and unproven alike."""
    stage1 = coverage.stage1_coverage(_UNPROVEN_LOG, set())

    assert stage1["equiv_cells"] == {"total": 1521, "proven": 1428, "unproven": 93}
    # No `clk2fflogic`/`equiv_make` section in this excerpt: no register
    # value, rather than one derived from the unproven lines alone.
    assert stage1["registers"] is None


def test_registers_count_flip_flops_of_every_family_and_skip_latches():
    stage1 = coverage.stage1_coverage(_FAMILIES_LOG, set())

    registers = stage1["registers"]
    assert registers["gold"] == 5
    assert registers["gate"] == 6  # q6 exists on gate only
    assert registers["compared"] == 5
    assert registers["names"] == ["q1", "q2", "q3", "q4", "q5"]


def test_blacklisted_register_is_not_compared():
    """A refinement pass that blacklisted ``q4`` re-ran ``equiv_make``
    without pairing it; whether or not that pass still logs the pairing,
    the blacklist file decides."""
    still_logged = _FAMILIES_LOG.replace("Found 9 $equiv", "Found 8 $equiv").replace(
        "cells 9 are proven", "cells 8 are proven"
    )

    for text in (still_logged, _FAMILIES_LOG):
        registers = coverage.stage1_coverage(text, {"q4"})["registers"]
        assert registers["gold"] == 5
        assert registers["compared"] == 4
        assert registers["names"] == ["q1", "q2", "q3", "q5"]


@pytest.mark.parametrize(
    "log",
    [
        "",  # a killed stage 1: its partial output is never trusted
        "4. Executing EQUIV_STATUS pass.\nEquivalence successfully proven!\n",
        "Found 3 unproven $equiv cells (3 groups) in equiv:\n"
        "  Of those cells 1 are proven and 2 are unproven.\n",
        _PROVEN_LOG.replace("Found 8 $equiv cells in equiv:", "Cells: 8"),
        _PROVEN_LOG.replace(
            "Of those cells 8 are proven and 0 are unproven.", "Proven."
        ),
    ],
    ids=[
        "empty",
        "success-line-only",
        "not-equiv-status",
        "tally-shape-a",
        "tally-shape-b",
    ],
)
def test_unestablished_cell_counts_are_null_never_zero(log):
    assert coverage.stage1_coverage(log, set())["equiv_cells"] is None


@pytest.mark.parametrize(
    "log",
    [
        "",
        "23. Executing EQUIV_STATUS pass.\nFound 8 $equiv cells in equiv:\n"
        "  Of those cells 8 are proven and 0 are unproven.\n",
        # A Q the parser cannot read costs the whole value, never part of it.
        _PROVEN_LOG.replace("Q=\\q_gold", "Q=$0\\q[1:0]_gold"),
        _PROVEN_LOG.replace(", Q=\\q_gold", ""),
    ],
    ids=["empty", "status-only", "private-q", "no-q"],
)
def test_unestablished_registers_are_null_never_a_partial_count(log):
    assert coverage.stage1_coverage(log, set())["registers"] is None


def test_output_bits_are_the_output_ports_of_the_pair(tmp_path):
    netlist = tmp_path / "netlist.v"
    netlist.write_text(_NETLIST, encoding="utf-8")

    assert coverage.output_bits(str(netlist)) == {
        "count": 6,
        "ports": [
            {"name": "bus", "width": 4},
            {"name": "y", "width": 1},
            {"name": "z", "width": 1},
        ],
    }
    # The run never wrote a netlist, or wrote one whose ports cannot be
    # read: nothing was compared as far as the report can say.
    assert coverage.output_bits(str(tmp_path / "absent.v")) is None
    unreadable = tmp_path / "unreadable.v"
    unreadable.write_text("module gold(q);\n  output [3:0] bus;\nendmodule\n")
    assert coverage.output_bits(str(unreadable)) is None


def test_coverage_block_defaults_to_null_stage_one_values(tmp_path):
    assert coverage.coverage_block(str(tmp_path / "absent.v"), None) == {
        "output_bits": None,
        "equiv_cells": None,
        "registers": None,
    }
    stage1 = {"equiv_cells": {"total": 1, "proven": 1, "unproven": 0}}
    block = coverage.coverage_block(str(tmp_path / "absent.v"), stage1)
    assert list(block) == ["output_bits", "equiv_cells", "registers"]
    assert block["equiv_cells"] == stage1["equiv_cells"]
    assert block["registers"] is None


def test_committed_stage1_coverage_reads_the_log_and_blacklist(tmp_path):
    log = tmp_path / "stage1.log"
    log.write_text(_FAMILIES_LOG, encoding="utf-8")

    netlist = str(tmp_path / "netlist.v")
    assert coverage.committed_stage1_coverage(str(log), None, netlist)["registers"] == {
        "gold": 5,
        "gate": 6,
        "compared": 5,
        "names": ["q1", "q2", "q3", "q4", "q5"],
    }
    blacklist = tmp_path / "blacklist.txt"
    blacklist.write_text("q2\nq4\n", encoding="utf-8")
    narrowed = coverage.committed_stage1_coverage(str(log), str(blacklist), netlist)
    assert narrowed["registers"]["names"] == ["q1", "q3", "q5"]
    assert narrowed["equiv_cells"] == {
        "total": 9,
        "proven": 9,
        "unproven": 0,
    }
    # A missing blacklist path is no refinement; a missing log, or a stage 1
    # that did not complete (no log path), is no stage.
    missing = coverage.committed_stage1_coverage(
        str(log), str(tmp_path / "nope.txt"), netlist
    )
    assert missing == coverage.committed_stage1_coverage(str(log), None, netlist)
    for log_path in (str(tmp_path / "nope.log"), None):
        assert coverage.committed_stage1_coverage(log_path, None, netlist) == {
            "equiv_cells": None,
            "registers": None,
        }


def test_register_name_that_keeps_its_backslash_is_still_compared():
    """Yosys 0.67+post on ``reg \\0sig ;``: a name starting with a digit
    keeps its backslash in the pairing line and in the blacklist, so the
    flip-flop's Q has to be spelled the same way to be matched."""
    log = "\n".join(
        (
            "3. Executing EQUIV_MAKE pass (creating equiv checking module).",
            r"Presumably equivalent wires: \0sig_gold (\0sig_gold), "
            r"\0sig_gate (\0sig_gate) -> \0sig",
            "5. Executing CLK2FFLOGIC pass (convert clocked FFs to generic $ff cells).",
            r"Replacing equiv.$procdff$4_gate ($dff): CLK=\clk_gate, "
            r"D=\d_gate, Q=\0sig_gate",
            r"Replacing equiv.$procdff$2_gold ($dff): CLK=\clk_gold, "
            r"D=\d_gold, Q=\0sig_gold",
        )
    )
    registers = coverage.stage1_coverage(log, set())["registers"]
    assert registers == {"gold": 1, "gate": 1, "compared": 1, "names": [r"\0sig"]}
    dropped = coverage.stage1_coverage(log, {r"\0sig"})["registers"]
    assert dropped["compared"] == 0 and dropped["names"] == []
