"""Batch clients count par() calls before splitting a corner sweep (#12419)."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr

import pytest

from helpers.subprocess_fakes import inputs_upload_of
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import _SET_MEASUREMENT, _grade_shard_reports, _split_runner
from test_sim_dry_run_batch_ceiling import _write_request


def _cards(count):
    return [
        {"name": f"m{i}", "spice": f".meas tran m{i} FIND par('v(out)+{i}') AT=500n"}
        for i in range(count)
    ]


def _sweep(tmp_path, measurements):
    return _write_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1, 2]},
        timeout_s=1800,
        batch={"max_job_seconds": 3600, "job_ceiling_check": "split"},
        measurements=[_SET_MEASUREMENT, *measurements],
    )


def _check_message(message, count):
    assert f"{count} par() calls" in message
    assert "99 per input file" in message
    assert "options.waveforms" in message


@pytest.mark.parametrize("submit_only", [False, True], ids=["blocking", "submit_only"])
@pytest.mark.parametrize(("count", "fmt"), [(99, "text"), (100, "text"), (377, "json")])
def test_split_sweep_warns_once_before_first_upload(
    tmp_path, monkeypatch, capsys, submit_only, fmt, count
):
    runner, sizes = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    transport = sb._run_subprocess
    stderr = io.StringIO()
    at_upload = []

    def observe(argv, timeout_s):
        if inputs_upload_of(argv) is not None:
            at_upload.append(stderr.getvalue())
        return transport(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", observe)
    path = _sweep(tmp_path, _cards(count))
    args = ["sim", path, "--format", fmt, "-o", str(tmp_path / "out")]
    if submit_only:
        args.append("--submit-only")
    with redirect_stderr(stderr):
        code = main(args)

    assert code == 0, stderr.getvalue()
    assert sizes == [1, 1, 1]
    assert len(runner.argvs_matching("launch", "--apply")) == 3
    if fmt == "json":
        # Only the fake runner's vout measurement has a limit to grade.
        assert json.loads(capsys.readouterr().out)["status"] == (
            "submitted" if submit_only else "pass_partial"
        )
    assert stderr.getvalue().count("par_call_cap") == (1 if count > 99 else 0)
    if count > 99:
        assert at_upload[0].count("par_call_cap") == 1
        _check_message(at_upload[0], count)


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("count", [99, 100, 377])
def test_dry_run_reports_per_deck_warning_without_submitting(
    tmp_path, monkeypatch, capsys, fmt, count
):
    runner, sizes = _split_runner(monkeypatch)
    path = _sweep(tmp_path, _cards(count))
    assert main(["sim", path, "--dry-run", "--format", fmt]) == 0
    captured = capsys.readouterr()
    assert not sizes and not runner.argvs_matching("launch")
    assert "par_call_cap" not in captured.err
    assert captured.out.count("par_call_cap") == (1 if count > 99 else 0)
    if fmt == "json":
        report = json.loads(captured.out)
        assert report["status"] == "valid"
        assert report["job_ceiling"]["effective_hosts"] == 3
        if count > 99:
            (warning,) = [
                d for d in report["diagnostics"] if d["code"] == "par_call_cap"
            ]
            assert warning["severity"] == "warning"
            _check_message(warning["message"], count)
    elif count > 99:
        _check_message(captured.out, count)


def test_counts_both_calls_on_one_card_with_mixed_case_and_spaces(tmp_path, capsys):
    cards = _cards(98)
    cards.append(
        {
            "name": "delay",
            "spice": ".meas tran delay TRIG PaR  ('v(out)') VAL=0.5 RISE=1 "
            "TARG PAR('v(out)') VAL=1 RISE=1",
        }
    )
    path = _sweep(tmp_path, cards)
    assert main(["sim", path, "--dry-run", "--format", "text"]) == 0
    _check_message(capsys.readouterr().out, 100)
