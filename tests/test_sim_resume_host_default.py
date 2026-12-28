"""A resumed run's backend under a host default (issues #8915, #8949).

`$KLT_SIM_BACKEND=batch` is a preference: `--resume` steps it back to
`local` when the output directory holds a checkpoint, because a checkpoint
is recovered where it was written. But a shard map, submit receipt or
completion record says the interrupted run was a batch run, so the resume
keeps `batch`, and the batch readers decide whether that state belongs to
this request. With neither artifact, a first `--resume` sends an eligible
multi-unit grid to the fleet and runs a single corner locally, like the
same request without the flag. This module covers the decision helpers and
the first dispatch. End-to-end harvest, receipt and record cases live in
test_sim_batch_resume_harvest_run.py, test_sim_batch_receipt_closure.py and
test_sim_batch_complete_resume.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim, sim_batch_complete
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from test_sim_batch import _launches, _write_body, _write_request
from test_sim_batch_receipt_closure import _divider, _submitted_job
from test_sim_batch_resume_harvest_run import (
    _LOG,
    _harvest_run_fixture,
    _must_not_dispatch,
)
from test_sim_resume_include_closure import _interrupt_after_first_record, _Interrupted
from test_sim_resume_pdk_root_include import _pdk_request
from test_sim_subckt_override import _request as _override_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_HOST_DEFAULT_BATCH = {
    "resolved": "batch",
    "source": "env",
    "requested": "batch",
}


@pytest.mark.parametrize(
    ("resume", "backend", "files", "expected"),
    [
        (True, "batch", [sb.BATCH_SHARDS_FILENAME], True),
        (True, "batch", [sb.BATCH_RECEIPT_FILENAME], True),
        (True, "batch", [sim_batch_complete.COMPLETE_FILENAME], True),
        (True, "batch", ["checkpoint.json"], False),
        (False, "batch", [sb.BATCH_SHARDS_FILENAME], False),
        (True, "local", [sb.BATCH_SHARDS_FILENAME], False),
        (True, "batch", [], False),
    ],
)
def test_continues_batch_run_needs_resume_batch_and_retained_state(
    tmp_path, resume, backend, files, expected
):
    """A resume continues a batch run only when the output directory holds
    one of the three artifacts a batch run writes."""
    artifacts = tmp_path / "out"
    artifacts.mkdir()
    for name in files:
        (artifacts / name).write_text("{}")
    decide = sim_batch_complete.continues_batch_run

    assert decide(str(artifacts), resume, backend) is expected
    assert decide(str(tmp_path / "missing"), resume, backend) is False
    assert decide(None, resume, backend) is False


def test_yield_sites_apply_the_host_default_for_the_grid_and_recovery_state(tmp_path):
    """Both of ``sim``'s yield sites. At the resume site an env-sourced
    ``batch`` steps back to ``local`` for a checkpoint, which is recovered
    where it was written; retained batch state keeps ``batch`` and outranks
    a checkpoint beside it. A directory with nothing to resume (issue #8949)
    -- empty, not yet created, or holding an unrelated file -- passes the
    preference through for a multi-unit dispatch. A fresh one-unit resume
    selects local before fingerprinting. Both sites honor an explicit choice."""
    checkpoint = tmp_path / "checkpoint"
    checkpoint.mkdir()
    (checkpoint / "checkpoint.json").write_text("{}")
    retained = tmp_path / "retained"
    retained.mkdir()
    (retained / sb.BATCH_SHARDS_FILENAME).write_text("{}")
    both = tmp_path / "both"
    both.mkdir()
    (both / sb.BATCH_SHARDS_FILENAME).write_text("{}")
    (both / "checkpoint.json").write_text("{}")
    empty = tmp_path / "empty"
    empty.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / "notes.txt").write_text("not a recovery artifact\n")
    resume_yield = sim_batch_complete.resume_yield
    single_unit_yield = sim_batch_complete.single_unit_yield

    assert resume_yield("batch", True, True, str(checkpoint), 2) == "local"
    assert resume_yield("batch", True, True, str(retained), 1) == "batch"
    assert resume_yield("batch", True, True, str(both), 1) == "batch"
    assert resume_yield("batch", True, True, str(empty), 1) == "local"
    assert resume_yield("batch", True, True, str(empty), 2) == "batch"
    assert resume_yield("batch", True, True, str(tmp_path / "missing"), 2) == "batch"
    assert resume_yield("batch", True, True, str(unrelated), 2) == "batch"
    assert resume_yield("batch", True, False, str(checkpoint), 2) == "batch"
    assert resume_yield("remote", True, True, str(empty), 2) == "local"
    assert single_unit_yield("batch", True, [1], str(empty), True) == "local"
    assert single_unit_yield("batch", True, [1], str(retained), True) == "batch"
    assert single_unit_yield("batch", True, [], str(retained), True) == "batch"
    assert single_unit_yield("batch", True, [1, 2], str(empty), False) == "batch"
    assert resume_yield("local", False, True, str(retained), 2) == "local"
    assert single_unit_yield("local", False, [1], str(retained), True) == "local"


@pytest.mark.parametrize(
    ("capacity_wait_s", "via", "stray"),
    [
        (None, "flag", False),
        (600, "flag", False),
        (None, "flag", True),
        (600, "request", False),
    ],
    ids=["plain", "capacity", "unrelated-file", "request-field"],
)
def test_first_resumable_run_dispatches_through_batch(
    tmp_path, monkeypatch, capsys, capacity_wait_s, via, stray
):
    """Issue #8949: a first run that passes ``--resume`` up front has nothing
    to resume, so it is a fresh dispatch. With only ``$KLT_SIM_BACKEND=batch``
    selecting the backend, all four units go to the fleet -- with or without
    ``--wait-for-capacity``, with an unrelated file in ``-o``, and whether
    resume is the argument the CLI's ``--resume`` passes down or the
    request's own ``options.resume`` -- submitting the same units with the
    same provenance as the same request run without resume. Resume stays
    live: the finished run is recorded in ``-o``, so the next ``--resume``
    re-reports it and submits nothing."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=False, host_default=True
    )
    artifacts.mkdir()
    if stray:
        (artifacts / "notes.txt").write_text("not a recovery artifact\n")
    plain = run(outdir=tmp_path / "plain", capacity_wait_s=capacity_wait_s)
    plain_submitted = sorted(map(tuple, submitted))
    assert len(plain_submitted) == 2  # hosts=2: two 2-unit shards
    if via == "request":
        request_path = tmp_path / "request.json"
        request = json.loads(request_path.read_text())
        request.setdefault("options", {})["resume"] = True
        request_path.write_text(json.dumps(request))
    submitted.clear()
    launches = len(_launches(runner))

    first = run(resume=True if via == "flag" else None, capacity_wait_s=capacity_wait_s)

    assert first["environment"]["backend"] == plain["environment"]["backend"]
    assert first["environment"]["backend"] == _HOST_DEFAULT_BATCH
    assert sorted(map(tuple, submitted)) == plain_submitted
    assert len(_launches(runner)) == launches + 2
    assert all(c["status"] == "pass" for c in first["corners"])
    assert [c["corner_id"] for c in first["corners"]] == [
        c["corner_id"] for c in plain["corners"]
    ]
    record = json.loads((artifacts / sim_batch_complete.COMPLETE_FILENAME).read_text())
    assert sorted(c["corner_id"] for c in record["corners"]) == sorted(
        c["corner_id"] for c in first["corners"]
    )
    submitted.clear()

    again = run(resume=True, capacity_wait_s=capacity_wait_s)

    assert submitted == []
    assert again["environment"]["backend"] == _HOST_DEFAULT_BATCH
    assert all(c["status"] == "pass" for c in again["corners"])
    assert [c["corner_id"] for c in again["corners"]] == [
        c["corner_id"] for c in first["corners"]
    ]
    assert "reused all 4 unit(s) of a completed run" in capsys.readouterr().err


def test_cli_first_resumable_run_submits_through_batch(tmp_path, monkeypatch, capsys):
    """Issue #8949's reported command, end to end through the CLI:
    ``klt sim request.json --resume --wait-for-capacity 600 -o <empty dir>``
    under ``KLT_SIM_BACKEND=batch`` exited 1 with ``--wait-for-capacity
    requires backend 'batch' (got 'local')``. It now submits every unit to
    the fleet and exits as the same command without ``--resume``."""
    _, _, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=False, host_default=True
    )
    artifacts.mkdir()

    def cli(outdir, *extra):
        return main(
            [
                "sim",
                str(tmp_path / "request.json"),
                "--wait-for-capacity",
                "600",
                "-o",
                str(outdir),
                "--hosts",
                "2",
                "--format",
                "json",
                *extra,
            ]
        )

    plain_code = cli(tmp_path / "plain")

    plain = json.loads(capsys.readouterr().out)
    plain_submitted = sorted(map(tuple, submitted))
    submitted.clear()

    code = cli(artifacts, "--resume")

    captured = capsys.readouterr()
    assert code == plain_code != 1, captured.err
    first = json.loads(captured.out)
    assert "error" not in first
    assert first["environment"]["backend"] == plain["environment"]["backend"]
    assert first["environment"]["backend"] == _HOST_DEFAULT_BATCH
    assert sorted(map(tuple, submitted)) == plain_submitted
    assert sorted(unit for shard in submitted for unit in shard) == sorted(
        c["corner_id"] for c in first["corners"]
    )
    assert (artifacts / sim_batch_complete.COMPLETE_FILENAME).is_file()


def test_interrupted_first_resumable_run_continues_through_batch(tmp_path, monkeypatch):
    """Why pass ``--resume`` up front: the first run can be interrupted and
    continued from the same output directory (issue #8949). The interrupted
    run leaves its shard map *and* the checkpoint of the units it collected;
    the map outranks the checkpoint, so the next ``--resume`` stays on
    ``batch``, reuses the two checkpointed units and submits only the two
    that never ran."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True, host_default=True
    )
    first = run(resume=True)
    lost_ids = sorted(c["corner_id"] for c in first["corners"] if c["status"] != "pass")
    assert len(lost_ids) == 2 and any(c["status"] == "error" for c in first["corners"])
    assert first["environment"]["backend"] == _HOST_DEFAULT_BATCH
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    assert (artifacts / "checkpoint.json").exists()
    submitted.clear()
    launches = len(_launches(runner))

    second = run(resume=True)

    assert second["environment"]["backend"] == _HOST_DEFAULT_BATCH
    assert sorted(map(tuple, submitted)) == [(unit,) for unit in lost_ids]
    assert len(_launches(runner)) == launches + 2
    assert [c["corner_id"] for c in second["corners"]] == [
        c["corner_id"] for c in first["corners"]
    ]
    assert all(c["status"] == "pass" for c in second["corners"])
    assert second["environment"]["resume"]["resumed_corners"] == 2
    # The finished sweep leaves the record for `--resume`, nothing stale.
    assert (artifacts / sim_batch_complete.COMPLETE_FILENAME).exists()
    assert not (artifacts / "checkpoint.json").exists()


@pytest.mark.parametrize("resume", [True, False], ids=["resume", "fresh"])
def test_fresh_single_unit_probe_stays_local_with_or_without_resume(
    tmp_path, monkeypatch, resume
):
    """The single-unit fallback survives issue #8949: one unit does not
    repay a Spot boot and no retained batch state says otherwise, so a
    one-corner request stays on this host under the ``batch`` host default
    whether or not it passes ``--resume``."""
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    monkeypatch.setitem(sim._BACKENDS, "batch", _must_not_dispatch("batch"))
    _write_body(tmp_path)
    path = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "corners": {"temperature_c": [27]},
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [{"name": "v", "spice": ".meas tran v FIND v(out) AT=1u"}],
            "options": {"resume": resume},
        },
    )
    _stub_subprocess_run(monkeypatch, log_text=_LOG)
    artifacts = tmp_path / "artifacts"

    report = sim.run_sim(str(path), artifacts_dir=str(artifacts))

    assert report["environment"]["backend"] == {
        "resolved": "local",
        "source": "env",
        "requested": "batch",
    }
    assert [c["status"] for c in report["corners"]] == ["pass"]
    assert not (artifacts / "checkpoint.json").exists()  # nothing left to resume


def test_interrupted_single_unit_probe_reuses_its_local_checkpoint(
    tmp_path, monkeypatch, stub_sim_build
):
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    path = _pdk_request(tmp_path, monkeypatch)
    request = json.loads(path.read_text())
    del request["backend"]
    request["corners"]["supply_v"]["vdd"] = [1.0]
    path.write_text(json.dumps(request))
    _stub_subprocess_run(
        monkeypatch, log_text="  Measurements for Transient Analysis\n\nvout = 0.5\n"
    )
    artifacts = tmp_path / "artifacts"

    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(path), artifacts_dir=str(artifacts), resume=True)
    checkpoint = json.loads((artifacts / "checkpoint.json").read_text())
    assert len(checkpoint["completed"]) == 1

    report = sim.run_sim(str(path), artifacts_dir=str(artifacts), resume=True)

    assert report["environment"]["backend"] == {
        "resolved": "local",
        "source": "env",
        "requested": "batch",
    }
    assert report["environment"]["resume"]["resumed_corners"] == 1
    assert [c["status"] for c in report["corners"]] == ["pass"]


def test_env_selected_resume_refuses_a_map_written_for_another_request(
    tmp_path, monkeypatch
):
    """The retained map keeps the resume on ``batch``; whether it belongs to
    this request is still the harvest's decision, so an edited request is
    refused before any launch -- not re-run on the submitting host."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True, host_default=True
    )
    run()
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    request_path = tmp_path / "request.json"
    request = json.loads(request_path.read_text())
    request["analysis"]["args"] = "1n 2u"
    request_path.write_text(json.dumps(request))
    submitted.clear()
    launches = len(_launches(runner))

    with pytest.raises(SimError) as error:
        run(resume=True)

    assert error.value.code == "resume_fingerprint_mismatch"
    assert submitted == [] and len(_launches(runner)) == launches


def test_env_selected_resume_keeps_subckt_override_local_with_a_batch_receipt(
    tmp_path, monkeypatch
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch, host_default=True)
    _submitted_job(runner, path, artifacts)
    assert (Path(artifacts) / sb.BATCH_RECEIPT_FILENAME).is_file()
    _stub_subprocess_run(monkeypatch)
    request = _override_request(tmp_path, batch=json.loads(path.read_text())["batch"])

    report = sim.run_sim(request, resume=True, artifacts_dir=artifacts)

    assert report["environment"]["backend"] == {
        "resolved": "local",
        "source": "env",
        "requested": "batch",
    }
    assert report["environment"]["netlist_overrides"]["subckt"][0]["name"] == "big"
    assert [corner["status"] for corner in report["corners"]] == ["pass"]
    assert runner.calls == []


def test_env_selected_resume_refuses_multi_corner_subckt_override_before_harvest(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    request = _override_request(tmp_path, corners={"temperature_c": [10, 20]})
    (tmp_path / sb.BATCH_SHARDS_FILENAME).write_text("{}")

    with pytest.raises(SimError, match="this request has 2 corners"):
        sim.run_sim(request, resume=True, artifacts_dir=str(tmp_path))


def test_explicit_local_flag_resumes_on_host_despite_a_retained_map(
    tmp_path, monkeypatch
):
    """``--backend local`` keeps its precedence over the host default and
    the retained map alike: the interrupted grid is re-run on this host."""
    real_local = sim._BACKENDS["local"]
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True, host_default=True
    )
    run()
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    monkeypatch.setitem(sim._BACKENDS, "local", real_local)
    _stub_subprocess_run(monkeypatch)
    submitted.clear()
    launches = len(_launches(runner))

    report = run(resume=True, backend="local")

    assert report["environment"]["backend"] == {
        "resolved": "local",
        "source": "flag",
        "requested": "local",
    }
    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert submitted == [] and len(_launches(runner)) == launches
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
