"""Every ``backend: batch`` entry path plans through ``plan_batch_job`` and so
assesses instance memory (issue #8457): the blocking run, ``--dry-run``,
``--submit-only``, the ``--batch-set`` preflight and the deck list.

Same fake fleet as ``test_sim_batch.py`` / ``test_sim_decks.py``: nothing
reaches the real ``aws`` CLI, 2am's provision script or the network, and
nothing is uploaded or launched.
"""

from __future__ import annotations

import pytest

from helpers import batch_memory_fakes as fakes
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_memory as memory
from klayout_tools.sim_batch_plan import preflight_batch_request
from test_sim_batch import (
    _batch_request,
    _corner_points,
    _error_envelope,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

_fleet, _read_kinds, _s3_calls = fakes.fleet, fakes.read_kinds, fakes.s3_calls
OBSERVED_AT = fakes.OBSERVED_AT


@pytest.fixture(autouse=True)
def _fresh_read_cache():
    memory._ADMISSION_CACHE.clear()
    yield
    memory._ADMISSION_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_ambient_batch_env(monkeypatch):
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    monkeypatch.delenv(sb.BUCKET_ENV, raising=False)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)


def _memory_request(tmp_path, **options) -> dict:
    _write_body(tmp_path)
    return _batch_request(tmp_path, options=options)


def _written(tmp_path, **options) -> str:
    return str(_write_request(tmp_path, _memory_request(tmp_path, **options)))


def _submitting_runner() -> _FakeRunner:
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    return runner


def test_run_sim_reports_the_field_in_environment_remote(tmp_path, monkeypatch):
    runner = _submitting_runner()
    _fleet(runner)
    _install_fake_batch_transport(monkeypatch, runner=runner)

    report = sim.run_sim(_written(tmp_path, mem_per_worker_mb=5120, max_workers=8))

    assessed = report["environment"]["remote"]["job_ceiling"]["instance_memory"]
    assert assessed["assessed"] is True
    assert assessed["fits"] == "some"
    assert assessed["pool_basis"] == "options.max_workers"
    assert len(runner.argvs_matching("launch", "--apply")) == 1
    # The two reads precede the first upload.
    assert _read_kinds(runner) == ["admission", "ec2"]
    assert runner.calls.index([a for a in runner.calls if "admission" in a][0]) < min(
        i for i, argv in enumerate(runner.calls) if "s3" in argv
    )


def test_warning_is_printed_before_the_first_s3_write(tmp_path, monkeypatch, capsys):
    seen: list[str] = []
    runner = _submitting_runner()
    _fleet(runner)

    def _record(argv, timeout_s):
        if "s3" in argv and not seen:
            seen.append(capsys.readouterr().err)
        return runner(argv, timeout_s)

    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sb, "_run_subprocess", _record)

    sim.run_sim(_written(tmp_path, mem_per_worker_mb=70000))

    assert "klt sim: warning: batch memory demand 70000 MiB" in seen[0]


def test_cli_error_envelope_carries_the_code(tmp_path, monkeypatch, capsys):
    from klayout_tools.cli import main

    # A submitting fake: should the refusal ever regress, the run completes
    # at once and the exit-code assertion fails instead of polling.
    runner = _submitting_runner()
    _fleet(runner)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    request = _memory_request(tmp_path, mem_per_worker_mb=70000)
    request["batch"]["job_ceiling_check"] = "enforce"

    path = str(_write_request(tmp_path, request))
    assert main(["sim", path, "--format", "json"]) == 1

    envelope = _error_envelope(capsys.readouterr().err)
    assert envelope["error"]["code"] == "batch_instance_memory_exceeded"
    assert "largest c7i.8xlarge at 65536 MiB" in envelope["error"]["message"]
    assert _s3_calls(runner) == []
    assert len(runner.calls) == 2


def test_dry_run_reports_the_field_and_mirrors_the_warning(
    tmp_path, monkeypatch, capsys
):
    runner = _FakeRunner()
    _fleet(runner)
    _install_fake_batch_transport(monkeypatch, runner=runner)

    report = sim.run_sim(_written(tmp_path, mem_per_worker_mb=70000), dry_run=True)

    assert report["status"] == "valid"
    assessed = report["job_ceiling"]["instance_memory"]
    assert assessed["assessed"] is True
    assert assessed["fits"] == "none"
    assert assessed["observed_at"] == OBSERVED_AT
    assert _s3_calls(runner) == []
    assert len(runner.calls) == 2
    assert "klt sim: warning: batch memory demand 70000 MiB" in capsys.readouterr().err


def test_dry_run_without_the_option_reads_nothing(tmp_path, monkeypatch, capsys):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)

    report = sim.run_sim(_written(tmp_path), dry_run=True)

    assert "instance_memory" not in report["job_ceiling"]
    assert _read_kinds(runner) == []
    assert "instance-memory" not in capsys.readouterr().err


def test_submit_only_assesses_through_the_injected_runner(tmp_path, monkeypatch):
    """``submit_only(runner=...)`` must carry the injected runner into the
    plan too, or the assessment would reach the real ``aws`` CLI."""
    from klayout_tools.sim_batch_async import submit_only

    module_runner = _FakeRunner()  # the image-pointer read's channel
    injected = _submitting_runner()
    _fleet(injected)
    monkeypatch.setattr(sb, "_run_subprocess", module_runner)
    monkeypatch.setattr(sb.time, "sleep", injected.sleep)

    submit_only(
        request=_memory_request(tmp_path, mem_per_worker_mb=70000),
        corner_points=_corner_points(1),
        netlist_path=str(tmp_path / "body.spice"),
        timeout_s=60.0,
        keep_artifacts=False,
        want_waveforms=False,
        runner=injected,
    )

    assert _read_kinds(injected)[:2] == ["admission", "ec2"]
    assert _read_kinds(module_runner) == []


def test_preflight_batch_request_carries_the_field(tmp_path, monkeypatch):
    runner = _FakeRunner()
    _fleet(runner)
    monkeypatch.setattr(sb, "_run_subprocess", runner)

    ceiling = preflight_batch_request(
        _written(tmp_path, mem_per_worker_mb=5120, max_workers=8)
    )

    assert ceiling["instance_memory"]["fits"] == "some"
    assert _read_kinds(runner) == ["admission", "ec2"]


def test_batch_set_preflight_does_not_print_a_second_warning(
    tmp_path, monkeypatch, capsys
):
    """Under ``--format json`` every warning is deferred past the preflight's
    stderr capture, so the preflight's copy must never be raised at all."""
    from klayout_tools.cli import main

    runner = _submitting_runner()
    _fleet(runner)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    path = _written(tmp_path, mem_per_worker_mb=5120, max_workers=8)

    code = main(["sim", "--batch-set", path, "--format", "json"])

    # The fake report grades nothing, so the exit code says nothing here.
    assert code in (0, 3, 4)
    err = capsys.readouterr().err
    assert err.count("klt sim: warning: batch memory demand 40960 MiB") == 1
    # One read serves the preflight and the member's own plan.
    assert _read_kinds(runner) == ["admission", "ec2"]


def _deck_fleet(monkeypatch, reader):
    """The deck tests' fake fleet (``test_sim_decks``) with the assessment's
    two reads answered by ``reader`` and every other command by the fleet's
    own ``job.json`` reader."""
    from helpers.subprocess_fakes import read_job_contract
    from test_sim_decks import TestBatchAsync, _FakeFleet

    fleet = _FakeFleet({"state": "done", "exit_code": "0"})

    def _run(argv, timeout_s):
        if "admission" in argv or "describe-instance-types" in argv:
            return reader(argv, timeout_s)
        return read_job_contract(argv, fleet.specs)

    TestBatchAsync.install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "_run_subprocess", _run)
    return fleet


def _deck_request(tmp_path, **options) -> dict:
    from test_sim_decks import batch_deck_request

    request = batch_deck_request(tmp_path)
    request["options"] = {**(request.get("options") or {}), **options}
    return request


def _run_deck(tmp_path, request):
    from test_sim_decks import TestBatchAsync

    return TestBatchAsync.run(
        tmp_path, request, submit_only=True, artifacts_dir=str(tmp_path / "out")
    )


def test_deck_list_submit_is_assessed_and_reports_the_field(
    tmp_path, monkeypatch, capsys
):
    reader = _FakeRunner()
    _fleet(reader)
    fleet = _deck_fleet(monkeypatch, reader)

    result = _run_deck(
        tmp_path, _deck_request(tmp_path, mem_per_worker_mb=5120, max_workers=8)
    )

    assessed = result["job_ceiling"]["instance_memory"]
    assert assessed["fits"] == "some"
    assert assessed["pool_basis"] == "options.max_workers"
    assert len(fleet.specs) == 1
    assert "klt sim: warning: batch memory demand 40960 MiB" in capsys.readouterr().err
    assert _read_kinds(reader) == ["admission", "ec2"]


def test_deck_list_under_enforce_is_refused_before_any_s3_write(tmp_path, monkeypatch):
    reader = _FakeRunner()
    _fleet(reader)
    fleet = _deck_fleet(monkeypatch, reader)
    request = _deck_request(tmp_path, mem_per_worker_mb=70000)
    request["batch"]["job_ceiling_check"] = "enforce"

    with pytest.raises(sim.SimError) as err:
        _run_deck(tmp_path, request)

    assert err.value.code == memory.BATCH_INSTANCE_MEMORY_CODE
    assert fleet.specs == {}  # nothing staged, uploaded or launched
    assert not (tmp_path / "out").exists()
