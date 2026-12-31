"""Worker-probe attribution for batch reports whose simulations timed out."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch
from test_sim_batch import (
    _batch_request,
    _capture,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_decks import batch_deck_request, install_fake_batch, run_local
from test_sim_decks_worker_env import _IMAGE_CAPTURE, _CapturingFleet
from test_sim_engine_build_host import _banner_block, _offhost, _pin_client_probe


class _TimedOutDeckFleet(_CapturingFleet):
    """A runner whose decks timed out, with separate report and unit versions."""

    def __init__(self, *, report_version=None, unit_version=None):
        super().__init__({"state": "done", "exit_code": "4"}, _IMAGE_CAPTURE)
        self.report_version = report_version
        self.unit_version = unit_version

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        path = Path(local_dir, sim_batch.BATCH_REPORT_FILENAME)
        report = json.loads(path.read_text())
        report.update(
            status="error", passed=0, errored=0, timed_out=len(report["units"])
        )
        report["environment"]["engine_version"] = self.report_version
        for unit in report["units"]:
            unit.update(
                status="timeout",
                timed_out=True,
                exit_code=None,
                engine_version=self.unit_version,
            )
        path.write_text(json.dumps(report))


@pytest.mark.parametrize(
    ("pin", "refusal"),
    [(None, None), ("46", "engine_version_unmet"), ("47", "engine_version_unreported")],
)
def test_collected_deck_probe_attributes_report_and_preserves_unit_pin(
    tmp_path, monkeypatch, pin, refusal
):
    install_fake_batch(monkeypatch, _TimedOutDeckFleet())
    request = batch_deck_request(tmp_path)
    if pin is None:
        report = run_local(tmp_path, request)
    else:
        request["engine_version"] = pin
        with pytest.raises(sim.SimError) as exc:
            run_local(tmp_path, request)
        assert exc.value.code == refusal
        report = json.loads(Path(exc.value.details["collected_report"]).read_text())

    assert report["status"] == "error"
    assert report["timed_out"] == report["unit_count"] == 2
    assert all(u["engine_version"] is None for u in report["units"])
    assert report["environment"]["engine_version"] == "47"
    assert report["environment"]["engine_version_source"] == "worker_probe"


def _collect_corner_timeout(tmp_path, monkeypatch, reported=None, pin=None):
    worker_report = json.loads(_sim_report(engine_version=reported))
    worker_report.update(status="error", passed=0, errored=1)
    worker_report["corners"][0].update(
        status="error",
        diagnostics=[
            {"severity": "error", "code": "timeout", "message": "corner timed out"}
        ],
    )
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done", exit_code="4"))
    runner.outputs = {
        "report.json": json.dumps(worker_report),
        "worker_environment.json": _capture(),
    }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _pin_client_probe(monkeypatch, "ngspice-47 client")
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    if pin is not None:
        request["engine_version"] = pin
    return sim.run_sim(str(_write_request(tmp_path, request)))


@pytest.mark.parametrize(("reported", "expected"), [(None, "46"), ("44", "44")])
def test_collected_corner_version(tmp_path, monkeypatch, reported, expected):
    report = _collect_corner_timeout(tmp_path, monkeypatch, reported=reported)
    assert report["corners"][0]["diagnostics"][0]["code"] == "timeout"
    env = report["environment"]
    assert env["engine_version"] == expected
    assert env.get("engine_version_source") == (
        "worker_probe" if reported is None else None
    )
    assert env["client_engine_build"]["version_banner"] == "ngspice-47 client"


@pytest.mark.parametrize("pin", ["46", "47"])
def test_a_corner_pin_requires_a_runner_reported_version(tmp_path, monkeypatch, pin):
    with pytest.raises(sim.SimError) as exc:
        _collect_corner_timeout(tmp_path, monkeypatch, pin=pin)
    assert exc.value.code == "engine_version_unreported"


@pytest.mark.parametrize("reported", [None, "46"])
def test_worker_probe_does_not_replace_a_deck_version(tmp_path, monkeypatch, reported):
    fleet = _TimedOutDeckFleet(report_version=reported, unit_version="46")
    install_fake_batch(monkeypatch, fleet)
    report = run_local(tmp_path, batch_deck_request(tmp_path))
    assert all(u["engine_version"] == "46" for u in report["units"])
    env = report["environment"]
    assert env["engine_version"] == reported
    assert "engine_version_source" not in env


@pytest.mark.parametrize("decks", [True, False], ids=["deck-shards", "corner-fleet"])
@pytest.mark.parametrize(
    ("other_capture", "other_banner", "other_probe", "expected"),
    [
        ("ok", "ngspice-46", "ok", "46"),
        ("absent", None, None, None),
        ("malformed", None, None, None),
        ("ok", "ngspice-46", "exit_1", None),
        ("ok", "ngspice-46", None, None),
        ("ok", "ngspice-45", "ok", None),
    ],
)
def test_every_shard_must_have_a_successful_agreeing_probe(
    decks, other_capture, other_banner, other_probe, expected
):
    members = [
        _banner_block("ok", "ngspice-46", "ok"),
        _banner_block(other_capture, other_banner, other_probe),
    ]
    if decks:
        env = {"remote": {"shards": [{"remote": member} for member in members]}}
        sim.apply_engine_host(env, backend="batch")
    else:
        env = _offhost({"fleet": members})
    assert env.get("engine_version") == expected
    assert ("engine_version_source" in env) == (expected is not None)


@pytest.mark.parametrize("banner", ["unknown simulator", "ngspice-unknown"])
def test_unparseable_worker_banner_cannot_attribute_a_version(banner):
    env = _offhost(_banner_block("ok", banner, "ok"))
    assert env.get("engine_version") is None
    assert "engine_version_source" not in env


def test_conflicting_worker_digests_block_a_shared_banner():
    members = [_banner_block("ok", "ngspice-46", "ok") for _ in range(2)]
    for member, digest in zip(members, ["a" * 64, "b" * 64], strict=True):
        member["worker_environment"]["simulator"]["binary_sha256"] = digest
    env = _offhost({"fleet": members})
    assert env["engine_build"]["probe"] == "disagreement"
    assert env.get("engine_version") is None
