"""``klt characterize --resume`` (issue #5350): collected legs are reloaded,
unsharded batch legs re-attach to the job their receipt names, changed inputs
resubmit."""

from __future__ import annotations

import json

import pytest

from klayout_tools import characterize_leg, sim, sim_batch, sim_batch_receipt
from klayout_tools.cli.parser import create_parser

REQUEST = {"netlist": "tb.spice", "corners": {"process": ["tt"]}}
PASS_REPORT = {"corners": [{"corner_id": "c0", "status": "pass", "diagnostics": []}]}


def _leg(tmp_path, calls, monkeypatch, **overrides):
    def fake_run_sim(path, **kwargs):
        calls.append(kwargs)
        return PASS_REPORT

    monkeypatch.setattr(sim, "run_sim", fake_run_sim)
    kwargs = dict(
        testbench_path=str(tmp_path / "leg" / "testbench.spice"),
        testbench_text="* tb\n",
        sim_request=REQUEST,
        sim_request_path=str(tmp_path / "leg" / "sim-request.json"),
        sim_report_path=str(tmp_path / "leg" / "sim-report.json"),
        sim_dir=str(tmp_path / "leg" / "sim"),
        backend="batch",
        resume=True,
    )
    kwargs.update(overrides)
    return characterize_leg.run_sim_leg(**kwargs)


def test_resume_skips_a_collected_leg(tmp_path, monkeypatch):
    calls: list = []
    _leg(tmp_path, calls, monkeypatch, resume=False)
    assert calls[-1]["resume"] is None
    assert _leg(tmp_path, calls, monkeypatch) == PASS_REPORT
    assert len(calls) == 1  # reloaded, not re-simulated


def test_resume_reruns_with_resume_when_report_missing(tmp_path, monkeypatch):
    calls: list = []
    _leg(tmp_path, calls, monkeypatch, resume=False)
    (tmp_path / "leg" / "sim-report.json").unlink()
    _leg(tmp_path, calls, monkeypatch)
    assert len(calls) == 2 and calls[-1]["resume"] is True


def test_changed_inputs_never_reuse_a_stale_report(tmp_path, monkeypatch):
    calls: list = []
    _leg(tmp_path, calls, monkeypatch, resume=False)
    _leg(tmp_path, calls, monkeypatch, testbench_text="* changed\n")
    assert len(calls) == 2


def test_non_utf8_cached_input_degrades_to_a_cache_miss(tmp_path, monkeypatch):
    """A cached file with invalid UTF-8 bytes must not raise out of the
    cache check (issue #5755): it degrades to a cache miss, like any other
    unreadable input, and the leg re-simulates."""
    calls: list = []
    _leg(tmp_path, calls, monkeypatch, resume=False)
    (tmp_path / "leg" / "testbench.spice").write_bytes(b"\xff\xfe not utf-8\n")
    _leg(tmp_path, calls, monkeypatch)
    assert len(calls) == 2


def test_unrun_corner_report_is_not_reused(tmp_path, monkeypatch):
    calls: list = []
    _leg(tmp_path, calls, monkeypatch, resume=False)
    path = tmp_path / "leg" / "sim-report.json"
    path.write_text(
        json.dumps(
            {
                "corners": [
                    {
                        "status": "error",
                        "diagnostics": [{"code": "lost_shard"}],
                    }
                ]
            }
        )
    )
    _leg(tmp_path, calls, monkeypatch)
    assert len(calls) == 2


def _receipt(tmp_path, **fields):
    receipt = {
        "job_id": "job-7",
        "request_sha256": sim_batch_receipt.receipt_request_sha256(REQUEST),
        "unit_count": 1,
    }
    receipt.update(fields)
    (tmp_path / sim_batch.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))


def _resumable(tmp_path, unit_count=1, *, resume=True, **criteria):
    """What dispatch gets for a ``--resume`` of ``REQUEST`` against the receipt
    in ``tmp_path``: ``None`` when it selects no job, else ``(job_id,
    reuse_blocker)``. A job that must not be reused still comes back, with its
    blocker set, so the two outcomes never read alike (issue #12307)."""
    job = sim_batch_receipt.resumable_job(
        str(tmp_path), REQUEST, unit_count, resume, **criteria
    )
    return None if job is None else (job.job_id, job.reuse_blocker)


def test_resumable_job_matches_receipt(tmp_path):
    _receipt(tmp_path)
    assert _resumable(tmp_path) == ("job-7", None)


@pytest.mark.parametrize(
    "fields",
    [{"request_sha256": "0" * 64}, {"unit_count": 3}, {"unit_count": None}],
)
def test_no_resumable_job_for_mismatch(tmp_path, fields):
    _receipt(tmp_path, **fields)
    assert _resumable(tmp_path) is None


def test_no_resumable_job_without_receipt(tmp_path):
    assert _resumable(tmp_path) is None


def test_no_resumable_job_when_not_resuming(tmp_path):
    _receipt(tmp_path)
    assert _resumable(tmp_path, resume=False) is None


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]", '"job-7"'])
def test_no_resumable_job_for_unreadable_receipt(tmp_path, raw):
    (tmp_path / sim_batch.BATCH_RECEIPT_FILENAME).write_text(raw)
    assert _resumable(tmp_path) is None


@pytest.mark.parametrize("job_id", [None, 7, ""])
def test_no_resumable_job_for_bad_job_id(tmp_path, job_id):
    _receipt(tmp_path, job_id=job_id)
    assert _resumable(tmp_path) is None


def test_no_resumable_job_for_missing_job_id(tmp_path):
    receipt = {
        "request_sha256": sim_batch_receipt.receipt_request_sha256(REQUEST),
        "unit_count": 1,
    }
    (tmp_path / sim_batch.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    assert _resumable(tmp_path) is None


def test_cli_accepts_resume():
    args = create_parser().parse_args(["characterize", "req.json", "--resume"])
    assert args.resume is True
    assert create_parser().parse_args(["characterize", "req.json"]).resume is None


def _config():
    return sim_batch.BatchConfig(
        provision_script="batch-fleet-provision.sh",
        bucket="fake-batch-jobs-000000000000",
        jobs_prefix="jobs",
        profile="fake",
        region=None,
        poll_interval_s=0.0,
        poll_timeout_s=1.0,
    )


def _run_batch_with(tmp_path, monkeypatch, checkpoint):
    seen: dict = {}

    def fake_job(**kwargs):
        seen.update(kwargs)
        return [], None, None

    monkeypatch.setattr(sim_batch, "_run_batch_job", fake_job)
    monkeypatch.setattr(sim_batch, "new_job_id", lambda: "fresh-job")
    # A real `BatchConfig`, not a bare sentinel: the resumed re-attach copies
    # it with a shortened `interrupted_grace_s` (issues #5371, #5459).
    monkeypatch.setattr(sim_batch, "resolve_batch_config", lambda *a, **k: _config())
    from klayout_tools import sim_batch_plan

    monkeypatch.setattr(sim_batch_plan, "plan_batch_job", lambda *a, **k: ({}, 1))
    monkeypatch.setattr(sim_batch, "_feature_diagnostic_field", lambda c: {})
    netlist = tmp_path / "tb.spice"
    netlist.write_text("* library-free characterization leg\n.end\n")
    sim_batch._run_batch(
        corner_points=[object()],
        netlist_path=str(netlist),
        models_lib=None,
        analysis={},
        measurements_spec=[],
        timeout_s=10,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path),
        max_workers=1,
        request=REQUEST,
        checkpoint=checkpoint,
    )
    return seen


def test_batch_resume_reattaches_to_receipt_job(tmp_path, monkeypatch):
    _receipt(tmp_path)
    seen = _run_batch_with(tmp_path, monkeypatch, checkpoint=object())
    assert seen["job_id"] == "job-7" and seen["attach"] is True


def test_batch_without_resume_submits_fresh(tmp_path, monkeypatch):
    _receipt(tmp_path)
    seen = _run_batch_with(tmp_path, monkeypatch, checkpoint=None)
    assert seen["job_id"] == "fresh-job" and seen["attach"] is False


def test_equal_size_resume_slices_require_the_same_ordered_draws(tmp_path):
    from types import SimpleNamespace

    def units(start):
        return [SimpleNamespace(corner_id=f"mc{i}") for i in range(start, start + 10)]

    tail = units(20)
    receipt = sim_batch_receipt.new_receipt(_config(), "tail-job", REQUEST, tail)
    receipt_path = tmp_path / sim_batch.BATCH_RECEIPT_FILENAME
    receipt_path.write_text(json.dumps(receipt))

    def resume(points, *, partial=True):
        return _resumable(
            tmp_path,
            len(points),
            units_sha256=sim_batch_receipt.units_digest(points),
            require_units_digest=partial,
        )

    assert resume(tail) == ("tail-job", None)
    assert resume(units(0)) is None
    assert resume(list(reversed(tail))) is None
    del receipt["units_sha256"]
    receipt_path.write_text(json.dumps(receipt))
    assert resume(tail) is None
    assert resume(tail, partial=False) == ("tail-job", None)
    assert "units_sha256" not in sim_batch_receipt.new_receipt(
        _config(), "stub", REQUEST, [object()]
    )
