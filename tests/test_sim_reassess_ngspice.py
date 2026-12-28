"""Real-``ngspice`` integration tests for ``klt sim-reassess`` (issue #11395).

The grading tests in ``test_sim_reassess.py`` stub ``subprocess.run`` with
tidied log text; these run the real ``ngspice -b`` on the issue's own
reproduction -- a PWL ramp whose one ``WHEN`` target is reached and another
never is -- and skip without the binary. What they guard is the evidence
match on ngspice's *own* log formatting (it pads the measurement name:
``measure  thigh  when(WHEN) : out of interval``), which the stubs spell with
single spaces.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import grade_view
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools.sim_reassess import reassess_report

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_BODY = "V1 out 0 PWL(0 0 10n 1)\nR1 out 0 1k\n"
_REACHED = {"name": "thalf", "spice": ".meas tran thalf when v(out)=0.5 rise=1"}
#: v(out) tops out at 1 V, so the 2 V crossing never happens.
_MISSED = {
    "name": "thigh",
    "spice": ".meas tran thigh when v(out)=2 rise=1",
    "limits": {"max": 1e-8},
}


def _run(directory: Path, measurements: list[dict]) -> dict:
    """A real local run of ``measurements`` over the ramp, in its own
    directory so one run's retained log never covers another's."""
    directory.mkdir(exist_ok=True)
    (directory / "body.spice").write_text(_BODY)
    request = directory / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "0.1n 20n"},
                "measurements": measurements,
                "options": {"keep_artifacts": True},
            }
        )
    )
    return sim.run_sim(str(request), backend="local")


def _archive(tmp_path: Path, reached_limits: dict) -> tuple[str, Path]:
    """``(request, report)`` of a default-policy run whose miss graded
    ``error``, the report committed beside the request."""
    report = _run(tmp_path, [{**_REACHED, "limits": reached_limits}, _MISSED])
    assert report["status"] == "error" and report["errored"] == 1
    assert report["coverage"]["skipped"] == [
        {"id": _LIMIT_ID, "reason": "unavailable_measurement"}
    ]
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return str(tmp_path / "request.json"), path


_LIMIT_ID = 'limit:[0,"default/novdd/27C","thigh","max"]'


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "reached_limits, status", [({"max": 9e-9}, "pass_partial"), ({"max": 1e-9}, "fail")]
)
def test_real_ngspice_reassessed_miss_matches_the_null_run(
    tmp_path, reached_limits, status
):
    request, report = _archive(tmp_path, reached_limits)

    derived = reassess_report(request, str(report), ["thigh"])

    oracle = _run(
        tmp_path / "oracle",
        [{**_REACHED, "limits": reached_limits}, {**_MISSED, "on_unreached": "null"}],
    )
    assert grade_view(derived) == grade_view(oracle)
    corner = derived["corners"][0]
    miss = next(m for m in corner["measurements"] if m["name"] == "thigh")
    assert (miss["status"], miss["value"], miss["margin"]) == (
        "not_reached",
        None,
        None,
    )
    assert derived["coverage"]["skipped"] == [
        {"id": _LIMIT_ID, "reason": "not_reached"}
    ]
    assert derived["status"] == status and derived["not_reached"] == 1
    (row,) = derived["reassess"]["candidates"]
    assert row["outcome"] == "regraded"
    assert row["corner_status"] == {"from": "error", "to": corner["status"]}


@_SKIP_NO_NGSPICE
def test_real_ngspice_retained_log_is_the_evidence_and_stays_untouched(tmp_path):
    request, report = _archive(tmp_path, {"max": 9e-9})
    log = Path(json.loads(report.read_text())["corners"][0]["artifacts"]["log"])
    before = log.read_bytes()
    assert b"measure  thigh  when(WHEN) : out of interval" in before
    assert b" .meas tran thigh when v(out)=2 rise=1 failed!" in before
    report_before = report.read_bytes()

    reassess_report(request, str(report), ["thigh"])

    assert log.read_bytes() == before and report.read_bytes() == report_before
    assert "reassess" not in json.loads(report.read_text())
