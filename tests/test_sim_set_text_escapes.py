"""A ``--batch-set`` member's file name stays on its row in ``klt sim`` text
(issue #10741).

The set's text names each member by the file name it was given, and a file
name is the caller's string: in an agent pipeline it comes from a checkout or
a request the tool does not control. Printed raw, an escape code in a name
drove the terminal and a line break in it added a row a reader takes for the
set's own ``status:`` row. Every test here drives the CLI entry point and
compares whole output, so a forged row cannot hide behind a substring match.
The other strings a set's refusal and notices name -- a member's request
values, its report paths, the fleet's job ids -- are covered by
``tests/test_sim_set_text_escapes_values.py``.

The set's transport is swapped for a scripted ``run``, as
``tests/test_sim_batch_set_forwarding.py`` does; a dry run and the preflight
refusal need none, since neither submits anything.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import sim, sim_batch_refusal, sim_set, sim_set_member
from klayout_tools.cli import main, sim_cmd
from klayout_tools.sim_batch_contract import BATCH_JOB_INTERRUPTED_CODE
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_batch import _batch_request, _fake_report, _write_body

#: Text shaped like the set's own status row.
_FORGED = "status: pass  requests: 1  submitted: 1  refused: 0  max_in_flight: 4"
#: What a file name can hold ahead of it: an escape code that erases the
#: line, then a line break.
_PAYLOAD = f"a\x1b[2K\n{_FORGED}"
#: The same text as a row shows it.
_SHOWN = f"a\\x1b[2K\\n{_FORGED}"

_REFUSED = "klt sim: --batch-set refused before submitting anything: "


def _lines(*rows: str) -> str:
    """The exact text of ``rows`` printed one per line."""
    return "".join(f"{row}\n" for row in rows)


def _members(tmp_path: Path, *names: str) -> list[str]:
    """One batch request file per name, beside the netlist they share."""
    _write_body(tmp_path)
    for name in names:
        (tmp_path / name).write_text(json.dumps(_batch_request(tmp_path)))
    return [str(tmp_path / name) for name in names]


def _script(monkeypatch, **defaults: Any) -> None:
    """Swap the set's transport: a scripted ``run`` (and ``cancel``), and no
    wait between a member's attempts."""
    monkeypatch.setattr(
        sim_set.run_sim_set,
        "__kwdefaults__",
        {**sim_set.run_sim_set.__kwdefaults__, "sleep": lambda _s: None, **defaults},
    )


def _klt_sim(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(["sim", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_a_dry_run_keeps_a_member_name_on_its_row(tmp_path, capsys):
    plain, named = _members(tmp_path, "req0.json", f"{_PAYLOAD}.json")

    code, out, err = _klt_sim(capsys, "--batch-set", plain, named, "--dry-run")

    assert (code, err) == (0, "")
    assert out == _lines(
        "dry run: every member passed preflight; nothing was submitted",
        "status: pass  requests: 2  submitted: 0  refused: 0  max_in_flight: 2",
        f"  {plain}  [dry_run]",
        "    1 unit(s) in 1 shard(s)",
        f"  {tmp_path}/{_SHOWN}.json  [dry_run]",
        "    1 unit(s) in 1 shard(s)",
    )


def test_a_submitting_run_keeps_a_member_name_on_its_row(tmp_path, monkeypatch, capsys):
    plain, named = _members(tmp_path, "req0.json", f"{_PAYLOAD}.json")
    _script(monkeypatch, run=lambda path, **kwargs: _fake_report())

    code, out, _ = _klt_sim(
        capsys, "--batch-set", plain, named, "--outdir", str(tmp_path / "out")
    )

    assert code == 0
    assert out == _lines(
        "status: pass  requests: 2  submitted: 2  refused: 0  max_in_flight: 2",
        f"  {plain}  [pass]  job=klt-sim-x",
        f"  {tmp_path}/{_SHOWN}.json  [pass]  job=klt-sim-x",
    )


def test_a_failed_members_error_stays_on_its_row(tmp_path, monkeypatch, capsys):
    """A member's run fails with an error that repeats the name: the row
    shows both copies fitted, and stays the member's one row."""
    plain, named = _members(tmp_path, "req0.json", f"{_PAYLOAD}.json")

    def run(path: str, **kwargs: Any) -> dict[str, Any]:
        if path == named:
            raise sim.SimError(f"could not stage '{path}'", code="batch_error")
        return _fake_report()

    _script(monkeypatch, run=run)

    code, out, _ = _klt_sim(
        capsys, "--batch-set", plain, named, "--outdir", str(tmp_path / "out")
    )

    shown = f"{tmp_path}/{_SHOWN}.json"
    assert code == 1
    assert out == _lines(
        "status: error  requests: 2  submitted: 1  refused: 1  max_in_flight: 2",
        f"  {plain}  [pass]  job=klt-sim-x",
        f"  {shown}  [error]  batch_error: could not stage '{shown}'",
    )


def test_every_string_a_row_takes_from_the_report_is_fitted(monkeypatch, capsys):
    """Beside the name: the job ids and states the fleet answered with, the
    code and message a member's run raised, a shard's error, and a warning the
    plan composed from the request."""
    report = {
        "schema_version": 1,
        "status": "error",
        "request_count": 1,
        "max_in_flight": 1,
        "submitted": 1,
        "refused": 1,
        "refused_codes": [],
        "requests": [
            {
                "index": 0,
                "request": "req0.json",
                "status": "error",
                "exit_code": 1,
                "job_id": None,
                "job_ids": [f"job-{_PAYLOAD}", "job-2"],
                "report": None,
                "error": {"message": f"message-{_PAYLOAD}", "code": f"c-{_PAYLOAD}"},
                "shards": [
                    {
                        "job_id": f"shard-{_PAYLOAD}",
                        "last_state": f"state-{_PAYLOAD}",
                        "interrupted_observations": 0,
                        "error": {"message": f"lost-{_PAYLOAD}", "code": None},
                    }
                ],
                "plan": {
                    "unit_count": 1,
                    "shard_count": 1,
                    "warnings": [f"warn-{_PAYLOAD}"],
                },
            }
        ],
    }
    monkeypatch.setattr(sim_cmd, "run_sim_set", lambda paths, **kwargs: report)

    code, out, _ = _klt_sim(capsys, "--batch-set", "req0.json")

    assert code == 1
    assert out == _lines(
        "status: error  requests: 1  submitted: 1  refused: 1  max_in_flight: 1",
        f"  req0.json  [error]  job=job-{_SHOWN},job-2  c-{_SHOWN}: message-{_SHOWN}",
        f"    shard shard-{_SHOWN}: state-{_SHOWN}  interrupted_observations=0"
        f" (lost-{_SHOWN})",
        "    1 unit(s) in 1 shard(s)",
        f"    warning: warn-{_SHOWN}",
    )


def test_text_for_ordinary_names_is_unchanged(tmp_path, monkeypatch, capsys):
    """Nothing to fit: the rows are as they were, a printable non-ASCII name
    as it is spelled."""
    plain, cafe = _members(tmp_path, "req0.json", "café.json")
    _script(monkeypatch, run=lambda path, **kwargs: _fake_report())

    code, out, err = _klt_sim(
        capsys, "--batch-set", plain, cafe, "--outdir", str(tmp_path / "out")
    )

    assert (code, err) == (0, "")
    assert out == _lines(
        "status: pass  requests: 2  submitted: 2  refused: 0  max_in_flight: 2",
        f"  {plain}  [pass]  job=klt-sim-x",
        f"  {cafe}  [pass]  job=klt-sim-x",
    )


def test_json_keeps_a_member_name_as_given(tmp_path, capsys):
    """The JSON is the contract: the report holds the name as it was given,
    and no field the text fitting added."""
    plain, named = _members(tmp_path, "req0.json", f"{_PAYLOAD}.json")

    code, out, _ = _klt_sim(
        capsys, "--batch-set", plain, named, "--dry-run", "--format", "json"
    )

    def entry(index: int, path: str) -> dict[str, Any]:
        return {
            "index": index,
            "request": path,
            "status": "dry_run",
            "exit_code": 0,
            "job_id": None,
            "job_ids": [],
            "report": None,
            "error": None,
            "plan": {"unit_count": 1, "shard_count": 1, "warnings": []},
        }

    assert code == 0
    assert json.loads(out) == {
        "schema_version": 1,
        "status": "pass",
        "dry_run": True,
        "request_count": 2,
        "max_in_flight": 2,
        "submitted": 0,
        "refused": 0,
        "refused_codes": [],
        "requests": [entry(0, plain), entry(1, named)],
    }


def _interrupted() -> dict[str, Any]:
    """A member report whose one unit the fleet's Spot reclaim interrupted."""
    diagnostic = {"code": BATCH_JOB_INTERRUPTED_CODE, "message": "reclaimed"}
    return {
        "status": "error",
        "units": [{"id": "u0", "status": "error", "diagnostics": [diagnostic]}],
        "environment": {"remote": {"job_id": "klt-sim-x", "state": "interrupted"}},
    }


def test_the_resume_notice_stays_one_line(tmp_path, monkeypatch, capsys):
    (named,) = _members(tmp_path, f"{_PAYLOAD}.json")
    reports = iter([_interrupted(), _fake_report()])
    _script(monkeypatch, run=lambda path, **kwargs: next(reports))

    code, _, err = _klt_sim(
        capsys, "--batch-set", named, "--retry-interrupted", "1",
        "--outdir", str(tmp_path / "out"),
    )  # fmt: skip

    assert code == 0
    assert err == _lines(
        f"klt sim: {tmp_path}/{_SHOWN}.json: job interrupted (Spot reclaimed); "
        "resuming member (retry 1 of 1) in 5s"
    )


def _refused_once(job_id: str | None = None):
    """A ``run`` the fleet refuses for capacity once, then runs. With
    ``job_id`` the refused launch leaves that job queued."""
    calls: list[str] = []

    def run(path: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(path)
        if len(calls) > 1:
            return _fake_report()
        if job_id is not None:
            observer = current_job_observer()
            observer.on_job(job_id)
            observer.on_state(job_id, "pending")
        raise sim.SimError("no capacity", code="batch_no_capacity")

    return run


def test_the_capacity_retry_notice_stays_one_line(tmp_path, monkeypatch, capsys):
    (named,) = _members(tmp_path, f"{_PAYLOAD}.json")
    _script(monkeypatch, run=_refused_once())

    code, _, err = _klt_sim(
        capsys, "--batch-set", named, "--capacity-retries", "1",
        "--outdir", str(tmp_path / "out"),
    )  # fmt: skip

    assert code == 0
    assert err == _lines(
        f"klt sim: {tmp_path}/{_SHOWN}.json: launch refused (batch_no_capacity); "
        "re-submitting the member (retry 1 of 1) in 5s"
    )


@pytest.mark.parametrize(
    "job_id, shown_job", [("job-one", "job-one"), (f"job-{_PAYLOAD}", f"job-{_SHOWN}")]
)
def test_the_withdrawal_notice_stays_one_line(
    tmp_path, monkeypatch, capsys, job_id, shown_job
):
    """A provisioner without the queued-only withdrawal: the notice names the
    member and the job left queued -- the fleet's string, fitted like the
    member's -- the job gets a line of its own (#11029), then the re-submit
    is announced as above."""
    (named,) = _members(tmp_path, f"{_PAYLOAD}.json")

    def cancel(path: str, job_id: str) -> None:
        raise sim.SimError("unknown argument", code="batch_cancel_unsupported")

    # A scripted run has no fleet to read: its refused job is still queued.
    monkeypatch.setattr(
        sim_set_member, "_withdrawal_probe", lambda *_: lambda _: "pending"
    )
    _script(monkeypatch, run=_refused_once(job_id), cancel=cancel)

    code, _, err = _klt_sim(
        capsys, "--batch-set", named, "--capacity-retries", "1",
        "--outdir", str(tmp_path / "out"),
    )  # fmt: skip

    member = f"{tmp_path}/{_SHOWN}.json"
    job_arg = shown_job if job_id == "job-one" else f"$'{shown_job}'"
    assert code == 0
    assert err == _lines(
        f"klt sim: notice: {member}: the fleet's provisioner does not support "
        "cancel-queued (2AMLogic/klayout-tools#10053); re-submitting without "
        f"withdrawing {shown_job}",
        f"klt sim: notice: {member}: batch job {shown_job} is still queued (pending) "
        "and may still hold a launch reservation -- clear it with "
        f"klt sim $'{member}' --cancel {job_arg}",
        f"klt sim: {member}: launch refused (batch_no_capacity); "
        "re-submitting the member (retry 1 of 1) in 5s",
    )


def test_final_refusal_quotes_the_member_and_job_in_both_commands(
    tmp_path, monkeypatch, capsys
):
    (named,) = _members(tmp_path, f"{_PAYLOAD}.json")
    _script(monkeypatch, run=_refused_once(f"job-{_PAYLOAD}"))

    code, _, err = _klt_sim(
        capsys, "--batch-set", named, "--capacity-retries", "0",
        "--outdir", str(tmp_path / "out"),
    )  # fmt: skip

    assert code == 1
    (notice,) = err.splitlines()
    member = f"{tmp_path}/{_SHOWN}.json"
    job = f"job-{_SHOWN}"
    assert notice.startswith(f"klt sim: notice: {member}: batch job {job} ")
    assert notice.endswith(
        f"check it with klt sim $'{member}' --job-status $'{job}'; "
        f"cancel it with klt sim $'{member}' --cancel $'{job}'"
    )


def test_the_preflight_refusal_keeps_each_member_on_its_line(tmp_path, capsys):
    """The refusal is the header and one line per failed member, the name
    fitted in both places the line holds it; the break after the header is
    the CLI's own and stays one."""
    (plain,) = _members(tmp_path, "req0.json")
    absent = str(tmp_path / f"{_PAYLOAD}.json")

    code, out, err = _klt_sim(capsys, "--batch-set", plain, absent, "--dry-run")

    shown = f"{tmp_path}/{_SHOWN}.json"
    assert (code, out) == (1, "")
    assert err == _lines(
        f"{_REFUSED}1 of 2 request(s) failed validation:",
        f"  {shown}: file not found: {shown}",
    )


def test_the_preflight_refusal_fits_what_a_members_error_names(tmp_path, capsys):
    """A member's own error names a value of its request: that value is
    fitted on the member's line as it is on a single request's error."""
    _write_body(tmp_path)
    member = tmp_path / "req0.json"
    member.write_text(json.dumps(_batch_request(tmp_path, engine=_PAYLOAD)))

    code, _, err = _klt_sim(capsys, "--batch-set", str(member), "--dry-run")

    assert code == 1
    assert err == _lines(
        f"{_REFUSED}1 of 1 request(s) failed validation:",
        f"  {member}: unsupported engine '{_SHOWN}' (supported: "
        f"{', '.join(sim.SUPPORTED_ENGINES)}); to run a non-SPICE simulator "
        "(e.g. iverilog) use a `commands` request (docs/cli/sim.md)",
    )


def test_the_preflight_refusal_of_ordinary_names_is_unchanged(tmp_path, capsys):
    (plain,) = _members(tmp_path, "req0.json")
    absent, cafe = str(tmp_path / "absent.json"), str(tmp_path / "café.json")

    code, _, err = _klt_sim(capsys, "--batch-set", plain, absent, cafe, "--dry-run")

    assert code == 1
    assert err == (
        f"{_REFUSED}2 of 3 request(s) failed validation:\n"
        f"  {absent}: file not found: {absent}\n"
        f"  {cafe}: file not found: {cafe}\n"
    )


def test_json_keeps_the_preflight_refusal_as_composed(tmp_path, capsys):
    (plain,) = _members(tmp_path, "req0.json")
    absent = str(tmp_path / f"{_PAYLOAD}.json")

    code, _, err = _klt_sim(
        capsys, "--batch-set", plain, absent, "--dry-run", "--format", "json"
    )

    envelope = {
        "schema_version": 1,
        "error": {
            "command": "sim",
            "message": "--batch-set refused before submitting anything: 1 of 2 "
            f"request(s) failed validation:\n  {absent}: file not found: {absent}",
            "code": "batch_set_preflight_failed",
        },
    }
    assert code == 1
    assert err == json.dumps(envelope, indent=2) + "\n"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_recovery_argument_survives_a_shell():
    """Quotes, backslashes and control bytes reach ``klt`` unchanged (#11029)."""
    value = "a'\\'b\\x41\n\t\x1b[0m\u00e9\u202e\x7f"
    quoted = sim_batch_refusal.shell_arg(value)
    assert quoted.startswith("$'") and quoted.isascii() and quoted.isprintable()

    run = subprocess.run(
        ["bash", "-c", f"printf %s {quoted}"], capture_output=True, check=True
    )

    assert run.stdout == os.fsencode(value)
