"""The rows a service job returns count only if their values support them."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, write_request
from klayout_tools.cli import main
from klayout_tools.sim_batch_contract import BatchError
from klayout_tools.sim_batch_service_evidence import check_rows
from klayout_tools.sim_corner_point import CornerPoint
from test_sim_batch_service_integrity import VOUT, _graded_report
from test_sim_batch_service_replay import IDS

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def _bad(**fields):
    return lambda row: row["measurements"][0].update(fields)


BAD = {
    "text": _bad(value="invalid"),
    "boolean": _bad(value=True),
    "list": _bad(value=[1.0]),
    "nan": _bad(value=float("nan")),
    "infinite": _bad(value=float("-inf"), margin=None),
    "text_margin": _bad(margin="0.9"),
    "over_the_limit": _bad(value=3.0, margin=-1.1),
    "wrong_margin": _bad(margin=0.5),
    "no_margin": _bad(margin=None),
    "no_value": _bad(value=None, margin=None),
    "undeclared_absence": _bad(value=None, margin=None, status="absent"),
    "undeclared_unreached": _bad(value=None, margin=None, status="not_reached"),
    "value_of_an_absence": _bad(status="absent"),
    "failing_measurement": _bad(value=3.0, margin=-1.1, status="fail"),
    "errored_measurement": _bad(value=None, margin=None, status="error"),
    "missing_measurement": lambda row: row.update(measurements=[]),
    "unexplained_failure": lambda row: row.update(status="fail"),
}


@pytest.mark.parametrize("bad", BAD)
def test_a_done_job_needs_sound_rows(worker, tmp_path, capsys, bad):
    outdir = tmp_path / "out"
    path = write_request(
        tmp_path, corners={"temperature_c": [27, 125]}, measurements=[VOUT]
    )
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]
    report = json.loads(_graded_report(IDS[:2])["report.json"])
    BAD[bad](report["corners"][1])
    worker.outputs = {"report.json": json.dumps(report).encode()}

    assert main(args) == 1

    assert "batch_report_invalid" in capsys.readouterr().err
    first = readied(worker)
    assert len(first) == 1 and open_ids(outdir) == first

    # The same job is collected once its report is sound, and not run again.
    worker.outputs = _graded_report(IDS[:2])
    worker.requests[first[0]].document["outputs"] = None
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["passed"] == 2
    assert readied(worker) == first and open_ids(outdir) == []


def _check(spec, entry, *, status="pass", supply_v=None, capture_only=False):
    point = CornerPoint(process=None, supply_v=supply_v or {}, temperature_c=27)
    measurements = [] if entry is None else [{"name": "vout", "unit": "V", **entry}]
    row = {
        "corner_id": point.corner_id,
        "status": status,
        "measurements": measurements,
        "diagnostics": [],
    }
    spec = {"name": "vout", "unit": "V", **spec}
    check_rows([row], [point], [spec], capture_only=capture_only)


NOTHING = {"value": None, "margin": None}


@pytest.mark.parametrize(
    ("spec", "entry", "status"),
    [
        ({"optional": True}, {**NOTHING, "status": "absent"}, "pass"),
        ({"on_unreached": "null"}, {**NOTHING, "status": "not_reached"}, "pass"),
        (
            {"optional": True, "on_absent": "inconclusive"},
            {**NOTHING, "status": "absent"},
            "inconclusive",
        ),
        (
            {"transfer": {"metric": "gain_margin_db"}, "limits": {"min": 6.0}},
            {**NOTHING, "status": "pass"},
            "pass",
        ),
        ({}, {"value": 7, "margin": None, "status": "pass"}, "pass"),
        (
            {"limits": {"min": 1.0}},
            {"value": 0.5, "margin": -0.5, "status": "fail"},
            "fail",
        ),
        (
            {"limits": {"min": 1.0}, "plausible_range": {"max": 5.0}},
            {"value": 9.0, "margin": None, "status": "inconclusive"},
            "inconclusive",
        ),
        ({"limits": {"min": 1.0}}, {**NOTHING, "status": "error"}, "error"),
        # A disqualifying diagnostic makes a row worse than its values are.
        ({}, {"value": 1.0, "margin": None, "status": "pass"}, "inconclusive"),
        ({}, None, "error"),
    ],
)
def test_sound_rows_are_accepted(spec, entry, status):
    _check(spec, entry, status=status)


@pytest.mark.parametrize(
    ("spec", "entry"),
    [
        (
            {"optional": True, "on_absent": "inconclusive"},
            {**NOTHING, "status": "absent"},
        ),
        (
            {"limits": {"min": 1.0}, "plausible_range": {"max": 5.0}},
            {"value": 9.0, "margin": 8.0, "status": "pass"},
        ),
        ({"transfer": {"metric": "gain_margin_db"}}, {**NOTHING, "status": "pass"}),
    ],
)
def test_a_pass_its_request_does_not_allow_is_refused(spec, entry):
    with pytest.raises(BatchError) as caught:
        _check(spec, entry)
    assert caught.value.code == "batch_report_invalid"


def test_a_capture_only_run_measures_nothing():
    _check({}, None, capture_only=True)
    with pytest.raises(BatchError):
        _check({}, None)
