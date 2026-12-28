"""Issue #11552: a deck-list batch job killed before it publishes its report
says how it pinned its units, from the record the worker wrote before its
first one.

``recover_failed`` took the launch facts only from the worker's deck report,
so a job killed at its ceiling reported
``environment.remote.worker_environment.threads_per_worker: null`` and
``ngspice_init: null`` even where every unit's ``.spiceinit`` carried the pin
-- a caller could not tell a pin applied from a pin dropped. The
``local-parallel`` runner a batch job re-invokes now writes the launch
configuration into the ``pool.json`` it already wrote for #10710, before its
first unit starts, and a collected-but-unreported job reads it back from
there -- never from the client's request.

The fake fleet is ``test_sim_decks_batch_pool_record._PoolFleet``: each
job's ``collect`` runs the real ``local-parallel`` worker with the record
directory the job command names, and publishes the worker's report only for
a job that finished ``done``. No test here invokes the real ``aws`` CLI,
touches S3, or makes a network call.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import test_sim_decks as decks_tests
from helpers.batch_memory_fakes import assert_reattached_shards
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_pool_width as pw
from test_sim_decks import write_stub_engine
from test_sim_decks_batch_pool_record import _FAILED, _RECORD, _PoolFleet, _wipe
from test_sim_decks_batch_split import _install, _run
from test_sim_decks_batch_timeout_recovery import _cut_off

_PIN = "set num_threads=1"
_UNKNOWN = {"threads_per_worker": None, "ngspice_init": None}
_DIGEST = "sha256:" + "0" * 64


@pytest.fixture(autouse=True)
def _uncapped_host(monkeypatch):
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)


def _digest(lines: list[str]) -> str:
    """The digest ``sim_spiceinit`` records for the init lines it wrote."""
    return (
        "sha256:"
        + hashlib.sha256("".join(line + "\n" for line in lines).encode()).hexdigest()
    )


def _launch(report: dict) -> dict:
    """The one-job report's launch facts, as ``remote.worker_environment``
    carries them."""
    worker = report["environment"]["remote"]["worker_environment"]
    return {key: worker[key] for key in ("threads_per_worker", "ngspice_init")}


def _shard_launch(shard: dict) -> dict:
    return {key: shard[key] for key in ("threads_per_worker", "ngspice_init")}


def _request(tmp_path, count=3, **options) -> dict:
    """``count`` passing stub decks over ``options``, on ``batch``."""
    write_stub_engine(tmp_path)
    request = decks_tests.batch_deck_request(tmp_path)
    base = request["decks"][0]
    request["decks"] = [
        {"id": f"d{i}", "deck": base["deck"], "outputs": [], "timeout_s": 30}
        for i in range(count)
    ]
    request["options"].update(options)
    return request


def _split(tmp_path, count, per_job, **options) -> dict:
    request = _request(tmp_path, count, **options)
    request["batch"].update(max_units_per_job=per_job, max_concurrent_jobs=1)
    return request


def _edit_record(edit):
    """Root damage that re-writes the record after ``edit(record)``."""

    def damage(artifacts: Path):
        path = artifacts.parent / _RECORD
        record = json.loads(path.read_text(encoding="utf-8"))
        edit(record)
        path.write_text(json.dumps(record), encoding="utf-8")

    return damage


def _drop_record(artifacts: Path):
    (artifacts.parent / _RECORD).unlink()


def _published(monkeypatch):
    _install(monkeypatch, _PoolFleet())


def _killed(monkeypatch, **fleet):
    """The fleet whose job holding ``d0`` is killed at the ceiling."""
    _install(monkeypatch, _PoolFleet(timed_out=("d0",), **fleet))


# --------------------------------------------------------------------------- #
# The record's launch block: the round trip, and what is not evidence
# --------------------------------------------------------------------------- #

_UNITS = [{"id": "a"}, {"id": "b"}]
_HEAD = {"record_version": 1, "unit_ids": ["a", "b"], "max_workers": 2}
_INIT = {"source": "thread_pin", "lines": [_PIN], "sha256": _DIGEST}


def _without(key: str) -> dict:
    return {name: value for name, value in _INIT.items() if name != key}


def _write(tmp_path: Path, record: dict) -> None:
    (tmp_path / _RECORD).write_text(json.dumps(record), encoding="utf-8")


def test_record_round_trips_the_launch_block(tmp_path):
    block = {
        "threads_per_worker": 2,
        "ngspice_init": {
            "source": "request",
            "lines": ["set num_threads=2", "set numdgt=12"],
            "sha256": _DIGEST,
        },
    }
    assert pw.write_pool_record(
        str(tmp_path), units=_UNITS, fields={"max_workers": 2}, launch=block
    )
    assert pw.read_launch_record(str(tmp_path), _UNITS) == block
    assert pw.read_pool_record(str(tmp_path), _UNITS) == {"max_workers": 2}


def test_an_unpinned_launch_round_trips_as_unknown(tmp_path):
    """A lone worker's launch: no pin, no generated init -- what its report
    carries, and neither value is invented on the way back."""
    units = [{"id": "a"}]
    assert pw.write_pool_record(
        str(tmp_path),
        units=units,
        fields={"max_workers": 1},
        launch={"ngspice_init": None},
    )
    assert pw.read_launch_record(str(tmp_path), units) == _UNKNOWN


@pytest.mark.parametrize("null_block", [True, False], ids=["null-block", "no-block"])
def test_a_record_without_a_launch_block_is_an_older_runners(tmp_path, null_block):
    """A runner image predating the block writes the pool record alone, and
    nothing in it says how the run pinned its units."""
    _write(tmp_path, {**_HEAD, "launch": None} if null_block else dict(_HEAD))
    assert pw.read_launch_record(str(tmp_path), _UNITS) == _UNKNOWN
    assert pw.read_pool_record(str(tmp_path), _UNITS) == {"max_workers": 2}


#: ``launch`` values that are not evidence, each with what may still be read
#: of it -- a well-formed fact beside a malformed one survives.
_MALFORMED = [
    ([], _UNKNOWN, "list"),
    (_PIN, _UNKNOWN, "string"),
    ({"threads_per_worker": 0}, _UNKNOWN, "zero"),
    ({"threads_per_worker": -1}, _UNKNOWN, "negative"),
    ({"threads_per_worker": "2"}, _UNKNOWN, "string-pin"),
    ({"threads_per_worker": True}, _UNKNOWN, "bool-pin"),
    ({"threads_per_worker": 1.5}, _UNKNOWN, "float-pin"),
    ({"ngspice_init": [_PIN]}, _UNKNOWN, "init-list"),
    ({"ngspice_init": _without("lines")}, _UNKNOWN, "init-without-lines"),
    ({"ngspice_init": _without("sha256")}, _UNKNOWN, "init-without-digest"),
    ({"ngspice_init": {**_INIT, "source": "runner"}}, _UNKNOWN, "runner-source"),
    ({"ngspice_init": {**_INIT, "lines": [7]}}, _UNKNOWN, "number-line"),
    ({"ngspice_init": {**_INIT, "lines": ["x" * 2001]}}, _UNKNOWN, "line-too-long"),
    ({"ngspice_init": {**_INIT, "sha256": "md5:" + "0" * 32}}, _UNKNOWN, "bad-digest"),
    (
        {"threads_per_worker": "4", "ngspice_init": _INIT},
        {"threads_per_worker": None, "ngspice_init": _INIT},
        "bad-pin-good-init",
    ),
    (
        {"threads_per_worker": 4, "ngspice_init": [_PIN]},
        {"threads_per_worker": 4, "ngspice_init": None},
        "good-pin-bad-init",
    ),
]


@pytest.mark.parametrize(
    ("launch", "expected"),
    [case[:2] for case in _MALFORMED],
    ids=[c[2] for c in _MALFORMED],
)
def test_a_malformed_launch_value_is_unknown_on_its_own(tmp_path, launch, expected):
    """Each bad value costs only itself: a well-formed fact beside it in
    the block, and the pool block, are still read."""
    _write(tmp_path, {**_HEAD, "launch": launch})
    assert pw.read_launch_record(str(tmp_path), _UNITS) == expected
    assert pw.read_pool_record(str(tmp_path), _UNITS) == {"max_workers": 2}


def test_a_well_formed_launch_survives_a_malformed_pool_beside_it(tmp_path):
    """The blocks are validated each on its own: a record whose pool block
    is not a report's still says how the run pinned its units."""
    launch = {"threads_per_worker": 4, "ngspice_init": _INIT}
    _write(tmp_path, {**_HEAD, "max_workers": "2", "launch": launch})
    assert pw.read_pool_record(str(tmp_path), _UNITS) is None
    assert pw.read_launch_record(str(tmp_path), _UNITS) == launch


def test_a_record_of_another_runs_launch_is_unknown(tmp_path):
    """Well formed, but not this run's: another version, or another run's
    units -- fewer, reordered or different -- so it says nothing."""
    launch = {"threads_per_worker": 1, "ngspice_init": _INIT}
    others = [
        {},
        {**_HEAD, "record_version": True, "launch": launch},
        {**_HEAD, "record_version": 2, "launch": launch},
        {**_HEAD, "unit_ids": ["a"], "launch": launch},
        {**_HEAD, "unit_ids": ["b", "a"], "launch": launch},
        {**_HEAD, "unit_ids": ["x", "y"], "launch": launch},
    ]
    for record in others:
        _write(tmp_path, record)
        assert pw.read_launch_record(str(tmp_path), _UNITS) == _UNKNOWN, record


@pytest.mark.parametrize("text", ["{", "[]", "null", "not json"])
def test_an_unreadable_record_is_unknown(tmp_path, text):
    (tmp_path / _RECORD).write_text(text, encoding="utf-8")
    assert pw.read_launch_record(str(tmp_path), _UNITS) == _UNKNOWN


def test_no_record_at_all_is_unknown(tmp_path):
    assert pw.read_launch_record(str(tmp_path / "missing"), _UNITS) == _UNKNOWN


# --------------------------------------------------------------------------- #
# One job that lost its report
# --------------------------------------------------------------------------- #


def _both(tmp_path, monkeypatch, **options) -> tuple[dict, dict]:
    """The same request collected twice: killed before its report, and
    published."""
    request = _request(tmp_path, **options)
    _killed(monkeypatch)
    killed = _run(tmp_path, request)
    _published(monkeypatch)
    return killed, _run(tmp_path, request)


def test_a_killed_job_reports_the_explicit_pin_a_published_report_would(
    tmp_path, monkeypatch
):
    """The issue's shape: ``options.threads_per_worker: 1``, no deck report.
    The recovered facts are the ones the same run publishes when it lives."""
    request = _request(tmp_path, threads_per_worker=1)
    _killed(monkeypatch)
    killed = _run(tmp_path, request)
    # The pin the record reports is the one on every unit's init file that
    # came back with the killed job.
    for unit_id in ("d0", "d1", "d2"):
        assert (tmp_path / "out" / unit_id / ".spiceinit").read_text() == f"{_PIN}\n"
    _published(monkeypatch)
    published = _run(tmp_path, request)

    assert killed["environment"]["remote"]["state"] == "timeout"
    assert _launch(killed) == _launch(published)
    assert _launch(killed) == {
        "threads_per_worker": 1,
        "ngspice_init": {
            "source": "thread_pin",
            "lines": [_PIN],
            "sha256": _digest([_PIN]),
        },
    }


def test_a_killed_job_reports_the_automatic_pin_too(tmp_path, monkeypatch):
    """No option: two decks share the host, so the worker pinned them, and
    a job killed before its report says so."""
    killed, published = _both(tmp_path, monkeypatch, max_workers=2)

    assert _launch(killed) == _launch(published)
    assert _launch(killed)["threads_per_worker"] == 1
    assert _launch(killed)["ngspice_init"]["lines"] == [_PIN]


def test_a_killed_job_reports_the_declared_init_after_the_pin(tmp_path, monkeypatch):
    killed, published = _both(
        tmp_path, monkeypatch, max_workers=2, ngspice_init=["set numdgt=12"]
    )

    assert _launch(killed) == _launch(published)
    assert _launch(killed)["threads_per_worker"] == 1
    assert _launch(killed)["ngspice_init"]["source"] == "request"
    assert _launch(killed)["ngspice_init"]["lines"] == [_PIN, "set numdgt=12"]


@pytest.mark.parametrize("cut", [_cut_off, _wipe], ids=["partial", "nothing"])
def test_a_job_killed_under_its_first_decks_still_reports_the_pin(
    tmp_path, monkeypatch, cut
):
    """No deck finished, so no completion record exists: the launch block,
    written before any unit started, is the whole of the evidence."""
    fleet = _PoolFleet(damage={f"d{i}": [cut] for i in range(3)}, timed_out=("d0",))
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path, threads_per_worker=1))

    assert (report["passed"], report["errored"]) == (0, 3)
    assert all(
        u["diagnostics"][0]["code"] == "batch_job_timeout" for u in report["units"]
    )
    assert _launch(report)["threads_per_worker"] == 1
    assert _launch(report)["ngspice_init"]["lines"] == [_PIN]


@pytest.mark.parametrize(
    "options", [{"max_workers": 1}, {"count": 1}], ids=["lone-worker", "one-deck"]
)
def test_with_the_option_unset_and_nothing_to_share_the_host_no_pin_is_reported(
    tmp_path, monkeypatch, options
):
    """The record says what the report would: the ambient settings decided."""
    _killed(monkeypatch)
    report = _run(tmp_path, _request(tmp_path, **options))
    assert report["environment"]["remote"]["state"] == "timeout"
    assert _launch(report) == _UNKNOWN


def test_an_older_runner_with_no_record_leaves_the_pin_unknown(tmp_path, monkeypatch):
    """A runner image predating the record: the decks still recover, the pin
    does not, and the client's own option is no fallback."""
    _killed(monkeypatch, root_damage=[_drop_record])
    report = _run(tmp_path, _request(tmp_path, threads_per_worker=1))

    assert [u["status"] for u in report["units"]] == ["pass", "pass", "pass"]
    assert report["environment"]["max_workers"] is None
    assert _launch(report) == _UNKNOWN


def test_a_record_of_another_runs_units_is_no_evidence(tmp_path, monkeypatch):
    def other_units(record):
        record["unit_ids"] = ["x0", "x1", "x2"]

    _killed(monkeypatch, root_damage=[_edit_record(other_units)])
    report = _run(tmp_path, _request(tmp_path, threads_per_worker=1))

    assert report["environment"]["max_workers"] is None
    assert _launch(report) == _UNKNOWN


def test_a_malformed_launch_block_leaves_the_pin_unknown_and_the_width(
    tmp_path, monkeypatch
):
    def garble(record):
        record["launch"] = [_PIN]

    _killed(monkeypatch, root_damage=[_edit_record(garble)])
    report = _run(tmp_path, _request(tmp_path, max_workers=4))

    assert report["environment"]["max_workers"] == 4
    assert _launch(report) == _UNKNOWN


def test_uncollected_outputs_leave_the_pin_unknown(tmp_path, monkeypatch):
    """The download itself fails: no record arrives, so nothing is known."""

    def lost(config, job_id, local_dir, **kwargs):
        raise sb.BatchError("s3 collect failed")

    _killed(monkeypatch)
    monkeypatch.setattr(sb, "collect_outputs", lost)
    report = _run(tmp_path, _request(tmp_path, threads_per_worker=1))

    assert (
        "[output recovery: s3 collect failed"
        in (report["units"][0]["diagnostics"][0]["message"])
    )
    assert _launch(report) == _UNKNOWN


def test_a_failed_job_reports_the_launch_too(tmp_path, monkeypatch):
    """Whatever ended the job: a job that failed is not recovered from unit
    records, but its launch block is read like its width is."""
    fleet = _PoolFleet()
    fleet.status = dict(_FAILED)
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path, threads_per_worker=1))

    assert report["environment"]["remote"]["state"] == "failed"
    assert {u["diagnostics"][0]["code"] for u in report["units"]} == {
        "batch_job_failed"
    }
    assert _launch(report)["threads_per_worker"] == 1


def test_a_collected_deck_report_takes_precedence_over_the_record(
    tmp_path, monkeypatch
):
    """The worker published its report: its facts stand, and a record
    disagreeing with them -- damaged on the way up -- is not consulted."""

    def lie(record):
        record["launch"]["threads_per_worker"] = 8

    _install(monkeypatch, _PoolFleet(root_damage=[_edit_record(lie)]))
    report = _run(tmp_path, _request(tmp_path, threads_per_worker=2))

    assert report["status"] == "pass"
    assert _launch(report)["threads_per_worker"] == 2
    assert _launch(report)["ngspice_init"]["lines"] == ["set num_threads=2"]


def test_attach_recovers_the_launch_a_blocking_run_does(tmp_path, monkeypatch):
    calls = decks_tests.TestBatchAsync.install(
        monkeypatch, _PoolFleet(timed_out=("d0",))
    )
    request = _request(tmp_path, threads_per_worker=1)
    blocking = _run(tmp_path, request)
    submitted = _run(tmp_path, request, submit_only=True)
    calls.clear()

    attached = _run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    assert _launch(attached) == _launch(blocking)
    assert _launch(attached)["threads_per_worker"] == 1


# --------------------------------------------------------------------------- #
# A split run: each shard's own launch facts, from its own record or report
# --------------------------------------------------------------------------- #


def test_each_shard_keeps_its_pin_killed_or_published(tmp_path, monkeypatch):
    """Three one-deck shards, every deck pinned by the option: the first
    lost its report, the others published theirs, and all three say ``2``."""
    _killed(monkeypatch)
    request = _split(tmp_path, 3, 1, threads_per_worker=2)
    report = _run(tmp_path, request)

    shards = report["environment"]["remote"]["shards"]
    assert [shard["state"] for shard in shards] == ["failed", "collected", "collected"]
    assert [_shard_launch(shard)["threads_per_worker"] for shard in shards] == [2, 2, 2]
    assert all(
        _shard_launch(shard)["ngspice_init"]["lines"] == ["set num_threads=2"]
        for shard in shards
    )

    attached = _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME),
    )
    assert_reattached_shards(shards, attached["environment"]["remote"]["shards"])


def test_a_killed_shard_of_two_decks_reports_the_automatic_pin(tmp_path, monkeypatch):
    """Shard 0 (two decks, killed) and shard 1 (two decks, published) ran
    the same implicit pin; the first says so from its record."""
    _killed(monkeypatch)
    report = _run(tmp_path, _split(tmp_path, 4, 2, max_workers=2))

    shards = report["environment"]["remote"]["shards"]
    assert [shard["state"] for shard in shards] == ["failed", "collected"]
    assert _shard_launch(shards[0]) == _shard_launch(shards[1])
    assert _shard_launch(shards[0])["threads_per_worker"] == 1
    assert _shard_launch(shards[0])["ngspice_init"]["source"] == "thread_pin"
    # One shard's pin is not the run's.
    assert "threads_per_worker" not in report["environment"]


def test_a_lone_shard_with_the_option_unset_reports_no_pin_killed_or_not(
    tmp_path, monkeypatch
):
    _killed(monkeypatch)
    report = _run(tmp_path, _split(tmp_path, 2, 1))

    shards = report["environment"]["remote"]["shards"]
    assert [shard["state"] for shard in shards] == ["failed", "collected"]
    assert all(_shard_launch(shard) == _UNKNOWN for shard in shards)
