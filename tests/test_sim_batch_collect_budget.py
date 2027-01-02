"""The time limit of a batch job's ``outputs/`` download grows with the size
of the outputs (issue #12637).

The fake transport moves small real files and *declares* a large size, then
times out any copy whose budget is shorter than that size takes at the
simulated link rate. No test waits, or reaches the ``aws`` CLI or the network.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_transport
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_collect_budget import (
    MIN_COLLECT_BYTES_PER_S,
    collect_timeout_s,
)
from test_sim_batch import FAKE_BUCKET, _config
from test_sim_decks import TestBatchAsync as _AsyncFlow
from test_sim_decks import _FakeFleet, batch_deck_request

_FIXED_S = 900.0
#: The size reported in the issue.
_OUTPUTS_BYTES = 700_000_000
_collect_outputs = sb.collect_outputs


class _SlowLink:
    """A finished deck job whose outputs take ``seconds`` to download."""

    def __init__(self, monkeypatch, *, seconds: float, omit: str | None = None) -> None:
        self.seconds = seconds
        self.omit = omit
        self.fleet = _FakeFleet({"state": "done", "exit_code": "0"})
        self.calls = _AsyncFlow.install(monkeypatch, self.fleet)
        self.budgets: list[float] = []
        self.sources: list[str] = []
        self.uploaded: dict[str, bytes] = {}
        self._inner = sb._run_subprocess
        monkeypatch.setattr(sb, "collect_outputs", _collect_outputs)
        monkeypatch.setattr(sb, "_run_subprocess", self._run)

    def _run(self, argv, timeout_s):
        if "list-objects-v2" in argv and argv[-3].endswith("/outputs/"):
            return fake_completed(json.dumps([_OUTPUTS_BYTES - 1, 1]))
        if "--recursive" in argv:
            source, local_dir = argv[argv.index("cp") + 1 :][:2]
            if source.endswith("/outputs/"):
                return self._download(argv, source, local_dir, timeout_s)
        return self._inner(argv, timeout_s)

    def _download(self, argv, source, local_dir, timeout_s):
        self.sources.append(source)
        self.budgets.append(timeout_s)
        if timeout_s < self.seconds:
            raise subprocess.TimeoutExpired(argv, timeout_s)
        self.fleet.collect(None, None, local_dir)
        artifacts = Path(local_dir) / sb.BATCH_ARTIFACTS_DIRNAME
        self.uploaded = _tree(artifacts)
        if self.omit:
            (Path(local_dir) / self.omit).unlink()
        return fake_completed()


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _assert_collected(report: dict, link: _SlowLink, outdir: Path) -> None:
    assert report["status"] == "pass"
    assert [unit["id"] for unit in report["units"]] == ["tt_27c", "ss_125c"]
    assert os.path.getsize(outdir / "tt_27c" / "out" / "measure.raw") == 300
    installed = _tree(outdir)
    assert "tt_27c/out/measure.raw" in link.uploaded
    assert {name: installed.get(name) for name in link.uploaded} == link.uploaded


def test_blocking_run_collects_outputs_slower_than_the_fixed_limit(
    tmp_path, monkeypatch
):
    link = _SlowLink(monkeypatch, seconds=_FIXED_S + 1)
    outdir = tmp_path / "out"

    report = _AsyncFlow.run(
        tmp_path, batch_deck_request(tmp_path), artifacts_dir=str(outdir)
    )

    _assert_collected(report, link, outdir)
    assert link.budgets == [_FIXED_S + _OUTPUTS_BYTES // MIN_COLLECT_BYTES_PER_S]


def test_attach_collects_a_finished_job_without_submitting_or_launching(
    tmp_path, monkeypatch
):
    link = _SlowLink(monkeypatch, seconds=_FIXED_S + 1)
    request = batch_deck_request(tmp_path)
    job_id = _AsyncFlow.run(tmp_path, request, submit_only=True)["job_id"]
    assert link.calls == ["submit", "launch"]
    link.calls.clear()
    outdir = tmp_path / "attached"

    report = _AsyncFlow.run(
        tmp_path, request, attach_job_id=job_id, artifacts_dir=str(outdir)
    )

    _assert_collected(report, link, outdir)
    assert report["environment"]["remote"]["job_id"] == job_id
    assert link.calls == ["poll"]  # no submit, no launch
    assert [source.split("/")[-3] for source in link.sources] == [job_id]


@pytest.mark.parametrize("omit", ["artifacts/tt_27c/out/measure.raw", "report.json"])
def test_attach_refuses_an_incomplete_download_before_installing(
    tmp_path, monkeypatch, omit
):
    link = _SlowLink(monkeypatch, seconds=_FIXED_S + 1, omit=omit)
    request = batch_deck_request(tmp_path)
    request["decks"].reverse()  # A missing file in the last deck blocks both.
    job_id = _AsyncFlow.run(tmp_path, request, submit_only=True)["job_id"]
    link.calls.clear()
    outdir = tmp_path / "attached"
    stale = outdir / "tt_27c" / "out" / "measure.raw"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"previous run")

    with pytest.raises(SimError) as err:
        _AsyncFlow.run(
            tmp_path, request, attach_job_id=job_id, artifacts_dir=str(outdir)
        )

    message = str(err.value)
    assert f"Batch job {job_id} is done. Download failed" in message
    assert omit in message
    assert f"klt sim <request> --backend batch --attach {job_id}" in message
    assert link.calls == ["poll"]
    assert _tree(outdir / "tt_27c") == {"out/measure.raw": b"previous run"}
    assert not (outdir / "ss_125c").exists()


def test_output_the_worker_reported_missing_is_not_a_download_failure(
    tmp_path, monkeypatch
):
    link = _SlowLink(monkeypatch, seconds=_FIXED_S + 1)
    request = batch_deck_request(tmp_path)
    request["decks"][0]["outputs"].append("not-written.raw")
    outdir = tmp_path / "out"

    report = _AsyncFlow.run(tmp_path, request, artifacts_dir=str(outdir))

    _assert_collected(report, link, outdir)
    assert report["units"][0]["missing_outputs"] == ["not-written.raw"]


def test_download_past_the_scaled_limit_names_the_job_and_its_attach_command(
    tmp_path, monkeypatch
):
    limit = _FIXED_S + _OUTPUTS_BYTES // MIN_COLLECT_BYTES_PER_S
    link = _SlowLink(monkeypatch, seconds=limit + 1)
    request = batch_deck_request(tmp_path)
    job_id = _AsyncFlow.run(tmp_path, request, submit_only=True)["job_id"]
    outdir = tmp_path / "attached"

    with pytest.raises(SimError) as err:
        _AsyncFlow.run(
            tmp_path, request, attach_job_id=job_id, artifacts_dir=str(outdir)
        )

    message = str(err.value)
    assert f"Batch job {job_id} is done. Download failed" in message
    assert f"timed out after {limit}s" in message
    assert f"klt sim <request> --backend batch --attach {job_id}" in message
    assert link.budgets == [limit]
    assert not (outdir / "tt_27c").exists()


def _listing(tmp_path, answer) -> tuple[float, list[list[str]]]:
    """The limit when the size listing gives ``answer``, and the commands run."""
    calls: list[list[str]] = []

    def run(argv, _timeout_s):
        calls.append(argv)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return collect_timeout_s(_config(tmp_path), "job-1", run), calls


def test_limit_adds_the_listed_bytes_of_this_job(tmp_path):
    limit, calls = _listing(tmp_path, fake_completed("[250000000, 50000000]"))
    assert limit == _FIXED_S + 3000
    (argv,) = calls
    assert argv[argv.index("--bucket") + 1] == FAKE_BUCKET
    assert argv[argv.index("--prefix") + 1] == "jobs/job-1/outputs/"


@pytest.mark.parametrize(
    "sizes, expected",
    [
        ([199_909_999_999], 1_999_999),
        ([199_910_000_000], 2_000_000),
        ([214_658_400_000], 2_000_000),  # first overflow in poll(timeout_ms)
        ([110_000_000_000, 110_000_000_000], 2_000_000),
        ([10**400], 2_000_000),  # overflows even a float
    ],
)
def test_limit_fits_the_subprocess_wait(tmp_path, sizes, expected):
    assert _listing(tmp_path, fake_completed(json.dumps(sizes)))[0] == expected


@pytest.mark.parametrize(
    "listing",
    ["[-90000001]", "[200000, -1]", "[1e309]", "[100000.0]", "[100000, true]"],
)
def test_invalid_size_discards_the_whole_listing(tmp_path, listing):
    assert _listing(tmp_path, fake_completed(listing))[0] == _FIXED_S


def test_download_that_skips_reused_files_gets_the_scaled_limit(tmp_path):
    """Files `--resume` already holds (#12551) are excluded from the copy but
    still counted in its limit, which can only make the limit longer."""
    copies: list[tuple[list[str], float]] = []

    def run(argv, timeout_s):
        if "list-objects-v2" in argv:
            return fake_completed(json.dumps([_OUTPUTS_BYTES]))
        copies.append((argv, timeout_s))
        return fake_completed()

    sb.collect_outputs(
        _config(tmp_path),
        "job-1",
        str(tmp_path / "o"),
        runner=run,
        reused=[Path("tt_27c/out/measure.raw")],
    )

    ((argv, limit),) = copies
    assert argv[argv.index("--exclude") + 1].endswith("/tt_27c/out/measure.raw")
    assert limit == _FIXED_S + _OUTPUTS_BYTES // MIN_COLLECT_BYTES_PER_S


@pytest.mark.parametrize(
    "answer",
    [
        fake_completed("null"),  # no objects
        fake_completed(""),
        fake_completed('["a"]'),
        fake_completed(returncode=254, stderr="AccessDenied"),
        subprocess.TimeoutExpired("aws", 900),
        OSError("no aws"),
    ],
    ids=["empty", "blank", "malformed", "refused", "timeout", "no-cli"],
)
def test_unreadable_listing_keeps_the_fixed_limit(tmp_path, answer):
    assert _listing(tmp_path, answer)[0] == _FIXED_S


def test_interrupt_during_the_listing_is_not_swallowed(tmp_path):
    interrupt = sb.BatchClientInterrupted("stopped", job_id="job-1", signum=15)
    with pytest.raises(sb.BatchClientInterrupted):
        _listing(tmp_path, interrupt)


def test_credential_failure_of_the_listing_ends_the_collection(tmp_path, monkeypatch):
    """The listing's retries are the ones the download would have made, so the
    download does not repeat them."""
    sleeps: list[float] = []
    calls: list[list[str]] = []
    monkeypatch.setattr(sim_batch_transport, "sleep", sleeps.append)

    def run(argv, _timeout_s):
        calls.append(argv)
        return fake_completed(
            returncode=255,
            stderr="aws: [ERROR]: Error when retrieving credentials from "
            "Ec2InstanceMetadata: No credentials found in credential_source "
            "referenced in profile batch-runner-submit",
        )

    with (
        pytest.raises(sb.BatchError) as err,
        sim_batch_transport.collecting_outputs("job-1", "done", "job-1"),
    ):
        sb.collect_outputs(_config(tmp_path), "job-1", str(tmp_path / "o"), runner=run)

    assert err.value.code == sim_batch_transport.BATCH_COLLECT_CREDENTIALS_CODE
    assert "--attach job-1" in str(err.value)
    assert sleeps == [1, 2] and len(calls) == 3
    assert all("list-objects-v2" in argv for argv in calls)
