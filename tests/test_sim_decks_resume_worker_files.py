"""``--resume`` of a ``batch`` deck list whose decks load files only the worker
can read (issue #10639): such a unit runs again, a unit whose inputs all ship
with the job is still reused, and a batch set's own retry keeps what the same
invocation finished.

The fake worker's files exist only while a job runs, and each deck copies the
one it loads into a declared output, so a stale result shows as a wrong value
and not only as a wrong flag."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import sim, sim_set
from klayout_tools import sim_batch as sb
from test_sim_decks import batch_deck_request, install_fake_batch, write_request
from test_sim_decks_batch_split import _MultiFleet, _staged_ids

_LOADS = {
    "lib": '.lib "{path}" tt',
    "include": '.include "{path}"',
    "osdi": "pre_osdi {path}",
}


class _WorkerFleet(_MultiFleet):
    """Runs each job with ``version`` written to every worker-only file, and
    records the unit ids of each job in ``jobs``. A job holding a unit in
    ``reclaim`` is Spot-reclaimed once; one in ``refuse`` fails to submit once."""

    def __init__(self, root: Path):
        super().__init__()
        self.root = root
        self.version = "v1"
        self.jobs: list[list[str]] = []
        self.reclaim: set[str] = set()
        self.refuse: set[str] = set()

    def submit(self, config, job_id, spec, **kwargs):
        ids = _staged_ids(spec)
        self.jobs.append(ids)
        if hit := self.refuse & set(ids):
            self.refuse -= hit
            raise sb.BatchError("upload failed", code="batch_submit_failed")
        super().submit(config, job_id, spec, **kwargs)

    def poll(self, config, job_id, **kwargs):
        if hit := self.reclaim & set(_staged_ids(self.specs[job_id])):
            self.reclaim -= hit
            raise sb.BatchJobInterrupted("Spot reclaimed", interrupted_s=1.0)
        return super().poll(config, job_id, **kwargs)

    def collect(self, config, job_id, local_dir, **kwargs):
        self.root.mkdir()
        try:
            for kind in _LOADS:
                (self.root / f"x.{kind}").write_text(self.version)
            super().collect(config, job_id, local_dir, **kwargs)
        finally:
            shutil.rmtree(self.root)

    def take_jobs(self) -> list[list[str]]:
        jobs, self.jobs = sorted(self.jobs), []
        return jobs


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    fake = _WorkerFleet(tmp_path / "worker-pdk")
    install_fake_batch(monkeypatch, fake)
    return fake


def _request(tmp_path: Path, fleet: _WorkerFleet, *kinds: str, **batch) -> dict:
    """One deck per kind in :data:`_LOADS`; ``"shipped"`` loads a file that
    sits beside the deck and travels with the job."""
    request = batch_deck_request(tmp_path)
    request["models"]["pdk_root"] = str(fleet.root)
    request["batch"].update(poll_interval_s=0.0, max_concurrent_jobs=1, **batch)
    (tmp_path / "local.inc").write_text("shipped")
    request["decks"] = []
    for kind in kinds:
        path = "local.inc" if kind == "shipped" else str(fleet.root / f"x.{kind}")
        load = _LOADS.get(kind, _LOADS["include"]).format(path=path)
        (tmp_path / f"{kind}.spice").write_text(
            f"* {kind}\n{load}\n* stub-copy-input: {path} seen.txt\n"
        )
        request["decks"].append(
            {"id": kind, "deck": f"{kind}.spice", "outputs": ["seen.txt"]}
        )
    return request


def _resume(tmp_path: Path, request: dict, out: str = "out") -> dict:
    return sim.run_sim(
        str(write_request(tmp_path, request)),
        backend="batch",
        artifacts_dir=str(tmp_path / out),
        resume=True,
    )


def _seen(outdir: Path, *ids: str) -> list[str]:
    return [(outdir / unit / "seen.txt").read_text() for unit in ids]


def _resumed(report: dict) -> dict[str, bool]:
    return {unit["id"]: unit["resumed"] for unit in report["units"]}


@pytest.mark.parametrize("kind", list(_LOADS))
def test_a_worker_resolved_unit_runs_again_beside_a_reused_one(
    tmp_path, fleet, capsys, kind
):
    request = _request(tmp_path, fleet, kind, "shipped")
    first = _resume(tmp_path, request)
    assert first["status"] == "pass"
    assert fleet.take_jobs() == [[kind, "shipped"]]
    assert "runs 1 finished" not in capsys.readouterr().err

    fleet.version = "v2"
    second = _resume(tmp_path, request)

    assert second["status"] == "pass"
    assert fleet.take_jobs() == [[kind]]
    assert _resumed(second) == {kind: False, "shipped": True}
    assert second["environment"]["resume"]["resumed_ids"] == ["shipped"]
    assert _seen(tmp_path / "out", kind, "shipped") == ["v2", "shipped"]
    target = str(fleet.root / f"x.{kind}")
    assert second["units"][0]["host_resolved"] == [target]
    err = capsys.readouterr().err
    assert "--resume runs 1 finished deck unit(s) again" in err
    assert err.count(target) == 1


def test_every_worker_resolved_unit_runs_again(tmp_path, fleet, capsys):
    request = _request(tmp_path, fleet, "lib", "include")
    _resume(tmp_path, request)
    fleet.take_jobs()
    fleet.version = "v2"
    report = _resume(tmp_path, request)
    assert fleet.take_jobs() == [["lib", "include"]]
    assert _resumed(report) == {"lib": False, "include": False}
    assert _seen(tmp_path / "out", "lib", "include") == ["v2", "v2"]
    assert "runs 2 finished deck unit(s) again" in capsys.readouterr().err


def test_a_variable_path_inside_a_shipped_include_counts(tmp_path, fleet):
    """The worker-only file may be named by a file the deck includes, and
    through a variable only the worker expands."""
    request = _request(tmp_path, fleet, "shipped")
    (tmp_path / "local.inc").write_text(".lib $PDK_ROOT/x.lib tt\n")
    _resume(tmp_path, request)
    fleet.take_jobs()
    report = _resume(tmp_path, request)
    assert fleet.take_jobs() == [["shipped"]]
    assert report["units"][0]["host_resolved"] == ["$PDK_ROOT/x.lib"]


def test_units_whose_inputs_all_ship_are_reused_silently(tmp_path, fleet, capsys):
    request = _request(tmp_path, fleet, "shipped")
    _resume(tmp_path, request)
    fleet.take_jobs()
    capsys.readouterr()
    report = _resume(tmp_path, request)
    assert fleet.take_jobs() == []
    assert _resumed(report) == {"shipped": True}
    assert capsys.readouterr().err == ""


def test_an_unfinished_worker_resolved_unit_is_not_announced(tmp_path, fleet, capsys):
    """The notice is about results set aside; a unit without one just runs."""
    request = _request(tmp_path, fleet, "lib")
    _resume(tmp_path, request)
    (tmp_path / "out" / "lib" / "unit.json").unlink()
    capsys.readouterr()
    _resume(tmp_path, request)
    assert "finished deck unit(s) again" not in capsys.readouterr().err


def _run_set(tmp_path: Path, request: dict, **kwargs) -> tuple[dict, Path]:
    """Run ``request`` as a one-member set; its entry and member directory."""
    report = sim_set.run_sim_set(
        [str(write_request(tmp_path, request))],
        outdir=str(tmp_path / "set"),
        max_in_flight=1,
        sleep=lambda _s: None,
        **kwargs,
    )
    (entry,) = report["requests"]
    return entry, Path(entry["report"]).parent


def test_retry_interrupted_keeps_what_the_same_run_finished(tmp_path, fleet, capsys):
    """The retry continues one invocation: the shard that finished minutes ago
    is not billed twice, and only the reclaimed one is replaced."""
    request = _request(tmp_path, fleet, "lib", "include", max_units_per_job=1)
    fleet.reclaim = {"include"}
    entry, member = _run_set(tmp_path, request, retry_interrupted=1)
    assert entry["status"] == "pass" and entry["interrupted_retries"] == 1
    assert fleet.take_jobs() == [["include"], ["include"], ["lib"]]
    report = json.loads(Path(entry["report"]).read_text())
    assert _resumed(report) == {"lib": True, "include": False}
    assert _seen(member, "lib", "include") == ["v1", "v1"]
    assert "finished deck unit(s) again" not in capsys.readouterr().err


def test_retry_interrupted_does_not_revive_an_earlier_invocation(tmp_path, fleet):
    """A shard that failed to submit leaves the earlier invocation's directory
    in place. The retry must not take that result for one of its own."""
    request = _request(tmp_path, fleet, "lib", "include", max_units_per_job=1)
    _run_set(tmp_path, request)
    fleet.take_jobs()

    fleet.version = "v2"
    fleet.refuse, fleet.reclaim = {"lib"}, {"include"}
    entry, member = _run_set(tmp_path, request, resume=True, retry_interrupted=1)

    assert entry["status"] == "pass" and entry["interrupted_retries"] == 1
    assert fleet.take_jobs() == [["include"], ["include"], ["lib"], ["lib"]]
    assert _seen(member, "lib", "include") == ["v2", "v2"]
