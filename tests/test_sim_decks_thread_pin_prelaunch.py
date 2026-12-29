"""Issue #11748: what is known about a batch deck list's implicit thread pin
before launch, from the published runner image, and what the submitting client
keeps afterwards. The harness is ``test_sim_decks_thread_pin_forward``'s. No
test here touches AWS, SSH or S3.
"""

from __future__ import annotations

import os

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_thread_pin as pin
from klayout_tools.sim import SimError
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    run_local,
    write_request,
)
from test_sim_decks_batch_feature_gate import BATCH_DRY_RUN_KEYS, _no_fleet
from test_sim_decks_thread_pin_forward import (
    CLIENT,
    DEV,
    NEW,
    OLD,
    PIN,
    READS_ONLY,
    _publish,
    _run_job,
    _staged,
    _warn,
)


def _submit(tmp_path, monkeypatch, request):
    fleet = install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )
    return run_local(tmp_path, request, outdir="out"), fleet


def _dry_run(tmp_path, request):
    path = str(write_request(tmp_path, request))
    return sim.run_sim(path, backend="batch", dry_run=True)


class TestPrelaunch:
    """The published image is known before any upload or launch."""

    def test_a_forwardable_list_is_silent(self, tmp_path, monkeypatch, capfd):
        _publish(monkeypatch, OLD)
        report, fleet = _submit(tmp_path, monkeypatch, batch_deck_request(tmp_path))
        assert report["status"] == "pass"
        assert "diagnostics" not in report
        assert pin.MARKER_FILENAME in fleet.spec.cmd
        assert pin.FEATURE not in capfd.readouterr().err
        _no_fleet(monkeypatch)
        assert set(_dry_run(tmp_path, batch_deck_request(tmp_path))) == (
            BATCH_DRY_RUN_KEYS
        )

    @pytest.mark.parametrize("line", ["set numdgt=12", READS_ONLY])
    def test_enforce_refuses_submit_and_dry_run_alike(
        self, tmp_path, monkeypatch, line
    ):
        _publish(monkeypatch, OLD)
        calls = _no_fleet(monkeypatch)
        with pytest.raises(SimError) as dry:
            _dry_run(tmp_path, _staged(tmp_path, line))
        assert calls == []
        fleet = install_fake_batch(monkeypatch, _FakeFleet({"state": "done"}))
        with pytest.raises(SimError) as submit:
            run_local(tmp_path, _staged(tmp_path, line))
        assert fleet.spec is None
        for raised in (dry, submit):
            assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
            assert "'set num_threads=1', or remove those files" in str(raised.value)

    def test_warn_submits_and_says_so(self, tmp_path, monkeypatch, capfd):
        _publish(monkeypatch, OLD)
        request = _warn(_staged(tmp_path, "set numdgt=12"))
        report, fleet = _submit(tmp_path, monkeypatch, request)
        assert fleet.spec is not None
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["source"] == "manifest"
        assert diagnostic["features"] == [pin.FEATURE]
        assert pin.FEATURE in capfd.readouterr().err
        _no_fleet(monkeypatch)
        (planned,) = _dry_run(tmp_path, request)["diagnostics"]
        assert planned == diagnostic

    @pytest.mark.parametrize("published", [(NEW,), (OLD, NEW), (None,), (DEV,)])
    def test_no_refusal_unless_every_image_predates_the_pin(
        self, tmp_path, monkeypatch, published
    ):
        _publish(monkeypatch, *published)
        report, _ = _submit(tmp_path, monkeypatch, _staged(tmp_path, "x"))
        assert report["status"] == "pass"
        assert "diagnostics" not in report
        _no_fleet(monkeypatch)
        planned = _dry_run(tmp_path, _staged(tmp_path, "x"))
        assert set(planned) == BATCH_DRY_RUN_KEYS

    @pytest.mark.parametrize(
        "change",
        [{"max_workers": 1}, {"ngspice_init": [PIN]}],
        ids=["one-worker", "declared-thread-count"],
    )
    def test_out_of_scope_requests_get_no_step(self, tmp_path, monkeypatch, change):
        _publish(monkeypatch, OLD)
        request = batch_deck_request(tmp_path)
        request["options"].update(change)
        report, fleet = _submit(tmp_path, monkeypatch, request)
        assert pin.MARKER_FILENAME not in fleet.spec.cmd
        assert "diagnostics" not in report

    def test_busy_single_worker_records_its_own_pin(self, tmp_path, monkeypatch):
        monkeypatch.setattr(os, "cpu_count", lambda: 4)
        monkeypatch.setattr(os, "getloadavg", lambda: (5.0, 0.0, 0.0))
        _publish(monkeypatch, CLIENT)
        request = batch_deck_request(tmp_path)
        request["options"]["max_workers"] = 1

        report, fleet = _submit(tmp_path, monkeypatch, request)

        assert report["status"] == "pass"
        assert report["environment"]["max_workers"] == 1
        assert pin.MARKER_FILENAME not in fleet.spec.cmd
        remote = report["environment"]["remote"]
        assert "deck_thread_pin" not in remote
        assert remote["worker_environment"]["threads_per_worker"] == 1
        assert remote["worker_environment"]["ngspice_init"]["source"] == "thread_pin"

    def test_resume_still_matches_the_units_a_pinned_job_ran(
        self, tmp_path, monkeypatch
    ):
        request = batch_deck_request(tmp_path)
        _, fleet = _run_job(tmp_path, monkeypatch, request, OLD)
        assert fleet.executed_request()["options"]["ngspice_init"] == [PIN]
        fleet.specs.clear()

        report = sim.run_sim(
            str(tmp_path / "request.json"),
            backend="batch",
            artifacts_dir=str(tmp_path / "out"),
            resume=True,
        )

        assert [unit["resumed"] for unit in report["units"]] == [True, True]
        assert fleet.specs == {}

    def test_a_known_old_runner_under_warn_reports_both_ends(
        self, tmp_path, monkeypatch
    ):
        """The manifest finding is the top-level entry; the job's own marker
        still settles ``runner_request_features``."""
        request = _warn(_staged(tmp_path, "set numdgt=12"))
        report, _ = _run_job(tmp_path, monkeypatch, request, OLD, published=OLD)
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["source"] == "manifest"
        features = report["environment"]["remote"]["runner_request_features"]
        assert features["missing"] == [pin.FEATURE]
        assert features["status"] == "unsupported"
