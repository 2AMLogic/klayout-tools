"""Issue #11400: an explicit deck-list `options.threads_per_worker` is a
required runner feature.

`decks[]` honours the pin from #9908 (`0f4a9e37b`, first in `v0.10.8`), but
the runner feature gate had no row for it, so a `0.10.0` fleet worker -- same
major.minor as a `0.10.13` client, so `runner_compatibility` read `match` and
`runner_request_features.status` read `supported` -- took the job and ran
every deck unpinned. The row `decks[] options.threads_per_worker` (`0.10.8`;
a use only when `decks[]` is non-empty and the option is set) feeds the three
existing consumers, none of which changed: the pre-launch manifest check, the
runner-side feature gate in the job command, and the collected report's
`runner_request_features`. The fake fleets are `test_sim_decks._FakeFleet`
behind the same transport names: no test here touches AWS, SSH or S3.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_contract_preflight import _feature_gate_shell
from klayout_tools.sim_deck_init_provenance import CODE as INIT_GAP_CODE
from test_sim_decks import (
    _FakeFleet,
    _publish_runner,
    batch_deck_request,
    install_fake_batch,
    run_local,
)
from test_sim_decks_batch_feature_gate import (
    BATCH_DRY_RUN_KEYS,
    _dry_run,
    _no_fleet,
    _run_job_command,
    _worker_request,
)
from test_sim_decks_batch_split import _install, _MultiFleet, _request, _run

PIN = "decks[] options.threads_per_worker"
#: The fleet worker that dropped the pin, the release that first applies it,
#: and a client of the same minor (the reporter's): the major.minor gate is a
#: match, so the registry row is what answers.
IMAGE = "0.10.0"
FLOOR = "0.10.8"
CLIENT = "0.10.13.dev209"


def _pinned(tmp_path, **overrides) -> dict:
    """A batch deck list with an explicit pin."""
    request = batch_deck_request(tmp_path)
    request["options"]["threads_per_worker"] = 1
    request.update(overrides)
    return request


def _warn(request: dict) -> dict:
    request["batch"]["runner_version_check"] = "warn"
    return request


def _publish(monkeypatch, *runners) -> None:
    """Pin the client and publish ``runners`` (``None``: identity unknown)."""
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: CLIENT)
    _publish_runner(monkeypatch, *runners)


def _fake_fleet(monkeypatch) -> _FakeFleet:
    return install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )


def _strip_launch_fields(local_dir: str) -> None:
    """Drop both launch fields from a collected job's worker report, as a
    pre-#9908 build's report reads."""
    path = Path(local_dir, sb.BATCH_REPORT_FILENAME)
    report = json.loads(path.read_text(encoding="utf-8"))
    for field in ("threads_per_worker", "ngspice_init"):
        report["environment"].pop(field, None)
    path.write_text(json.dumps(report), encoding="utf-8")


def _name_runner(local_dir: str, runner: str | None) -> None:
    """Leave an identity file naming ``runner``; ``None`` leaves none."""
    if runner is not None:
        Path(local_dir, sb.BATCH_RUNNER_IDENTITY_FILENAME).write_text(
            json.dumps({"runner_klt_version": runner}), encoding="utf-8"
        )


class _RunnerFleet(_FakeFleet):
    """A done-job fake fleet whose collected outputs name ``runner`` and
    whose worker report drops both launch fields unless ``records``."""

    def __init__(self, runner: str | None, *, records: bool = False):
        super().__init__({"state": "done", "exit_code": "0"})
        self.runner = runner
        self.records = records

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        if not self.records:
            _strip_launch_fields(local_dir)
        _name_runner(local_dir, self.runner)


def _identity(tmp_path, monkeypatch, runner: str | None, request: dict) -> dict:
    """``environment.remote`` of a deck job, read from its worker request."""
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: CLIENT)
    _name_runner(str(tmp_path), runner)
    _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
    return sb.read_runner_identity(str(tmp_path), worker_request)


def test_the_row_is_deck_list_scoped():
    assert sb.REQUEST_FEATURE_MIN_RUNNER_VERSION[PIN] == FLOOR
    deck = {"decks": [{"id": "u"}], "options": {"threads_per_worker": 1}}
    assert sb._request_features(deck) == [PIN]
    # Unset: no explicit-pin requirement.
    assert sb._request_features({**deck, "options": {}}) == []
    assert sb._request_features({**deck, "options": {"threads_per_worker": None}}) == []
    # A corner request keeps its own rule: no deck-specific requirement.
    assert sb._request_features({**deck, "decks": []}) == []
    assert sb._request_features({k: v for k, v in deck.items() if k != "decks"}) == []
    # Not mandatory: ``warn`` submits anyway.
    assert PIN not in sb._MANDATORY_RUNNER_FEATURES


class TestIdentityReport:
    """``runner_compatibility`` keeps its major.minor meaning;
    ``runner_request_features`` names the pin."""

    @pytest.mark.parametrize("runner", [IMAGE, "0.10.7.dev300+gabc"])
    def test_a_runner_before_the_floor_is_unsupported_on_a_match(
        self, tmp_path, monkeypatch, runner
    ):
        fields = _identity(tmp_path, monkeypatch, runner, _pinned(tmp_path))
        assert fields["runner_compatibility"] == "match"
        assert fields["runner_request_features"] == {
            "required": [PIN, "decks"],
            "missing": [PIN],
            "status": "unsupported",
        }
        assert PIN in fields["runner_compatibility_warning"]
        assert fields["request_feature_diagnostic"]["features"] == [PIN]
        assert fields["request_feature_diagnostic"]["source"] == "runner"

    @pytest.mark.parametrize("runner", [FLOOR, "0.10.8.dev40+gabc", CLIENT])
    def test_a_runner_from_the_floor_is_supported(self, tmp_path, monkeypatch, runner):
        fields = _identity(tmp_path, monkeypatch, runner, _pinned(tmp_path))
        assert fields["runner_request_features"] == {
            "required": [PIN, "decks"],
            "missing": [],
            "status": "supported",
        }
        assert "runner_compatibility_warning" not in fields
        assert "request_feature_diagnostic" not in fields

    def test_the_option_unset_requires_only_decks(self, tmp_path, monkeypatch):
        fields = _identity(tmp_path, monkeypatch, IMAGE, batch_deck_request(tmp_path))
        assert fields["runner_request_features"] == {
            "required": ["decks"],
            "missing": [],
            "status": "supported",
        }

    def test_an_unreadable_runner_version_stays_unknown(self, tmp_path, monkeypatch):
        fields = _identity(tmp_path, monkeypatch, None, _pinned(tmp_path))
        assert fields["runner_request_features"] == {
            "required": [PIN, "decks"],
            "missing": None,
            "status": "unknown",
        }
        assert "request_feature_diagnostic" not in fields


class TestPrelaunch:
    """The published image is known before any upload or launch."""

    @pytest.mark.parametrize("runner", [IMAGE, "0.10.7.dev300+gabc"])
    def test_enforce_refuses_a_predated_image_before_submission(
        self, tmp_path, monkeypatch, runner
    ):
        _publish(monkeypatch, runner)
        fleet = _fake_fleet(monkeypatch)
        with pytest.raises(SimError) as raised:
            run_local(tmp_path, _pinned(tmp_path), outdir="out")
        assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
        assert PIN in str(raised.value) and runner in str(raised.value)
        assert "the request was not submitted" in str(raised.value)
        assert fleet.spec is None

    def test_dry_run_refuses_what_the_submit_refuses(self, tmp_path, monkeypatch):
        _publish(monkeypatch, IMAGE)
        calls = _no_fleet(monkeypatch)
        with pytest.raises(SimError) as raised:
            _dry_run(tmp_path, _pinned(tmp_path))
        assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
        assert PIN in str(raised.value)
        assert calls == []

    def test_warn_dry_run_report_carries_the_prelaunch_diagnostic(
        self, tmp_path, monkeypatch
    ):
        _publish(monkeypatch, IMAGE)
        calls = _no_fleet(monkeypatch)

        report = _dry_run(tmp_path, _warn(_pinned(tmp_path)))

        assert report["dry_run"] is True and report["status"] == "valid"
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
        assert diagnostic["severity"] == "warning"
        assert diagnostic["source"] == "manifest"
        assert diagnostic["features"] == [PIN]
        assert diagnostic["runner_klt_version"] == IMAGE
        assert diagnostic["client_klt_version"] == CLIENT
        assert set(report) == BATCH_DRY_RUN_KEYS | {"diagnostics"}
        assert calls == []

    def test_a_supporting_image_dry_runs_clean(self, tmp_path, monkeypatch):
        _publish(monkeypatch, FLOOR)
        _no_fleet(monkeypatch)
        report = _dry_run(tmp_path, _pinned(tmp_path))
        assert report["status"] == "valid"
        assert set(report) == BATCH_DRY_RUN_KEYS


class TestRunnerGate:
    """Identity unavailable before launch: the job's own preflight answers."""

    @pytest.mark.parametrize(("runner", "predates"), [(IMAGE, True), (FLOOR, False)])
    def test_the_job_preflight_refuses_a_runner_predating_the_pin(
        self, tmp_path, monkeypatch, runner, predates
    ):
        _publish(monkeypatch, None)
        fleet = _fake_fleet(monkeypatch)
        run_local(tmp_path, _pinned(tmp_path), outdir="out")
        assert _feature_gate_shell((PIN,), CLIENT) in fleet.spec.cmd

        proc, out_dir, reached = _run_job_command(tmp_path, fleet.spec.cmd, runner)
        if not predates:
            assert proc.returncode == 0, proc.stderr
            assert reached.exists()
            return
        assert proc.returncode == sb._BATCH_PREFLIGHT_REJECT_EXIT, proc.stderr
        assert not reached.exists()
        error = json.loads((out_dir / sb.BATCH_REPORT_FILENAME).read_text())["error"]
        assert error["code"] == sb.BATCH_RUNNER_FEATURE_CODE
        assert PIN in error["message"]

    def test_a_deck_list_without_the_pin_builds_an_ungated_command(
        self, tmp_path, monkeypatch
    ):
        _publish(monkeypatch, None)
        fleet = _fake_fleet(monkeypatch)
        run_local(tmp_path, batch_deck_request(tmp_path), outdir="out")
        assert sb._request_features(_worker_request(fleet.spec)) == []
        assert PIN not in fleet.spec.cmd


class TestWarnSubmit:
    """``runner_version_check: "warn"`` submits and reports instead."""

    def test_a_known_image_is_named_in_a_warning_and_the_report(
        self, tmp_path, monkeypatch, capfd
    ):
        _publish(monkeypatch, IMAGE)
        fleet = _fake_fleet(monkeypatch)
        report = run_local(tmp_path, _warn(_pinned(tmp_path)), outdir="out")
        assert report["status"] == "pass", report["units"]
        assert fleet.spec is not None
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
        assert diagnostic["severity"] == "warning"
        assert diagnostic["source"] == "manifest"
        assert diagnostic["features"] == [PIN]
        assert diagnostic["runner_klt_version"] == IMAGE
        assert "request_feature_diagnostic" not in report["environment"]["remote"]
        err = capfd.readouterr().err
        assert "klt sim: warning:" in err and PIN in err and IMAGE in err

    def test_a_runner_learned_only_at_collection_is_reported_unsupported(
        self, tmp_path, monkeypatch
    ):
        _publish(monkeypatch, None)  # nothing is known before launch
        install_fake_batch(monkeypatch, _RunnerFleet(IMAGE))
        report = run_local(tmp_path, _warn(_pinned(tmp_path)), outdir="out")
        assert report["status"] == "pass", report["units"]
        remote = report["environment"]["remote"]
        assert remote["runner_compatibility"] == "match"
        assert remote["runner_request_features"] == {
            "required": [PIN, "decks"],
            "missing": [PIN],
            "status": "unsupported",
        }
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
        assert diagnostic["source"] == "runner"
        assert diagnostic["features"] == [PIN]
        assert diagnostic["runner_klt_version"] == IMAGE
        assert "request_feature_diagnostic" not in remote
        # Missing worker launch evidence stays null: the client's pin is no fallback.
        assert remote["worker_environment"]["threads_per_worker"] is None
        assert remote["worker_environment"]["ngspice_init"] is None

    def test_a_gap_runner_reports_the_pin_and_the_init_gap_apart(
        self, tmp_path, monkeypatch
    ):
        # 0.10.4 applies deck-list ``options.ngspice_init`` yet drops the
        # explicit pin: two findings, each true (#11353's is never a refusal).
        _publish(monkeypatch, None)
        install_fake_batch(monkeypatch, _RunnerFleet("0.10.4"))
        request = _warn(_pinned(tmp_path))
        request["options"]["ngspice_init"] = ["set numdgt=12"]
        report = run_local(tmp_path, request, outdir="out")
        assert report["status"] == "pass", report["units"]
        assert [d["code"] for d in report["diagnostics"]] == [
            sb.BATCH_RUNNER_FEATURE_PREDATED_CODE,
            INIT_GAP_CODE,
        ]
        features = report["environment"]["remote"]["runner_request_features"]
        assert features["missing"] == [PIN]
        assert features["status"] == "unsupported"

    @pytest.mark.parametrize("runner", [FLOOR, "0.10.8.dev40+gabc"])
    def test_a_supporting_image_submits_without_a_pin_warning(
        self, tmp_path, monkeypatch, capfd, runner
    ):
        _publish(monkeypatch, runner)
        install_fake_batch(monkeypatch, _RunnerFleet(runner, records=True))
        report = run_local(tmp_path, _pinned(tmp_path), outdir="out")
        assert report["status"] == "pass", report["units"]
        assert "diagnostics" not in report
        remote = report["environment"]["remote"]
        assert remote["runner_request_features"] == {
            "required": [PIN, "decks"],
            "missing": [],
            "status": "supported",
        }
        assert remote["worker_environment"]["threads_per_worker"] == 1
        assert PIN not in capfd.readouterr().err


def test_the_option_unset_adds_no_requirement(tmp_path, monkeypatch):
    _publish(monkeypatch, IMAGE)
    fleet = install_fake_batch(monkeypatch, _RunnerFleet(IMAGE))
    report = run_local(tmp_path, batch_deck_request(tmp_path), outdir="out")
    assert report["status"] == "pass", report["units"]
    assert fleet.spec is not None
    assert "diagnostics" not in report
    assert report["environment"]["remote"]["runner_request_features"] == {
        "required": ["decks"],
        "missing": [],
        "status": "supported",
    }


class _RunnerMultiFleet(_MultiFleet):
    """``_MultiFleet`` whose every shard ran on ``runner``, a pre-#9908 build."""

    def __init__(self, runner: str):
        super().__init__()
        self.runner = runner

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        _strip_launch_fields(local_dir)
        _name_runner(local_dir, self.runner)


def test_the_runner_diagnostic_survives_split_collection(tmp_path, monkeypatch):
    _publish(monkeypatch, None)
    _install(monkeypatch, _RunnerMultiFleet(IMAGE))
    request = _warn(_request(tmp_path, count=3))
    request["options"]["threads_per_worker"] = 1
    report = _run(tmp_path, request, max_units_per_job=2)

    remote = report["environment"]["remote"]
    assert remote["split"] is True and remote["shard_count"] == 2
    (diagnostic,) = report["diagnostics"]
    assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
    assert diagnostic["source"] == "runner"
    assert diagnostic["features"] == [PIN]
    assert diagnostic["runner_klt_version"] == IMAGE
    # Where identity is reported -- each shard's own block -- the pin is missing.
    for shard in remote["shards"]:
        assert shard["remote"]["runner_request_features"] == {
            "required": [PIN, "decks"],
            "missing": [PIN],
            "status": "unsupported",
        }
        assert shard["threads_per_worker"] is None
        assert shard["ngspice_init"] is None
    assert "threads_per_worker" not in report["environment"]

    attached = _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME),
        max_units_per_job=2,
    )
    (diagnostic,) = attached["diagnostics"]
    assert (diagnostic["source"], diagnostic["features"]) == ("runner", [PIN])
