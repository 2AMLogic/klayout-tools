"""The batch job ledger's own contract (issue #11686): inert without
``$KLT_BATCH_JOB_LEDGER``, silent when it cannot be written, and a reader that
keeps what holds and skips the rest. The jobs a ``klt sim`` run records through
it are ``test_sim_batch_ledger``; the attestation that reads it is
``test_signoff_attest_batch_jobs``.

Nothing here reaches ``aws`` or S3: the one run goes to a fake fleet.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch_ledger as ledger
from test_sim_batch import (
    _batch_request,
    _install_fake_batch_transport,
    _pin_client_version,
    _write_body,
    _write_request,
)
from test_sim_batch_ledger import _done_runner, _jobs, _record
from test_sim_batch_ledger import _fresh_ledger as _fresh_ledger  # a fixture


def test_nothing_is_written_without_the_variable(tmp_path, monkeypatch, _fresh_ledger):
    _pin_client_version(monkeypatch)
    runner = _done_runner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))

    sim.run_sim(str(path))

    assert list(_fresh_ledger.iterdir()) == []
    assert ledger.read(str(_fresh_ledger)) == []
    assert ledger.read(str(tmp_path / "never-made")) == []


def test_an_observation_names_only_a_job_this_process_published(
    monkeypatch, _fresh_ledger
):
    _record(monkeypatch, _fresh_ledger)
    identity = {
        "runner_klt_version": "0.9.0",
        "runner_compatibility": "match",
        "client_klt_version": "0.9.0",
    }

    # An identity read from a directory no job was collected into.
    assert ledger.observed("/never/collected", identity) == identity
    assert ledger.observed(None, identity) == identity
    assert _jobs(_fresh_ledger) == []

    # One read from a job an earlier run launched (an --attach).
    assert ledger.collected("klt-sim-earlier", "/outputs/earlier") == (
        "/outputs/earlier"
    )
    ledger.observed("/outputs/earlier", identity)
    assert _jobs(_fresh_ledger) == []

    ledger.published("klt-sim-mine", 7)
    ledger.collected("klt-sim-mine", "/outputs/mine")
    ledger.observed("/outputs/mine", identity)
    # A second read of the same outputs adds the same facts, not a new job.
    ledger.observed("/outputs/mine", identity)

    assert _jobs(_fresh_ledger) == [
        {"job_id": "klt-sim-mine", "unit_count": 7, **identity}
    ]


def test_a_ledger_that_cannot_be_written_is_skipped_not_raised(tmp_path, monkeypatch):
    monkeypatch.setenv(ledger.LEDGER_ENV, str(tmp_path / "no-such-dir"))

    ledger.published("klt-sim-1", 1)  # nothing to write to: no error

    assert not (tmp_path / "no-such-dir").exists()


def test_the_reader_keeps_what_holds_and_skips_the_rest(tmp_path):
    (tmp_path / ledger.LEDGER_FILENAME).write_text(
        # torn by a concurrent append
        '{"job_id": "klt-sim-tor'
        "\n"
        "not json at all\n"
        "\n"
        '["job_id", "klt-sim-list"]\n'
        # a job id is an S3 prefix and an EC2 tag: nothing else is one
        '{"job_id": "../escape"}\n'
        '{"job_id": "has space"}\n'
        '{"job_id": ""}\n'
        '{"job_id": 5}\n'
        # a record that is not a job record
        '{"bucket": "fake-batch-bucket"}\n'
        # a first line with values of the wrong shape: never reported
        '{"job_id": "klt-sim-a", "unit_count": -1, "runner_klt_version": 7,'
        ' "runner_compatibility": "fine", "client_klt_version": true}\n'
        '{"job_id": "klt-sim-b", "unit_count": 3}\n'
        # the same job again, later, with what a collection observed
        '{"job_id": "klt-sim-a", "unit_count": true, "runner_klt_version": "0.9.0",'
        ' "runner_compatibility": "mismatch", "client_klt_version": "0.9.1"}\n'
        # an observation with nothing new does not erase what is there
        '{"job_id": "klt-sim-a", "runner_klt_version": null}\n'
        # a version carrying a newline is not a version
        '{"job_id": "klt-sim-b", "runner_klt_version": "0.9.0\\nrm -rf /"}\n'
        # extra fields are ignored, and no path or bucket survives
        '{"job_id": "klt-sim-c", "unit_count": 1, "bucket": "acct-bucket",'
        ' "receipt": "/scratch/batch-receipt.json"}\n',
        encoding="utf-8",
    )

    assert ledger.read(str(tmp_path)) == [
        {
            "job_id": "klt-sim-a",
            "unit_count": None,
            "runner_klt_version": "0.9.0",
            "runner_compatibility": "mismatch",
            "client_klt_version": "0.9.1",
        },
        {
            "job_id": "klt-sim-b",
            "unit_count": 3,
            "runner_klt_version": None,
            "runner_compatibility": None,
            "client_klt_version": None,
        },
        {
            "job_id": "klt-sim-c",
            "unit_count": 1,
            "runner_klt_version": None,
            "runner_compatibility": None,
            "client_klt_version": None,
        },
    ]


def test_the_reader_bounds_what_a_command_could_write(tmp_path):
    many = "".join(
        f'{{"job_id": "klt-sim-{n:06d}", "unit_count": {n}}}\n'
        for n in range(ledger.MAX_ENTRIES * 2)
    )
    (tmp_path / ledger.LEDGER_FILENAME).write_text(many, encoding="utf-8")

    jobs = ledger.read(str(tmp_path))

    assert len(jobs) == ledger.MAX_ENTRIES
    assert jobs[0]["job_id"] == "klt-sim-000000"
    assert jobs[-1]["job_id"] == f"klt-sim-{ledger.MAX_ENTRIES - 1:06d}"


def test_an_unreadable_ledger_raises_for_the_reader_to_warn(tmp_path):
    # A directory where the file should be: open() fails on every platform.
    (tmp_path / ledger.LEDGER_FILENAME).mkdir()

    with pytest.raises(OSError):
        ledger.read(str(tmp_path))


def test_bytes_that_are_not_utf8_are_skipped_not_fatal(tmp_path):
    (tmp_path / ledger.LEDGER_FILENAME).write_bytes(
        b'\xff\xfe not text\n{"job_id": "klt-sim-1", "unit_count": 1}\n'
    )

    assert ledger.read(str(tmp_path)) == [
        {
            "job_id": "klt-sim-1",
            "unit_count": 1,
            "runner_klt_version": None,
            "runner_compatibility": None,
            "client_klt_version": None,
        }
    ]
