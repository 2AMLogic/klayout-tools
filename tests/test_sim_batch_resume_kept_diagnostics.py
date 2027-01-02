"""``--resume`` reads an errored corner's abort cause from a reused engine log
(issue #12551).

When the worker's report gives an errored corner no ngspice abort code, the
client reads the cause from the job's engine log. A harvest leaves a log it
verified in place out of the transfer, so that reader has to be given the
reused logs too: without them a corner loses its cause, or the one log that
was downloaded is taken for the job's only log and its cause is given to a
corner whose own log shows no abort.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import job_id_of
from test_sim_batch_resume_kept_paths import FILES, _corner, _Fleet, _Run

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_ABORT = "Error: Could not find include file models.spice\n"
_NO_VALUE = {
    "severity": "error",
    "code": "measurement",
    "message": "measurement 'vout' produced no value",
}


class _ErroredFleet(_Fleet):
    """Every corner errors and its report names only the missing measurement;
    the log of the units at ``aborted`` in their job also shows why."""

    def __init__(self, aborted: int) -> None:
        super().__init__()
        self.aborted = aborted

    def job_outputs(self, job_id: str) -> dict[str, str]:
        outputs = super().job_outputs(job_id)
        report = json.loads(outputs["report.json"])
        for index, corner in enumerate(report["corners"]):
            corner["status"] = "error"
            corner["measurements"][0].update(value=None, status="error", margin=None)
            corner["diagnostics"] = [dict(_NO_VALUE)]
            if index == self.aborted:
                outputs[f"artifacts/{corner['corner_id']}/{FILES['log']}"] += _ABORT
        outputs["report.json"] = json.dumps(report)
        return outputs


def _codes(report: dict, units: tuple[str, ...]) -> list[list[str]]:
    return [[d["code"] for d in _corner(report, u)["diagnostics"]] for u in units]


def test_a_reused_log_still_gives_its_corner_the_abort_cause(
    tmp_path, monkeypatch, capsys
):
    run = _Run(tmp_path, monkeypatch, capsys, fleet=_ErroredFleet(aborted=0))
    _code, first = run()
    (job_a,) = run.fleet.launches()
    units = run.fleet.units[job_a]
    assert len(units) == 1
    assert _codes(first, units) == [["measurement", "missing_include"]]
    _calls, transfers = run.marks()
    run.release()

    _code, second = run("--resume")
    _code, third = run("--resume")

    # The log was reused, not downloaded, and every report says the same.
    log = f"artifacts/{units[0]}/{FILES['log']}"
    assert log not in run.fleet.fetched(job_a, transfers)
    for report in (second, third):
        diagnostics = _corner(report, units[0])["diagnostics"]
        assert diagnostics == _corner(first, units[0])["diagnostics"]


@pytest.mark.parametrize("lost", [0, 1], ids=["clean-log", "abort-log"])
def test_a_downloaded_log_is_not_taken_for_the_only_one_beside_a_reused_log(
    tmp_path, monkeypatch, capsys, lost
):
    """Two errored units in one job, the abort in the second one's log only.
    Whichever log is downloaded again, each corner keeps its own cause."""
    run = _Run(
        tmp_path,
        monkeypatch,
        capsys,
        fleet=_ErroredFleet(aborted=1),
        batch={"max_units_per_job": 2},
        temperatures=(-40, 0, 27, 125),
    )
    _code, first = run()
    (job_a,) = run.fleet.launches()
    units = run.fleet.units[job_a]
    causes = [["measurement"], ["measurement", "missing_include"]]
    assert _codes(first, units) == causes
    (run.out / job_a / units[lost] / FILES["log"]).unlink()
    _calls, transfers = run.marks()
    run.release()

    _code, second = run("--resume")
    _code, third = run("--resume")

    logs = [n for n in run.fleet.fetched(job_a, transfers) if n.endswith(FILES["log"])]
    assert logs == [f"artifacts/{units[lost]}/{FILES['log']}"]
    assert _codes(second, units) == causes
    assert _codes(third, units) == causes


@pytest.mark.parametrize("field", ["raw", "log"])
def test_reuse_is_checked_again_after_the_transfer(
    tmp_path, monkeypatch, capsys, field
):
    """An external cleanup or same-size edit after the exclusions were chosen
    must not put a missing file or the wrong abort cause in the replay."""
    fleet = _ErroredFleet(aborted=0)
    run = _Run(tmp_path, monkeypatch, capsys, fleet=fleet)
    _, first = run()
    (job,) = fleet.launches()
    (unit,) = fleet.units[job]
    corner = _corner(first, unit)
    path = run.artifact(corner, field)
    original = path.read_bytes()
    fetch = fleet._outputs_for
    disturbed = False

    def during_transfer(uri):
        nonlocal disturbed
        sent = fetch(uri)
        if job_id_of(uri) == job and not disturbed:
            assert f"artifacts/{unit}/{path.name}" not in sent
            disturbed = True
            if field == "raw":
                path.unlink()
            else:
                path.write_bytes(b"x" * len(original))
        return sent

    monkeypatch.setattr(fleet, "_outputs_for", during_transfer)
    run.release()
    for _ in range(2):
        _, report = run("--resume")
        assert disturbed
        resumed = _corner(report, unit)
        assert resumed["diagnostics"] == corner["diagnostics"]
        assert run.artifact(resumed, field) == path
        assert path.read_bytes() == original
    assert fleet.fetched(job).count(f"artifacts/{unit}/{path.name}") == 2
    assert fleet.fetched(job).count(f"artifacts/{unit}/{FILES['waveform']}") == 1
