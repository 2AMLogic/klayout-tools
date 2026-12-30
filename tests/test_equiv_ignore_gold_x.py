"""``request.ignore_gold_x`` of ``klt equiv``'s combinational engine
(issue #11742): an ``x`` on a gold output bit is a don't-care.

Pinned here: the mask is per bit and per input assignment, a gate-only ``x``
is still a mismatch, the report says the policy was relaxed and which gold
outputs can be ``x`` (``null`` when that was not established, never a
partial list), and ``--check``/``--rerun`` notice a changed policy.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_gold_x_scan, equiv_replay
from klayout_tools.cli import main
from klayout_tools.equiv import (
    EquivError,
    check_equiv_report,
    rerun_equiv_report,
    run_equiv,
)
from klayout_tools.equiv_gold_x import (
    bits_differ,
    miter_proof_lines,
    resolve_ignore_gold_x,
)
from klayout_tools.equiv_yosys import _YosysRunResult

needs_tools = pytest.mark.skipif(
    not (shutil.which("yosys") and shutil.which("iverilog")),
    reason="yosys and iverilog are not both installed on this machine",
)
needs_verilator = pytest.mark.skipif(
    not shutil.which("verilator"), reason="verilator is not installed on this machine"
)


def _module(body: str, outputs: str = "output y") -> str:
    return f"module t(input a, input s, {outputs});\n  {body}\nendmodule\n"


_GOLD = _module("assign y = s ? 1'bx : a;")
_BUFFER = _module("assign y = a;")

_TWO_BITS = "output [1:0] y"
#: Bit 1 of gold is ``x`` when ``s``; bit 0 is always ``a``.
_HALF_X_GOLD = _module("assign y = {s ? 1'bx : a, a};", _TWO_BITS)


def _request(tmp_path: Path, gold: str, gate: str, **fields) -> str:
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    path = tmp_path / "r.json"
    path.write_text(
        json.dumps(
            {
                "gold": {"sources": ["gold.v"], "top": "t"},
                "gate": {"sources": ["gate.v"], "top": "t"},
                **fields,
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def _relaxed(tmp_path: Path, gold: str, gate: str, **fields) -> dict:
    return run_equiv(_request(tmp_path, gold, gate, ignore_gold_x=True, **fields))


# -- request field ----------------------------------------------------------


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_non_boolean_value_is_a_request_error(value):
    with pytest.raises(EquivError, match=r"request\.ignore_gold_x must be a boolean"):
        resolve_ignore_gold_x({"ignore_gold_x": value}, "yosys")


def test_enabling_it_for_the_sequential_engine_is_a_request_error():
    with pytest.raises(EquivError, match=r"request\.ignore_gold_x is only supported"):
        resolve_ignore_gold_x({"ignore_gold_x": True}, "yosys-sequential")


def test_off_is_accepted_by_either_engine():
    for engine in ("yosys", "yosys-sequential"):
        assert resolve_ignore_gold_x({}, engine) is False
        assert resolve_ignore_gold_x({"ignore_gold_x": False}, engine) is False


@needs_tools
@pytest.mark.parametrize(
    "fields",
    [
        {"ignore_gold_x": "yes"},
        {"ignore_gold_x": True, "engine": "yosys-sequential"},
    ],
)
def test_run_refuses_a_bad_field_before_building_a_proof(tmp_path, fields):
    with pytest.raises(EquivError, match="ignore_gold_x"):
        run_equiv(_request(tmp_path, _GOLD, _BUFFER, **fields))
    assert not (tmp_path / ".klt").exists()


def test_strict_proof_script_is_unchanged():
    assert miter_proof_lines(60, None) == [
        "miter -equiv -make_assert -make_outputs -flatten gold gate miter",
        "flatten miter",
        "hierarchy -top miter",
        "sat -prove-asserts -show-ports -timeout 60 miter",
    ]


# -- the bit rule -----------------------------------------------------------


@pytest.mark.parametrize(
    ("gold", "gate", "masks", "expected"),
    [
        ("x", "1", (), False),
        ("x0", "10", (), False),
        ("x0", "11", (), True),
        ("0", "x", (), True),
        ("z", "1", (), True),
        ("z", "1", ("x",), False),
        ("01", "11", ("x1",), False),
        # Unequal widths cannot be aligned bit by bit.
        ("x", "00", (), True),
    ],
)
def test_bits_differ(gold, gate, masks, expected):
    assert bits_differ(gold, gate, *masks) is expected


def _solver_model() -> dict:
    """``p`` is don't-care in the solver's model; ``q`` differs on bit 0."""
    return equiv._build_counterexample(
        {"in_a": "0", "gold_p": "x", "gold_q": "x0", "gate_p": "1", "gate_q": "01"},
        True,
    )


def test_solver_list_counts_only_defined_gold_bits():
    assert _solver_model()["diverging_outputs"] == ["q"]


@pytest.mark.parametrize(
    ("gold_q", "gate_q", "confirmed"),
    [
        ("x0", "01", True),
        # Only the don't-care bit differs: not a reproduction.
        ("x0", "10", False),
        # A two-state backend reads the don't-care as 0; still masked.
        ("00", "10", False),
    ],
)
def test_replay_confirms_on_unmasked_bits_only(
    tmp_path, monkeypatch, gold_q, gate_q, confirmed
):
    stdout = (
        f"EQUIV_SIM gold p 0\nEQUIV_SIM gold q {gold_q}\n"
        f"EQUIV_SIM gate p 1\nEQUIV_SIM gate q {gate_q}\n"
    )
    monkeypatch.setattr(
        equiv_replay, "run_replay_backend", lambda **kwargs: (stdout, None, {})
    )
    monkeypatch.setattr(
        equiv_replay, "sim_backend_version", lambda backend, binary=None: "0.0"
    )
    counterexample = _solver_model()
    equiv_replay.confirm_counterexample(
        counterexample=counterexample,
        netlist_path=str(tmp_path / "netlist.v"),
        output_dir=str(tmp_path),
        diagnostics=[],
        request_doc={},
        request_dir=str(tmp_path),
        ignore_gold_x=True,
    )

    assert counterexample["confirmed_by_simulation"] is confirmed
    assert counterexample["diverging_outputs"] == ["q"]


# -- proofs -----------------------------------------------------------------


@needs_tools
@pytest.mark.parametrize("fields", [{}, {"ignore_gold_x": False}])
def test_strict_run_is_a_confirmed_counterexample_of_the_old_shape(tmp_path, fields):
    report = run_equiv(_request(tmp_path, _GOLD, _BUFFER, **fields))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["confirmed_by_simulation"] is True
    assert report["counterexample"]["simulation"]["gold_outputs"] == {"y": "x"}
    assert "ignore_gold_x" not in report
    assert "gold_x_outputs" not in report


@needs_tools
def test_relaxed_run_accepts_an_implementation_of_an_x(tmp_path):
    report = _relaxed(tmp_path, _GOLD, _BUFFER)

    assert report["status"] == "equivalent"
    assert report["ignore_gold_x"] is True
    assert report["gold_x_outputs"] == ["y"]
    assert report["diagnostics"] == []


@needs_tools
def test_defined_bit_mismatch_beside_an_x_bit_is_confirmed(tmp_path):
    gate = _module("assign y = {a, a ^ s};", _TWO_BITS)

    report = _relaxed(tmp_path, _HALF_X_GOLD, gate)

    assert report["status"] == "counterexample"
    assert report["gold_x_outputs"] == ["y"]
    counterexample = report["counterexample"]
    assert counterexample["inputs"]["s"]["value"] == 1
    assert counterexample["diverging_outputs"] == ["y"]
    assert counterexample["confirmed_by_simulation"] is True
    gold_bits = counterexample["simulation"]["gold_outputs"]["y"]
    gate_bits = counterexample["simulation"]["gate_outputs"]["y"]
    assert gold_bits[0] == "x"
    assert gold_bits[1] in "01" and gate_bits[1] in "01"
    assert gold_bits[1] != gate_bits[1]


@needs_tools
@pytest.mark.parametrize("gold_value", ["1'b0", "a"])
def test_gate_only_x_is_a_mismatch(tmp_path, gold_value):
    """``1'b0`` is the case a solve without undef modelling passes."""
    gold = _module(f"assign y = s ? {gold_value} : a;")
    gate = _module("assign y = s ? 1'bx : a;")

    report = _relaxed(tmp_path, gold, gate)

    assert report["status"] == "counterexample"
    assert report["counterexample"]["confirmed_by_simulation"] is True
    assert report["counterexample"]["simulation"]["gate_outputs"] == {"y": "x"}
    assert report["gold_x_outputs"] == []


@needs_tools
def test_mask_follows_the_input_assignment(tmp_path):
    """Gold is ``x`` only when ``s``; a gate wrong when ``!s`` is caught."""
    report = _relaxed(tmp_path, _GOLD, _module("assign y = ~a;"))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["inputs"]["s"]["value"] == 0
    assert report["counterexample"]["confirmed_by_simulation"] is True


@needs_tools
def test_only_outputs_that_can_be_x_are_listed(tmp_path):
    outputs = "output p, output q"
    gold = _module("assign p = s ? 1'bx : a; assign q = a & s;", outputs)
    gate = _module("assign p = a; assign q = a & s;", outputs)

    report = _relaxed(tmp_path, gold, gate)

    assert report["status"] == "equivalent"
    assert report["gold_x_outputs"] == ["p"]


@needs_tools
def test_completed_scan_without_x_outputs_is_an_empty_list(tmp_path):
    report = _relaxed(tmp_path, _BUFFER, _BUFFER)

    assert report["status"] == "equivalent"
    assert report["gold_x_outputs"] == []
    assert report["diagnostics"] == []


@needs_tools
def test_scan_keeps_port_names_out_of_its_script(tmp_path):
    """A trailing ``;`` would split the ``sat`` command line."""
    outputs = r"output \e; , output \{r} , output \s[0] "
    gold = _module(
        r"assign \e;  = s ? 1'bx : a; assign \{r}  = a; assign \s[0]  = s ? 1'bx : a;",
        outputs,
    )
    gate = _module(r"assign \e;  = a; assign \{r}  = a; assign \s[0]  = a;", outputs)

    report = _relaxed(tmp_path, gold, gate)

    assert report["status"] == "equivalent"
    assert report["gold_x_outputs"] == ["e;", "s[0]"]


@needs_tools
def test_undriven_gold_bit_is_dont_care_and_listed(tmp_path):
    """Yosys's miter ties an undriven bit to ``x``."""
    gold = _module("assign y[0] = a;", _TWO_BITS)
    gate = _module("assign y = {a, a};", _TWO_BITS)

    report = _relaxed(tmp_path, gold, gate)

    assert report["status"] == "equivalent"
    assert report["gold_x_outputs"] == ["y"]


@needs_tools
def test_gold_z_is_not_an_x(tmp_path):
    gold = _module("assign y = s ? 1'bz : a;")

    report = _relaxed(tmp_path, gold, _module("assign y = a | s;"))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["confirmed_by_simulation"] is True


@needs_tools
@needs_verilator
def test_two_state_replay_uses_the_solver_mask(tmp_path):
    gate = _module("assign y = {a, a ^ s};", _TWO_BITS)

    report = _relaxed(tmp_path, _HALF_X_GOLD, gate, sim_backend="both")

    assert report["status"] == "counterexample"
    assert report["counterexample"]["confirmed_by_simulation"] is True
    assert report["counterexample"]["simulation_cross_check"]["agreement"] == "agree"


# -- an incomplete scan -----------------------------------------------------


def _sat_log(*verdicts: str) -> str:
    return "".join(
        f"{number}. Executing SAT pass (solving SAT problems in the circuit).\n"
        f"{verdict}\n"
        for number, verdict in enumerate(verdicts, start=2)
    )


_FOUND = "SAT solving finished - model found:"
_NONE = "SAT solving finished - no model found."
_TIMEOUT = "Interrupted SAT solver: TIMEOUT!"


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (_sat_log(_FOUND, _NONE), ["p"]),
        (_sat_log(_NONE, _NONE), []),
        (_sat_log(_FOUND, _TIMEOUT), None),
        (_sat_log(_FOUND, "garbled"), None),
        (_sat_log(_FOUND), None),
    ],
)
def test_one_unanswered_query_costs_the_whole_list(log, expected):
    assert equiv_gold_x_scan._classify_scan(log, ["p", "q"]) == expected


def _miter_json(tmp_path: Path) -> str:
    path = tmp_path / "miter.json"
    ports = {"gold_y": {}, "gate_y": {}}
    path.write_text(
        json.dumps({"modules": {"miter": {"ports": ports, "netnames": dict(ports)}}}),
        encoding="utf-8",
    )
    return str(path)


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        (_YosysRunResult(True, None, "", "", 1.0), "did not complete"),
        (_YosysRunResult(False, 1, "", "boom", 1.0), "yosys failed"),
        (_YosysRunResult(False, 0, _sat_log(_TIMEOUT), "", 1.0), "no verdict"),
    ],
)
def test_incomplete_scan_is_null_with_a_warning(tmp_path, run, reason):
    names, diagnostics, elapsed_s = equiv_gold_x_scan.scan_gold_x_outputs(
        miter_json_path=_miter_json(tmp_path),
        output_dir=str(tmp_path),
        timeout_s=5,
        yosys_binary="yosys",
        run_yosys=lambda *args: run,
    )

    assert names is None
    assert elapsed_s == 1.0
    [diagnostic] = diagnostics
    assert diagnostic["code"] == "gold_x_scan_incomplete"
    assert diagnostic["severity"] == "warning"
    assert reason in diagnostic["message"]


def test_missing_miter_is_null_without_running_yosys(tmp_path):
    def _never(*args):
        raise AssertionError("yosys must not run")

    names, diagnostics, _ = equiv_gold_x_scan.scan_gold_x_outputs(
        miter_json_path=str(tmp_path / "absent.json"),
        output_dir=str(tmp_path),
        timeout_s=5,
        yosys_binary="yosys",
        run_yosys=_never,
    )

    assert names is None
    assert [diag["code"] for diag in diagnostics] == ["gold_x_scan_incomplete"]


@needs_tools
def test_report_keeps_its_verdict_when_the_scan_times_out(tmp_path, monkeypatch):
    real = equiv._run_yosys_subprocess

    def _run(script_path, timeout_s, binary):
        if script_path.endswith("equiv_gold_x.ys"):
            return _YosysRunResult(True, None, "", "", 0.5)
        return real(script_path, timeout_s, binary)

    monkeypatch.setattr(equiv, "_run_yosys_subprocess", _run)

    report = _relaxed(tmp_path, _GOLD, _BUFFER)

    assert report["status"] == "equivalent"
    assert report["gold_x_outputs"] is None
    assert [diag["code"] for diag in report["diagnostics"]] == [
        "gold_x_scan_incomplete"
    ]


@needs_tools
def test_proof_that_timed_out_reports_no_output_list(tmp_path, monkeypatch):
    monkeypatch.setattr(
        equiv,
        "_run_yosys_subprocess",
        lambda *args: _YosysRunResult(True, None, "", "", 0.5),
    )

    report = _relaxed(tmp_path, _GOLD, _BUFFER)

    assert report["status"] == "inconclusive"
    assert report["ignore_gold_x"] is True
    assert report["gold_x_outputs"] is None


# -- text output, --check and --rerun ---------------------------------------


@needs_tools
def test_text_output_names_the_relaxed_policy(tmp_path, capsys):
    request = _request(tmp_path, _GOLD, _BUFFER, ignore_gold_x=True)

    assert main(["equiv", request]) == 0

    assert "ignore_gold_x: true" in capsys.readouterr().out


def _saved(tmp_path: Path, request: str) -> str:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(run_equiv(request)), encoding="utf-8")
    return str(path)


def _policy_entries(result: dict) -> list[dict]:
    return [check for check in result["checks"] if check["field"] == "ignore_gold_x"]


@needs_tools
@pytest.mark.parametrize("recorded", [False, True])
@pytest.mark.parametrize("requested", [False, True])
def test_check_and_rerun_notice_a_changed_policy(tmp_path, recorded, requested):
    """No ``x`` anywhere, so both policies reach the same verdict."""
    fields = {"ignore_gold_x": True} if recorded else {}
    report = _saved(tmp_path, _request(tmp_path, _BUFFER, _BUFFER, **fields))
    request = _request(tmp_path, _BUFFER, _BUFFER, ignore_gold_x=requested)

    checked = check_equiv_report(report, request)
    rerun = rerun_equiv_report(report, request)

    expected = "match" if recorded is requested else "drifted"
    assert checked["status"] == expected
    assert rerun["status"] == expected
    if recorded or requested:
        [entry] = _policy_entries(checked)
        assert (entry["expected"], entry["actual"]) == (recorded, requested)
    else:
        assert _policy_entries(checked) == []
    if recorded is not requested:
        assert "ignore_gold_x" in [drift["field"] for drift in rerun["drift"]]


@needs_tools
def test_report_saved_before_the_field_verifies_with_a_strict_request(tmp_path):
    report = _saved(tmp_path, _request(tmp_path, _BUFFER, _BUFFER))
    assert "ignore_gold_x" not in json.loads(Path(report).read_text(encoding="utf-8"))

    for fields in ({}, {"ignore_gold_x": False}):
        request = _request(tmp_path, _BUFFER, _BUFFER, **fields)
        assert check_equiv_report(report, request)["status"] == "match"
        assert rerun_equiv_report(report, request)["status"] == "match"
