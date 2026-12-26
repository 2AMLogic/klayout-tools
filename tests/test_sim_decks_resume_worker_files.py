"""``--resume`` of a ``batch`` deck list whose decks load files only the worker
can read (issue #10639): the finished unit is reused at no cost, and the report
and stderr name the files klt could not check. A unit whose inputs all ship
with the job is reused without either.

The fake worker's files exist only while a job runs, and each deck copies the
one it loads into a declared output, so a test can tell which version of the
file a result came from."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import sim, sim_set
from klayout_tools import sim_batch as sb
from test_sim_decks import batch_deck_request, install_fake_batch, write_request
from test_sim_decks_batch_split import _MultiFleet, _staged_ids
from test_sim_set_partial_capacity_retry import _deck_fleet

_LOADS = {
    "lib": '.lib "{path}" tt',
    "include": '.include "{path}"',
    "osdi": "pre_osdi {path}",
}

_NOTICE = "finished deck unit(s) without checking file(s)"


class _WorkerFleet(_MultiFleet):
    """Runs each job with ``version`` written to every worker-only file, and
    records the unit ids of each job in ``jobs``. A job holding a unit in
    ``reclaim`` is Spot-reclaimed once."""

    def __init__(self, root: Path):
        super().__init__()
        self.root = root
        self.version = "v1"
        self.jobs: list[list[str]] = []
        self.reclaim: set[str] = set()
        self.reclaimed: set[str] = set()

    def submit(self, config, job_id, spec, **kwargs):
        self.jobs.append(_staged_ids(spec))
        super().submit(config, job_id, spec, **kwargs)

    def poll(self, config, job_id, **kwargs):
        if hit := self.reclaim & set(_staged_ids(self.specs[job_id])):
            self.reclaim -= hit
            self.reclaimed.add(job_id)
        if job_id in self.reclaimed:  # its status.json stays ``interrupted``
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


def _resume(
    tmp_path: Path, request: dict, out: str = "out", resume: bool = True
) -> dict:
    return sim.run_sim(
        str(write_request(tmp_path, request)),
        backend="batch",
        artifacts_dir=str(tmp_path / out),
        resume=resume,
    )


def _seen(outdir: Path, *ids: str) -> list[str]:
    return [(outdir / unit / "seen.txt").read_text() for unit in ids]


def _resumed(report: dict) -> dict[str, bool]:
    return {unit["id"]: unit["resumed"] for unit in report["units"]}


def _unverified(report: dict) -> dict[str, list[str]]:
    """The files named per unit; a unit without the field is left out."""
    return {
        unit["id"]: unit["unverified_files"]
        for unit in report["units"]
        if "unverified_files" in unit
    }


def _forget(outdir: Path, unit: str) -> None:
    """Drop one completion record, so the next ``--resume`` runs that unit."""
    (outdir / unit / "unit.json").unlink()


@pytest.mark.parametrize("kind", list(_LOADS))
def test_a_reused_worker_resolved_unit_is_named_beside_one_that_runs(
    tmp_path, fleet, capsys, kind
):
    request = _request(tmp_path, fleet, kind, "shipped")
    first = _resume(tmp_path, request)
    assert first["status"] == "pass"
    assert fleet.take_jobs() == [[kind, "shipped"]]
    assert _unverified(first) == {}
    assert _NOTICE not in capsys.readouterr().err

    fleet.version = "v2"
    _forget(tmp_path / "out", "shipped")
    second = _resume(tmp_path, request)

    assert second["status"] == "pass"
    assert fleet.take_jobs() == [["shipped"]]
    assert _resumed(second) == {kind: True, "shipped": False}
    assert _seen(tmp_path / "out", kind, "shipped") == ["v1", "shipped"]
    target = str(fleet.root / f"x.{kind}")
    assert _unverified(second) == {kind: [target]}
    err = capsys.readouterr().err
    assert f"reused 1 {_NOTICE}" in err
    assert err.count(target) == 1


def test_every_resume_reuses_and_names_them_again(tmp_path, fleet, capsys):
    """Repeating ``--resume`` launches nothing, and never stops saying so."""
    request = _request(tmp_path, fleet, "lib", "include")
    _resume(tmp_path, request)
    assert fleet.take_jobs() == [["lib", "include"]]
    for _ in range(2):
        report = _resume(tmp_path, request)
        assert fleet.take_jobs() == []
        assert _resumed(report) == {"lib": True, "include": True}
        assert _unverified(report) == {
            kind: [str(fleet.root / f"x.{kind}")] for kind in ("lib", "include")
        }
        assert f"reused 2 {_NOTICE}" in capsys.readouterr().err


def test_a_run_without_resume_reads_the_changed_file(tmp_path, fleet):
    """The way out the notice names."""
    request = _request(tmp_path, fleet, "lib")
    _resume(tmp_path, request)
    fleet.version = "v2"
    report = _resume(tmp_path, request, resume=False)
    assert _unverified(report) == {}
    assert _seen(tmp_path / "out", "lib") == ["v2"]


def test_a_variable_path_inside_a_shipped_include_counts(tmp_path, fleet):
    """The worker-only file may be named by a file the deck includes, and
    through a variable only the worker expands."""
    request = _request(tmp_path, fleet, "shipped")
    (tmp_path / "local.inc").write_text(".lib $PDK_ROOT/x.lib tt\n")
    _resume(tmp_path, request)
    fleet.take_jobs()
    report = _resume(tmp_path, request)
    assert fleet.take_jobs() == []
    assert _unverified(report) == {"shipped": ["$PDK_ROOT/x.lib"]}


def test_units_whose_inputs_all_ship_are_reused_silently(tmp_path, fleet, capsys):
    request = _request(tmp_path, fleet, "shipped")
    _resume(tmp_path, request)
    fleet.take_jobs()
    capsys.readouterr()
    report = _resume(tmp_path, request)
    assert fleet.take_jobs() == []
    assert _resumed(report) == {"shipped": True}
    assert _unverified(report) == {}
    assert capsys.readouterr().err == ""


def test_an_unfinished_worker_resolved_unit_is_not_announced(tmp_path, fleet, capsys):
    """The notice is about reused results; a unit without one just runs."""
    request = _request(tmp_path, fleet, "lib")
    _resume(tmp_path, request)
    _forget(tmp_path / "out", "lib")
    capsys.readouterr()
    report = _resume(tmp_path, request)
    assert _resumed(report) == {"lib": False}
    assert _unverified(report) == {}
    assert _NOTICE not in capsys.readouterr().err


def _run_set(
    tmp_path: Path, request: dict, sleep=lambda _s: None, **kwargs
) -> tuple[dict, Path]:
    """Run ``request`` as a one-member set; its report and member directory."""
    envelope = sim_set.run_sim_set(
        [str(write_request(tmp_path, request))],
        outdir=str(tmp_path / "set"),
        max_in_flight=1,
        sleep=sleep,
        **kwargs,
    )
    (entry,) = envelope["requests"]
    assert entry["status"] == "pass"
    return json.loads(Path(entry["report"]).read_text()), Path(entry["report"]).parent


@pytest.mark.parametrize("second_writer", [False, True])
def test_retry_interrupted_names_what_it_picks_up(
    tmp_path, fleet, capsys, second_writer
):
    """The retry reuses the shard that finished and replaces only the reclaimed
    one. The member's directory is unlocked during the backoff, so another run
    may have replaced the finished unit by then: the report names its file
    either way, and never presents it as checked."""
    request = _request(tmp_path, fleet, "lib", "include", max_units_per_job=1)
    fleet.reclaim = {"include"}
    member = tmp_path / "set" / "request"

    def backoff(_seconds: float) -> None:
        assert (member / "lib" / "unit.json").is_file()
        if second_writer:
            fleet.version = "v2"
            _resume(tmp_path, request, out="set/request", resume=False)
            fleet.version = "v1"

    report, directory = _run_set(tmp_path, request, sleep=backoff, retry_interrupted=1)

    assert directory == member
    assert _resumed(report)["lib"] is True
    assert _unverified(report)["lib"] == [str(fleet.root / "x.lib")]
    assert _seen(member, "lib") == ["v2" if second_writer else "v1"]
    assert _NOTICE in capsys.readouterr().err
    if not second_writer:
        assert fleet.take_jobs() == [["include"], ["include"], ["lib"]]
        assert _resumed(report)["include"] is False
        assert "include" not in _unverified(report)


def test_a_capacity_retry_keeps_the_files_an_earlier_resume_named(
    tmp_path, monkeypatch, capsys
):
    """That retry carries the reused unit over from the first attempt's report
    instead of reading its record again, so the notice is not repeated."""
    fleet, request, launches, _ = _deck_fleet(tmp_path, monkeypatch, {5})
    base = request["decks"][0]
    (tmp_path / "local.inc").write_text(".lib $PDK_ROOT/x.lib tt\n")
    (tmp_path / "loads.spice").write_text("* loads\n.include local.inc\n")
    request["decks"] = [
        {**base, "id": "lib", "deck": "loads.spice"},
        *({**base, "id": unit} for unit in ("d1", "d2")),
    ]
    _, member = _run_set(tmp_path, request)
    for unit in ("d1", "d2"):
        _forget(member, unit)
    capsys.readouterr()

    report, _ = _run_set(tmp_path, request, resume=True, capacity_retries=1)

    submitted = [_staged_ids(fleet.specs[job]) for job in launches[3:]]
    assert submitted == [["d1"], ["d2"], ["d2"]]
    assert _resumed(report) == {"lib": True, "d1": True, "d2": False}
    assert _unverified(report) == {"lib": ["$PDK_ROOT/x.lib"]}
    assert capsys.readouterr().err.count(_NOTICE) == 1
