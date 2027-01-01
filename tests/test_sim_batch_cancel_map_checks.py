"""``klt sim --cancel <dir>/batch-shards.json`` (issue #12375): the region every
send uses, the map's identity and saved records, and settlement on a repeat.

Nothing here calls the cloud.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.cancel_map_fakes import (
    FLEET_ENV,
    destination,
    install,
    records,
    refused,
    row,
    write_map,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shards, sim_decks_shard_map
from klayout_tools.cli import main
from test_sim_batch import FAKE_BUCKET
from test_sim_decks import write_request


def _cancel(path, capsys, request=None):
    argv = ["sim", *([str(request)] if request else []), "--cancel", str(path)]
    code = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


def _refused_untouched(runner, capsys, path, request=None):
    """The message of a refusal that sent nothing and wrote nothing."""
    before = path.read_bytes()
    code, payload = _cancel(path, capsys, request)
    assert code == 1
    assert runner.cancelled == []
    assert path.read_bytes() == before
    return payload["error"]["message"]


def _edit(path, change):
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document))


@pytest.mark.parametrize("line", ["", "BATCH_REGION=$FLEET_LOCATION\n"])
def test_no_send_without_an_established_region(tmp_path, monkeypatch, capsys, line):
    runner = install(tmp_path, monkeypatch)
    monkeypatch.delenv(sb.REGION_ENV)
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV + line)
    path = write_map(tmp_path, [row(0, "a"), row(1, "b")], region=None)

    message = _refused_untouched(runner, capsys, path)

    assert "needs one region" in message


def _legacy_map(tmp_path):
    path = write_map(tmp_path, [row(0, "a"), row(1, "b")])
    _edit(path, lambda d: d.pop("bucket_sha256"))
    return path


@pytest.mark.parametrize(
    ("head", "reason"),
    [
        ("An error occurred (404) when calling the HeadObject operation", "bucket"),
        ("An error occurred (403) when calling the HeadObject operation", "verify"),
    ],
)
def test_a_legacy_map_needs_its_bucket_verified(
    tmp_path, monkeypatch, capsys, head, reason
):
    runner = install(tmp_path, monkeypatch)
    for _ in "ab":
        runner.queue("head-object", fake_completed(returncode=255, stderr=head))
    path = _legacy_map(tmp_path)

    message = _refused_untouched(runner, capsys, path)

    assert reason in message
    assert "Nothing was cancelled" in message


def test_a_legacy_map_with_a_found_job_is_cancelled(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = _legacy_map(tmp_path)

    code, _payload = _cancel(path, capsys)

    assert code == 0
    assert runner.cancelled == ["a", "b"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(bucket_sha256="0" * 64),
        lambda d: d.pop("bucket_sha256"),
        lambda d: d["shards"][0].update(location={"region": "eu-west-1"}),
    ],
    ids=["bucket", "bucket-dropped", "row-location"],
)
def test_a_result_is_not_written_to_a_rebound_map(
    tmp_path, monkeypatch, capsys, change
):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a")])

    def rebind():
        _edit(path, change)
        return fake_completed()

    runner.cancel_answers["a"] = rebind
    code, payload = _cancel(path, capsys)

    assert code == 4
    (job,) = payload["jobs"]
    assert (job["outcome"], job["recorded"]) == ("cancelled", False)
    assert "record_error" in job
    assert records(path) == {"a": "unknown"}


def _units(index, job, names, recorded=None):
    digest = sb._ids_digest(recorded or names)
    return row(index, job, units=names, units_sha256=digest)


def test_corner_units_must_match_their_digest(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [_units(0, "a", ["TT"], recorded=["FF"])])

    message = _refused_untouched(runner, capsys, path)

    assert "units do not match" in message


def _decks(tmp_path, slices, **header):
    rows = [
        row(index, job, units_sha256=sim_decks_shard_map.units_digest(ids))
        for index, (job, ids) in enumerate(zip("ab", slices, strict=False))
    ]
    return write_map(tmp_path, rows, deck_slices=slices, mode="decks", **header)


def test_a_deck_is_listed_in_one_shard_only(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = _decks(tmp_path, [["d0"], ["d0"]])

    message = _refused_untouched(runner, capsys, path)

    assert "listed more than once" in message


def test_the_fingerprint_identifies_a_deck_request(tmp_path, monkeypatch, capsys):
    """A deck map without a request digest still refuses another deck file."""
    runner = install(tmp_path, monkeypatch)
    submitted = {"decks": [{"id": "d0", "path": "one.spice"}]}
    fingerprint = sim_batch_shards.request_sha256(submitted)
    path = _decks(tmp_path, [["d0"]], fingerprint=fingerprint)
    other = write_request(tmp_path, {"decks": [{"id": "d0", "path": "two.spice"}]})

    message = _refused_untouched(runner, capsys, path, request=other)

    assert "a different request" in message
    code, _payload = _cancel(path, capsys, write_request(tmp_path, submitted))
    assert code == 0
    assert runner.cancelled == ["a"]


@pytest.mark.parametrize(
    "record",
    [
        "cancelled",
        {"outcome": "cancelled"},
        {"job_id": "b", "outcome": "done"},
        {"job_id": "b", "outcome": "finished", "warnings": 17},
        {"job_id": "b", "outcome": "finished", "warnings": [17]},
        {"job_id": "b", "outcome": "finished", "detail": 17},
        {"job_id": "b", "outcome": "nothing_to_cancel", "status_state": 17},
        {"job_id": "b", "outcome": "cancelled", "unterminated_instances": ["i-0a"]},
        {"job_id": "b", "outcome": "unterminated"},
        {
            "job_id": "b",
            "outcome": "nothing_to_cancel",
            "status_state": "done",
            "hint": "queued",
        },
    ],
)
def test_a_bad_saved_record_is_refused_before_any_send(
    tmp_path, monkeypatch, capsys, record
):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a"), row(1, "b", cancel=record)])

    message = _refused_untouched(runner, capsys, path)

    assert "invalid cancel record" in message


def test_another_jobs_record_is_ignored(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    old = {"job_id": "earlier", "outcome": "cancelled"}
    path = write_map(tmp_path, [row(0, "a", cancel=old)])

    code, _payload = _cancel(path, capsys)

    assert code == 0
    assert runner.cancelled == ["a"]


def test_a_confirmed_cancellation_stays_settled(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    runner.cancel_answers["a"] = refused("job a has no instance — nothing to cancel")
    runner.states["a"] = "cancelled"
    path = write_map(tmp_path, [row(0, "a")], **destination())
    assert _cancel(path, capsys)[0] == 0
    after_first = path.read_bytes()
    runner.cancelled.clear()
    runner.cancel_answers["a"] = subprocess.TimeoutExpired("cancel", 900)

    code, payload = _cancel(path, capsys)

    assert code == 0
    assert runner.cancelled == []
    (job,) = payload["jobs"]
    assert (job["outcome"], job["resolved"], job["attempted"]) == (
        "nothing_to_cancel",
        True,
        False,
    )
    assert path.read_bytes() == after_first
    assert FAKE_BUCKET not in path.read_text()
