"""Tests for `klt lvs --backend batch` (issue #10076,
`src/klayout_tools/lvs_batch.py`).

Hermetic like `tests/test_drc_batch.py`: every `aws` / launch-script call
goes through a fake command runner. Unlike a canned answer, the fake here
*executes* the job: on launch it unpacks the uploaded `tree.tar.gz` into a
git-less scratch "runner" directory and runs the real
`klt lvs request.json --format json` there in-process, so the acceptance
cases compare a genuine runner-side report -- collected and bound back to the
caller's checkout -- against a local run on the same committed inputs
(`tests/lvs_batch_support.py`). The live fleet run is a separate,
operator-gated step and is not exercised here.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tarfile
from pathlib import Path

import pytest

from helpers.fake_s3_batch import FakeS3BatchRunner
from klayout_tools import _provenance, sim_batch
from klayout_tools import env_provenance as ep
from klayout_tools import lvs_batch as lb
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from lvs_batch_support import STREAMS, build_repo

FAKE_BUCKET = "fake-batch-jobs-000000000000"
CLIENT_VERSION = "0.7.0"


class _ExecutingRunner(FakeS3BatchRunner):
    """Runs the uploaded job's `klt lvs request.json` locally at launch, then
    answers status/collect from that run -- exit 3/4 finish ``done`` as the
    real job command's ``case $rc in 3|4) rc=0`` makes them."""

    #: Exceptions that stand for the runner's ``timeout`` killing ``klt lvs``
    #: mid-run: the job fails with exit 124 and no report.
    killed_by: tuple[type[BaseException], ...] = ()

    def __init__(self, keep_dir: Path, runner_dir: Path) -> None:
        super().__init__(keep_dir)
        self.runner_dir = runner_dir
        self.runner_requests: list[dict] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "launch" in argv and "--apply" in argv and not self._is_failing(argv):
            self._execute()
        return super().__call__(argv, timeout_s)

    def _is_failing(self, argv: list[str]) -> bool:
        joined = " ".join(argv)
        return any(key in joined for key in self.failures)

    def _execute(self) -> None:
        tree = self.runner_dir / "tree"
        shutil.rmtree(tree, ignore_errors=True)
        tree.mkdir(parents=True)
        with tarfile.open(self.uploads[lb.BATCH_TREE_FILENAME]) as archive:
            archive.extractall(tree, filter="data")
        self.runner_requests.append(
            json.loads((tree / lb.BATCH_REQUEST_FILENAME).read_text(encoding="utf-8"))
        )
        out, err = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        previous = os.environ.get(lb.BACKEND_ENV)
        os.environ[lb.BACKEND_ENV] = "local"
        outputs = self.runner_dir / "outputs"
        shutil.rmtree(outputs, ignore_errors=True)
        outputs.mkdir()
        try:
            os.chdir(tree)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = main(["lvs", lb.BATCH_REQUEST_FILENAME, "--format", "json"])
                except self.killed_by:
                    rc = 124
        finally:
            os.chdir(cwd)
            if previous is None:
                os.environ.pop(lb.BACKEND_ENV, None)
            else:
                os.environ[lb.BACKEND_ENV] = previous
        job_rc = 0 if rc in (0, 3, 4) else rc
        self.statuses = [
            json.dumps(
                {
                    "job_id": "klt-lvs-fake",
                    "state": "done" if job_rc == 0 else "failed",
                    "exit_code": str(job_rc),
                    "instance_id": "i-0fake",
                    "region": "us-east-1",
                }
            )
        ]
        self.outputs = {
            "report.json": out.getvalue(),
            "stderr.log": err.getvalue(),
            "tree_root.txt": f"{tree}\n{tree}\n",
            "runner_identity.json": json.dumps(
                {
                    "runner_klt_version": CLIENT_VERSION,
                    "client_klt_version": CLIENT_VERSION,
                }
            ),
        }


@pytest.fixture
def repo(tmp_path) -> Path:
    """A committed checkout holding the three streams and their inputs."""
    return build_repo(tmp_path / "repo")


@pytest.fixture
def fake(tmp_path, monkeypatch) -> _ExecutingRunner:
    script = tmp_path / "batch-fleet-provision.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    monkeypatch.setenv(sim_batch.PROVISION_SCRIPT_ENV, str(script))
    monkeypatch.setenv(sim_batch.BUCKET_ENV, FAKE_BUCKET)
    monkeypatch.setenv(sim_batch.REGION_ENV, "us-east-1")
    for name in (lb.BACKEND_ENV, sim_batch.PROFILE_ENV, sim_batch.MAX_JOB_SECONDS_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_provenance, "klt_version", lambda: CLIENT_VERSION)
    keep = tmp_path / "uploads"
    keep.mkdir()
    runner = _ExecutingRunner(keep, tmp_path / "runner")
    monkeypatch.setattr(sim_batch, "_run_subprocess", runner)
    return runner


def _envelope(stderr: str) -> str:
    """The error envelope in ``stderr``: its last JSON document, after any
    diagnostic line (the submitted job id, a runner stderr tail)."""
    return stderr[stderr.rindex("\n{") + 1 :] if "\n{" in stderr else stderr


def _run(capsys, argv: list[str]) -> tuple[int, dict]:
    rc = main(argv)
    captured = capsys.readouterr()
    text = captured.out if rc != 1 else _envelope(captured.err)
    return rc, json.loads(text)


def _doc(repo, stream: str = "pads") -> Path:
    return repo / f"lvs-{stream}.json"


def _batch(repo, *extra: str, stream: str = "pads") -> list[str]:
    return [
        "lvs",
        str(_doc(repo, stream)),
        "--backend",
        "batch",
        "--format",
        "json",
        *extra,
    ]


def _local(repo, stream: str = "pads") -> list[str]:
    return ["lvs", str(_doc(repo, stream)), "--format", "json"]


def _matches_local(report: dict, local: dict) -> bool:
    """Whether ``report`` equals the local run's ``local`` report field for
    field, except for what differs between any two runs of one request:
    ``environment.remote`` (where it ran) and ``timing`` (its wall seconds,
    issue #11432)."""

    def stable(run: dict) -> dict:
        environment = {k: v for k, v in run["environment"].items() if k != "remote"}
        return {**run, "environment": environment, "timing": None}

    return stable(report) == stable(local)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------------------------------- #
# The falsifiable acceptance cases: parity, binding, drift
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("stream", "expected_rc"), STREAMS)
def test_batch_report_matches_local(repo, fake, capsys, stream, expected_rc) -> None:
    """The runner's report, collected, is the local run's report field for
    field (verdict, power findings, every digest and envelope) plus
    ``environment.remote``; the exit codes agree. The default backend is
    local: the control run touches no transport."""
    local_rc, local = _run(capsys, _local(repo, stream))
    assert fake.calls == []
    assert local_rc == expected_rc

    batch_rc, batch = _run(capsys, _batch(repo, stream=stream))

    assert batch_rc == expected_rc
    assert _matches_local(batch, local)
    # Issue #11432: both timed the same stages; the seconds are per run.
    assert set(local["timing"]) == set(batch["timing"])
    assert "extract_layout" in batch["timing"]["stages"]
    assert batch["status"] == local["status"]
    assert (
        batch["power_connectivity"]["status"] == local["power_connectivity"]["status"]
    )
    assert batch["provenance"]["deck"] == local["provenance"]["deck"]
    remote = batch["environment"]["remote"]
    assert remote["job_id"].startswith("klt-lvs-")
    assert remote["batch_root"] == str(repo)
    assert remote["timeout_s"] == lb.DEFAULT_TIMEOUT_S


def test_report_binds_the_original_stream_not_an_intermediate_spice(
    repo, fake, capsys
) -> None:
    """The issue's outcome: ``provenance.input`` is the staged stream's
    digest with role ``layout``, and both input envelopes name the caller's
    checkout, so no extracted SPICE has to be committed."""
    rc, report = _run(capsys, _batch(repo))

    assert rc == 0
    assert report["provenance"]["input"] == {
        "content_hash": f"sha256:{_sha256(repo / 'layout' / 'pads.gds')}",
        "role": "layout",
    }
    assert report["environment"]["layout_sha256"] == _sha256(
        repo / "layout" / "pads.gds"
    )
    assert report["environment"]["reference_sha256"] == _sha256(repo / "ref.v")
    assert report["layout"] == {"path": "layout/pads.gds", "scope": "repo"}
    assert report["reference"] == {"path": "ref.v", "scope": "repo"}
    assert report["environment"]["extracted_netlist"] is None
    assert report["reference_conversion"]["pin_order_files"] == [
        {"path": "mylib.spice", "scope": "repo"}
    ]
    assert report["provenance"]["pin_order_sources"][0]["path"] == {
        "path": "mylib.spice",
        "scope": "repo",
    }
    assert report["abstract_cell_lef"] == ["mylib.lef"]


def test_cheap_check_verifies_the_report_then_reports_drift(repo, fake, capsys) -> None:
    """``klt lvs --check`` of the collected report verifies every input on
    this checkout, and reports drift once the stream changes."""
    out = repo / "lvs-report.json"
    rc, report = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 0
    assert json.loads(out.read_text(encoding="utf-8")) == report

    rc, checked = _run(capsys, ["lvs", "--check", str(out), "--format", "json"])
    assert rc == 0, checked
    assert checked["status"] == "match"
    assert [check["field"] for check in checked["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
        "provenance.pin_order_sources[0].sha256",
        "provenance.deck.content_hash",
    ]
    assert all(check["match"] for check in checked["checks"])

    with (repo / "layout" / "pads.gds").open("ab") as handle:
        handle.write(b"edited after the compare")

    rc, checked = _run(capsys, ["lvs", "--check", str(out), "--format", "json"])
    assert rc == 3
    assert checked["status"] == "drifted"
    (layout,) = [c for c in checked["checks"] if not c["match"]]
    assert layout["field"] == "environment.layout_sha256"


def test_signoff_verifies_the_input_then_reports_stale_evidence(
    repo, fake, capsys, monkeypatch, tmp_path
) -> None:
    """T1 item 4 of a committed batch report grades ``input_verified``, and
    ``stale_evidence`` once the stream drifts -- the
    ``tests/test_signoff_lvs_layout_drift.py`` harness."""
    out = repo / "lvs-report.json"
    rc, _ = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 0
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    def item4() -> dict:
        graded = build_tier_report(
            {"block": "demo", "kind": "analog", "evidence": {"4": str(out)}}
        )
        return next(item for item in graded["items"] if item["id"] == 4)

    assert (item4()["status"], item4()["citation"]["input_verified"]) == ("met", True)
    with (repo / "layout" / "pads.gds").open("ab") as handle:
        handle.write(b"edited after the compare")
    drifted = item4()
    assert (drifted["status"], drifted["reason"]) == ("unmet", "stale_evidence")


def test_inconclusive_keeps_its_exit_code(
    repo, fake, capsys, monkeypatch, tmp_path
) -> None:
    """Exit 3/4 are verdicts the job finishes ``done`` with; the client
    recomputes the CLI exit code from the collected ``status``. The
    mismatch case runs for real above (``pads-swap-y``); an inconclusive
    report is answered by a non-executing runner, as a runner whose compare
    exhausted its combine budget would."""
    rc, _ = _run(capsys, _batch(repo))
    assert rc == 0
    keep = tmp_path / "uploads-canned"
    keep.mkdir()
    canned = FakeS3BatchRunner(keep, job_id="klt-lvs-canned")
    raw = json.loads(fake.outputs["report.json"])
    canned.outputs = {
        **fake.outputs,
        "report.json": json.dumps({**raw, "status": "inconclusive"}),
    }
    monkeypatch.setattr(sim_batch, "_run_subprocess", canned)

    rc, inconclusive = _run(capsys, _batch(repo))

    assert rc == 4, inconclusive
    assert inconclusive["status"] == "inconclusive"
    assert inconclusive["environment"]["remote"]["state"] == "done"


# --------------------------------------------------------------------------- #
# The input chain's integrity
# --------------------------------------------------------------------------- #


def test_report_whose_layout_digest_disagrees_with_the_staged_stream_is_refused(
    repo, fake, capsys
) -> None:
    """A collected report that does not describe the uploaded bytes is never
    a verdict: the stream edited on the runner side, or a report from
    another job, fails collection with its own code and nothing written."""
    out = repo / "lvs-report.json"
    real_execute = fake._execute

    def _tampered() -> None:
        real_execute()
        report = json.loads(fake.outputs["report.json"])
        report["provenance"]["input"]["content_hash"] = "sha256:" + "0" * 64
        fake.outputs["report.json"] = json.dumps(report)

    fake._execute = _tampered
    rc, error = _run(capsys, _batch(repo, "-o", str(out)))

    assert rc == 1
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert error["error"]["job_id"].startswith("klt-lvs-")
    assert "does not describe the staged inputs" in error["error"]["message"]
    assert error["error"]["input_mismatches"] == [
        "provenance.input.content_hash is not the digest of the staged layout/pads.gds"
    ]
    assert "no local fallback" in error["error"]["message"]
    assert not out.exists()


@pytest.mark.parametrize(
    ("field", "value", "problem"),
    [
        ("layout_sha256", "0" * 64, "environment.layout_sha256"),
        ("reference_sha256", "0" * 64, "environment.reference_sha256"),
    ],
)
def test_every_pinned_input_is_checked_against_the_staged_bytes(
    repo, fake, capsys, field, value, problem
) -> None:
    real_execute = fake._execute

    def _tampered() -> None:
        real_execute()
        report = json.loads(fake.outputs["report.json"])
        report["environment"][field] = value
        fake.outputs["report.json"] = json.dumps(report)

    fake._execute = _tampered
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert [p.split(" is not")[0] for p in error["error"]["input_mismatches"]] == [
        problem
    ]


def test_pin_order_library_digest_is_checked_too(repo, fake, capsys) -> None:
    real_execute = fake._execute

    def _tampered() -> None:
        real_execute()
        report = json.loads(fake.outputs["report.json"])
        report["provenance"]["pin_order_sources"][0]["sha256"] = "0" * 64
        fake.outputs["report.json"] = json.dumps(report)

    fake._execute = _tampered
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["input_mismatches"] == [
        "provenance.pin_order_sources[0].sha256 is not the digest of the "
        "staged mylib.spice"
    ]


def test_staged_digests_come_from_the_archive_not_the_checkout(repo) -> None:
    """The digests a collected report is checked against are read back from
    the built archive, so a layout edited on this host after the upload
    changes neither the check nor the report."""
    request = json.loads(_doc(repo).read_text())
    tree, runner_request = lb.package(
        request, str(repo), batch_root=None, include=(), exclude=()
    )
    tarball = repo.parent / "tree.tar.gz"
    lb.build_tarball(tree, runner_request, str(tarball))
    before = _sha256(repo / "layout" / "pads.gds")
    with (repo / "layout" / "pads.gds").open("ab") as handle:
        handle.write(b"edited after the upload")

    assert lb.staged_digests(
        str(tarball), ["layout/pads.gds"], err_cls=lb.LvsBatchError
    ) == {"layout/pads.gds": before}
    with pytest.raises(lb.LvsBatchError, match="no layout/missing.gds"):
        lb.staged_digests(
            str(tarball), ["layout/missing.gds"], err_cls=lb.LvsBatchError
        )


# --------------------------------------------------------------------------- #
# The job contract
# --------------------------------------------------------------------------- #


def test_job_command_forces_local_and_treats_verdicts_as_done(
    repo, fake, capsys
) -> None:
    """The job pins the backend to local on the runner, finishes a verdict
    job ``done``, and ships only tracked files."""
    rc, _ = _run(capsys, _batch(repo))
    assert rc == 0
    cmd = fake.job_json["cmd"]
    assert f"{lb.BACKEND_ENV}=local timeout --kill-after=30 3000 klt lvs" in cmd
    assert "case $rc in 3|4) rc=0;; esac" in cmd
    with tarfile.open(fake.uploads[lb.BATCH_TREE_FILENAME]) as archive:
        names = set(archive.getnames())
    assert {"layout/pads.gds", "ref.v", "mylib.spice", "mylib.lef"} <= names
    assert "layout/scratch.gds" not in names
    sent = fake.runner_requests[-1]
    assert sent["layout"]["file"] == "layout/pads.gds"
    assert sent["layout"]["abstract_cell_lef"] == ["mylib.lef"]
    assert sent["reference"]["netlist"] == "ref.v"
    assert sent["reference"]["pin_order_files"] == ["mylib.spice"]
    assert sent["layout"]["abstract_cells"] == ["mylib__pad*"]


def test_default_report_names_no_absolute_host_path(repo, fake, capsys) -> None:
    """As a local run plus ``environment.remote``: the LEF the report names
    as it was read, re-rooted under the caller's checkout (a local run's own
    host path), and ``batch_root`` -- the two a ``--portable-paths`` run
    rewrites below."""
    rc, report = _run(capsys, _batch(repo))
    assert rc == 0
    assert [finding["field"] for finding in ep.find_absolute_path_fields(report)] == [
        "abstracted_cells.0.lef_path",
        "environment.remote.batch_root",
    ]
    assert report["abstracted_cells"][0]["lef_path"] == str(repo / "mylib.lef")
    assert report["environment"]["remote"]["batch_root"] == str(repo)


def test_portable_paths_is_applied_on_the_caller(repo, fake, capsys) -> None:
    body = json.loads(_doc(repo).read_text())
    body["portable_paths"] = True
    doc = repo / "lvs-portable.json"
    doc.write_text(json.dumps(body))
    rc, report = _run(
        capsys, ["lvs", str(doc), "--backend", "batch", "--format", "json"]
    )
    assert rc == 0
    assert "portable_paths" not in fake.runner_requests[-1]
    assert report["environment"]["remote"]["batch_root"] == {
        "path": ".",
        "scope": "repo",
    }
    assert report["abstracted_cells"][0]["lef_path"] == {
        "path": "mylib.lef",
        "scope": "repo",
    }
    assert ep.find_absolute_path_fields(report) == []
