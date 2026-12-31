"""Tests for `klt drc --backend batch` (issue #8360,
`src/klayout_tools/drc_batch.py`).

Hermetic like `tests/test_extract_batch.py`: every `aws` / launch-script call
goes through a fake command runner (`sim_batch._run_subprocess` is replaced).
Unlike that file's canned outputs, the fake here *executes* the job: on
launch it unpacks the uploaded `tree.tar.gz` into a scratch "runner" directory
and runs the real `klt drc request.json --format json` there in-process, so
the acceptance case compares a genuine runner-side report against a local
one on the committed sky130 `nfet-unit` clean/negative pair. The live fleet
run on the real AMI is a separate, operator-gated step and is not exercised
here.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from helpers.fake_s3_batch import FakeS3BatchRunner
from helpers.subprocess_fakes import fake_completed
from klayout_tools import _provenance, drc, sim_batch
from klayout_tools import drc_batch as db
from klayout_tools.cli import main
from klayout_tools.drc_checkpoint import CHECKPOINT_ENV, CHECKPOINT_FILENAME
from test_sim_batch_fleet_status import inventory

FAKE_BUCKET = "fake-batch-jobs-000000000000"
CLIENT_VERSION = "0.7.0"
CORPUS = (
    Path(__file__).resolve().parent.parent
    / "benchmarks"
    / "design-agent"
    / "layout-corpus"
    / "nfet-unit"
)
#: Recorded on issue #8360 for all eight committed sky130 corpus layouts, and
#: re-recorded on issue #8101 when `decks/sky130.py`'s docstrings moved from
#: `_PDK_ROLE_LAYERS` to `PDK_ROLE_LAYERS` (the deck identity covers its bytes),
#: on issue #9037 when `decks/sky130_tap.py` added `difftap.10`, and on
#: issue #9295 when the SKY130 deck docstring explained the MiM capacitance estimate,
#: on issue #10032 when the unmodeled MiM rule inventory was reconciled with
#: the native decks, on issue #10072 when the inductor definitions joined
#: the deck identity, on issue #10367 when `decks/sky130_resistor.py`
#: added rpm.3 and rpm.7, on issue #10389 when the edge-direction
#: disclosures were added, on issue #10385 when the latch-up and ESD
#: disclosures and five area markers joined the deck, and on issue #10417
#: when the edge-direction disclosures extended to poly and met1 to met5.
#: Issue #10366 adds li.5 / licon.7 / m1.5 and the diff/tap angle split,
#: issue #11358 the clipped-operand resistor rules of
#: `decks/sky130_resistor.py`, issue #10997 the published hvntm.6b and
#: hvntm.10 disclosures, and issue #11397 its licon.15.
#: Issue #11273 moved the parasitics table out of the primary deck module.
#: Read the pin with `klt deck hash --deck sky130 --format json`.
SKY130_DECK_HASH = (
    "sha256:35f4e081620dbf5416ec0cdc3982552344c33d7a28a6c2027a001d6ff79a99e8"
)
WRONG_HASH = "sha256:" + "0" * 64


class _ExecutingRunner(FakeS3BatchRunner):
    """Runs the uploaded job's `klt drc request.json` locally at launch, then
    answers status/collect from that run -- exit 3/4 finish ``done`` as the
    real job command's ``case $rc in 3|4) rc=0`` makes them."""

    #: Exceptions that stand for the runner's ``timeout`` killing ``klt drc``
    #: mid-run (issue #9786): the job fails with exit 124 and no report.
    killed_by: tuple[type[BaseException], ...] = ()
    #: What the runner's identity file reports, and whether its klt writes a
    #: checkpoint at all (an image pinned below klt 0.10.2 writes none).
    runner_version: str = CLIENT_VERSION
    checkpoint: bool = True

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
        with tarfile.open(self.uploads[db.BATCH_TREE_FILENAME]) as archive:
            archive.extractall(tree, filter="data")
        self.runner_requests.append(
            json.loads((tree / db.BATCH_REQUEST_FILENAME).read_text(encoding="utf-8"))
        )
        out, err = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        previous = os.environ.get(db.BACKEND_ENV)
        os.environ[db.BACKEND_ENV] = "local"
        # What the job command exports beside it: `$EDA_OUTPUT_DIR/<file>`.
        outputs = self.runner_dir / "outputs"
        shutil.rmtree(outputs, ignore_errors=True)
        outputs.mkdir()
        checkpoint = outputs / CHECKPOINT_FILENAME
        if self.checkpoint:
            os.environ[CHECKPOINT_ENV] = str(checkpoint)
        try:
            os.chdir(tree)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = main(["drc", db.BATCH_REQUEST_FILENAME, "--format", "json"])
                except self.killed_by:
                    rc = 124
        finally:
            os.chdir(cwd)
            os.environ.pop(CHECKPOINT_ENV, None)
            if previous is None:
                os.environ.pop(db.BACKEND_ENV, None)
            else:
                os.environ[db.BACKEND_ENV] = previous
        job_rc = 0 if rc in (0, 3, 4) else rc
        # The fleet harness's own mapping: exit 124/137 is its ``timeout``
        # state, whichever timer ended the job (the runner's ``timeout`` or
        # its cap), as two live jobs on 2026-12-21 showed.
        state = (
            "done" if job_rc == 0 else "timeout" if job_rc in (124, 137) else "failed"
        )
        self.statuses = [
            json.dumps(
                {
                    "job_id": "klt-drc-fake",
                    "state": state,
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
                    "runner_klt_version": self.runner_version,
                    "client_klt_version": CLIENT_VERSION,
                }
            ),
        }
        if self.checkpoint and checkpoint.exists():
            self.outputs[CHECKPOINT_FILENAME] = checkpoint.read_text(encoding="utf-8")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path) -> Path:
    """A git repo holding the committed nfet-unit clean/negative pair."""
    root = tmp_path / "repo"
    (root / "layout").mkdir(parents=True)
    for name in ("reference.gds", "neg-drc.gds"):
        shutil.copyfile(CORPUS / name, root / "layout" / name)
    _git(root, "init", "-q")
    _git(root, "add", "layout/reference.gds", "layout/neg-drc.gds")
    (root / "layout" / "scratch.gds").write_bytes(b"untracked")
    return root


@pytest.fixture
def fake(tmp_path, monkeypatch) -> _ExecutingRunner:
    script = tmp_path / "batch-fleet-provision.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    monkeypatch.setenv(sim_batch.PROVISION_SCRIPT_ENV, str(script))
    monkeypatch.setenv(sim_batch.BUCKET_ENV, FAKE_BUCKET)
    monkeypatch.setenv(sim_batch.REGION_ENV, "us-east-1")
    for name in (db.BACKEND_ENV, sim_batch.PROFILE_ENV, sim_batch.MAX_JOB_SECONDS_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_provenance, "klt_version", lambda: CLIENT_VERSION)
    keep = tmp_path / "uploads"
    keep.mkdir()
    runner = _ExecutingRunner(keep, tmp_path / "runner")
    monkeypatch.setattr(sim_batch, "_run_subprocess", runner)
    return runner


def _run(capsys, argv: list[str]) -> tuple[int, dict]:
    rc = main(argv)
    captured = capsys.readouterr()
    text = captured.out if rc != 1 else captured.err
    return rc, json.loads(text)


def _argv(layout: Path, *extra: str) -> list[str]:
    return ["drc", str(layout), "--deck", "sky130", "--pdk", "sky130A", *extra]


def _summary(report: dict) -> tuple:
    return (
        report["status"],
        report["violation_count"],
        report["provenance"]["deck"]["content_hash"],
        sorted(report["rule_counts"]),
        report["provenance"]["input"]["content_hash"],
    )


# --------------------------------------------------------------------------- #
# The falsifiable acceptance case
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "expected_rc", "expected_rules"),
    [("reference.gds", 0, []), ("neg-drc.gds", 3, ["met1.width.1"])],
)
def test_batch_report_matches_local(
    repo, fake, capsys, name, expected_rc, expected_rules
) -> None:
    layout = repo / "layout" / name
    local_rc, local = _run(capsys, [*_argv(layout, "--format", "json")])
    assert fake.calls == []  # the default backend is local, untouched
    assert local_rc == expected_rc
    assert sorted(local["rule_counts"]) == expected_rules  # the control bites
    assert local["provenance"]["deck"]["content_hash"] == SKY130_DECK_HASH

    batch_rc, batch = _run(
        capsys,
        _argv(
            layout,
            "--backend",
            "batch",
            "--expect-deck-hash",
            SKY130_DECK_HASH,
            "--format",
            "json",
        ),
    )
    assert batch_rc == expected_rc
    assert _summary(batch) == _summary(local)
    remote = batch["environment"]["remote"]
    assert remote["job_id"].startswith("klt-drc-")
    assert remote["batch_root"] == str(repo)
    assert fake.runner_requests[-1]["file"] == f"layout/{name}"
    assert fake.runner_requests[-1]["expect_deck_hash"] == SKY130_DECK_HASH


def test_runner_deck_pin_mismatch_fails_not_clean(repo, fake, capsys) -> None:
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds",
            "--backend",
            "batch",
            "--expect-deck-hash",
            WRONG_HASH,
            "--format",
            "json",
        ),
    )
    assert rc == 1
    message = error["error"]["message"]
    assert "deck-hash assertion failed" in message
    assert "no local fallback" in message
    assert error["error"]["job_id"].startswith("klt-drc-")


# --------------------------------------------------------------------------- #
# Job contract
# --------------------------------------------------------------------------- #


def test_job_command_forces_local_and_treats_verdicts_as_done(
    repo, fake, capsys
) -> None:
    rc, _ = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds", "--backend", "batch", "--format", "json"
        ),
    )
    assert rc == 0
    cmd = fake.job_json["cmd"]
    assert f"{db.BACKEND_ENV}=local timeout --kill-after=30 3000 klt drc" in cmd
    assert "case $rc in 3|4) rc=0;; esac" in cmd
    with tarfile.open(fake.uploads[db.BATCH_TREE_FILENAME]) as archive:
        names = set(archive.getnames())
    assert "layout/reference.gds" in names
    assert "layout/scratch.gds" not in names  # untracked files stay home


def test_request_document_forwarded_with_batch_section_stripped(
    repo, fake, capsys
) -> None:
    doc = repo / "drc.json"
    doc.write_text(
        json.dumps(
            {
                "schema": drc.REQUEST_SCHEMA,
                "file": "layout/neg-drc.gds",
                "deck": "sky130",
                "pdk": "sky130A",
                "batch": {"capacity_wait_s": 0},
                "output": "copy.json",
            }
        ),
        encoding="utf-8",
    )
    out = repo / "copy.json"  # resolved against the document's dir
    rc, report = _run(
        capsys, ["drc", str(doc), "--backend", "batch", "--format", "json"]
    )
    assert rc == 3, report
    sent = fake.runner_requests[-1]
    assert sent["file"] == "layout/neg-drc.gds"
    assert "batch" not in sent and "output" not in sent
    assert report["violation_count"] == 1
    assert json.loads(out.read_text())["violation_count"] == 1


# --------------------------------------------------------------------------- #
# Backend selection, refusals, no fallback
# --------------------------------------------------------------------------- #


def test_env_selects_batch_and_flag_overrides(repo, fake, capsys, monkeypatch) -> None:
    monkeypatch.setenv(db.BACKEND_ENV, "batch")
    layout = repo / "layout" / "reference.gds"
    rc, report = _run(capsys, [*_argv(layout, "--format", "json")])
    assert rc == 0 and "remote" in report["environment"]
    fake.calls.clear()
    rc, report = _run(
        capsys, [*_argv(layout, "--backend", "local", "--format", "json")]
    )
    assert rc == 0 and "environment" not in report
    assert fake.calls == []


@pytest.mark.parametrize(
    ("extra", "field"),
    [
        (("--pdk-root", "/opt/pdk"), "pdk_root"),
        (("--klayout-binary", "/usr/bin/klayout"), "klayout_binary"),
    ],
)
def test_host_path_inputs_refused_before_any_s3_write(
    repo, fake, capsys, extra, field
) -> None:
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds",
            "--backend",
            "batch",
            *extra,
            "--format",
            "json",
        ),
    )
    assert rc == 1
    assert field in error["error"]["message"]
    assert fake.calls == []


def test_untracked_layout_refused(repo, fake, capsys) -> None:
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "scratch.gds", "--backend", "batch", "--format", "json"
        ),
    )
    assert rc == 1
    assert "tracked" in error["error"]["message"]
    assert fake.calls == []


def test_check_with_explicit_batch_refused(repo, fake, capsys, tmp_path) -> None:
    report = tmp_path / "r.json"
    report.write_text("{}", encoding="utf-8")
    rc, error = _run(
        capsys,
        ["drc", "--check", str(report), "--backend", "batch", "--format", "json"],
    )
    assert rc == 1 and "--check" in error["error"]["message"]
    assert fake.calls == []


def test_batch_only_flag_refused_on_local(repo, fake, capsys) -> None:
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds",
            "--wait-for-capacity",
            "60",
            "--format",
            "json",
        ),
    )
    assert rc == 1
    assert "--wait-for-capacity requires --backend batch" in error["error"]["message"]


def test_launch_refusal_is_batch_error_never_local(
    repo, fake, capsys, monkeypatch
) -> None:
    def _no_local(*args, **kwargs):
        raise AssertionError("run_drc called on the batch path")

    monkeypatch.setattr("klayout_tools.cli.drc_cmd.run_drc", _no_local)
    fake.failures["launch"] = fake_completed(returncode=75, stderr="no capacity")
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds", "--backend", "batch", "--format", "json"
        ),
    )
    assert rc == 1
    assert error["error"]["code"] == "batch_no_capacity"
    assert "no local fallback" in error["error"]["message"]


def test_cancelled_job_after_launch_timeout(repo, fake, capsys):
    fake.statuses = ['{"state":"cancelled"}']
    fake.failures["--apply"] = subprocess.TimeoutExpired("launch", 900)
    fake.failures["status --json"] = fake_completed(json.dumps(inventory()))
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds", "--backend", "batch", "--format", "json"
        ),
    )
    assert rc == 1 and error["error"]["code"] == "batch_job_cancelled"
    assert sum("--apply" in argv for argv in fake.calls) == 1


@pytest.mark.parametrize(
    ("flag", "doc_wait", "expected"),
    [(None, None, 0.0), (None, 90, 90.0), ("30", 90, 30.0)],
)
def test_capacity_wait_reaches_shared_launch(
    repo, fake, capsys, monkeypatch, flag, doc_wait, expected
) -> None:
    seen: list[float] = []
    real_launch = sim_batch.launch_job

    def _spy(config, job_id, **kwargs):
        seen.append(config.capacity_wait_s)
        return real_launch(config, job_id, **kwargs)

    monkeypatch.setattr(sim_batch, "launch_job", _spy)
    body = {
        "schema": drc.REQUEST_SCHEMA,
        "file": str(repo / "layout" / "reference.gds"),
        "deck": "sky130",
        "pdk": "sky130A",
    }
    if doc_wait is not None:
        body["batch"] = {"capacity_wait_s": doc_wait}
    argv = ["drc", json.dumps(body), "--backend", "batch"]
    if flag is not None:
        argv += ["--wait-for-capacity", flag]
    rc, _ = _run(capsys, [*argv, "--format", "json"])
    assert rc == 0
    assert seen == [expected]


def test_unknown_batch_key_refused(repo, fake, capsys) -> None:
    body = {
        "schema": drc.REQUEST_SCHEMA,
        "file": str(repo / "layout" / "reference.gds"),
        "deck": "sky130",
        "pdk": "sky130A",
        "batch": {"hosts": 2},
    }
    rc, error = _run(
        capsys, ["drc", json.dumps(body), "--backend", "batch", "--format", "json"]
    )
    assert rc == 1 and "hosts" in error["error"]["message"]
    assert fake.calls == []


# The whole-job ceiling (the check ``klt extract`` shares) lives in
# ``tests/test_drc_batch_ceiling.py``, split out so this file keeps headroom
# under the 500-line file-size ratchet.
