"""A deck-list ``--dry-run --backend batch`` report carries the request digest
a job of that request is staged with (issue #12423), so a caller holding a job
id can compare the local request with what ``--job-status`` reports before
attaching, with no submit directory and no fleet listing.

The digest covers the request document only. These tests pin both halves of
that: it follows the document through every submission flag, and it does not
move when a deck or an include is edited in place.

Every test uses the fake bucket; nothing here reaches ``aws`` or S3.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.batch_submit_fakes import FakeBucket, deck_case, install
from klayout_tools import sim
from klayout_tools import sim_batch_job_identity as ji
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_decks import deck_request, write_request
from test_sim_job_status_requestless import _requestless_batch_env


@pytest.fixture(autouse=True)
def fleet_environment(tmp_path, monkeypatch):
    _requestless_batch_env(tmp_path, monkeypatch)


@pytest.fixture
def bucket(monkeypatch):
    return install(monkeypatch, FakeBucket())


def _deck_list(tmp_path: Path) -> Path:
    """A two-deck batch list whose deck pulls in one include, so the job
    would ship a deck, a declared input and a staged include."""
    path = deck_case(tmp_path)
    (tmp_path / "models.inc").write_text("* models\n", encoding="utf-8")
    (tmp_path / "deck.spice").write_text(
        "* caller-composed deck\n.include models.inc\n", encoding="utf-8"
    )
    return path


def _json(capsys, *argv: str) -> dict:
    assert main(["sim", *argv, "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


def _dry_run(capsys, path: Path, *flags: str) -> dict:
    report = _json(capsys, str(path), "--backend", "batch", "--dry-run", *flags)
    assert report["status"] == "valid"
    return report


def _submit(capsys, path: Path, *flags: str) -> dict:
    out = str(path.parent / "out")
    return _json(
        capsys, str(path), "--backend", "batch", "--submit-only", *flags, "-o", out
    )


def _job_status(capsys, bucket, path: Path, job_id: str) -> dict:
    bucket.status = _status("done")
    return _json(capsys, str(path), "--job-status", job_id)


def _staged(report: dict) -> dict[str, str]:
    """The digest of each file the job would ship, by its client file name."""
    return {
        Path(item["source_path"]).name: item["sha256"]
        for item in report["staged_files"]
    }


def test_dry_run_reports_the_digest_job_status_reports(tmp_path, bucket, capsys):
    path = _deck_list(tmp_path)

    plan = _dry_run(capsys, path)

    digest = plan["request_sha256"]
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == ji.listing_sha256(sim.load_request(str(path)))
    # No job id or receipt went in, and nothing was asked of the fleet: no job
    # lookup, inventory read, upload or launch.
    assert bucket.calls == [] and bucket.jobs == {}

    # `--max-workers` is folded into the request that is dispatched, so the
    # submit payload hashes a different document; the job does not.
    payload = _submit(capsys, path, "--max-workers", "2")
    assert payload["request_sha256"] != digest
    status = _job_status(capsys, bucket, path, payload["job_id"])
    assert status["request_sha256"] == digest
    assert (status["shard_index"], status["shard_count"]) == (0, 1)
    # Repeating the flag on the dry run is harmless.
    assert _dry_run(capsys, path, "--max-workers", "2")["request_sha256"] == digest


def test_every_shard_of_a_split_submit_carries_the_dry_run_digest(
    tmp_path, bucket, capsys
):
    path = _deck_list(tmp_path)
    digest = _dry_run(capsys, path)["request_sha256"]

    payload = _submit(capsys, path, "--max-units-per-job", "1")

    shards = payload["shards"]
    assert len(shards) == 2
    for shard in shards:
        status = _job_status(capsys, bucket, path, shard["job_id"])
        assert status["request_sha256"] == digest
        assert (status["shard_index"], status["shard_count"]) == (shard["index"], 2)
    assert (
        _dry_run(capsys, path, "--max-units-per-job", "1")["request_sha256"] == digest
    )


def test_the_digest_follows_the_request_document(tmp_path, bucket, capsys):
    path = _deck_list(tmp_path)
    digest = _dry_run(capsys, path)["request_sha256"]
    request = json.loads(path.read_text())

    # How long a submit waits for capacity is not part of what a job ran.
    request["batch"]["capacity_wait_s"] = 600
    path.write_text(json.dumps(request))
    assert _dry_run(capsys, path)["request_sha256"] == digest

    request["decks"][0]["timeout_s"] += 1
    path.write_text(json.dumps(request))
    assert _dry_run(capsys, path)["request_sha256"] != digest


@pytest.mark.parametrize("edited", ["deck.spice", "extra.spice", "models.inc"])
def test_a_file_edited_in_place_changes_only_its_staged_digest(
    tmp_path, bucket, capsys, edited
):
    """Equal request digests do not establish equal file contents: the files
    are read through ``staged_files[].sha256``."""
    path = _deck_list(tmp_path)
    before = _dry_run(capsys, path)
    assert set(_staged(before)) == {"deck.spice", "extra.spice", "models.inc"}

    with (tmp_path / edited).open("a", encoding="utf-8") as handle:
        handle.write("* edited in place\n")
    after = _dry_run(capsys, path)

    assert after["request_sha256"] == before["request_sha256"]
    was, now = _staged(before), _staged(after)
    assert {name for name in was if was[name] != now[name]} == {edited}


def test_text_output_prints_the_line_job_status_prints(tmp_path, bucket, capsys):
    path = _deck_list(tmp_path)
    digest = _dry_run(capsys, path)["request_sha256"]

    assert main(["sim", str(path), "--backend", "batch", "--dry-run"]) == 0
    plan_text = capsys.readouterr().out
    job_id = _submit(capsys, path)["job_id"]
    bucket.status = _status("done")
    assert main(["sim", str(path), "--job-status", job_id]) == 0
    status_text = capsys.readouterr().out

    assert f"  request_sha256: {digest}\n" in plan_text
    assert f"\nrequest_sha256: {digest}\n" in status_text


def test_a_local_dry_run_reports_no_digest(tmp_path, capsys):
    """A job identity is a ``batch`` job's: another backend's plan names none."""
    path = write_request(tmp_path, deck_request(tmp_path))

    report = _json(capsys, str(path), "--backend", "local", "--dry-run")
    assert main(["sim", str(path), "--backend", "local", "--dry-run"]) == 0

    assert report["status"] == "valid" and "request_sha256" not in report
    assert "request_sha256" not in capsys.readouterr().out
