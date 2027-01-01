"""Ways a map-based ``klt equiv`` proof could say ``"equivalent"`` about two
designs that differ, or refuse two that agree (issue #10176), with real Yosys
and no PDK. The pair is the binary counter and hand-written one-hot ring
counter of ``tests/test_equiv_fsm_encoding.py``.

- a wildcard in the map lets the gate's logic read a state the gate is not in;
- without a corresponding start (an asynchronous reset, or declared initial
  values that agree) the induction's step proves nothing about the designs;
- a bus reset, a map path with a space and the names Yosys writes for
  generate blocks and escaped identifiers must all still prove;
- the start must compare the pairs the induction assumed and no others;
- a stage-2 trace from the all-zero start never shows that a mapped pair
  differs.
"""

from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest

from klayout_tools import equiv_artifacts, equiv_sequential
from klayout_tools._digest import content_hash_bytes
from klayout_tools.equiv import check_equiv_report, run_equiv
from klayout_tools.equiv_verdict import require_equivalence
from klayout_tools.output_lock import OutputLockError
from test_equiv_fsm_encoding import (
    _COUNTER_MAP,
    _COUNTER_RTL,
    _RING_NEXT,
    _RING_RTL,
    _SWAPPED_MAP,
)

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

#: The map's idle code with one bit left open: `0011` also reads as idle.
_WILDCARD_MAP = _COUNTER_MAP.replace(".map 00 0001", ".map 00 00-1")

#: Enters `4'b0011` on the fourth edge after reset and diverges from the
#: counter on the sixth, though it agrees with it from every listed code.
_WILDCARD_MUTANT_RTL = _RING_RTL.replace(
    _RING_NEXT, "state <= {state[2:0], state[3]} | {2'b00, state[3], 1'b0};"
)

# clk and rst are shared inputs. The multi-bit state and the output done
# each contribute one assertion, repeated at every step of the final proof.
_COUNTER_COVERAGE = {
    "paired_signals": 4,
    "non_input_pairs": 2,
    "asserted": 2,
    "imported_asserts": 2,
}


def _report(
    tmp_path: Path,
    gold: str,
    gate: str,
    encoding: str | None = _COUNTER_MAP,
    map_name: str = "map.enc",
    resume: bool = False,
) -> dict:
    for name, text in (("gold.v", gold), ("gate.v", gate)):
        (tmp_path / name).write_text(text, encoding="utf-8")
    map_field = {} if encoding is None else {"fsm_encoding": map_name}
    if encoding is not None:
        (tmp_path / map_name).write_text(encoding, encoding="utf-8")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "gold": {"sources": ["gold.v"], "top": "top"},
                "gate": {"sources": ["gate.v"], "top": "top"},
                "engine": "yosys-sequential",
                **map_field,
            }
        ),
        encoding="utf-8",
    )
    return run_equiv(str(request), resume=resume)


def _codes(report: dict) -> list[str]:
    return [diagnostic["code"] for diagnostic in report["diagnostics"]]


def _assert_refused(report: dict, code: str) -> None:
    assert report["status"] == "inconclusive"
    assert code in _codes(report)
    with pytest.raises(RuntimeError, match="did not reach a verdict"):
        require_equivalence(
            report,
            error_cls=RuntimeError,
            counterexample_prefix="x",
            no_verdict_prefix="y",
        )


# --------------------------------------------------------------------------- #
# The substitution
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("signal", ["state", r"\state"])
def test_a_wildcard_row_never_hides_a_state_the_gate_reaches(tmp_path, signal):
    encoding = _WILDCARD_MAP.replace(".fsm top state", f".fsm top {signal}")
    report = _report(tmp_path, _COUNTER_RTL, _WILDCARD_MUTANT_RTL, encoding)

    _assert_refused(report, "fsm_map_unfaithful")
    assert report["reset_check"]["status"] == "failed"


def _replace_file(path: Path, encoding: str) -> None:
    replacement = path.with_suffix(".new")
    replacement.write_text(encoding, encoding="utf-8")
    replacement.replace(path)


def test_a_map_replaced_after_stage_one_drifts_the_report(tmp_path, monkeypatch):
    launch = equiv_sequential._run_yosys_subprocess
    encoding = tmp_path / "map.enc"

    def replace_after_stage_one(script, timeout, binary):
        result = launch(script, timeout, binary)
        if Path(script).name == "equiv_seq_stage1.ys":
            _replace_file(encoding, _COUNTER_MAP)
        return result

    monkeypatch.setattr(
        equiv_sequential, "_run_yosys_subprocess", replace_after_stage_one
    )
    report = _report(tmp_path, _COUNTER_RTL, _WILDCARD_MUTANT_RTL, _WILDCARD_MAP)

    _assert_refused(report, "fsm_map_unfaithful")
    assert report["provenance"]["input"]["aux_content_hash"] == content_hash_bytes(
        _WILDCARD_MAP.encode()
    )
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")
    check = check_equiv_report(str(committed), str(tmp_path / "request.json"))
    assert check["status"] == "drifted"
    assert [c["field"] for c in check["checks"] if not c["match"]] == [
        "provenance.input.aux_content_hash"
    ]


def test_map_replacement_during_stage_one_cannot_poison_resume(tmp_path, monkeypatch):
    launch = equiv_sequential._run_yosys_subprocess
    encoding = tmp_path / "map.enc"

    def replace_during_stage_one(script, timeout, binary):
        if Path(script).name != "equiv_seq_stage1.ys":
            return launch(script, timeout, binary)
        _replace_file(encoding, _WILDCARD_MAP)
        try:
            return launch(script, timeout, binary)
        finally:
            _replace_file(encoding, _COUNTER_MAP)

    with monkeypatch.context() as patch:
        patch.setattr(
            equiv_sequential, "_run_yosys_subprocess", replace_during_stage_one
        )
        first = _report(tmp_path, _COUNTER_RTL, _WILDCARD_MUTANT_RTL, resume=True)
    resumed = run_equiv(str(tmp_path / "request.json"), resume=True)

    assert first["status"] == resumed["status"] == "inconclusive"
    assert resumed["resume"]["resumed_stage"] == 1


def test_concurrent_proof_cannot_replace_the_running_script(tmp_path, monkeypatch):
    launch = equiv_sequential._run_yosys_subprocess
    claim = equiv_artifacts.hold_output_dir
    entered, refused, proceed = Event(), Event(), Event()

    def pause_stage_one(script, timeout, binary):
        if Path(script).name == "equiv_seq_stage1.ys" and not entered.is_set():
            entered.set()
            assert proceed.wait(15)
        return launch(script, timeout, binary)

    @contextmanager
    def note_refusal(path, **options):
        try:
            with claim(path, **options) as held:
                yield held
        except OutputLockError:
            refused.set()
            raise

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", pause_stage_one)
    monkeypatch.setattr(equiv_artifacts, "hold_output_dir", note_refusal)
    with ThreadPoolExecutor(max_workers=2) as worker:
        first = worker.submit(_report, tmp_path, _COUNTER_RTL, _RING_RTL)
        try:
            assert entered.wait(15)
            _replace_file(tmp_path / "map.enc", _WILDCARD_MAP)
            second = worker.submit(run_equiv, str(tmp_path / "request.json"))
            # Observed, not timed: the second run found the writer lock taken.
            assert refused.wait(15)
        finally:
            proceed.set()
        original = first.result(timeout=60)
        changed = second.result(timeout=60)

    assert original["status"] == "equivalent"
    _assert_refused(changed, "fsm_map_unfaithful")
    assert original["artifacts"]["attempt_dir"] != changed["artifacts"]["attempt_dir"]


def test_an_unfaithful_map_is_refused_even_beside_a_correct_gate(tmp_path):
    """The check is over every register value, not the reachable ones: it
    cannot tell that this gate never enters the open code."""

    report = _report(tmp_path, _COUNTER_RTL, _RING_RTL, _WILDCARD_MAP)

    _assert_refused(report, "fsm_map_unfaithful")


def test_the_one_hot_wildcards_synth_writes_are_faithful(tmp_path):
    """`synth -encfile` leaves every other bit of a one-hot code open; each
    such value is covered by another row, so it re-encodes to `x`."""

    dashed = ".fsm top state\n.map 00 ---1\n.map 01 --1-\n.map 10 -1--\n.map 11 1---\n"
    report = _report(tmp_path, _COUNTER_RTL, _RING_RTL, dashed)

    assert report["status"] == "equivalent"
    assert report["reset_check"]["status"] == "proven"


def test_a_map_that_recodes_nothing_is_never_equivalent(tmp_path):
    stray = _COUNTER_MAP.replace("state", "absent")

    report = _report(tmp_path, _COUNTER_RTL, _COUNTER_RTL, stray)

    _assert_refused(report, "fsm_reset_inconclusive")
    assert report["reset_check"]["status"] == "inconclusive"
    assert report["reset_check"]["coverage"] is None


# --------------------------------------------------------------------------- #
# The start
# --------------------------------------------------------------------------- #

_ASYNC = "posedge clk or posedge rst"


def _no_reset(rtl: str, init: str | None = None, extra: str = "") -> str:
    """``rtl`` with its reset branch gone and ``state`` initialized to
    ``init``."""

    head, body = rtl.split("always", 1)
    start = body.index("state <=", body.index("else"))
    end = body.index(";", start) + 1
    declaration = head.rstrip()
    if init is not None:
        declaration = declaration.replace("state;", f"state = {init};")
    tail = body[end:]
    return f"{declaration}\n  {extra}\n  always @(posedge clk) {body[start:end]}{tail}"


def test_initial_values_that_disagree_are_never_equivalent(tmp_path):
    report = _report(
        tmp_path,
        _no_reset(_COUNTER_RTL, "2'b00"),
        _no_reset(_RING_RTL, "4'b1000"),
    )

    _assert_refused(report, "fsm_reset_mismatch")
    assert report["reset_check"]["status"] == "failed"
    assert report["reset_check"]["coverage"] == _COUNTER_COVERAGE
    assert "declared initial values" in report["reset_check"]["reason"]


def test_initial_values_that_agree_establish_the_start(tmp_path):
    report = _report(
        tmp_path,
        _no_reset(_COUNTER_RTL, "2'b00"),
        _no_reset(_RING_RTL, "4'b0001"),
    )

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["status"] == "proven"
    assert report["reset_check"]["resets"] == {}


@pytest.mark.parametrize(("gold", "gate"), [("2'b00", None), (None, "4'b0001")])
def test_a_start_only_one_side_declares_is_never_equivalent(tmp_path, gold, gate):
    report = _report(
        tmp_path, _no_reset(_COUNTER_RTL, gold), _no_reset(_RING_RTL, gate)
    )

    assert report["status"] == "inconclusive"


def test_no_reset_and_no_initial_value_is_never_equivalent(tmp_path):
    report = _report(tmp_path, _no_reset(_COUNTER_RTL), _no_reset(_RING_RTL))

    _assert_refused(report, "fsm_reset_inconclusive")


def test_another_registers_initial_value_does_not_anchor_the_state(tmp_path):
    """The mapped register is `x` from such a start, and `x === x` holds: the
    query for a start with it defined is what stops the proof."""

    extra = "reg seen = 1'b0;\n  always @(posedge clk) seen <= 1'b1;"
    report = _report(
        tmp_path,
        _no_reset(_COUNTER_RTL, extra=extra),
        _no_reset(_RING_RTL, extra=extra),
    )

    _assert_refused(report, "fsm_reset_inconclusive")


def test_a_reset_overrides_the_initial_values_of_what_it_drives(tmp_path):
    gold = _COUNTER_RTL.replace("reg [1:0] state;", "reg [1:0] state = 2'b00;")
    gate = _RING_RTL.replace("reg [3:0] state;", "reg [3:0] state = 4'b1000;")
    assert gold != _COUNTER_RTL and gate != _RING_RTL

    report = _report(tmp_path, gold, gate)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["resets"] == {"rst": "1"}


def test_a_register_the_reset_does_not_drive_keeps_its_initial_value(tmp_path):
    """What technology mapping does to such a value: the netlist drops it,
    and the register powers up unknown where the RTL says ``0``."""

    def toggling(rtl: str, init: str) -> str:
        rtl = rtl.replace("output done);", "output done, output reg odd);")
        return rtl.replace(
            "  assign done",
            f"  initial begin {init} end\n"
            "  always @(posedge clk) odd <= ~odd;\n  assign done",
        )

    report = _report(
        tmp_path, toggling(_COUNTER_RTL, "odd = 1'b0;"), toggling(_RING_RTL, "")
    )

    _assert_refused(report, "fsm_reset_mismatch")


# --------------------------------------------------------------------------- #
# Names and paths
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("declared", "used"), [("[1:0]", "rst[1]"), ("[4:5]", "rst[4]")]
)
def test_one_bit_of_a_bus_can_be_the_reset(tmp_path, declared, used):
    def bus(rtl: str) -> str:
        rtl = rtl.replace("input rst,", f"input {declared} rst,")
        rtl = rtl.replace(_ASYNC, f"posedge clk or posedge {used}")
        return rtl.replace("if (rst)", f"if ({used})")

    report = _report(tmp_path, bus(_COUNTER_RTL), bus(_RING_RTL))

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["resets"] == {used: "1"}
    assert report["reset_check"]["coverage"] == _COUNTER_COVERAGE


def test_a_map_path_with_a_space_proves(tmp_path):
    report = _report(tmp_path, _COUNTER_RTL, _RING_RTL, map_name="map file.enc")

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["fsm_encoding"] == str(tmp_path / "map file.enc")
    for key in ("script_path", "reset_design_path"):
        assert Path(report["artifacts"][key]).is_file()


@pytest.mark.parametrize(
    ("name", "spelling", "canonical"),
    [
        (r"\fsm-reg", "fsm-reg", "fsm-reg"),
        (r"\g[0].state", "g[0].state", "g[0].state"),
        (r"\fsm-reg", r"\fsm-reg", "fsm-reg"),
        (r"\0fsm", r"\0fsm", r"\0fsm"),
    ],
)
def test_an_escaped_or_generated_register_name_proves(
    tmp_path, name, spelling, canonical
):
    def renamed(rtl: str) -> str:
        return rtl.replace("state", f"{name} ")

    encoding = _COUNTER_MAP.replace("state", spelling)
    report = _report(tmp_path, renamed(_COUNTER_RTL), renamed(_RING_RTL), encoding)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["signals"] == [canonical]
    assert report["reset_check"]["coverage"] == _COUNTER_COVERAGE


# --------------------------------------------------------------------------- #
# The pairing the start is established on
# --------------------------------------------------------------------------- #


def _flagged(rtl: str, flag: str, used: str) -> str:
    """``rtl`` with a kept wire ``flag`` that ``done`` reads through ``used``."""

    return rtl.replace("input rst,", "input rst, input en, input enable2,").replace(
        "assign done = ",
        f"(* keep *) wire flag = {flag};\n  assign done = ({used} & enable2) ^ ",
    )


@pytest.mark.parametrize("resume", [False, True])
def test_a_wire_stage_one_stopped_pairing_is_not_compared_at_the_start(
    tmp_path, resume
):
    """``flag`` has one name and two meanings; the outputs agree. Stage 1
    blacklists it, so the reset base case must not compare it either."""

    gold = _flagged(_COUNTER_RTL, "en", "flag")
    gate = _flagged(_RING_RTL, "~en", "~flag")
    report = _report(tmp_path, gold, gate, resume=resume)
    if resume:
        blacklist = Path(report["artifacts"]["stage1_blacklist_path"])
        blacklist.write_text("flag\nstale\n", encoding="utf-8")
        report = _report(tmp_path, gold, gate, resume=True)
        assert report["resume"]["resumed_stage"] == 1

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["status"] == "proven"
    # Only the additional inputs en and enable2 join the counter's pairs.
    assert report["reset_check"]["coverage"] == dict(
        _COUNTER_COVERAGE, paired_signals=6
    )
    blacklist = Path(report["artifacts"]["stage1_blacklist_path"])
    assert blacklist.read_text(encoding="utf-8") == "flag\n"


# --------------------------------------------------------------------------- #
# Stage 2's trace
# --------------------------------------------------------------------------- #

#: Correct after reset: ``aux`` holds 31 for ever. From the all-zero start it
#: is 0, and ``done`` differs from the counter's.
_AUX_RING_RTL = _RING_RTL.replace(
    "  assign done = state[3];\n",
    """  reg [4:0] aux;
  always @(posedge clk or posedge rst) if (rst) aux <= 5'd31;
    else aux <= aux == 5'd31 ? 5'd31 : aux == 5'd30 ? 5'd0 : aux + 1;
  assign done = state[3] ^ (aux == 5'd0);
""",
)


def _yosys_only(tmp_path: Path, monkeypatch) -> None:
    """``PATH`` with Yosys and no replay simulator."""

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "yosys").symlink_to(shutil.which("yosys"))
    monkeypatch.setenv("PATH", str(bin_dir))
    for name in ("KLT_IVERILOG_BINARY", "KLT_VVP_BINARY", "KLT_YOSYS_BINARY"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "gate, encoding",
    [(_RING_RTL, _SWAPPED_MAP), (_AUX_RING_RTL, _COUNTER_MAP)],
    ids=["wrong-map", "correct-map"],
)
@pytest.mark.parametrize("replay", ["yosys-only", "installed"])
def test_a_trace_from_the_all_zero_start_is_never_a_counterexample(
    tmp_path, monkeypatch, gate, encoding, replay
):
    if replay == "yosys-only":
        _yosys_only(tmp_path, monkeypatch)
    report = _report(tmp_path, _COUNTER_RTL, gate, encoding)

    assert report["status"] == "inconclusive", report["diagnostics"]
    # Whatever a replay said of the trace, its start is the same.
    assert "fsm_counterexample_start_unverified" in _codes(report)
    if replay == "yosys-only":
        assert report["counterexample"]["confirmed_by_simulation"] is None
