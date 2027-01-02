"""A resumed shard's files stay inside the output directory (issue #12551).

The user may point the output directory elsewhere with a symlink. The job
directory below it is generated, so a link there leads to files the run does
not own: ``--resume`` must neither overwrite them nor report them as the job's,
whether the link was there before the collection or appeared during it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.subprocess_fakes import job_id_of
from klayout_tools import sim
from klayout_tools.sim_batch_corner_jobs import JOB_ID_FIELD
from test_sim_batch_resume_kept_paths import (
    FILES,
    _assert_job_files,
    _corner,
    _Run,
)
from test_sim_batch_resume_kept_timeout import _with_waveforms

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _redirect(job_dir: Path, unit: str) -> tuple[Path, Path]:
    """Move the job's directory aside and leave a link to another output tree
    in its place. Returns the moved directory and the other tree's raw file."""
    other = job_dir.parent.parent / "other-output"
    theirs = other / unit / FILES["raw"]
    theirs.parent.mkdir(parents=True)
    theirs.write_text("another run")
    aside = job_dir.with_name("aside")
    job_dir.rename(aside)
    job_dir.symlink_to(other)
    return aside, theirs


@pytest.mark.parametrize("portable", [False, True], ids=["absolute", "portable"])
@pytest.mark.parametrize(
    ("when", "listed"),
    [
        ("before", True),
        ("before", False),
        ("transfer", True),
        ("transfer", False),  # no file qualifies for reuse
        ("retry", True),  # a second transfer needs a reused file that changed
    ],
)
def test_resume_does_not_follow_a_linked_job_directory(
    tmp_path, monkeypatch, capsys, when, listed, portable
):
    flags = ["--portable-paths"] if portable else []
    run = _Run(tmp_path, monkeypatch, capsys)
    fleet = run.fleet
    _code, first = run(*flags)
    (job,) = fleet.launches()
    (unit,) = fleet.units[job]
    job_dir = run.out / job
    fleet.listing_fails = not listed
    moved: list[tuple[Path, Path]] = []
    fetch = fleet._outputs_for
    fetches = 0

    def during_transfer(uri):
        nonlocal fetches
        sent = fetch(uri)
        if job_id_of(uri) == job:
            fetches += 1
            if when == "retry" and fetches == 1:
                (job_dir / unit / FILES["raw"]).unlink()
            elif not moved:
                moved.append(_redirect(job_dir, unit))
        return sent

    if when == "before":
        moved.append(_redirect(job_dir, unit))
    monkeypatch.setattr(fleet, "_outputs_for", during_transfer)
    run.release()
    calls, _transfers = run.marks()

    code, second = run("--resume", *flags)

    assert fetches == {"before": 0, "transfer": 1, "retry": 2}[when]
    ((aside, theirs),) = moved
    others = [p for p in theirs.parents[1].rglob("*") if p.is_file()]
    assert others == [theirs] and theirs.read_text() == "another run"
    # The job finished, so its unit is held for a later resume, not run again.
    assert code != 0 and job not in fleet.launches(calls)
    assert len(fleet.launches(calls)) == 2
    held = _corner(second, unit)
    assert held["status"] == "error"
    assert set(held["artifacts"].values()) == {None}
    assert str(theirs.parents[1]) not in run.report.read_text()
    assert "other-output" not in run.report.read_text()

    # With the directory back, the same command collects the shard in place.
    job_dir.unlink()
    aside.rename(job_dir)
    fleet.listing_fails = False
    code, third = run("--resume", *flags)
    assert code == 0 and third["status"] == "pass"
    assert _corner(third, unit)["artifacts"] == _corner(first, unit)["artifacts"]
    _assert_job_files(run, third, job)
    assert fleet.launches().count(job) == 1


def test_resume_follows_a_symlink_chosen_as_the_output_directory(
    tmp_path, monkeypatch, capsys
):
    run = _Run(tmp_path, monkeypatch, capsys)
    real = tmp_path / "elsewhere"
    real.mkdir()
    run.out.symlink_to(real)
    _code, first = run()
    (job,) = run.fleet.launches()
    (unit,) = run.fleet.units[job]
    _calls, transfers = run.marks()
    run.release()

    code, second = run("--resume")

    assert code == 0 and second["status"] == "pass"
    assert _corner(second, unit)["artifacts"] == _corner(first, unit)["artifacts"]
    for job_id in second["environment"]["remote"]["job_ids"]:
        _assert_job_files(run, second, job_id)
        assert (real / job_id).is_dir()
    raw = f"artifacts/{unit}/{FILES['raw']}"
    assert raw not in run.fleet.fetched(job, transfers)


@pytest.mark.parametrize("when", ["before", "transfer"])
def test_timeout_recovery_does_not_follow_a_linked_job_directory(
    tmp_path, monkeypatch, when
):
    worker, request, store = _with_waveforms(tmp_path, monkeypatch)
    out = tmp_path / "out"

    def run(**kwargs):
        return sim.run_sim(str(request), artifacts_dir=str(out), hosts=2, **kwargs)

    worker.interrupt_at = 27
    corner = run()["corners"][0]
    job, raw = corner[JOB_ID_FIELD], Path(corner["artifacts"]["raw"])
    moved: list[tuple[Path, Path]] = []
    fetch = store._outputs_for

    def during_transfer(uri):
        sent = fetch(uri)
        if job_id_of(uri) == job and not moved:
            moved.append(_redirect(out / job, raw.parent.name))
        return sent

    if when == "before":
        moved.append(_redirect(out / job, raw.parent.name))
    monkeypatch.setattr(store, "_outputs_for", during_transfer)
    worker.interrupt_at = None
    worker.grades.clear()

    second = run(resume=True)

    # Neither the harvest nor the dispatch that re-attaches to the job next
    # followed the link, for the files or for the job's receipt.
    ((aside, theirs),) = moved
    others = [p for p in theirs.parents[1].rglob("*") if p.is_file()]
    assert others == [theirs] and theirs.read_text() == "another run"
    for resumed in second["corners"]:
        for path in filter(None, resumed["artifacts"].values()):
            assert "other-output" not in str(Path(path).resolve())

    # Its completed corners are still there to collect once it is back.
    (out / job).unlink()
    aside.rename(out / job)
    resumed = run(resume=True)["corners"][0]
    assert resumed[JOB_ID_FIELD] == job and resumed["status"] == "pass"
    assert resumed["artifacts"] == corner["artifacts"] and raw.is_file()
    assert 24 not in {c["temperature_c"] for c in worker.grades.values()}
