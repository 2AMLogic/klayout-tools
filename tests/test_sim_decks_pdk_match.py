"""The PDK revision gate on batch deck-list jobs (issue #9399): where it
applies, how an asynchronous job is graded at collection, and how a split
run keeps and grades each shard's own worker stamp. ``--resume`` under the
gate is in ``test_sim_decks_resume_pdk_match.py`` (issue #11978). The single-job grading
matrix lives in ``test_sim_decks_worker_env.py``; the corner gate it reuses
in ``test_sim_batch_pdk_match.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import assert_reattached_shards
from helpers.pdk_install_fixtures import scrub_pdk_search_space
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_decks import (
    TestBatchAsync,
    _FakeFleet,
    batch_deck_request,
    write_request,
    write_stub_engine,
)
from test_sim_decks_batch_split import (
    _install,
    _MultiFleet,
    _request,
    _run,
    _staged_ids,
)
from test_sim_decks_worker_env import (
    _OTHER_SHA,
    _PDK_SHA,
    _capture,
    _CapturingFleet,
    _codes,
    _comparison,
    _gated_request,
)


def _no_local_pdk(monkeypatch, tmp_path):
    scrub_pdk_search_space(monkeypatch)


class _StampFleet(_MultiFleet):
    """The split fake fleet, plus a worker capture per job: the stamp is
    chosen by the shard's first deck id (``stamps``); an id left out, or a
    ``None`` stamp, writes no capture."""

    def __init__(self, stamps):
        super().__init__()
        self.stamps = stamps

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        stamp = self.stamps.get(_staged_ids(self.specs[job_id])[0])
        if stamp is not None:
            (Path(local_dir) / sb.BATCH_WORKER_ENVIRONMENT_FILENAME).write_text(
                json.dumps(_capture(stamp=stamp)), encoding="utf-8"
            )


def _gated_split_request(tmp_path, *, enabled=True):
    """A four-deck request under ``max_units_per_job: 2`` (two shards), pinned
    and requiring the check when ``enabled``."""
    request = _request(tmp_path, count=4, max_units_per_job=2)
    request["models"]["pdk_expect"] = {"stamp_sha256": _PDK_SHA}
    request["options"]["require_pdk_match"] = enabled
    return request


def _shard_map(tmp_path):
    return str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)


class TestDeckPdkMatchGate:
    """Where the gate applies: ``batch`` only, and kept there."""

    @pytest.mark.parametrize("backend", ["local", "local-parallel", "remote"])
    @pytest.mark.parametrize("via_flag", [True, False])
    def test_refuses_non_batch_backends(self, tmp_path, monkeypatch, backend, via_flag):
        write_stub_engine(tmp_path)
        calls = TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
        request = batch_deck_request(tmp_path)
        del request["backend"]
        if not via_flag:
            request["options"]["require_pdk_match"] = True
        path = write_request(tmp_path, request)

        with pytest.raises(sim.SimError, match="'batch' backend"):
            sim.run_sim(
                path, backend=backend, require_pdk_match=True if via_flag else None
            )

        assert calls == []

    def test_single_unit_stays_on_a_host_default_batch(self, tmp_path, monkeypatch):
        # A one-deck run would otherwise step a host default back to local,
        # where there is no worker stamp to check.
        _no_local_pdk(monkeypatch, tmp_path)
        monkeypatch.setenv(sim.BACKEND_ENV, "batch")
        fleet = _StampFleet({"image": _OTHER_SHA})
        _install(monkeypatch, fleet)
        request = _gated_request(tmp_path, pin=_PDK_SHA)
        del request["backend"]

        report = sim.run_sim(str(write_request(tmp_path, request)))

        assert report["backend"] == "batch"
        assert _codes(report["units"][0]) == ["pdk_stamp_mismatch"]

    def test_resume_without_the_gate_is_unchanged(self, tmp_path):
        write_stub_engine(tmp_path)
        path = write_request(tmp_path, batch_deck_request(tmp_path))
        report = sim.run_sim(str(path), backend="local", resume=True)
        assert report["status"] == "pass"
        with pytest.raises(sim.SimError, match="--resume.*remote"):
            sim.run_sim(str(path), backend="remote", resume=True)


class TestDeckPdkMatchAsync:
    """``--submit-only`` grades nothing; the job is graded when collected."""

    @staticmethod
    def _install(monkeypatch, tmp_path, capture):
        _no_local_pdk(monkeypatch, tmp_path)
        fleet = _CapturingFleet({"state": "done", "exit_code": "0"}, capture)
        return TestBatchAsync, TestBatchAsync.install(monkeypatch, fleet), fleet

    def test_submit_only_grades_at_collection(self, tmp_path, monkeypatch):
        async_gate, calls, _ = self._install(monkeypatch, tmp_path, _capture())
        request = _gated_request(tmp_path, pin=_OTHER_SHA)
        submitted = async_gate.run(tmp_path, request, submit_only=True)
        assert submitted["status"] == "submitted"
        calls.clear()

        attached = async_gate.run(tmp_path, request, attach_job_id=submitted["job_id"])

        assert calls == ["poll", "collect"]
        assert attached["status"] == "error"
        assert _codes(attached["units"][0]) == ["pdk_stamp_mismatch"]
        assert _comparison(attached)["required"] is True

    @pytest.mark.parametrize("stamp", [_PDK_SHA, _OTHER_SHA], ids=["equal", "other"])
    def test_a_pin_grades_a_store_version_worker(self, tmp_path, monkeypatch, stamp):
        # Issue #12455: the pin is a bare digest, whichever of the two schemes
        # a klt worker reports it under.
        capture = _capture(stamp, stamp_scheme="store-version-sha256")
        async_gate, _, _ = self._install(monkeypatch, tmp_path, capture)
        request = _gated_request(tmp_path)
        submitted = async_gate.run(tmp_path, request, submit_only=True)

        attached = async_gate.run(tmp_path, request, attach_job_id=submitted["job_id"])

        comparison = _comparison(attached)
        assert comparison["expected"] == {"stamp_sha256": _PDK_SHA}
        assert comparison["required"] is True
        (unit,) = attached["units"]
        if stamp == _PDK_SHA:
            assert comparison["status"] == "match" and attached["status"] == "pass"
            assert unit["status"] == "pass" and unit["diagnostics"] == []
        else:
            assert comparison["status"] == "mismatch" and attached["status"] == "error"
            assert _codes(unit) == ["pdk_stamp_mismatch"]

    def test_attach_repeats_a_flag_only_policy(self, tmp_path, monkeypatch):
        async_gate, _, _ = self._install(monkeypatch, tmp_path, _capture(_OTHER_SHA))
        request = _gated_request(tmp_path, pin=None, enabled=False)
        submitted = async_gate.run(
            tmp_path, request, submit_only=True, require_pdk_match=True
        )
        job_id = submitted["job_id"]
        # Without the flag the policy is gone: the job is not graded...
        attached = async_gate.run(tmp_path, request, attach_job_id=job_id)
        assert attached["status"] == "pass"
        # ...and the flag alone then fails closed: no pin, no local install.
        attached = async_gate.run(
            tmp_path, request, attach_job_id=job_id, require_pdk_match=True
        )
        assert _codes(attached["units"][0]) == ["pdk_stamp_not_comparable"]
        # A pin names the expected revision without a local install -- the
        # form to use when attaching from another machine -- but only grades
        # while the check is required: by the repeated flag...
        request["models"]["pdk_expect"] = {"stamp_sha256": _PDK_SHA}
        assert (
            async_gate.run(tmp_path, request, attach_job_id=job_id)["status"] == "pass"
        )
        attached = async_gate.run(
            tmp_path, request, attach_job_id=job_id, require_pdk_match=True
        )
        (diagnostic,) = attached["units"][0]["diagnostics"]
        assert diagnostic["code"] == "pdk_stamp_mismatch"
        assert _OTHER_SHA in diagnostic["message"]
        assert _PDK_SHA in diagnostic["message"]
        # ...or by the request file, which then needs no flag at all.
        request["options"]["require_pdk_match"] = True
        attached = async_gate.run(tmp_path, request, attach_job_id=job_id)
        assert _codes(attached["units"][0]) == ["pdk_stamp_mismatch"]

    def test_cli_exit_code_is_the_deck_error_exit(self, tmp_path, monkeypatch, capsys):
        from klayout_tools.cli import main
        from test_sim_decks import install_fake_batch

        _no_local_pdk(monkeypatch, tmp_path)
        install_fake_batch(
            monkeypatch,
            _CapturingFleet({"state": "done", "exit_code": "0"}, _capture()),
        )
        path = write_request(tmp_path, _gated_request(tmp_path, pin=_OTHER_SHA))

        assert main(["sim", str(path), "--format", "json"]) == 4

        report = json.loads(capsys.readouterr().out)
        assert report["mode"] == "decks" and report["status"] == "error"
        assert _codes(report["units"][0]) == ["pdk_stamp_mismatch"]
        assert _comparison(report)["required"] is True


def test_grading_a_report_without_a_capture_does_not_alias_the_default():
    # A report with no collected worker capture grades as "unknown worker";
    # the block written into it must be its own, not the module default.
    from klayout_tools import sim_decks_collect as collect

    unknown_before = json.dumps(collect._UNKNOWN_WORKER, sort_keys=True)
    report = {"units": [{"id": "d0", "status": "pass"}]}

    collect.grade(report, {"options": {"require_pdk_match": True}})

    worker = report["environment"]["remote"]["worker_environment"]
    assert worker["pdk_stamp_comparison"]["reason"] == "worker_stamp_unavailable"
    worker["pdk_stamp_comparison"]["status"] = "mutated"
    assert json.dumps(collect._UNKNOWN_WORKER, sort_keys=True) == unknown_before


class TestDeckPdkMatchSplit:
    """A split deck list grades every shard against its own worker and keeps
    each stamp on the shard that ran it."""

    def test_each_shard_is_graded_against_its_own_worker(self, tmp_path, monkeypatch):
        _no_local_pdk(monkeypatch, tmp_path)
        _install(monkeypatch, _StampFleet({"d0": _PDK_SHA, "d2": _OTHER_SHA}))

        report = _run(tmp_path, _gated_split_request(tmp_path), max_units_per_job=2)

        assert report["status"] == "error"
        assert [u["status"] for u in report["units"]] == [
            "pass",
            "pass",
            "error",
            "error",
        ]
        (diagnostic,) = report["units"][2]["diagnostics"]
        assert diagnostic["code"] == "pdk_stamp_mismatch"
        assert _OTHER_SHA in diagnostic["message"] and _PDK_SHA in diagnostic["message"]
        first, second = report["environment"]["remote"]["shards"]
        assert first["state"] == "collected" and second["state"] == "failed"
        assert first["worker_pdk"]["stamp_sha256"] == _PDK_SHA
        assert first["pdk_stamp_comparison"] == {
            "status": "match",
            "required": True,
            "expected": {"stamp_sha256": _PDK_SHA},
        }
        assert second["worker_pdk"]["stamp_sha256"] == _OTHER_SHA
        assert second["pdk_stamp_comparison"]["status"] == "mismatch"
        assert second["pdk_stamp_comparison"]["required"] is True

    def test_split_report_lints_clean_like_the_unsplit_one(self, tmp_path, monkeypatch):
        # The per-shard worker PDK block carries the worker's PDK root, a path
        # on the execution host: `klt env-provenance lint-envelope` skips it
        # as it skips the unsplit `worker_environment` (#5133), so whether a
        # report's worker facts lint clean does not depend on the run sharding.
        from klayout_tools import env_provenance as ep

        _no_local_pdk(monkeypatch, tmp_path)
        _install(monkeypatch, _StampFleet({"d0": _PDK_SHA, "d2": _OTHER_SHA}))

        report = _run(tmp_path, _gated_split_request(tmp_path), max_units_per_job=2)

        remote = report["environment"]["remote"]
        assert remote["shards"][0]["worker_pdk"]["root"].startswith("/")
        # The client's own shard-map path is a separate, documented field
        # (repo-relative inside a git repo; absolute under pytest's tmp dir).
        remote.pop("shard_map")
        assert ep.find_absolute_path_fields(report) == []

    def test_stamps_are_kept_without_enforcement(self, tmp_path, monkeypatch):
        _no_local_pdk(monkeypatch, tmp_path)
        _install(monkeypatch, _StampFleet({"d0": _PDK_SHA, "d2": _OTHER_SHA}))

        report = _run(
            tmp_path, _gated_split_request(tmp_path, enabled=False), max_units_per_job=2
        )

        assert report["status"] == "pass"
        assert all(u["diagnostics"] == [] for u in report["units"])
        first, second = report["environment"]["remote"]["shards"]
        assert first["pdk_stamp_comparison"]["status"] == "match"
        assert second["pdk_stamp_comparison"]["status"] == "mismatch"
        assert "required" not in second["pdk_stamp_comparison"]

    def test_shard_map_attach_repeats_the_flag(self, tmp_path, monkeypatch):
        _no_local_pdk(monkeypatch, tmp_path)
        _install(monkeypatch, _StampFleet({"d0": _PDK_SHA, "d2": _OTHER_SHA}))
        request = _gated_split_request(tmp_path, enabled=False)
        blocking = _run(tmp_path, request, max_units_per_job=2, require_pdk_match=True)
        assert blocking["status"] == "error"

        # The map records the gated request: attaching without the flag is
        # refused by name, as for any override the shards were submitted with.
        with pytest.raises(sim.SimError) as err:
            _run(
                tmp_path,
                request,
                attach_job_id=_shard_map(tmp_path),
                max_units_per_job=2,
            )
        assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
        assert "differing request field(s): options.require_pdk_match" in str(err.value)

        attached = _run(
            tmp_path,
            request,
            attach_job_id=_shard_map(tmp_path),
            max_units_per_job=2,
            require_pdk_match=True,
        )
        assert [u["status"] for u in attached["units"]] == [
            "pass",
            "pass",
            "error",
            "error",
        ]
        assert _codes(attached["units"][3]) == ["pdk_stamp_mismatch"]
        assert_reattached_shards(
            blocking["environment"]["remote"]["shards"],
            attached["environment"]["remote"]["shards"],
        )

    def test_partial_attach_leaves_the_unfinished_shard_unstamped(
        self, tmp_path, monkeypatch
    ):
        _no_local_pdk(monkeypatch, tmp_path)
        fleet = _StampFleet({"d0": _PDK_SHA, "d2": _OTHER_SHA})
        _install(monkeypatch, fleet)
        request = _gated_split_request(tmp_path)
        _run(tmp_path, request, max_units_per_job=2)
        # Shards submit in parallel, so find the second one's job by its decks.
        second_job = next(j for j in fleet.specs if "d2" in _staged_ids(fleet.specs[j]))
        fleet.statuses[second_job] = {"state": "running"}
        monkeypatch.setattr(
            sb,
            "_read_status",
            lambda config, job_id, runner: fleet.poll(config, job_id),
        )
        path = write_request(tmp_path, request)

        report = sim.run_sim(
            str(path),
            backend="batch",
            artifacts_dir=str(tmp_path / "out"),
            attach_job_id=_shard_map(tmp_path),
            collect_partial=True,
            max_units_per_job=2,
        )

        assert [u["status"] for u in report["units"]] == [
            "pass",
            "pass",
            "error",
            "error",
        ]
        assert report["units"][2]["diagnostics"][0]["code"] == "batch_shard_unfinished"
        remote = report["environment"]["remote"]
        first, second = remote["shards"]
        assert first["worker_pdk"]["stamp_sha256"] == _PDK_SHA
        assert first["pdk_stamp_comparison"]["status"] == "match"
        assert second["state"] == "running"
        assert second["worker_pdk"] is None
        assert second["pdk_stamp_comparison"] is None
        assert remote["unfinished_shards"][0]["unit_ids"] == ["d2", "d3"]

    def test_a_shard_without_a_collected_worker_has_no_stamp(
        self, tmp_path, monkeypatch
    ):
        _no_local_pdk(monkeypatch, tmp_path)
        fleet = _StampFleet({"d0": _PDK_SHA, "d2": _OTHER_SHA})
        _install(monkeypatch, fleet)
        real_submit = fleet.submit

        def submit(config, job_id, spec, **kw):
            if _staged_ids(spec) == ["d2", "d3"]:
                raise sb.BatchError("boom", code="batch_submit_failed")
            real_submit(config, job_id, spec, **kw)

        monkeypatch.setattr(sb, "submit_job", submit)
        report = _run(tmp_path, _gated_split_request(tmp_path), max_units_per_job=2)

        assert [u["status"] for u in report["units"]] == [
            "pass",
            "pass",
            "error",
            "error",
        ]
        first, second = report["environment"]["remote"]["shards"]
        assert first["worker_pdk"]["stamp_sha256"] == _PDK_SHA
        assert second["state"] == "failed"
        assert second["worker_pdk"] is None
        assert second["pdk_stamp_comparison"] is None
        assert report["units"][2]["diagnostics"][0]["code"] == "batch_submit_failed"


class _KilledAtCeiling(_CapturingFleet):
    """The same worker after the harness killed the job at its ceiling: the
    unit trees and the capture come back, the report does not (#9412)."""

    def __init__(self, capture):
        super().__init__({"state": "timeout", "exit_code": "124"}, capture)

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        (Path(local_dir) / sb.BATCH_REPORT_FILENAME).unlink()


@pytest.mark.parametrize(
    ("worker_stamp", "required", "codes"),
    [
        (_OTHER_SHA, True, ["pdk_stamp_mismatch"]),
        (_PDK_SHA, True, []),
        (_OTHER_SHA, False, []),
    ],
    ids=["other-revision", "matching", "advisory"],
)
def test_a_recovered_report_is_graded_like_a_collected_one(
    tmp_path, monkeypatch, worker_stamp, required, codes
):
    """Issue #9412: a job killed at the ceiling keeps the decks whose
    completion record verified. That report is collected evidence, so the
    gate vets it exactly as a published one -- a different revision fails the
    recovered deck; a match, or an advisory comparison, leaves its verdict --
    while the job's own failure stays the run's status."""
    _no_local_pdk(monkeypatch, tmp_path)
    _install(monkeypatch, _KilledAtCeiling(_capture(worker_stamp)))

    report = _run(tmp_path, _gated_request(tmp_path, enabled=required))

    remote = report["environment"]["remote"]
    assert remote["state"] == "timeout"
    assert remote["unit_recovery"]["recovered_ids"] == ["image"]
    assert _codes(report["units"][0]) == codes
    assert report["status"] == "error"
