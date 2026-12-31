"""What ``klt sim --cancel <dir>/batch-shards.json`` refuses before it sends any
cancel (issue #12375): an unusable map, another destination, another request,
a conflicting flag and a directory a run still owns."""

from __future__ import annotations

import json
import threading

import pytest

from helpers.cancel_map_fakes import (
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
from klayout_tools.output_lock import hold_output_dir
from test_sim_batch import _batch_request, _FakeRunner, _status, _write_request
from test_sim_batch_async import _stderr_json


def _refusal(runner, capsys, path, *extra, request=None, code=1):
    """The error envelope of a refused map cancel, which changed nothing."""
    before = path.read_text() if path.is_file() else None
    argv = ["sim", *([str(request)] if request else []), "--cancel", str(path)]

    assert main([*argv, "--format", "json", *extra]) == code

    error = _stderr_json(capsys)["error"]
    assert runner.cancelled == []
    assert (path.read_text() if path.is_file() else None) == before
    return error


def _edit(path, change):
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document))


def _set(**fields):
    return lambda document: document.update(fields)


def _set_row(**fields):
    return lambda document: document["shards"][1].update(fields)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_set(schema_version=2), "unsupported schema_version"),
        (_set(schema_version=True), "unsupported schema_version"),
        (lambda d: d.pop("fingerprint"), "fingerprint"),
        (_set(fingerprint=""), "invalid fingerprint"),
        (_set(hosts=0), "invalid hosts"),
        (_set(hosts="2"), "invalid hosts"),
        (_set(shards={}), "shards must be a list"),
        (_set(shards=[1]), "shards must be a list"),
        (_set_row(job_id="a b"), "invalid recorded job ID"),
        (_set_row(job_id=None), "invalid recorded job ID"),
        (_set_row(job_id="a"), "duplicate shard job id"),
        (_set_row(index=0), "duplicate shard index"),
        (_set_row(index=-1), "invalid shard index"),
        (_set_row(index="1"), "invalid shard index"),
        (_set_row(units_sha256=None), "no units_sha256"),
        (_set_row(state="running"), "unrecognized state"),
        (_set_row(state="failed"), "unrecognized state"),
        (_set_row(location="us-east-1"), "invalid location"),
        (_set(replacement_jobs="a"), "list of job IDs"),
    ],
)
def test_an_unusable_map_is_refused(tmp_path, monkeypatch, capsys, change, reason):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a"), row(1, "b")])
    _edit(path, change)

    error = _refusal(runner, capsys, path)

    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert reason in error["message"]
    assert "Nothing was cancelled" in error["message"]


@pytest.mark.parametrize("content", [None, "{", "[]"])
def test_a_missing_or_unparsable_map_is_refused(tmp_path, monkeypatch, capsys, content):
    runner = install(tmp_path, monkeypatch)
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    if content is not None:
        path.write_text(content)

    error = _refusal(runner, capsys, path)

    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE


def test_a_map_under_another_name_is_refused(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a")]).rename(tmp_path / "old.json")

    error = _refusal(runner, capsys, path)

    assert error["code"] == sb.BATCH_SHARD_FILENAME_CODE
    assert error["message"].startswith("--cancel ")


def test_harvested_job_is_skipped_even_if_still_launched(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(
        tmp_path,
        [row(0, "old"), row(1, "live"), row(2, "old")],
        hosts=2,
        replacement_jobs=["old"],
        probed={"old": "cancelled"},
    )

    assert main(["sim", "--cancel", str(path), "--format", "json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert runner.cancelled == ["live"]
    assert records(path) == {"live": "cancelled"}
    assert payload["skipped"] == [
        {"index": 0, "job_id": "old", "shard_state": "launched", "reason": "replaced"}
    ]


def test_json_job_id_is_not_a_map_path(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "nightly.json").write_text("{}")

    assert main(["sim", "--cancel", "nightly.json", "--format", "json"]) == 0
    assert runner.cancelled == ["nightly.json"]
    assert json.loads(capsys.readouterr().out)["job_id"] == "nightly.json"


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (
            refused(
                "An error occurred (AccessDenied) when calling the GetObject operation"
            ),
            None,
        ),
        (fake_completed("not JSON"), None),
        (fake_completed(_status("running")), "running"),
        (fake_completed(_status("unrecognized")), None),
    ],
)
def test_refusal_without_terminal_evidence_is_unresolved(
    tmp_path, monkeypatch, capsys, status, state
):
    install(tmp_path, monkeypatch)
    runner = _FakeRunner()
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    runner.queue("cancel", refused("nothing to cancel"))
    runner.queue("status.json", status)
    path = write_map(tmp_path, [row(0, "a", "submitted")])

    assert main(["sim", "--cancel", str(path), "--format", "json"]) == 4

    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "incomplete"
    assert payload["unresolved"] == 1
    job = payload["jobs"][0]
    assert job["outcome"] == "nothing_to_cancel"
    assert job["status_state"] == state
    assert job["resolved"] is False
    assert "hint" not in job
    assert records(path) == {"a": "nothing_to_cancel"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("jobs_prefix", "other"),
        ("region", "eu-west-1"),
        ("region", None),
        ("profile", "other"),
        ("bucket_sha256", "0" * 64),
    ],
)
@pytest.mark.parametrize("where", ["header", "row"])
def test_another_recorded_destination_is_refused(
    tmp_path, monkeypatch, capsys, field, value, where
):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a"), row(1, "b")])
    if where == "header":
        _edit(path, _set(**{field: value}))
    else:
        _edit(path, _set_row(location={**destination(), field: value}))

    error = _refusal(runner, capsys, path)

    assert f"records a different batch {field}" in error["message"]


def test_a_map_recording_no_destination_uses_the_resolved_one(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a")])
    _edit(path, lambda d: [d.pop(key) for key in destination()])

    assert main(["sim", "--cancel", str(path), "--format", "json"]) == 0
    assert runner.cancelled == ["a"]


def test_the_fleet_job_store_check_still_applies(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a")])
    (tmp_path / "batch-fleet.env").write_text("BATCH_JOB_BUCKET=other-store\n")

    error = _refusal(runner, capsys, path)

    assert "the job store must match" in error["message"]


def _request(tmp_path):
    request = _batch_request(tmp_path)
    return _write_request(tmp_path, request), request


@pytest.mark.parametrize("field", ["request_sha256", "dispatch_request_sha256"])
def test_a_supplied_request_must_be_the_recorded_one(
    tmp_path, monkeypatch, capsys, field
):
    runner = install(tmp_path, monkeypatch)
    request_path, request = _request(tmp_path)
    digest = sim_batch_shards.corner_request_sha256(request)
    if field == "dispatch_request_sha256":
        digest = sim_batch_shards.dispatched_request_sha256(request)
    path = write_map(tmp_path, [row(0, "a")], **{field: "0" * 64})

    error = _refusal(runner, capsys, path, request=request_path)
    assert "submitted from a different request" in error["message"]

    _edit(path, _set(**{field: digest}))
    argv = ["sim", str(request_path), "--cancel", str(path), "--format", "json"]
    assert main(argv) == 0
    assert records(path) == {"a": "cancelled"}


def test_the_submit_split_flag_is_part_of_the_request(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    request_path, request = _request(tmp_path)
    submitted = {**request, "batch": {**request["batch"], "max_units_per_job": 5}}
    digest = sim_batch_shards.corner_request_sha256(submitted)
    path = write_map(tmp_path, [row(0, "a")], request_sha256=digest)

    _refusal(runner, capsys, path, request=request_path)

    argv = ["sim", str(request_path), "--cancel", str(path), "--format", "json"]
    assert main([*argv, "--max-units-per-job", "5"]) == 0
    assert runner.cancelled == ["a"]


def test_a_deck_request_does_not_match_a_corner_map(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a")])
    request_path = _write_request(tmp_path, {"decks": [{"id": "d0"}]})

    error = _refusal(runner, capsys, path, request=request_path)

    assert "a different kind of request" in error["message"]


def _deck_map(tmp_path, **header):
    """A split deck-list map: one launched shard, one held back before launch."""
    slices = [["d0"], ["d1"]]
    rows = [
        row(index, job, state, units_sha256=sim_decks_shard_map.units_digest(ids))
        for index, (job, state, ids) in enumerate(
            zip(["a", "b"], ["launched", "failed"], slices, strict=True)
        )
    ]
    header = {"deck_slices": slices, "mode": "decks", **header}
    return write_map(tmp_path, rows, **header)


def test_a_split_deck_map_is_cancelled(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    request = {"decks": [{"id": "d0"}, {"id": "d1"}]}
    digest = sim_batch_shards.request_sha256(request)
    path = _deck_map(tmp_path, request_sha256=digest)
    request_path = _write_request(tmp_path, request)
    argv = ["sim", str(request_path), "--cancel", str(path), "--format", "json"]

    assert main(argv) == 0

    payload = json.loads(capsys.readouterr().out)
    assert runner.cancelled == ["a"]
    assert [(i["job_id"], i["reason"]) for i in payload["skipped"]] == [("b", "failed")]


@pytest.mark.parametrize("header", [{"mode": "decks"}, {"deck_slices": [["d0"]]}])
def test_deck_mode_and_slices_must_agree(tmp_path, monkeypatch, capsys, header):
    runner = install(tmp_path, monkeypatch)
    shard = row(0, "a", units_sha256=sim_decks_shard_map.units_digest(["d0"]))
    path = write_map(tmp_path, [shard], **header)

    error = _refusal(runner, capsys, path)

    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert runner.calls == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_set_row(units_sha256="0" * 64), "digest does not match"),
        (_set(hosts=3), "incomplete or invalid"),
    ],
)
def test_an_inconsistent_deck_map_is_refused(
    tmp_path, monkeypatch, capsys, change, reason
):
    runner = install(tmp_path, monkeypatch)
    path = _deck_map(tmp_path)
    _edit(path, change)

    error = _refusal(runner, capsys, path)

    assert reason in error["message"]


def test_a_deck_request_must_declare_the_mapped_decks(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = _deck_map(tmp_path)
    request_path = _write_request(tmp_path, {"decks": [{"id": "d0"}]})

    error = _refusal(runner, capsys, path, request=request_path)

    assert "names decks ['d1']" in error["message"]


@pytest.mark.parametrize(
    "flags",
    [["--dry-run"], ["--submit-only"], ["--attach", "x"], ["--backend", "local"]],
)
def test_the_single_job_flag_conflicts_apply(tmp_path, monkeypatch, capsys, flags):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a")])

    _refusal(runner, capsys, path, *flags, code=2)


def test_a_directory_owned_by_a_run_is_refused(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a")])
    owned, release = threading.Event(), threading.Event()

    def run():
        with hold_output_dir(path.parent):
            owned.set()
            release.wait(30)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert owned.wait(30)
        error = _refusal(runner, capsys, path)
    finally:
        release.set()
        thread.join()

    assert error["code"] == "outdir_locked"
