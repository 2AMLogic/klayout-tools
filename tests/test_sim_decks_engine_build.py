"""The worker's ngspice binary on a batch deck-list report (issue #11629).

A corner report names the binary that ran on the worker twice --
`environment.remote.worker_environment.simulator.binary_sha256` and
`environment.engine_build.binary_sha256` -- and a deck-list report named it
not at all: the job's capture was told to skip the hash and the collector
stripped one if it came. A harness that ships its own decks needs the same
evidence to tell "same deck, different engine build" from "different deck",
and re-expressing the campaign as corners would change the artifact.

Every test here is offline: the end-to-end cases run `sim.run_sim(...,
backend="batch")` against `test_sim_decks`'s fake fleet, which executes the
staged worker request locally and writes a faked worker capture beside the
collected report. The real capture program is exercised through the job's
own shell against a stub executable whose hash is computed independently.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from klayout_tools import sim, sim_batch, sim_decks, sim_decks_batch
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_worker_engine_build import apply_deck_engine_build
from test_sim_decks import (
    TestBatchAsync,
    _FakeFleet,
    batch_deck_request,
    deck_request,
    run_local,
    write_request,
)
from test_sim_decks import install_fake_batch as _install_fake_batch
from test_sim_decks_batch_split import (
    _install,
    _MultiFleet,
    _request,
    _run,
    _staged_ids,
)
from test_sim_decks_worker_env import _IMAGE_CAPTURE, _CapturingFleet

_WORKER_BANNER = "ngspice-46 worker build\nfeatures: osdi"
_ABSENT = object()

#: What a report without a usable worker capture carries: no observed
#: banner, no probe code, and nothing borrowed from the submitter.
_ABSENT_BUILD = {
    "version_banner": None,
    "binary_sha256": None,
    "probe": "absent",
    "reason": "the worker reported no --version banner",
}

#: The worker's banner without a usable hash: still evidence of the build,
#: never a digest.
_BANNER_ONLY = {
    "version_banner": _WORKER_BANNER,
    "binary_sha256": None,
    "probe": "ok",
    "reason": None,
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stub(path: Path, banner: str) -> str:
    """An executable printing `banner`; its digest, computed independently of
    the capture program under test."""
    path.write_text(f"#!/bin/sh\nprintf '{banner}\\n'\n", encoding="utf-8")
    path.chmod(0o755)
    return _sha256(path)


def _capture(digest=_ABSENT, banner=_WORKER_BANNER, **simulator) -> dict:
    """`_IMAGE_CAPTURE` with the worker's simulator block overridden;
    `digest` is the executable hash the worker observed, `_ABSENT` for a
    capture that carries none (a runner image whose client predated this)."""
    doc = copy.deepcopy(_IMAGE_CAPTURE)
    doc["simulator"].update({"version_banner": banner, **simulator})
    if digest is not _ABSENT:
        doc["simulator"]["binary_sha256"] = digest
    return doc


def _omits_digest(command: str) -> bool:
    """Whether a job command passes ``--omit-binary-digest`` to the capture.
    Argument-shaped, because the capture program's own source names the flag
    inside its quoted text."""
    return " --omit-binary-digest " in command


def _engine_build(report) -> dict:
    return report["environment"]["engine_build"]


def _worker_digest(report) -> str | None:
    worker = report["environment"]["remote"]["worker_environment"]
    return (worker["simulator"] or {}).get("binary_sha256")


# --------------------------------------------------------------------------- #
# The job: the capture digests the executable for a deck list
# --------------------------------------------------------------------------- #


class TestJobCapture:
    def test_deck_job_command_does_not_omit_the_digest(self):
        request = {"models": {"pdk": "sky130A"}, "options": {}}
        decks = {"engine": "ngspice", "decks": [{"id": "d0"}], **request}
        cmd = sim_decks_batch._deck_batch_command("enforce", decks, [])
        assert "worker_environment.json" in cmd
        assert not _omits_digest(cmd)

    def test_xyce_job_command_still_omits_the_digest(self):
        xyce = {"engine": "xyce", "options": {"ngspice_binary": "xyce"}}
        assert _omits_digest(sim_batch._worker_capture_command(xyce))

    def test_real_capture_hashes_the_selected_executable_for_a_deck_list(
        self, tmp_path
    ):
        """The generated preflight, run as the job runs it, digests the
        executable it selected -- not one named by the submitter -- and the
        collector keeps that digest for a request carrying `decks`."""
        worker_stub = tmp_path / "worker-ngspice"
        digest = _stub(worker_stub, "ngspice-46 worker build")
        _, worker_request = sim_decks.stage_deck_job(
            deck_request(tmp_path), request_dir=str(tmp_path)
        )
        assert worker_request["engine"] == "ngspice" and worker_request["decks"]
        worker_request["options"]["ngspice_binary"] = str(worker_stub)
        command = sim_batch._worker_capture_command(worker_request, [])

        subprocess.run(
            ["sh", "-c", command],
            env={**os.environ, "EDA_OUTPUT_DIR": str(tmp_path)},
            check=True,
        )

        captured = json.loads((tmp_path / "worker_environment.json").read_text())
        assert captured["simulator"]["binary_sha256"] == digest
        assert captured["simulator"]["binary_source"] == "request"
        collected = sim_batch._read_worker_environment(str(tmp_path), worker_request)
        assert collected["capture"] == "ok"
        assert collected["simulator"]["binary_sha256"] == digest


# --------------------------------------------------------------------------- #
# One job, collected
# --------------------------------------------------------------------------- #


def _run_captured(tmp_path, monkeypatch, capture, request=None, outdir="out"):
    """One blocking batch job whose worker wrote ``capture`` (``None``: none at
    all); the report, and the fleet that holds the job's submitted spec."""
    request = request or batch_deck_request(tmp_path)
    if capture is None:
        fleet = _FakeFleet({"state": "done", "exit_code": "0"})
    else:
        fleet = _CapturingFleet({"state": "done", "exit_code": "0"}, capture)
    _install_fake_batch(monkeypatch, fleet)
    return run_local(tmp_path, request, outdir=outdir), fleet


def _uploaded_request(fleet) -> dict:
    """The worker request of the one job the fake fleet was given."""
    return json.loads(
        next(i.content for i in fleet.spec.inputs if i.name == "request.json")
    )


def test_collected_report_names_the_workers_binary_not_the_submitters(
    tmp_path, monkeypatch
):
    """The whole gap in one report: the worker's hash at both paths, the
    submitter's binary nowhere, and the supplied deck bytes still what the
    job was given."""
    request = batch_deck_request(tmp_path)
    submitter_stub = Path(request["options"]["ngspice_binary"])
    worker_stub = tmp_path / "worker-ngspice"
    worker_digest = _stub(worker_stub, "ngspice-46 worker build")
    assert worker_digest != _sha256(submitter_stub)
    before = sim_decks.stage_deck_job(request, request_dir=str(tmp_path))[1]

    report, fleet = _run_captured(tmp_path, monkeypatch, _capture(worker_digest))

    assert report["status"] == "pass"
    assert report["backend"] == "batch"
    assert report["environment"]["engine_host"] == "worker"
    assert _worker_digest(report) == worker_digest
    assert _engine_build(report) == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": worker_digest,
        "probe": "ok",
        "reason": None,
    }
    environment = report["environment"]
    assert "client_engine_build" not in environment
    assert "engine_build_comparison" not in environment["remote"]["worker_environment"]
    assert str(worker_stub) not in json.dumps(environment)
    assert str(submitter_stub) not in json.dumps(environment)
    # The job hashes the executable; the request still carries the supplied
    # deck bytes, staged exactly as before.
    assert not _omits_digest(fleet.spec.cmd)
    uploaded = _uploaded_request(fleet)
    assert uploaded["decks"] == before["decks"]
    assert uploaded["options"]["ngspice_binary"] == str(submitter_stub)


def test_attach_reads_the_same_digest_from_the_same_artifacts(tmp_path, monkeypatch):
    """`--attach <job id>` and the blocking run collect identically: one
    digest, from the worker's capture either way."""
    digest = "a" * 64
    TestBatchAsync.install(
        monkeypatch,
        _CapturingFleet({"state": "done", "exit_code": "0"}, _capture(digest)),
    )
    request = batch_deck_request(tmp_path)
    submitted = TestBatchAsync.run(
        tmp_path, request, submit_only=True, artifacts_dir=str(tmp_path / "out")
    )

    attached = TestBatchAsync.run(
        tmp_path,
        request,
        attach_job_id=submitted["job_id"],
        artifacts_dir=str(tmp_path / "attached"),
    )
    blocking = TestBatchAsync.run(
        tmp_path, request, artifacts_dir=str(tmp_path / "blocking")
    )
    for report in (attached, blocking):
        assert _worker_digest(report) == digest
        assert _engine_build(report) == {
            "version_banner": _WORKER_BANNER,
            "binary_sha256": digest,
            "probe": "ok",
            "reason": None,
        }
        assert "client_engine_build" not in report["environment"]


@pytest.mark.parametrize(
    ("capture", "expected"),
    [
        (_capture(), _BANNER_ONLY),
        (_capture(None), _BANNER_ONLY),
        (_capture("g" * 64), _BANNER_ONLY),
        (_capture("a" * 63), _BANNER_ONLY),
        (_capture(123), _BANNER_ONLY),
        (
            _capture(
                selected_path=None, version_banner=None, version_probe="unavailable"
            ),
            {
                "version_banner": None,
                "binary_sha256": None,
                "probe": "unavailable",
                "reason": "the worker's --version probe reported 'unavailable'",
            },
        ),
        (
            _capture(_ABSENT, version_banner=None, version_probe="timeout"),
            {
                "version_banner": None,
                "binary_sha256": None,
                "probe": "timeout",
                "reason": "the worker's --version probe reported 'timeout'",
            },
        ),
        (None, _ABSENT_BUILD),
        ("{nope", _ABSENT_BUILD),
    ],
    ids=[
        "legacy-capture",
        "hash-failed",
        "non-hex",
        "short",
        "not-a-string",
        "unresolved-executable",
        "probe-timeout",
        "absent",
        "malformed",
    ],
)
def test_unavailable_evidence_leaves_the_digest_null_and_the_job_passing(
    tmp_path, monkeypatch, capture, expected
):
    """Nothing here is substituted: no client hash, no invented banner. The
    banner a capture does have is still reported, and the job's own outcome
    is untouched."""
    report, _ = _run_captured(tmp_path, monkeypatch, capture)
    assert report["status"] == "pass"
    assert _engine_build(report) == expected
    assert "client_engine_build" not in report["environment"]
    assert _worker_digest(report) is None


def test_a_malformed_digest_is_dropped_from_the_simulator_block(tmp_path, monkeypatch):
    report, _ = _run_captured(tmp_path, monkeypatch, _capture("not-a-digest"))
    assert _worker_digest(report) is None
    assert _engine_build(report)["version_banner"] == _WORKER_BANNER


def test_upper_case_digests_are_normalised(tmp_path, monkeypatch):
    report, _ = _run_captured(tmp_path, monkeypatch, _capture("A" * 64))
    assert _worker_digest(report) == "a" * 64
    assert _engine_build(report)["binary_sha256"] == "a" * 64


def test_a_local_deck_report_still_carries_no_engine_build(tmp_path):
    """Nothing ran off-host, so nothing was captured and no probe was spent."""
    report = run_local(tmp_path, deck_request(tmp_path))
    assert report["backend"] == "local"
    assert "engine_build" not in report["environment"]
    assert "client_engine_build" not in report["environment"]


# --------------------------------------------------------------------------- #
# `apply_deck_engine_build` directly
# --------------------------------------------------------------------------- #


def _block(digest=_ABSENT, banner=_WORKER_BANNER, capture="ok"):
    simulator = {"version_banner": banner, "version_probe": "ok"}
    if digest is not _ABSENT:
        simulator["binary_sha256"] = digest
    return {"worker_environment": {"capture": capture, "simulator": simulator}}


def _split(*blocks) -> dict:
    return {
        "provider": "aws-batch-fleet",
        "split": True,
        "shard_count": len(blocks),
        "shards": [{"index": n, "remote": block} for n, block in enumerate(blocks)],
    }


@pytest.mark.parametrize(
    "remote", [None, {}, "nonsense", [], {"shards": []}, {"shards": ["x", None]}]
)
def test_without_a_usable_capture_the_build_is_absent(remote):
    environment = {"remote": remote}
    apply_deck_engine_build(environment)
    assert environment == {"remote": remote, "engine_build": _ABSENT_BUILD}


def test_a_malformed_capture_counts_as_no_evidence():
    environment = {"remote": _block(capture="malformed")}
    apply_deck_engine_build(environment)
    assert environment["engine_build"] == _ABSENT_BUILD


def test_a_shard_that_ran_nothing_blocks_the_run_level_build():
    """A held-back or failed shard observed nothing, so the run cannot say
    every shard ran one build -- while the shard that did run keeps its own."""
    environment = {"remote": _split(_block("a" * 64), {"worker_environment": None})}
    apply_deck_engine_build(environment)
    assert environment["engine_build"] == {
        "version_banner": None,
        "binary_sha256": None,
        "probe": "disagreement",
        "reason": "the sharded members did not report the same banner",
    }
    shards = environment["remote"]["shards"]
    assert _shard_digest(shards[0]) == "a" * 64
    assert shards[1]["remote"]["worker_environment"] is None


# --------------------------------------------------------------------------- #
# A split run
# --------------------------------------------------------------------------- #


class _ShardCapturingFleet(_MultiFleet):
    """`_MultiFleet`, plus the worker capture of each shard -- chosen by the
    shard's first deck id -- written beside its collected report, as the
    job's own preflight leaves it. `None` writes no capture at all."""

    def __init__(self, captures: dict[str, dict | None]):
        super().__init__()
        self.captures = captures

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        capture = self.captures[_staged_ids(self.specs[job_id])[0]]
        if capture is not None:
            (Path(local_dir) / sb.BATCH_WORKER_ENVIRONMENT_FILENAME).write_text(
                json.dumps(capture), encoding="utf-8"
            )


def _run_split(tmp_path, monkeypatch, captures):
    """A four-deck list in two shards under the given per-first-deck captures."""
    fleet = _ShardCapturingFleet(captures)
    _install(monkeypatch, fleet)
    request = _request(tmp_path, count=4)
    report = _run(tmp_path, request, max_units_per_job=2)
    shards = report["environment"]["remote"]["shards"]
    assert report["environment"]["remote"]["shard_count"] == 2
    assert [s["state"] for s in shards] == ["collected", "collected"]
    return request, report, shards


def _shard_digest(shard) -> str | None:
    simulator = shard["remote"]["worker_environment"]["simulator"]
    return simulator.get("binary_sha256")


def test_split_run_agrees_on_one_digest_and_keeps_it_beside_each_shard(
    tmp_path, monkeypatch
):
    """Blocking collection and `--attach <shard map>` read the same run-level
    digest, reported only because both shards observed the same one."""
    request, report, shards = _run_split(
        tmp_path, monkeypatch, {"d0": _capture("a" * 64), "d2": _capture("A" * 64)}
    )
    assert _engine_build(report) == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": "a" * 64,
        "probe": "ok",
        "reason": None,
    }
    assert [_shard_digest(s) for s in shards] == ["a" * 64, "a" * 64]
    assert "client_engine_build" not in report["environment"]

    map_path = str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
    path = write_request(tmp_path, request)
    attached = sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        attach_job_id=map_path,
        max_units_per_job=2,
    )
    assert attached["status"] == "pass"
    assert _engine_build(attached) == _engine_build(report)
    assert [_shard_digest(s) for s in attached["environment"]["remote"]["shards"]] == [
        "a" * 64,
        "a" * 64,
    ]


def test_split_run_with_different_digests_under_one_banner_reports_disagreement(
    tmp_path, monkeypatch
):
    """The case a banner cannot see: two builds of one version ran the two
    shards. The run says so; each shard still names its own binary."""
    _, report, shards = _run_split(
        tmp_path, monkeypatch, {"d0": _capture("a" * 64), "d2": _capture("b" * 64)}
    )
    assert _engine_build(report) == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": None,
        "probe": "disagreement",
        "reason": "the sharded members reported different binary digests",
    }
    assert [_shard_digest(s) for s in shards] == ["a" * 64, "b" * 64]
    assert report["status"] == "pass"


def test_split_run_with_one_shard_missing_its_hash_has_no_run_level_digest(
    tmp_path, monkeypatch
):
    """One shard's runner image predates the capture: its banner agrees, so
    the banner is reported, but the run claims no digest it cannot back."""
    _, report, shards = _run_split(
        tmp_path, monkeypatch, {"d0": _capture("a" * 64), "d2": _capture()}
    )
    assert _engine_build(report) == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": None,
        "probe": "ok",
        "reason": None,
    }
    assert _shard_digest(shards[0]) == "a" * 64
    assert "binary_sha256" not in shards[1]["remote"]["worker_environment"]["simulator"]


def test_split_run_with_a_failed_shard_reports_no_run_level_digest(
    tmp_path, monkeypatch
):
    """A shard that never launched observed nothing, so the run-level build
    is withheld even though the shard that ran reports a digest."""
    fleet = _ShardCapturingFleet({"d0": _capture("a" * 64), "d2": _capture("a" * 64)})
    _install(monkeypatch, fleet)
    real_submit = fleet.submit

    def submit(config, job_id, spec, **kw):
        if _staged_ids(spec) == ["d0", "d1"]:
            raise sb.BatchError("boom", code="batch_submit_failed")
        real_submit(config, job_id, spec, **kw)

    monkeypatch.setattr(sb, "submit_job", submit)
    report = _run(tmp_path, _request(tmp_path, count=4), max_units_per_job=2)
    shards = report["environment"]["remote"]["shards"]
    assert [s["state"] for s in shards] == ["failed", "collected"]
    assert _engine_build(report) == {
        "version_banner": None,
        "binary_sha256": None,
        "probe": "disagreement",
        "reason": "the sharded members did not report the same banner",
    }
    assert shards[0]["remote"]["worker_environment"] is None
    assert _shard_digest(shards[1]) == "a" * 64
