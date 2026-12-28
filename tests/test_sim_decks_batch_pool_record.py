"""Issue #10710: a deck-list worker records the pool it built before its
first unit starts, so a batch job killed before ``klt sim`` publishes its
report still says how wide it ran -- and a split report keeps each shard's
own width instead of presenting its first slice's as the whole run's.

The fake fleet is ``test_sim_decks_batch_timeout_recovery._KilledFleet``'s
with one change: its ``collect`` runs the real ``local-parallel`` worker --
the worker every off-host job re-invokes, and the one that writes the record
-- then damages trees per scenario and publishes a deck report only for a
job that finished ``done``. No test here invokes the real ``aws`` CLI,
touches S3, or makes a network call.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

import test_sim_decks as decks_tests
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools import sim_decks_pool_width as pw
from klayout_tools import sim_memory_cap as mc
from klayout_tools.sim_decks_pool import POOL_DIAGNOSTIC_KEY
from klayout_tools.sim_decks_record import UNIT_RECORD_FILENAME
from test_sim_decks import deck_request, run_local, write_stub_engine
from test_sim_decks_batch_split import _install, _MultiFleet, _run, _staged_ids
from test_sim_decks_batch_timeout_recovery import (
    _FAILED,
    _TIMED_OUT,
    _cut_off,
    _request,
)
from test_sim_decks_memory_cap import CONSTRAINED_MB, GIB, _capped_width, _meminfo

_DONE = {"state": "done", "exit_code": "0"}
_RECORD = pw.POOL_RECORD_FILENAME
#: The ids of ``test_sim_decks_batch_timeout_recovery._request``: naming all
#: three makes the one job a ceiling kill that published no report.
_KILLED = ("done", "boom", "cut")


#: The fake workers share this process's environment, and shards collect
#: concurrently.
_WORKER_ENV_LOCK = threading.Lock()


def _drop_record(artifacts: Path) -> None:
    """The record sits in the job's output root, beside ``artifacts/``."""
    (artifacts.parent / _RECORD).unlink()


def _job_dir(tmp_path: Path, monkeypatch) -> Path:
    """Run as the batch job command does: name a job-owned record directory."""
    job = tmp_path / "job-output"
    job.mkdir()
    monkeypatch.setenv(pw.POOL_RECORD_DIR_ENV, str(job))
    return job


def _wipe(unit_dir: Path) -> None:
    """A unit the kill caught with nothing on disk but its directory."""
    for name in (UNIT_RECORD_FILENAME, "stdout.bin", "stderr.bin"):
        (unit_dir / name).unlink(missing_ok=True)


class _PoolFleet(_MultiFleet):
    """Each job's ``collect`` runs the real ``local-parallel`` worker for its
    staged decks -- so every ``pool.json`` is the one the runner writes --
    then applies ``damage[unit id]`` to each produced unit tree and
    ``root_damage`` to the artifacts root, and publishes the worker's report
    only for a job whose status is ``done``. ``submit`` gives a job whose
    decks include a ``timed_out`` id the ceiling-kill status; a job with a
    ``capped`` id runs its worker under ``KLT_SIM_MAX_WORKERS=2``."""

    def __init__(self, *, damage=None, root_damage=(), timed_out=(), capped=()):
        super().__init__(dict(_DONE))
        self.damage = damage or {}
        self.root_damage = list(root_damage)
        self.timed_out = set(timed_out)
        self.capped = set(capped)

    def submit(self, config, job_id, spec, **kwargs):
        super().submit(config, job_id, spec, **kwargs)
        if self.timed_out & set(_staged_ids(spec)):
            self.statuses[job_id] = dict(_TIMED_OUT)

    def collect(self, config, job_id, local_dir, **kwargs):
        job_dir = Path(local_dir, "job")  # per job: shards collect concurrently
        job_dir.mkdir(parents=True, exist_ok=True)
        worker = None
        for item in self.specs[job_id].inputs:
            if item.local_path is not None:
                (job_dir / item.name).write_bytes(Path(item.local_path).read_bytes())
            else:
                worker = json.loads(item.content)
                (job_dir / item.name).write_text(item.content, encoding="utf-8")
        artifacts = Path(local_dir) / sb.BATCH_ARTIFACTS_DIRNAME
        env = {pw.POOL_RECORD_DIR_ENV: str(local_dir)}
        if self.capped & {deck["id"] for deck in worker["decks"]}:
            env[sim.MAX_WORKERS_ENV] = "2"
        with _WORKER_ENV_LOCK, patch.dict(os.environ, env):
            report = sd.run_deck_request(
                worker,
                request_dir=str(job_dir),
                backend="local-parallel",
                artifacts_dir=str(artifacts),
            )
        for deck in worker["decks"]:
            for damage in self.damage.get(deck["id"], ()):
                damage(artifacts / deck["id"])
        for damage in self.root_damage:
            damage(artifacts)
        if self.statuses.get(job_id, self.status)["state"] == "done":
            (Path(local_dir) / sb.BATCH_REPORT_FILENAME).write_text(
                json.dumps(report), encoding="utf-8"
            )


# --------------------------------------------------------------------------- #
# The record: written before the first unit starts, read only when it is this run's
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("width", [1, 2], ids=["serial-loop", "pool"])
def test_the_record_is_on_disk_before_the_first_unit_starts(
    tmp_path, monkeypatch, width
):
    """Whichever branch runs the units -- the serial loop or the pool -- each
    unit starts with the record already beside its directory."""
    seen: list[dict] = []
    real = sd.run_deck_unit
    job = _job_dir(tmp_path, monkeypatch)

    def spy(unit, *, unit_dir, **kwargs):
        path = job / _RECORD
        seen.append(json.loads(path.read_text(encoding="utf-8")))
        return real(unit, unit_dir=unit_dir, **kwargs)

    monkeypatch.setattr(sd, "run_deck_unit", spy)
    request = deck_request(tmp_path, backend="local-parallel")
    request["options"]["max_workers"] = width
    report = run_local(tmp_path, request)
    assert len(seen) == 2
    assert set(seen[0]) == {"record_version", "unit_ids", "max_workers", "launch"}
    assert seen[0]["unit_ids"] == ["tt_27c", "ss_125c"]
    assert {record["max_workers"] for record in seen} == {width}
    assert report["environment"]["max_workers"] == width
    # The launch block is what the report carries (issue #11552): the
    # implicit pin on a two-wide pool, nothing on a serial loop.
    launch = {
        key: report["environment"][key]
        for key in ("threads_per_worker", "ngspice_init")
        if key in report["environment"]
    }
    assert all(record["launch"] == launch for record in seen)
    assert launch.get("threads_per_worker") == (1 if width > 1 else None)


def test_the_memory_cap_rides_the_record(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    job = _job_dir(tmp_path, monkeypatch)
    request = deck_request(tmp_path, backend="local-parallel")
    request["options"].update(max_workers=8, mem_per_worker_mb=CONSTRAINED_MB)
    report = run_local(tmp_path, request)
    record = json.loads((job / _RECORD).read_text(encoding="utf-8"))
    assert (
        record["max_workers"] == _capped_width() == report["environment"]["max_workers"]
    )
    assert record["memory_cap"] == {
        "workers": _capped_width(),
        "available_bytes": 32 * GIB,
    }


def test_a_serial_local_run_writes_no_record(tmp_path, monkeypatch):
    job = _job_dir(tmp_path, monkeypatch)
    run_local(tmp_path, deck_request(tmp_path))
    assert not (tmp_path / "out" / _RECORD).exists()
    assert not (job / _RECORD).exists()


def _round_trip(tmp_path: Path, **fields) -> dict | None:
    units = [{"id": "a"}, {"id": "b"}]
    assert pw.write_pool_record(str(tmp_path), units=units, fields=fields)
    return pw.read_pool_record(str(tmp_path), units)


def test_record_round_trips_the_pool_block(tmp_path):
    fields = {
        "max_workers": 6,
        "mem_per_worker_mb": 4616.5,
        "memory_cap": {"workers": 6, "available_bytes": 32 * GIB},
    }
    assert _round_trip(tmp_path, **fields) == fields
    assert _round_trip(tmp_path, max_workers=1) == {"max_workers": 1}


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"record_version": True, "unit_ids": ["a", "b"], "max_workers": 2},
        {"record_version": 2, "unit_ids": ["a", "b"], "max_workers": 2},
        {"record_version": 1, "unit_ids": ["a"], "max_workers": 2},
        {"record_version": 1, "unit_ids": ["b", "a"], "max_workers": 2},
        {"record_version": 1, "unit_ids": ["a", "b"]},
        {"record_version": 1, "unit_ids": ["a", "b"], "max_workers": 0},
        {"record_version": 1, "unit_ids": ["a", "b"], "max_workers": "2"},
        {"record_version": 1, "unit_ids": ["a", "b"], "max_workers": True},
        {"record_version": 1, "unit_ids": ["a", "b"], "max_workers": 1.5},
        {
            "record_version": 1,
            "unit_ids": ["a", "b"],
            "max_workers": 2,
            "mem_per_worker_mb": 0,
        },
        {
            "record_version": 1,
            "unit_ids": ["a", "b"],
            "max_workers": 2,
            "memory_cap": [],
        },
        {
            "record_version": 1,
            "unit_ids": ["a", "b"],
            "max_workers": 2,
            "memory_cap": {"workers": "2", "available_bytes": 1},
        },
    ],
    ids=[
        "empty",
        "bool-version",
        "other-version",
        "fewer-ids",
        "other-order",
        "no-width",
        "zero",
        "string",
        "bool",
        "float",
        "bad-footprint",
        "cap-not-an-object",
        "cap-with-a-string",
    ],
)
def test_a_record_that_is_not_this_runs_pool_is_unknown(tmp_path, record):
    (tmp_path / _RECORD).write_text(json.dumps(record), encoding="utf-8")
    assert pw.read_pool_record(str(tmp_path), [{"id": "a"}, {"id": "b"}]) is None


@pytest.mark.parametrize("text", ["{", "[]", "null", "not json"])
def test_an_unreadable_record_is_unknown(tmp_path, text):
    (tmp_path / _RECORD).write_text(text, encoding="utf-8")
    assert pw.read_pool_record(str(tmp_path), [{"id": "a"}]) is None


def test_no_record_at_all_is_unknown(tmp_path):
    assert pw.read_pool_record(str(tmp_path / "missing"), [{"id": "a"}]) is None


# --------------------------------------------------------------------------- #
# One job that lost its report
# --------------------------------------------------------------------------- #


def test_a_timed_out_job_recovers_the_width_below_the_request(
    tmp_path, monkeypatch, capsys
):
    """The worker asked for eight ran two wide under its host cap and was
    killed before it published a report: the record gives the width back,
    and the #8243 comparison -- which a lost report used to silence -- runs."""
    fleet = _PoolFleet(damage={"cut": [_cut_off]}, timed_out=_KILLED)
    _install(monkeypatch, fleet)
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    request = _request(tmp_path)
    request["options"]["max_workers"] = 8
    report = _run(tmp_path, request)

    remote = report["environment"]["remote"]
    assert remote["state"] == "timeout"
    assert report["environment"]["max_workers"] == 2
    diagnostic = remote[POOL_DIAGNOSTIC_KEY]
    assert (diagnostic["requested"], diagnostic["observed"]) == (8, 2)
    assert (
        "options.max_workers asked for 8 workers but the fleet worker ran the "
        "deck list on a pool of 2" in capsys.readouterr().err
    )


def test_a_failed_job_reports_the_pool_it_built_too(tmp_path, monkeypatch):
    """The record says which pool the worker built, whatever ended the job:
    a job that failed is not recovered from unit records, but its width is."""
    fleet = _PoolFleet()
    fleet.status = dict(_FAILED)
    _install(monkeypatch, fleet)
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    request = _request(tmp_path)
    request["options"]["max_workers"] = 8
    report = _run(tmp_path, request)

    assert report["environment"]["remote"]["state"] == "failed"
    assert {u["diagnostics"][0]["code"] for u in report["units"]} == {
        "batch_job_failed"
    }
    assert report["environment"]["max_workers"] == 2


def test_a_recovered_memory_cap_is_the_pool_the_request_asked_for(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    fleet = _PoolFleet(damage={"cut": [_cut_off]}, timed_out=_KILLED)
    _install(monkeypatch, fleet)
    request = _request(tmp_path)
    request["options"].update(max_workers=8, mem_per_worker_mb=CONSTRAINED_MB)
    report = _run(tmp_path, request)

    environment = report["environment"]
    assert environment["max_workers"] == _capped_width()
    assert environment["mem_per_worker_mb"] == CONSTRAINED_MB
    assert environment["memory_cap"] == {
        "workers": _capped_width(),
        "available_bytes": 32 * GIB,
    }
    assert POOL_DIAGNOSTIC_KEY not in environment["remote"]
    assert "options.max_workers asked for" not in capsys.readouterr().err


def test_an_older_job_with_no_record_leaves_the_width_unknown(tmp_path, monkeypatch):
    """A runner image predating the record: the decks still recover from
    their completion records, the width does not, and nothing is guessed
    from the request."""
    fleet = _PoolFleet(
        damage={"cut": [_cut_off]}, root_damage=[_drop_record], timed_out=_KILLED
    )
    _install(monkeypatch, fleet)
    request = _request(tmp_path)
    request["options"]["max_workers"] = 8
    report = _run(tmp_path, request)

    assert [u["status"] for u in report["units"]] == ["pass", "error", "error"]
    assert report["environment"]["max_workers"] is None
    assert POOL_DIAGNOSTIC_KEY not in report["environment"]["remote"]


@pytest.mark.parametrize("damage", [_cut_off, _wipe], ids=["partial", "nothing"])
def test_a_job_killed_under_its_first_decks_still_reports_the_pool(
    tmp_path, monkeypatch, damage
):
    """No deck finished, so no completion record exists: the pool record,
    written before any unit started, is the whole of the evidence."""
    every = {unit_id: [damage] for unit_id in ("done", "boom", "cut")}
    fleet = _PoolFleet(damage=every, timed_out=_KILLED)
    _install(monkeypatch, fleet)
    request = _request(tmp_path)
    request["options"]["max_workers"] = 4
    report = _run(tmp_path, request)

    assert (report["passed"], report["errored"]) == (0, 3)
    assert report["environment"]["max_workers"] == 4
    assert all(
        u["diagnostics"][0]["code"] == "batch_job_timeout" for u in report["units"]
    )


def test_attach_recovers_the_width_a_blocking_run_does(tmp_path, monkeypatch):
    calls = decks_tests.TestBatchAsync.install(
        monkeypatch, _PoolFleet(timed_out=_KILLED)
    )
    request = _request(tmp_path)
    request["options"]["max_workers"] = 3
    blocking = _run(tmp_path, request)
    submitted = _run(tmp_path, request, submit_only=True)
    calls.clear()

    attached = _run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    assert (
        attached["environment"]["max_workers"]
        == blocking["environment"]["max_workers"]
        == 3
    )


# --------------------------------------------------------------------------- #
# A split run: each shard's width, and a summary that claims only what they share
# --------------------------------------------------------------------------- #


def _split_request(tmp_path, **options) -> dict:
    write_stub_engine(tmp_path)
    request = decks_tests.batch_deck_request(tmp_path)
    base = request["decks"][0]
    request["decks"] = [
        {"id": f"d{i}", "deck": base["deck"], "outputs": [], "timeout_s": 30}
        for i in range(4)
    ]
    request["options"].update(max_workers=8, **options)
    request["batch"].update(max_units_per_job=1, max_concurrent_jobs=1)
    return request


def _widths(report: dict) -> list:
    return [shard["max_workers"] for shard in report["environment"]["remote"]["shards"]]


def test_one_width_every_shard_observed_is_the_runs(tmp_path, monkeypatch):
    fleet = _PoolFleet()
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _split_request(tmp_path))
    assert report["environment"]["remote"]["shard_count"] == 4
    assert _widths(report) == [8, 8, 8, 8]
    assert report["environment"]["max_workers"] == 8


def test_shards_of_different_widths_are_each_reported_and_summarised_as_unknown(
    tmp_path, monkeypatch, capsys
):
    """Shard 0 collected at the requested eight; shard 1 lost its report and
    its record (an older runner); shard 2 lost its report but kept the record
    of its host-capped pool; shard 3 never ran. The first slice's eight is
    not the run's width."""
    fleet = _PoolFleet(timed_out=("d1", "d2"), capped=("d2",))
    real_collect = fleet.collect

    def collect(config, job_id, local_dir, **kwargs):
        # Shard 1's runner predates the record: its job uploads none.
        fleet.root_damage = [_drop_record] * ("d1" in _staged_ids(fleet.specs[job_id]))
        return real_collect(config, job_id, local_dir, **kwargs)

    monkeypatch.setattr(fleet, "collect", collect)
    real_submit = fleet.submit

    def submit(config, job_id, spec, **kwargs):
        if _staged_ids(spec) == ["d3"]:
            raise sb.BatchError("boom", code="batch_submit_failed")
        real_submit(config, job_id, spec, **kwargs)

    _install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "submit_job", submit)
    request = _split_request(tmp_path)
    report = _run(tmp_path, request)

    shards = report["environment"]["remote"]["shards"]
    assert [shard["state"] for shard in shards] == [
        "collected",
        "failed",
        "failed",
        "failed",
    ]
    assert _widths(report) == [8, None, 2, None]
    assert report["environment"]["max_workers"] is None
    assert [u["status"] for u in report["units"]] == ["pass", "pass", "pass", "error"]
    # The one shard whose pool skewed is the one the diagnostic names.
    assert report["environment"]["remote"][POOL_DIAGNOSTIC_KEY]["observed"] == 2
    assert "ran the deck list on a pool of 2" in capsys.readouterr().err


def test_common_pool_width_claims_only_what_every_shard_observed():
    assert pw.common_pool_width([{"max_workers": 8}, {"max_workers": 8}]) == 8
    assert pw.common_pool_width([{"max_workers": 8}, {"max_workers": 2}]) is None
    assert pw.common_pool_width([{"max_workers": 8}, {"max_workers": None}]) is None
    assert pw.common_pool_width([{"max_workers": True}, {"max_workers": True}]) is None
    assert pw.common_pool_width([]) is None
