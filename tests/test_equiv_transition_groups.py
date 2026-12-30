"""The register-transition proof is asked in groups once one query is too much
(issue #12078).

One query over every compared bit reported nothing when a single cone was too
hard. These tests pin what the report may say after that: a bit is proven only
if a successful query asserted it, a hard group does not hide the easy ones, a
found model still ends in ``not_proven``, and the stage keeps to its
``timeout_s``. The timeouts are made deterministic through the ``run_yosys``
seam: a fake Yosys for the driver's decisions, and the real one behind a seam
that "times out" chosen bits for the circuits it is handed.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_transition_groups
from klayout_tools.equiv_rerun import tolerated_absent_paths
from klayout_tools.equiv_transition import (
    ANALYSIS_SCRIPT,
    MITER_JSON,
    PROOF_LOG,
    PROOF_SCRIPT,
    TransitionOutcome,
    run_transition_check,
)
from klayout_tools.equiv_transition_groups import Cones, bits_of, progress
from klayout_tools.equiv_transition_miter import Comparison

needs_yosys = pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")

_GROUP = equiv_transition_groups.GROUP_STEM
_SUCCESS = "SAT proof finished - no model found: SUCCESS!\n"
_SOLVER_TIMEOUT = "Interrupted SAT solver: TIMEOUT!\n"
_WIDTH = 4
_TIMEOUT_S = 60.0


def _design() -> dict:
    """Both sides load ``q`` from ``d`` (one shared net, nothing to search)
    and ``p`` from a multiplier whose operands the gate swaps."""

    def side(swapped: bool) -> dict:
        nets = iter(range(2, 1000))
        take = lambda: [next(nets) for _ in range(_WIDTH)]  # noqa: E731
        clk = [next(nets)]
        a, b, d, product, q, p = (take() for _ in range(6))
        left, right = (b, a) if swapped else (a, b)
        cells = {
            "mul": {
                "type": "$mul",
                "port_directions": {"A": "input", "B": "input", "Y": "output"},
                "connections": {"A": left, "B": right, "Y": product},
            }
        }
        for name, loads, state in (("q", d, q), ("p", product, p)):
            for bit, (load, held) in enumerate(zip(loads, state, strict=True)):
                cells[f"ff_{name}{bit}"] = {
                    "type": "$_DFF_P_",
                    "port_directions": {"C": "input", "D": "input", "Q": "output"},
                    "connections": {"C": clk, "D": [load], "Q": [held]},
                }
        inputs = {"clk": clk, "a": a, "b": b, "d": d}
        outputs = {"q": q, "p": p}
        ports = {
            name: {"direction": direction, "bits": bits}
            for direction, named in (("input", inputs), ("output", outputs))
            for name, bits in named.items()
        }
        netnames = {
            name: {"hide_name": 0, "bits": bits}
            for name, bits in (inputs | outputs).items()
        }
        return {"ports": ports, "cells": cells, "netnames": netnames}

    return {"modules": {"gold": side(False), "gate": side(True)}}


def _labels(name: str, bits: range) -> set[str]:
    return {f"reg.{name}[{bit}].{port}" for bit in bits for port in "CD"}


_EVERY_LABEL = (
    _labels("q", range(_WIDTH))
    | _labels("p", range(_WIDTH))
    | {f"out.{name}[{bit}]" for name in "qp" for bit in range(_WIDTH)}
)
#: The high half of ``p``.
_HARD = _labels("p", range(2, _WIDTH))


def _asked(script_path: str) -> list[str]:
    """The labels the circuit a proof script reads asserts."""

    first = Path(script_path).read_text(encoding="utf-8").splitlines()[0]
    circuit = json.loads(Path(first.split(" ", 1)[1].strip('"')).read_text())
    cells = circuit["modules"]["equiv_transition"]["cells"]
    return [
        name.removeprefix("klt_assert.")
        for name in cells
        if name.startswith("klt_assert.")
    ]


class _FakeYosys:
    """A query times out if it asserts a ``hard`` label, errs on a ``broken``
    one, finds a model for a ``wrong`` one, and proves otherwise. A timed-out
    query is charged all the time it was given."""

    def __init__(self, *, hard=(), wrong=(), broken=(), killed=True) -> None:
        self.hard, self.wrong, self.broken = set(hard), set(wrong), set(broken)
        self.killed = killed
        self.queries: list[tuple[str, set[str], float]] = []

    def __call__(self, script_path: str, timeout_s: float, binary: str = "yosys"):
        name = Path(script_path).name
        if name == ANALYSIS_SCRIPT:
            for line in Path(script_path).read_text().splitlines():
                if line.startswith("write_json "):
                    Path(line[11:]).write_text(json.dumps(_design()))
            return equiv._YosysRunResult(False, 0, "", "", 0.5)
        asked = set(_asked(script_path))
        self.queries.append((name, asked, timeout_s))
        if asked & self.hard:
            stdout = "" if self.killed else _SOLVER_TIMEOUT
            code = None if self.killed else 0
            return equiv._YosysRunResult(self.killed, code, stdout, "", timeout_s)
        if asked & self.broken:
            return equiv._YosysRunResult(False, 1, "", "ERROR: boom\n", 0.5)
        if wrong := asked & self.wrong:
            rows = "".join(f"  \\klt_cmp.{label}  0  0  0\n" for label in wrong)
            stdout = (
                "SAT proof finished - model found: FAIL!\n\n"
                "  Signal Name   Dec   Hex   Bin\n  ----\n" + rows + "\n"
            )
            return equiv._YosysRunResult(False, 0, stdout, "", 0.5)
        return equiv._YosysRunResult(False, 0, _SUCCESS, "", 0.5)


def _run(
    tmp_path: Path, run_yosys, *, gate_liberty=None, **sources
) -> TransitionOutcome:
    side = {"top": "top", "liberty": None, "parameters": {}, "defines": {}}
    return run_transition_check(
        gold=side | {"sources": [sources.get("gold", "gold.v")]},
        gate=side
        | {"sources": [sources.get("gate", "gate.v")], "liberty": gate_liberty},
        port_map={},
        output_dir=str(tmp_path),
        timeout_s=_TIMEOUT_S,
        yosys_binary="yosys",
        run_yosys=run_yosys,
    )


@pytest.mark.usefixtures("frozen_transition_clock")
@pytest.mark.parametrize("killed", [True, False], ids=["killed", "solver-timeout"])
def test_a_hard_cone_leaves_the_other_bits_proven(tmp_path, killed):
    fake = _FakeYosys(hard=_HARD, killed=killed)

    outcome = _run(tmp_path, fake)

    block = outcome.block
    assert outcome.status == block["status"] == "inconclusive"
    assert outcome.diagnostic["code"] == "equiv_transition_inconclusive"
    assert block["registers"] == {"gold": 8, "gate": 8, "mapped": 8}
    assert block["compared"] == {"output_bits": 8, "register_input_bits": 16}
    assert block["proven"] == {
        "registers": 6,
        "output_bits": 8,
        "register_input_bits": 12,
    }
    assert set(block["unproven"]) == _HARD
    assert len(block["mapping"]) == 8
    assert block["violations"] is None
    assert "proven 6 of 8 register pair(s)" in block["reason"]
    assert "8 of 8 primary output bit(s)" in block["reason"]
    assert "not proven: reg.p[2].C" in block["reason"]
    assert outcome.elapsed_s <= _TIMEOUT_S
    # The whole circuit first, on half the budget; then each hard bit alone.
    (first, everything, limit), *groups = fake.queries
    assert (first, everything, limit) == (PROOF_SCRIPT, _EVERY_LABEL, 29.75)
    assert all(name.startswith(_GROUP) for name, _, _ in groups)
    assert _labels("p", range(2, 3)) in [asked for _, asked, _ in groups]
    assert _labels("p", range(3, 4)) in [asked for _, asked, _ in groups]
    assert Path(outcome.log_path).name == PROOF_LOG
    for suffix in (".json", ".ys", ".log"):
        assert (tmp_path / f"{_GROUP}_1{suffix}").is_file()
    assert "-timeout 30 " in (tmp_path / PROOF_SCRIPT).read_text()


@pytest.mark.usefixtures("frozen_transition_clock")
def test_the_whole_circuit_timing_out_alone_still_ends_proven(tmp_path):
    """Every group succeeding is a proof like one successful query."""

    class Slow(_FakeYosys):
        def __call__(self, script_path, timeout_s, binary="yosys"):
            self.hard = _EVERY_LABEL if script_path.endswith(PROOF_SCRIPT) else set()
            return super().__call__(script_path, timeout_s, binary)

    fake = Slow()

    outcome = _run(tmp_path, fake)

    assert outcome.status == "proven", outcome.block["reason"]
    assert outcome.diagnostic["code"] == "equiv_transition_proven"
    assert "16 flip-flop input bit(s) proven equal" in outcome.diagnostic["message"]
    assert outcome.block["unproven"] == []
    assert outcome.block["proven"] == {
        "registers": 8,
        "output_bits": 8,
        "register_input_bits": 16,
    }
    assert outcome.block["violations"] == []
    assert outcome.block["reason"] is None
    assert set().union(*(asked for _, asked, _ in fake.queries[1:])) == _EVERY_LABEL


@pytest.mark.usefixtures("frozen_transition_clock")
def test_one_failed_group_among_proven_ones_is_not_a_proof(tmp_path):
    class Broken(_FakeYosys):
        def __call__(self, script_path, timeout_s, binary="yosys"):
            self.hard = _EVERY_LABEL if script_path.endswith(PROOF_SCRIPT) else set()
            return super().__call__(script_path, timeout_s, binary)

    outcome = _run(tmp_path, Broken(broken=_labels("p", range(3, 4))))

    assert outcome.status == "inconclusive"
    assert "ERROR: boom" in outcome.block["reason"]
    assert set(outcome.block["unproven"]) == _labels("p", range(2, 4))
    assert outcome.block["proven"]["registers"] == 6


def test_groups_the_budget_never_reaches_are_not_proven(
    tmp_path, monkeypatch, frozen_transition_clock
):
    """Writing the first group's circuit spends what is left: nothing more
    runs, and nothing is counted as proven."""

    circuit = Cones.circuit

    def slow(self, comparisons):
        frozen_transition_clock.advance(_TIMEOUT_S)
        return circuit(self, comparisons)

    monkeypatch.setattr(Cones, "circuit", slow)
    fake = _FakeYosys(hard=_HARD)

    outcome = _run(tmp_path, fake)

    assert [name for name, _, _ in fake.queries] == [PROOF_SCRIPT]
    assert outcome.status == "inconclusive"
    assert set(outcome.block["unproven"]) == _EVERY_LABEL
    assert outcome.block["proven"] == {
        "registers": 0,
        "output_bits": 0,
        "register_input_bits": 0,
    }


@pytest.mark.usefixtures("frozen_transition_clock")
def test_a_refuted_group_is_reported_although_another_timed_out(tmp_path):
    fake = _FakeYosys(hard={"reg.p[0].D"}, wrong={"reg.p[3].D"})

    outcome = _run(tmp_path, fake)

    assert outcome.status == "not_proven"
    assert outcome.diagnostic["code"] == "equiv_transition_not_proven"
    assert outcome.block["violations"] == ["reg.p[3].D"]
    assert outcome.block["reason"].endswith("compared bits differ: reg.p[3].D")
    assert "reg.p[3].D" in outcome.block["unproven"]
    assert "reg.p[0].D" in outcome.block["unproven"]
    assert outcome.block["proven"]["registers"] == 4
    # The model ends the search.
    assert "reg.p[3].D" in fake.queries[-1][1]


@pytest.mark.usefixtures("frozen_transition_clock")
def test_a_refuted_whole_query_runs_no_group(tmp_path):
    fake = _FakeYosys(wrong={"reg.p[3].D"})

    outcome = _run(tmp_path, fake)

    assert outcome.status == "not_proven"
    assert [name for name, _, _ in fake.queries] == [PROOF_SCRIPT]
    assert fake.queries[0][2] == 29.75
    assert outcome.block["violations"] == ["reg.p[3].D"]
    assert set(outcome.block["unproven"]) == _EVERY_LABEL


@pytest.mark.usefixtures("frozen_transition_clock")
def test_the_stage_keeps_to_its_budget_when_nothing_completes(tmp_path):
    fake = _FakeYosys(hard=_EVERY_LABEL)

    outcome = _run(tmp_path, fake)

    assert outcome.status == "inconclusive"
    assert outcome.elapsed_s <= _TIMEOUT_S
    assert outcome.block["proven"]["registers"] == 0
    assert set(outcome.block["unproven"]) == _EVERY_LABEL
    assert all(limit <= _TIMEOUT_S for _, _, limit in fake.queries)


@pytest.mark.usefixtures("frozen_transition_clock")
def test_a_group_that_cannot_be_written_ends_the_search(tmp_path, monkeypatch):
    def full(self, comparisons):
        raise OSError("disk full")

    monkeypatch.setattr(Cones, "circuit", full)
    fake = _FakeYosys(hard=_HARD)

    outcome = _run(tmp_path, fake)

    assert outcome.status == "inconclusive"
    assert "could not write the proof artifacts (disk full)" in outcome.block["reason"]
    assert [name for name, _, _ in fake.queries] == [PROOF_SCRIPT]
    assert set(outcome.block["unproven"]) == _EVERY_LABEL


@pytest.mark.usefixtures("frozen_transition_clock")
def test_a_circuit_that_cannot_be_written_still_reports_the_map(tmp_path):
    (tmp_path / MITER_JSON).mkdir()
    fake = _FakeYosys()

    outcome = _run(tmp_path, fake)

    assert outcome.status == "inconclusive"
    assert outcome.block["reason"].startswith("could not write the proof artifacts")
    assert outcome.log_path is None
    assert fake.queries == []
    assert outcome.block["registers"]["mapped"] == 8
    assert set(outcome.block["unproven"]) == _EVERY_LABEL


def _compare(label: str, left, right) -> Comparison:
    return Comparison(label, "klt_cmp." + label, left, right)


def test_a_register_is_proven_only_with_all_of_its_assertions():
    comparisons = [
        _compare("out.q[0]", 1, 1),
        _compare("reg.state.q[0].C", 2, 2),
        _compare("reg.state.q[0].D", 3, 4),
        _compare("defined.state.q[0].D", 5, "0"),
    ]

    assert [bit.name for bit in bits_of(comparisons)] == [
        "out.q[0]",
        "reg.state.q[0]",
    ]
    some = progress(comparisons, frozenset(c.label for c in comparisons[:3]))
    assert some["proven"] == {
        "registers": 0,
        "output_bits": 1,
        "register_input_bits": 2,
    }
    assert some["unproven"] == ["defined.state.q[0].D"]


def test_a_cone_follows_a_cell_of_unknown_direction_both_ways():
    """Keeping too much of the circuit is sound; losing a driver is not."""

    module = {
        "ports": {},
        "cells": {
            "klt_assert.out.q[0]": {
                "port_directions": {"A": "input"},
                "connections": {"A": [5]},
            },
            "gate": {"port_directions": {"Y": "output"}, "connections": {"Y": [5]}},
            "unknown": {"connections": {"A": [6], "Y": [5]}},
            "elsewhere": {
                "port_directions": {"Y": "output"},
                "connections": {"Y": [9]},
            },
        },
        "netnames": {"klt_cmp.out.q[0]": {"bits": [5]}},
    }

    circuit = Cones(module).circuit([_compare("out.q[0]", 5, 6)])

    kept = circuit["equiv_transition"]["cells"]
    assert sorted(kept) == ["gate", "klt_assert.out.q[0]", "unknown"]


def test_a_report_written_before_the_counts_still_reruns():
    fields = {
        ("transition_check", name)
        for name in ("proven", "unproven", "complemented_registers")
    }
    assert fields <= tolerated_absent_paths({"transition_check": {"status": "proven"}})
    carried = {name: None for _, name in fields}
    for block in (carried, None):
        assert fields.isdisjoint(tolerated_absent_paths({"transition_check": block}))


# --------------------------------------------------------------------------- #
# Real Yosys on the group circuits, with the timeouts made by the seam
# --------------------------------------------------------------------------- #

_MULTIPLY = """\
module top(input clk, input [3:0] a, input [3:0] b, input [7:0] d,
           output reg [7:0] q, output reg [7:0] p);
  always @(posedge clk) begin q <= d; p <= PRODUCT; end
endmodule
"""


def _timing_out(hard):
    """Real Yosys, except that a query over a ``hard`` label never finishes."""

    def run(script_path: str, timeout_s: float, binary: str = "yosys"):
        if Path(script_path).name != ANALYSIS_SCRIPT:
            if any(hard(label) for label in _asked(script_path)):
                return equiv._YosysRunResult(True, None, "", "", 0.01)
        return equiv._run_yosys_subprocess(script_path, timeout_s, binary)

    return run


def _products(tmp_path: Path, gate_product: str) -> dict[str, str]:
    paths = {}
    for side, product in (("gold", "a * b"), ("gate", gate_product)):
        path = tmp_path / f"{side}.v"
        path.write_text(_MULTIPLY.replace("PRODUCT", product))
        paths[side] = str(path)
    return paths


def _high_product_bits(label: str) -> bool:
    found = re.match(r"reg\.p\[(\d+)\]", label)
    return bool(found) and int(found.group(1)) >= 2


@needs_yosys
def test_the_easy_bits_of_a_real_multiplier_pair_are_proven(tmp_path):
    outcome = _run(
        tmp_path, _timing_out(_high_product_bits), **_products(tmp_path, "b * a")
    )

    block = outcome.block
    assert outcome.status == "inconclusive", block["reason"]
    assert block["registers"] == {"gold": 16, "gate": 16, "mapped": 16}
    # All of `q`, and the two low bits of `p`.
    assert block["proven"]["registers"] == 10
    assert block["proven"]["output_bits"] == 16
    assert set(block["unproven"]) == _labels("p", range(2, 8))


def _after_whole_timeout(script_path, timeout_s, binary="yosys"):
    if Path(script_path).name == PROOF_SCRIPT:
        return equiv._YosysRunResult(True, None, "", "", 0.01)
    return equiv._run_yosys_subprocess(script_path, timeout_s, binary)


@needs_yosys
def test_real_groups_prove_and_refute_what_one_query_would(tmp_path):
    proven = _run(tmp_path, _after_whole_timeout, **_products(tmp_path, "b * a"))
    assert proven.status == "proven", proven.block["reason"]
    assert proven.block["unproven"] == []

    wrong = _products(tmp_path, "(b * a) ^ 8'h80")
    refuted = _run(tmp_path, _after_whole_timeout, **wrong)

    assert refuted.status == "not_proven", refuted.block["reason"]
    assert refuted.block["violations"] == ["reg.p[7].D"]
