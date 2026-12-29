"""``klt lvs --backend batch --submit-only`` / ``--attach JOB_ID`` (issue
#11486, `src/klayout_tools/lvs_batch_attach.py`): the hand-off itself.

Shares the executing ``repo`` fixture of ``tests/test_lvs_batch.py``. The
fake S3 here also serves a job back -- its ``job.json`` and its uploaded
``tree.tar.gz`` -- so an attach reads what a submit put there, as a second
process would once the first is gone. Every case is hermetic: the job runs
in-process on launch, as in ``test_lvs_batch.py``. What an attach refuses,
and the jobs it reports rather than collects, are in
``tests/test_lvs_batch_attach_refusals.py``, which shares these fixtures.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tarfile
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _provenance, sim_batch
from klayout_tools import lvs_batch as lb
from klayout_tools.cli import main
from lvs_batch_support import LIBRARY, REFERENCE, pad_layout
from test_lvs_batch import (
    CLIENT_VERSION,
    FAKE_BUCKET,
    _batch,
    _doc,
    _ExecutingRunner,
    _local,
    _run,
)
from test_lvs_batch import repo as repo
from test_lvs_batch_inputs import _include_library
from test_lvs_batch_refusals import _variant


class _AttachableRunner(_ExecutingRunner):
    """The executing runner, plus the two reads an attach makes that a
    blocking run does not -- ``cp <job>/job.json -`` and ``cp <job>/inputs/
    tree.tar.gz <local>`` -- answered from the uploads. Records the
    diagnostics printed before each launch."""

    def __init__(self, keep_dir: Path, runner_dir: Path) -> None:
        super().__init__(keep_dir, runner_dir)
        self.seen: list[str] = []
        self.at_launch: list[list[str]] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "launch" in argv and "--apply" in argv:
            self.at_launch.append(list(self.seen))
        if "cp" in argv and self._injected_failure(" ".join(argv)) is None:
            served = self._serve(argv)
            if served is not None:
                self.calls.append(list(argv))
                return served
        return super().__call__(argv, timeout_s)

    def _serve(self, argv: list[str]) -> object | None:
        if "cp" not in argv:
            return None
        source, destination = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
        name = source.rsplit("/", 1)[-1]
        if not source.startswith("s3://") or name not in self.uploads:
            return None
        if destination == "-":
            return fake_completed(self.uploads[name].read_text(encoding="utf-8"))
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.uploads[name], destination)
        return fake_completed()


@pytest.fixture
def fake(tmp_path, monkeypatch) -> _AttachableRunner:
    """``test_lvs_batch.py``'s ``fake`` with the attach-capable runner and
    a record of every diagnostic the LVS batch module prints."""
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
    runner = _AttachableRunner(keep, tmp_path / "runner")
    monkeypatch.setattr(sim_batch, "_run_subprocess", runner)
    real = lb.print_diagnostic
    monkeypatch.setattr(
        lb,
        "print_diagnostic",
        lambda message: (runner.seen.append(message), real(message)),
    )
    return runner


def _submit(repo, *extra, stream: str = "pads") -> list[str]:
    return _batch(repo, "--submit-only", *extra, stream=stream)


def _attach(repo, job_id: str, *extra, stream: str = "pads") -> list[str]:
    return [
        "lvs",
        str(_doc(repo, stream)),
        "--backend",
        "batch",
        "--attach",
        job_id,
        "--format",
        "json",
        *extra,
    ]


def _launches(fake) -> list[list[str]]:
    return [argv for argv in fake.calls if "launch" in argv and "--apply" in argv]


def _launched_id(fake) -> str:
    """The job id of the one job launched so far, as the fleet knows it."""
    (launch,) = _launches(fake)
    return launch[launch.index("--job") + 1]


def _operand(argv: list[str], index: int) -> str:
    """A ``cp``'s source (``0``) or destination (``1``), else ``""``."""
    operands = argv[argv.index("cp") + 1 :] if "cp" in argv else []
    return operands[index] if len(operands) > index else ""


def _reads(fake, suffix: str, since: int = 0) -> list[list[str]]:
    """The ``cp`` calls since ``since`` that read an S3 object ending in
    ``suffix``."""
    return [
        argv
        for argv in fake.calls[since:]
        if _operand(argv, 0).startswith("s3://") and _operand(argv, 0).endswith(suffix)
    ]


def _writes(fake, since: int = 0) -> list[list[str]]:
    """The ``cp`` calls since ``since`` that write to S3."""
    return [
        argv for argv in fake.calls[since:] if _operand(argv, 1).startswith("s3://")
    ]


def _stable(report: dict) -> dict:
    """The report without what differs between two jobs over one request:
    the job's own id and its wall seconds (``timing``, issue #11432)."""
    remote = {k: v for k, v in report["environment"]["remote"].items() if k != "job_id"}
    return {
        **report,
        "timing": None,
        "environment": {**report["environment"], "remote": remote},
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------------------------------- #
# The job id reaches stderr before the capacity wait and the polling
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("progress", [(), ("--progress",)])
def test_job_id_is_on_stderr_before_launch_and_polling(
    repo, fake, capsys, progress
) -> None:
    """Blocking run: the id is printed once the job is uploaded -- visible
    when ``launch_job`` is entered, so a session that dies in the capacity
    wait or the poll still has it -- with or without ``--progress``. stdout
    stays the report."""
    rc, report = _run(capsys, _batch(repo, *progress))

    assert rc == 0
    job_id = report["environment"]["remote"]["job_id"]
    (before_launch,) = fake.at_launch
    assert [m for m in before_launch if job_id in m] == [
        f"klt lvs: batch job {job_id} submitted to s3://<bucket>/jobs/{job_id}"
    ]


# --------------------------------------------------------------------------- #
# Submit now, collect later
# --------------------------------------------------------------------------- #


def test_submit_only_launches_and_returns_without_polling(repo, fake, capsys) -> None:
    """``--submit-only`` uploads, launches and exits 0 with the submitted
    payload on stdout and the id on stderr; it reads no status and collects
    nothing."""
    rc = main(_submit(repo))
    captured = capsys.readouterr()

    assert rc == 0
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["status"] == "submitted"
    job_id = payload["job_id"]
    assert job_id == _launched_id(fake)
    assert job_id.startswith("klt-lvs-")
    assert payload["job_uri"] == f"s3://{FAKE_BUCKET}/jobs/{job_id}"
    assert payload["bucket"] == FAKE_BUCKET
    assert payload["region"] == "us-east-1"
    with tarfile.open(fake.uploads["tree.tar.gz"]) as archive:
        carried = archive.extractfile("request.json").read()
    assert payload["request_sha256"] == hashlib.sha256(carried).hexdigest()
    assert payload["job_ceiling"]["check"] == "enforce"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", payload["launched_at"])
    assert captured.err.strip() == (
        f"klt lvs: batch job {job_id} submitted to s3://<bucket>/jobs/{job_id}"
    )
    assert len(_launches(fake)) == 1
    assert _reads(fake, "/status.json") == []
    assert _reads(fake, "/outputs/") == []


def test_submit_only_text_names_the_id_and_how_to_collect(repo, fake, capsys) -> None:
    rc = main([*_submit(repo), "--format", "text"])

    assert rc == 0
    out = capsys.readouterr().out
    assert re.search(r"job: klt-lvs-[0-9a-f]{12}  status: submitted", out)
    assert "read it:    klt sim --job-status " in out
    assert "collect it: klt lvs REQUEST --backend batch --attach klt-lvs-" in out


def test_attach_collects_a_submitted_job_as_the_blocking_run_would(
    repo, fake, capsys
) -> None:
    """A second invocation, holding nothing of the first but the id and the
    request, waits for the job and reports as the blocking run does: same
    report (bar the job's own id), same exit code, no upload, no launch."""
    blocking_rc, blocking = _run(capsys, _batch(repo))
    _, payload = _run(capsys, _submit(repo))
    assert blocking_rc == 0
    since = len(fake.calls)

    rc, attached = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == blocking_rc
    assert _stable(attached) == _stable(blocking)
    assert attached["environment"]["remote"]["job_id"] == payload["job_id"]
    assert attached["environment"]["remote"]["timeout_s"] == 3000.0
    assert attached["provenance"]["input"]["content_hash"] == (
        "sha256:" + _sha256(repo / "layout/pads.gds")
    )
    assert _reads(fake, "/outputs/", since) != []
    assert _writes(fake, since) == []
    assert len(_launches(fake)) == 2


def test_attach_collects_what_a_client_that_died_after_launch_lost(
    repo, fake, capsys, monkeypatch
) -> None:
    """The submitting side is discarded after launch (its poll never
    returns); the job's outputs are collected later by id."""

    class _ClientDied(BaseException):
        pass

    real_poll = sim_batch.poll_status

    def die(*_args, **_kwargs):
        raise _ClientDied

    monkeypatch.setattr(sim_batch, "poll_status", die)
    with pytest.raises(_ClientDied):
        main(_batch(repo))
    job_id = _launched_id(fake)
    assert _reads(fake, "/outputs/") == []
    monkeypatch.setattr(sim_batch, "poll_status", real_poll)

    rc, report = _run(capsys, _attach(repo, job_id))

    assert rc == 0
    assert report["status"] == "match"
    assert report["environment"]["remote"]["job_id"] == job_id


@pytest.mark.parametrize(("stream", "expected_rc"), [("pads", 0), ("pads-swap-y", 3)])
def test_attach_exit_codes_follow_the_report(
    repo, fake, capsys, stream, expected_rc
) -> None:
    _, payload = _run(capsys, _submit(repo, stream=stream))

    rc, report = _run(capsys, _attach(repo, payload["job_id"], stream=stream))

    assert rc == expected_rc
    assert report["status"] == ("match" if expected_rc == 0 else "mismatch")


def test_attach_honours_the_collect_side_flags(repo, fake, capsys, tmp_path) -> None:
    """``-o``, ``--markers``, ``--expect-deck-hash``, both compaction flags
    and ``portable_paths`` apply to an attached report exactly as to a
    blocking run's."""
    deck_hash = _run(capsys, _local(repo))[1]["provenance"]["deck"]["content_hash"]
    argv = [
        "lvs",
        _variant(repo, portable_paths=True),
        "--backend",
        "batch",
        "--omit-mismatches",
        "--omit-net-correspondence",
        "--format",
        "json",
    ]
    out = tmp_path / "reports"
    out.mkdir()
    blocking_rc, blocking = _run(capsys, [*argv, "-o", str(out / "blocking.json")])
    _, payload = _run(capsys, [*argv, "--submit-only"])

    rc, attached = _run(
        capsys,
        [
            *argv,
            "--attach",
            payload["job_id"],
            "-o",
            str(out / "attached.json"),
            "--markers",
            str(out / "attached.lyrdb"),
            "--expect-deck-hash",
            deck_hash,
        ],
    )

    assert (blocking_rc, rc) == (0, 0)
    assert _stable(attached) == _stable(blocking)
    assert attached["mismatches_omitted"] is True
    assert attached["net_correspondence_omitted"] is True
    assert attached["net_correspondence"] == []
    assert attached["net_correspondence_count"] == attached["counts"]["nets"]["matched"]
    assert attached["layout"] == {"path": "layout/pads.gds", "scope": "repo"}
    written = json.loads((out / "attached.json").read_text())
    assert written["environment"]["remote"]["job_id"] == payload["job_id"]
    assert (out / "attached.lyrdb").is_file()


@pytest.mark.parametrize("omit", [False, True])
def test_attach_replays_request_compaction(repo, fake, capsys, omit) -> None:
    argv = [
        "lvs",
        _variant(repo, omit_net_correspondence=omit),
        "--backend",
        "batch",
        "--format",
        "json",
    ]
    rc, payload = _run(capsys, [*argv, "--submit-only"])
    assert rc == 0
    assert ("omit_net_correspondence" in fake.runner_requests[-1]) is omit

    rc, report = _run(capsys, [*argv, "--attach", payload["job_id"]])
    assert rc == 0, report
    assert report["net_correspondence_omitted"] is omit
    assert report["net_correspondence_count"] == report["counts"]["nets"]["matched"]
    assert report["net_correspondence_count"] > 0
    assert bool(report["net_correspondence"]) is not omit


def test_attach_refuses_inconsistent_compacted_report(repo, fake, capsys) -> None:
    rc, payload = _run(capsys, _submit(repo, "--omit-net-correspondence"))
    assert rc == 0
    report = json.loads(fake.outputs["report.json"])
    report["net_correspondence_count"] = 0
    fake.outputs["report.json"] = json.dumps(report)
    out = repo / "lvs-report.json"
    rc, error = _run(
        capsys,
        _attach(repo, payload["job_id"], "--omit-net-correspondence", "-o", str(out)),
    )
    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert not out.exists()


def test_attach_refuses_a_wrong_deck_hash_naming_the_job(repo, fake, capsys) -> None:
    _, payload = _run(capsys, _submit(repo))

    rc, error = _run(
        capsys,
        _attach(repo, payload["job_id"], "--expect-deck-hash", "sha256:" + "0" * 64),
    )

    assert rc == 1
    assert error["error"]["job_id"] == payload["job_id"]
    assert "deck" in error["error"]["message"].lower()


# --------------------------------------------------------------------------- #
# Collection checks what was submitted, not the checkout now
# --------------------------------------------------------------------------- #


def test_attach_binds_the_submitted_bytes_after_the_layout_was_edited(
    repo, fake, capsys, monkeypatch
) -> None:
    """A layout edited after the submit: the attached report still carries
    the uploaded digest, so ``--check`` reports drift (exit 3) rather than
    a clean verdict over bytes the runner never saw."""
    submitted_digest = _sha256(repo / "layout/pads.gds")
    _, payload = _run(capsys, _submit(repo))
    pad_layout(swap_y=True).write(str(repo / "layout/pads.gds"))

    rc, attached = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 0
    assert (
        attached["provenance"]["input"]["content_hash"] == f"sha256:{submitted_digest}"
    )
    report_path = repo / "attached.json"
    report_path.write_text(json.dumps(attached))
    monkeypatch.chdir(repo)
    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 3


def test_attach_binds_the_submitted_bytes_after_the_reference_was_edited(
    repo, fake, capsys
) -> None:
    _, payload = _run(capsys, _submit(repo))
    (repo / "ref.v").write_text("module top();\nendmodule\n")

    rc, attached = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 0
    assert (
        attached["environment"]["reference_sha256"]
        == hashlib.sha256(REFERENCE.encode()).hexdigest()
    )


def test_attach_reads_the_include_closure_from_the_upload(repo, fake, capsys) -> None:
    """The pin-order library's include closure is the uploaded one: an
    include dropped from the checkout after the submit is still verified in
    the report, as the runner read it."""
    _include_library(repo)
    _, payload = _run(capsys, _submit(repo))
    (repo / "mylib.spice").write_text(LIBRARY)
    (repo / "extra.spice").unlink()

    rc, attached = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 0
    (include,) = attached["provenance"]["pin_order_sources"][0]["includes"]
    assert include["path"] == {"path": "extra.spice", "scope": "repo"}
