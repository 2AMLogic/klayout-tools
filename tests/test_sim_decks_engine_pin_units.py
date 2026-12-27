"""An off-host engine pin applies to every collected deck, including cached ones."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_pin_settle
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_sim_batch_async import _stderr_json
from test_sim_decks import batch_deck_request, write_request
from test_sim_decks_batch_split import (
    _install,
    _install_and_fleet,
    _MultiFleet,
    _staged_ids,
)


def _write_deck(root, unit_id, version):
    banner = f"ngspice-{version}" if version is not None else "unknown build"
    (root / f"{unit_id}.spice").write_text(f"* {banner}\n.end\n")


def _request(tmp_path, versions, pin="46"):
    decks = []
    for unit_id, version in versions.items():
        _write_deck(tmp_path, unit_id, version)
        decks.append({"id": unit_id, "deck": f"{unit_id}.spice"})
    request = batch_deck_request(tmp_path, decks=decks, engine_version=pin)
    # Each run prints the banner in its deck. The fallback --version probe
    # prints nothing, as on a worker that cannot identify the binary.
    Path(request["options"]["ngspice_binary"]).write_text(
        '#!/bin/sh\nif [ "$1" = "-b" ]; then cat "$2"; fi\n'
    )
    return str(write_request(tmp_path, request))


def _refused(capsys, path, outdir, code, *flags):
    exit_code = main(["sim", path, "--format", "json", "-o", str(outdir), *flags])
    assert exit_code == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == code
    kept = outdir / "report.unvouched.json"
    assert error["collected_report"] == str(kept)
    return json.loads(kept.read_text()), error["message"]


@pytest.mark.parametrize("split", [False, True], ids=["single-job", "split"])
@pytest.mark.parametrize("wrong", ["a", "b"], ids=["mismatch-first", "mismatch-last"])
def test_mismatching_deck_refuses_the_collected_report(
    tmp_path, monkeypatch, capsys, wrong, split
):
    fleet = _install_and_fleet(monkeypatch)
    versions = dict.fromkeys(("a", "b"), "47")
    versions[wrong] = "42"
    path = _request(tmp_path, versions, pin=">=46")
    flags = ("--max-units-per-job", "1") if split else ()

    report, message = _refused(
        capsys, path, tmp_path / "out", "engine_version_unmet", *flags
    )

    assert len(fleet.specs) == (2 if split else 1)
    assert [(u["id"], u["engine_version"]) for u in report["units"]] == list(
        versions.items()
    )
    assert f"deck {wrong!r}" in message and "found ngspice 42" in message


@pytest.mark.parametrize("cached,rerun", [("a", "b"), ("b", "a")])
def test_resume_checks_the_cached_deck_against_the_pin(
    tmp_path, monkeypatch, capsys, cached, rerun
):
    _install_and_fleet(monkeypatch)
    path = _request(tmp_path, {"a": "42", "b": "42"})
    outdir = tmp_path / "out"
    _refused(capsys, path, outdir, "engine_version_unmet")
    # Changing one deck invalidates just its completion record.
    _write_deck(tmp_path, rerun, "46")

    report, message = _refused(capsys, path, outdir, "engine_version_unmet", "--resume")

    assert report["environment"]["engine_version"] == "46"
    assert {u["id"]: (u["resumed"], u["engine_version"]) for u in report["units"]} == {
        cached: (True, "42"),
        rerun: (False, "46"),
    }
    assert f"deck {cached!r}" in message


def test_passing_deck_without_a_version_refuses_the_report(
    tmp_path, monkeypatch, capsys
):
    _install_and_fleet(monkeypatch)
    path = _request(tmp_path, {"a": None, "b": "46"})

    report, message = _refused(
        capsys, path, tmp_path / "out", "engine_version_unreported"
    )

    assert [(u["status"], u["engine_version"]) for u in report["units"]] == [
        ("pass", None),
        ("pass", "46"),
    ]
    assert "deck 'a'" in message


@pytest.mark.parametrize(
    ("exit_code", "timed_out", "status"),
    [(1, False, "error"), (None, True, "timeout")],
)
def test_a_failed_engine_run_with_no_version_cannot_satisfy_a_pin(
    exit_code, timed_out, status
):
    unit = {"id": "a", "status": status, "exit_code": exit_code, "timed_out": timed_out}
    report = {"environment": {"engine_version": "46"}, "units": [unit]}
    with pytest.raises(SimError) as exc:
        sim_pin_settle.settle_deck_engine_version_pin(
            (46,), "batch", report, False, False
        )
    assert exc.value.code == "engine_version_unreported"


def test_compatible_versions_and_an_unstarted_unit_satisfy_the_pin():
    units = [
        {"id": "a", "status": "error", "exit_code": None, "timed_out": False},
        {"id": "b", "status": "pass", "engine_version": "46"},
        {"id": "c", "status": "pass", "engine_version": "46.1"},
    ]
    report = {"environment": {"engine_version": "46"}, "units": units}
    sim_pin_settle.settle_deck_engine_version_pin((46,), "batch", report, False, False)


def test_a_known_mismatch_takes_precedence_over_a_missing_version():
    units = [
        {"id": "a", "status": "pass", "engine_version": None},
        {"id": "b", "status": "pass", "engine_version": "46"},
        {"id": "c", "status": "pass", "engine_version": "42"},
    ]
    report = {"environment": {"engine_version": "46"}, "units": units}
    with pytest.raises(SimError, match="found ngspice 42") as exc:
        sim_pin_settle.settle_deck_engine_version_pin(
            (46,), "batch", report, False, False
        )
    assert exc.value.code == "engine_version_unmet"


class _OneJobRefusesPin(_MultiFleet):
    """The job holding deck ``refused`` ends on its runner's own pin refusal,
    before any engine run; every other job runs and reports as usual."""

    def __init__(self, refused):
        super().__init__()
        self.refused = refused

    def _refuses(self, job_id):
        return self.refused in _staged_ids(self.specs[job_id])

    def poll(self, config, job_id, **kwargs):
        if self._refuses(job_id):
            return {"state": "failed", "exit_code": "1"}
        return super().poll(config, job_id, **kwargs)

    def collect(self, config, job_id, local_dir, **kwargs):
        if not self._refuses(job_id):
            return super().collect(config, job_id, local_dir, **kwargs)
        error = {
            "command": "sim",
            "message": "pinned simulator unavailable on this runner",
            "code": "engine_version_unmet",
        }
        Path(local_dir, sb.BATCH_REPORT_FILENAME).write_text(
            json.dumps({"schema_version": 1, "error": error})
        )


@pytest.mark.parametrize("refused", ["a", "b"], ids=["refusal-first", "refusal-last"])
def test_a_runner_pin_refusal_outweighs_another_jobs_matching_version(
    tmp_path, monkeypatch, capsys, refused
):
    _install(monkeypatch, _OneJobRefusesPin(refused))
    path = _request(tmp_path, {"a": "46", "b": "46"})

    report, message = _refused(
        capsys,
        path,
        tmp_path / "out",
        "engine_version_unmet",
        "--max-units-per-job",
        "1",
    )

    assert report["environment"]["engine_version"] == "46"
    assert f"deck {refused!r}" in message
    assert "runner_code: engine_version_unmet" in message


class _RetypedVersionFleet(_MultiFleet):
    """The collected report carries ``value`` where a version string belongs."""

    def __init__(self, block, value):
        super().__init__()
        self.block, self.value = block, value

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        path = Path(local_dir, sb.BATCH_REPORT_FILENAME)
        report = json.loads(path.read_text())
        target = report["units"][-1] if self.block == "unit" else report["environment"]
        target["engine_version"] = self.value
        path.write_text(json.dumps(report))


@pytest.mark.parametrize("value", [42, 46.0, ["46"], {"major": 46}, False])
@pytest.mark.parametrize("block", ["unit", "environment"])
def test_an_ill_typed_version_is_a_structured_refusal(
    tmp_path, monkeypatch, capsys, block, value
):
    _install(monkeypatch, _RetypedVersionFleet(block, value))
    path = _request(tmp_path, {"a": "46", "b": "46"})

    report, message = _refused(capsys, path, tmp_path / "out", "engine_version_unmet")

    kept = report["units"][-1] if block == "unit" else report["environment"]
    assert kept["engine_version"] == value
    assert f"unparseable ngspice version {value!r}" in message
